package main

import (
	"bytes"
	"encoding/binary"
	"errors"
	"io"
	"os"
	"path/filepath"
	"testing"
)

func TestFraming(t *testing.T) {
	var buf bytes.Buffer
	in := request("session.list", M{})
	if err := send(&buf, in); err != nil {
		t.Fatal(err)
	}
	raw := buf.Bytes()
	if int(binary.LittleEndian.Uint32(raw[:4])) != len(raw)-4 {
		t.Fatal("wrong length")
	}
	result, err := receive(io.MultiReader(bytes.NewReader(raw[:2]), bytes.NewReader(raw[2:5]), bytes.NewReader(raw[5:])))
	if err != nil || hash(result) != hash(in) {
		t.Fatal(result, err)
	}
	for _, bad := range [][]byte{{0, 0, 0, 0}, {1, 0, 32, 0}, raw[:len(raw)-1]} {
		if _, err = receive(bytes.NewReader(bad)); err == nil {
			t.Fatal("invalid frame accepted")
		}
	}
}

func TestInputs(t *testing.T) {
	raw := []byte(`{"mode":13,"start_flags":24,"sun":750,"deck":[0,1,3,2,20,30,16,8,27,57],"layout":[[2,1,0,0,0],[5,1,0,0,0]]}`)
	spec, err := decode(raw)
	if err != nil {
		t.Fatal(err)
	}
	s, err := parseScenario(spec)
	if err != nil || string(s.input) != "1 13 24 750 2\n0 1 3 2 20 30 16 8 27 57\n2 1 0 0 0\n5 1 0 0 0\n" {
		t.Fatal(s, err)
	}
	for _, bad := range []M{{"start_flags": 1}, {"mode": 10}, {"deck": []int{1}}, {"save": "../x"}, {"save_base64": "bad"}, {"mode": true}, {"layout": []any{[]any{0, 1, 1, 0, 0}}}} {
		if _, err := parseScenario(merge(spec, bad)); err == nil {
			t.Fatal(bad)
		}
	}
}

func TestServerBoundaries(t *testing.T) {
	b, err := openBackend(config{State: t.TempDir()})
	if err != nil {
		t.Fatal(err)
	}
	defer b.db.Close()
	s := &session{W: worker{SID: token()}, B: M{"generation": 2, "tick": 20, "state_version": 3, "phase": "fight"}, Root: M{"flags": 2022}, Saved: map[string]M{}}
	b.game = s
	acquire := request("lease.acquire", M{})
	acquire["session_id"] = s.W.SID
	acquire["at"] = "2:20:3"
	lease := b.dispatch(acquire)
	if lease["ok"] != true || str(lease["lease"]) == "" || hash(b.dispatch(acquire)) != hash(lease) {
		t.Fatal("idempotent grant")
	}
	r := b.dispatch(request("request.show", M{"id": acquire["request_id"]}))
	if asMap(r["response"])["lease"] != nil {
		t.Fatal("leaked lease")
	}
	step := merge(request("advance", M{"ticks": 10}), M{"session_id": s.W.SID, "lease": lease["lease"], "at": "1:20:3"})
	for _, test := range []struct{ at, code string }{{"1:20:3", "stale_generation"}, {"2:19:3", "stale_observation"}} {
		step["at"] = test.at
		if b.dispatch(step)["error"] != test.code {
			t.Fatal(test.code)
		}
	}
	step["at"] = "2:20:3"
	step["request_id"] = acquire["request_id"]
	if b.dispatch(step)["error"] != "request_conflict" {
		t.Fatal("ID conflict accepted")
	}
}

func TestConfirmedTerminal(t *testing.T) {
	for _, flags := range []int{2022, 2024} {
		s := &session{W: worker{SID: token(), folder: t.TempDir()}, B: M{"generation": 1, "tick": 9, "state_version": 8, "phase": "fight"}, Root: M{"flags": 2022}, Branches: []M{{"branch": "b0"}}}
		row := M{"ui": 2, "tick": 10, "previous_flags": 2022, "flags": flags, "wave": 0, "event": "round_complete"}
		r := M{"ui": 2, "code": "round_complete", "generation": 1, "version": 9, "frames": 1, "executed_ticks": 1, "blocked": true, "previous_flags": 2022, "flags": flags, "state_hash": stateHash(row)}
		out := s.commit(request("advance", M{"ticks": 5000}), r, row, false)
		if (out["outcome"] == "round_complete") != (flags == 2024) {
			t.Fatal(out)
		}
		if flags == 2022 && out["unknown"] != true {
			t.Fatal("bad completion should be unknown")
		}
	}
}
func TestPrivateState(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "test")
	if err := atomicFile(path, encode(M{"k": "v"})); err != nil {
		t.Fatal(err)
	}
	var m M
	if err := readPrivate(path, &m); err != nil || m["k"] != "v" {
		t.Fatal(err)
	}
	if err := os.Chmod(path, 0644); err != nil {
		t.Fatal(err)
	}
	if readPrivate(path, &m) == nil {
		t.Fatal("insecure permissions")
	}
	l, e := lockFile(filepath.Join(dir, "lock"))
	if e != nil {
		t.Fatal(e)
	}
	defer l.Close()
	if _, e = lockFile(filepath.Join(dir, "lock")); e == nil {
		t.Fatal("concurrent writer")
	}
	if err := os.WriteFile(filepath.Join(dir, "journal.sqlite"), nil, 0600); err != nil {
		t.Fatal(err)
	}
	if _, e = openBackend(config{State: dir}); e == nil || errors.Is(e, os.ErrNotExist) {
		t.Fatal("legacy database accepted")
	}
}
