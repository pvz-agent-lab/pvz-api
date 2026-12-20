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
