package main

import (
	"fmt"
	"os"
	"path/filepath"
	"testing"
)

func TestInterruptedWrite(t *testing.T) {
	cfg := config{State: t.TempDir()}
	b, err := openBackend(cfg)
	if err != nil {
		t.Fatal(err)
	}
	sid := token()
	q := request("advance", M{"ticks": 23})
	q["session_id"] = sid
	q["lease"] = "private"
	q["at"] = "1:1:0"
	if err = b.begin(q, sid, hash(q)); err != nil {
		t.Fatal(err)
	}
	var raw string
	if err = b.db.QueryRow("SELECT data FROM pending").Scan(&raw); err != nil {
		t.Fatal(err)
	}
	intent, err := decode([]byte(raw))
	if err != nil || intent["lease"] != nil {
		t.Fatal("private token persisted")
	}
	// An in-flight write may not be overwritten by another intent.
	if !b.pending() {
		t.Fatal("lost intent")
	}
	if err = b.begin(request("advance", M{"ticks": 1}), sid, "different"); err == nil {
		t.Fatal("overwrote pending intent")
	}
	if err = b.finish(q, M{"ok": false, "error": "execution_unknown", "unknown": true}); err != nil {
		t.Fatal(err)
	}
	defer b.db.Close()
	_, status, reply, err := b.lookup(str(q["request_id"]))
	if err != nil || status != "unknown" || reply["unknown"] != true || !b.pending() {
		t.Fatal(status, reply, err)
	}
}
func TestVerifiedTrace(t *testing.T) {
	// This test exercises projection, not in-game execution.
	w := worker{SID: token(), folder: t.TempDir()}
	if err := os.Mkdir(w.box(), 0700); err != nil {
		t.Fatal(err)
	}
	defer os.RemoveAll(w.box())
	frame := M{"tick": 1, "wave": 0, "ui": 3, "plants": [][]int{{99, 1, 2, 0, 300, 0, 0, 0, 0, 0}}, "zombies": [][]int{}, "n": 0, "event": "observe"}
	receipt := M{"seq": 0, "instance": "test", "request_id": "root", "blocked": false, "executed_ticks": 0}
	raw := fmt.Sprintf("%s\r\n%s\r\n", encode(frame), encode(receipt))
	if err := os.WriteFile(w.path("reply-0"), []byte(raw), 0600); err != nil {
		t.Fatal(err)
	}
	r, row, err := w.receive(0, "root")
	if err != nil || stateHash(row) != r["state_hash"] || r["trace_sha256"] != sha([]byte(fmt.Sprintf("%s\r\n", encode(frame)))) {
		t.Fatal(err, r)
	}
	got := project(w.folder, r, 0)
	if num(got["frames"]) != 1 {
		t.Fatal(got)
	}
	if err = os.WriteFile(filepath.Join(w.folder, str(r["trace"])), nil, 0600); err != nil {
		t.Fatal(err)
	}
	if project(w.folder, r, 0)["error"] != "record_corrupt" {
		t.Fatal("accepted bad trace")
	}
}

func TestManagedWriteBarrier(t *testing.T) {
	x := cursor{path: filepath.Join(t.TempDir(), "state"), Session: token(), At: "1:1:0", Names: map[string]string{}, Pending: M{"op": "advance", "id": "previous"}}
	r := x.run(request("advance", M{"ticks": 1}), "")
	if r["error"] != "pending_request" || r["pending_request_id"] != "previous" {
		t.Fatal(r)
	}
	x.finish(M{"ok": false, "unknown": true})
	if x.Pending == nil {
		t.Fatal("unconfirmed write unblocked the cursor")
	}
	x.finish(M{"ok": true, "at": "1:24:23"})
	if x.Pending != nil || x.At != "1:24:23" {
		t.Fatal("confirmed cursor not restored")
	}
}

func TestUnavailableWorkerCannotOfferCheckpoints(t *testing.T) {
	s := &session{
		W: worker{SID: token()}, B: M{"generation": 1, "tick": 2, "state_version": 1, "phase": "fight"},
		Saved: map[string]M{"cp-one": {"handle": 1}}, Branch: "b0",
	}
	if err := os.Mkdir(s.W.box(), 0700); err != nil {
		t.Fatal(err)
	}
	defer os.RemoveAll(s.W.box())
	for _, code := range []string{"worker_unverified", "worker_exited"} {
		if code == "worker_exited" {
			if err := os.WriteFile(s.W.path("finished"), []byte("done"), 0600); err != nil {
				t.Fatal(err)
			}
		}
		for _, op := range []string{"session.show", "observe", "checkpoint.list"} {
			r := s.read(op)
			if r["worker_error"] != code || r["worker_alive"] != false || r["blocked"] != true ||
				r["checkout_allowed"] != false || r["observation"] != nil || r["checkpoints"] != nil ||
				(op != "session.show" && r["error"] != code) {
				t.Fatalf("%s: stale observation or restore handle: %v", op, r)
			}
		}
		r := s.run(request("checkout", M{"checkpoint": "cp-one"}))
		if r["error"] != code || r["unknown"] != false || exists(s.W.path("request-1")) {
			t.Fatal("published a write without a verified worker", r)
		}
	}
}

func TestMissingConfigNotAnEmptyService(t *testing.T) {
	dir := t.TempDir()
	if err := os.Chmod(dir, 0700); err != nil {
		t.Fatal(err)
	}
	q := request("session.list", M{})
	if r := managed(dir, nil, q, ""); r["ok"] != true || r["request_id"] != q["request_id"] {
		t.Fatal(r)
	}
	if e := os.Mkdir(filepath.Join(dir, "state"), 0700); e != nil {
		t.Fatal(e)
	}
	if e := os.WriteFile(filepath.Join(dir, "state", "engine"), []byte("pvz-go-v1\n"), 0600); e != nil {
		t.Fatal(e)
	}
	if r := managed(dir, nil, q, ""); r["error"] != "service_unavailable" || r["sessions"] != nil {
		t.Fatal("unverified session list", r)
	}
}

func TestCloseAfterInterruptedRequestClearsCursor(t *testing.T) {
	dir := t.TempDir()
	x := cursor{path: filepath.Join(dir, "go-context.json"), Session: token(), At: "1:1:0",
		Names: map[string]string{}, Pending: M{"id": "close", "op": "session.close",
			"interrupted": M{"id": "old", "op": "advance"}},
	}
	if err := x.save(); err != nil {
		t.Fatal(err)
	}
	x.finish(M{"ok": true, "closed": true, "session_id": x.Session, "at": x.At})
	if x.Pending != nil || x.Session != "" {
		t.Fatal("close restored obsolete pending request", x)
	}
}

func TestRejectedClosePreservesInterruptedRequest(t *testing.T) {
	x := cursor{path: filepath.Join(t.TempDir(), "go-context.json"), Session: token(), At: "1:1:0",
		Names: map[string]string{}, Pending: M{"id": "close", "op": "session.close", "interrupted": M{"id": "old", "op": "advance"}}}
	x.finish(M{"ok": false, "error": "lease_expired"})
	var saved cursor
	if err := readPrivate(x.path, &saved); err != nil || saved.Session != x.Session || saved.Pending["id"] != "old" {
		t.Fatal("rejected close lost interrupted request", err, saved)
	}
}
