package main

import (
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func probeFixture(t *testing.T) (*session, M) {
	t.Helper()
	s := &session{
		W:     worker{SID: token(), Container: token(), Instance: token(), Last: "root"},
		B:     M{"generation": 1, "tick": 1, "state_version": 0, "phase": "fight"},
		Row:   M{"event": "observe", "tick": 1, "sun": 50},
		Saved: map[string]M{"cp-a": {"handle": 3}, "cp-b": {"handle": 4}},
	}
	s.Hash = stateHash(s.Row)
	if err := os.Mkdir(s.W.box(), 0700); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(s.W.box()) })
	return s, M{"instance": s.W.Instance, "last_request": "root", "seq": 0,
		"generation": 1, "version": 0, "blocked": false, "handles": []any{4, 3}}
}

func TestProbeBoundary(t *testing.T) {
	s, status := probeFixture(t)
	row := merge(s.Row, M{"event": "inspect", "n": 0})
	for _, reply := range []M{status, merge(status, M{"branch": "legacy"})} {
		if err := s.matchNative(reply, row); err != nil {
			t.Fatal(err)
		}
	}
	for _, changed := range []M{
		{"instance": "other"}, {"last_request": "other"}, {"seq": nil}, {"seq": 1},
		{"generation": 2}, {"version": false}, {"version": 1}, {"blocked": true},
		{"handles": nil}, {"handles": []any{3}}, {"handles": []any{3, 3}}, {"handles": []any{3, 5}},
	} {
		if s.matchNative(merge(status, changed), row) == nil {
			t.Errorf("accepted wrong status: %v", changed)
		}
	}
	for _, changed := range []M{nil, merge(row, M{"sun": 51}), merge(row, M{"tick": 2})} {
		if s.matchNative(status, changed) == nil {
			t.Errorf("accepted wrong state: %v", changed)
		}
	}
}

func TestFreshProbeWithoutDocker(t *testing.T) {
	s, status := probeFixture(t)
	bin := t.TempDir()
	t.Setenv("PATH", bin)
	marker := filepath.Join(bin, "unexpected")
	t.Setenv("DOCKER_MARKER", marker)
	if err := os.WriteFile(filepath.Join(bin, "docker"), []byte("#!/bin/sh\n: > \"$DOCKER_MARKER\"\nexit 1\n"), 0700); err != nil {
		t.Fatal(err)
	}
	for _, test := range []struct{ mode, op string }{
		{"ok", "observe"}, {"ok", "lease.renew"}, {"nonce", "observe"},
		{"instance", "checkpoint.list"}, {"version", "checkout"},
	} {
		done := make(chan error, 1)
		go func() {
			end := time.Now().Add(time.Second)
			for time.Now().Before(end) {
				data, err := os.ReadFile(s.W.path("inspect"))
				if os.IsNotExist(err) {
					time.Sleep(time.Millisecond)
					continue
				}
				if err != nil {
					done <- err
					return
				}
				if err := os.Remove(s.W.path("inspect")); err != nil {
					done <- err
					return
				}
				header := merge(status, M{"nonce": string(data)})
				if test.mode != "ok" {
					header[test.mode] = "wrong"
				}
				body := fmt.Sprintf("%s\n%s\n", encode(s.Row), encode(header))
				done <- atomicFile(s.W.path("status-"+string(data)), []byte(body))
				return
			}
			done <- fmt.Errorf("no challenge published")
		}()
		var r M
		if readOnly(test.op) {
			r = s.read(test.op)
		} else {
			r = s.run(request(test.op, M{"checkpoint": "cp-a"}))
		}
		if err := <-done; err != nil {
			t.Fatal(err)
		}
		if test.mode == "ok" {
			if r["worker_alive"] != true || r["checkout_allowed"] != true {
				t.Fatal(r)
			}
		} else if r["error"] != "worker_unverified" || r["observation"] != nil || r["checkout_allowed"] != false {
			t.Fatalf("invalid %s accepted: %v", test.mode, r)
		}
		if exists(marker) || exists(s.W.path("request-1")) || s.W.Seq != 0 || s.W.Instance != status["instance"] {
			t.Fatal("probe invoked Docker, affected identity or issued a native action")
		}
	}
}
