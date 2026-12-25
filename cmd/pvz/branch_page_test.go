package main

import (
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func historyFixture(t *testing.T, count int) *backend {
	t.Helper()
	s := &session{W: worker{SID: token(), folder: t.TempDir()}, B: M{"generation": 1, "tick": 7, "state_version": 8, "phase": "fight"}}
	for i := 0; i < count; i++ {
		s.Branches = append(s.Branches, M{"branch": fmt.Sprint("b", i), "root": s.B, "tip": s.B, "parent": M{"branch": "b0", "checkpoint": "same", "boundary": s.B}})
	}
	return &backend{game: s}
}

func TestBranchPages(t *testing.T) {
	b := historyFixture(t, branchBatch+1)
	s := b.game
	call := func(p M) M {
		q := request("branch.list", p)
		q["session_id"] = s.W.SID
		q["request_id"] = strings.Repeat("x", 96)
		r := b.dispatch(q)
		if len(encode(r)) > limit {
			t.Fatal("response too large")
		}
		return r
	}
	old := call(M{})
	if hash(old["branches"]) != hash(s.Branches) || old["next_cursor"] != nil {
		t.Fatal("legacy list truncated")
	}
	first := call(M{"cursor": "start"})
	if hash(first["branches"]) != hash(s.Branches[:branchBatch]) {
		t.Fatal("wrong first page")
	}
	s.Branches = append(s.Branches, M{"branch": "new"})
	last := call(M{"cursor": first["next_cursor"]})
	if hash(last["branches"]) != hash(s.Branches[branchBatch:branchBatch+1]) || last["next_cursor"] != nil {
		t.Fatal("scan did not end at original count")
	}
	for _, bad := range []any{nil, 42, "", "other:1:2", s.W.SID + ":-1:2", s.W.SID + ":2:2", s.W.SID + ":1:9999"} {
		if call(M{"cursor": bad})["error"] != "invalid_cursor" {
			t.Fatalf("bad cursor %v", bad)
		}
	}
	s.Branches = []M{{"text": strings.Repeat("冰\n", 250000)}, {"text": strings.Repeat("冰\n", 250000)}}
	if call(M{})["error"] != "branch_pagination_required" {
		t.Fatal("legacy failure")
	}
	first = call(M{"cursor": "start"})
	last = call(M{"cursor": first["next_cursor"]})
	if hash(first["branches"]) != hash(s.Branches[:1]) || hash(last["branches"]) != hash(s.Branches[1:]) || last["next_cursor"] != nil {
		t.Fatal("byte split")
	}
	s.Branches[0]["text"] = strings.Repeat("x", limit)
	if call(M{"cursor": "start"})["error"] != "branch_entry_too_large" {
		t.Fatal("oversized entry")
	}
}

func TestBranchCLIAndSDK(t *testing.T) {
	b := oldJournal(t, 18000)
	expected := b.game.Branches
	indexed, _, err := loadCursor(b.db, true)
	historyCheck(t, err)
	b.game = indexed
	path := filepath.Join(t.TempDir(), "s")
	l, err := net.Listen("unix", path)
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	go func() {
		for {
			c, e := l.Accept()
			if e != nil {
				return
			}
			go b.handle(c, l)
		}
	}()
	sid := b.game.W.SID
	args := []string{"branch", "list", "--session", sid, "--socket", path}
	cli := func(args []string) M {
		t.Helper()
		binary := os.Getenv("PVZ_BRANCH_TEST_BINARY")
		if binary == "" {
			return run(args)
		}
		cmd := exec.Command(binary, args...)
		raw, err := cmd.Output()
		r, decodeErr := decode(raw)
		if decodeErr != nil || (err != nil && (cmd.ProcessState == nil || cmd.ProcessState.ExitCode() != 2 || r["ok"] != false)) || (err == nil && r["ok"] != true) {
			t.Fatalf("CLI response: %v %v", err, decodeErr)
		}
		return r
	}
	if r := cli(args); r["error"] != "branch_pagination_required" {
		t.Fatal(r["error"])
	}
	pos := 0
	for cursor := "start"; cursor != ""; {
		r := cli(append(args, "--cursor", cursor))
		rows := list(r["branches"])
		if r["ok"] != true || len(rows) == 0 || pos+len(rows) > 18000 || hash(rows) != hash(expected[pos:pos+len(rows)]) {
			t.Fatalf("wrong CLI page at %d: %v", pos, r["error"])
		}
		pos += len(rows)
		cursor = str(r["next_cursor"])
	}
	if pos != 18000 {
		t.Fatal(pos)
	}
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("SDK integration requires Python 3")
	}
	cmd := exec.Command("python3", "-B", "-c", `
import sys
from pvz_control import Client, ControlError
sid = sys.argv[2]
with Client(sys.argv[1]) as c:
    try:
        c.request("branch.list", session=sid)
    except ControlError as exc:
        assert exc.code == "branch_pagination_required"
    else:
        raise AssertionError("oversized legacy request succeeded")
    count = 0
    for b in c.iter_branches(sid):
        assert b["branch"] == f"b{count}"
        assert b["tip"] == b["root"]
        assert b["tip"]["generation"] == count + 1
        if count:
            assert b["parent"]["boundary"]["generation"] == 1
        else:
            assert b["parent"] is None
        count += 1
    assert count == 18000
`, path, sid)
	cmd.Dir = "../.."
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("SDK: %v %s", err, out)
	}
}
