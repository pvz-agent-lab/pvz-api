package main

import (
	"database/sql"
	"encoding/json"
	"fmt"
	"testing"
)

func historyCheck(t testing.TB, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func syntheticBranch(sid string, ordinal int) M {
	root := M{"session_id": sid, "generation": ordinal + 1, "tick": 1, "state_version": 0, "phase": "fight"}
	var parent M
	if ordinal > 0 {
		parent = M{"branch": "b0", "checkpoint": "cp-000000000000", "boundary": merge(root, M{"generation": 1})}
	}
	return M{"branch": fmt.Sprint("b", ordinal), "root": root, "tip": root, "parent": parent}
}

func oldJournal(t testing.TB, n int) *backend {
	t.Helper()
	b, err := openBackend(config{State: t.TempDir()})
	historyCheck(t, err)
	t.Cleanup(func() { b.db.Close() })
	s := &session{db: b.db, W: worker{SID: token()}, Saved: map[string]M{}}
	for i := 0; i < n; i++ {
		s.Branches = append(s.Branches, syntheticBranch(s.W.SID, i))
	}
	s.B = asMap(s.Branches[n-1]["tip"])
	s.Branch = str(s.Branches[n-1]["branch"])
	_, err = b.db.Exec("INSERT INTO live VALUES(1,?)", string(encode(s)))
	historyCheck(t, err)
	b.game = s
	return b
}

func loadCursor(db *sql.DB, indexed bool) (*session, int, error) {
	var raw []byte
	if err := db.QueryRow("SELECT data FROM live WHERE slot=1").Scan(&raw); err != nil {
		return nil, 0, err
	}
	s := &session{db: db}
	err := json.Unmarshal(raw, s)
	if err == nil && indexed {
		err = s.restoreHistory()
	}
	return s, len(raw), err
}

func TestBranchUpgrade(t *testing.T) {
	b := oldJournal(t, 520)
	old := b.game.Branches
	// Fail midway. Neither a partial history nor a compact cursor can escape.
	_, err := b.db.Exec("CREATE TRIGGER broken BEFORE INSERT ON branches WHEN NEW.ordinal=7 BEGIN SELECT RAISE(ABORT,'test'); END")
	historyCheck(t, err)
	if _, _, err = loadCursor(b.db, true); err == nil {
		t.Fatal("migration succeeded")
	}
	s, _, err := loadCursor(b.db, false)
	historyCheck(t, err)
	if len(s.Branches) != 520 {
		t.Fatal("migration damaged live")
	}
	_, err = b.db.Exec("DROP TRIGGER broken")
	historyCheck(t, err)
	_, _, err = loadCursor(b.db, true)
	historyCheck(t, err)
	s, size, err := loadCursor(b.db, true)
	historyCheck(t, err)
	if s.Branches != nil || size > 1024 || s.branchCount() != 520 {
		t.Fatal("expanded cursor", size)
	}
	for i := 0; i < len(old); i += 127 {
		rows, err := s.readBranches(i, 127)
		historyCheck(t, err)
		if hash(rows) != hash(old[i:min(i+127, len(old))]) {
			t.Fatalf("page differs at %d", i)
		}
	}
	// Recovery must not read earlier pages, or silently skip a damaged row.
	_, err = b.db.Exec("DELETE FROM branches WHERE ordinal=5")
	historyCheck(t, err)
	s, _, err = loadCursor(b.db, true)
	historyCheck(t, err)
	if _, err = s.readBranches(0, 20); err == nil {
		t.Fatal("hole silently skipped")
	}
	_, err = b.db.Exec("UPDATE branches SET tip='{}' WHERE ordinal=519")
	historyCheck(t, err)
	if _, _, err = loadCursor(b.db, true); err == nil {
		t.Fatal("damaged current tip accepted")
	}
}

func TestBranchTransaction(t *testing.T) {
	b := oldJournal(t, 2)
	s, _, err := loadCursor(b.db, true)
	historyCheck(t, err)
	b.game = s
	sid := s.W.SID
	q := merge(request("checkout", M{"checkpoint": "cp-000000000000"}), M{"session_id": sid, "at": position(s.B)})
	historyCheck(t, b.begin(q, sid, hash(q)))
	s.newBranch = syntheticBranch(sid, 2)
	s.Branch = "b2"
	s.B = asMap(s.newBranch["root"])
	r := M{"ok": true, "branch": "b2"}
	_, err = b.db.Exec("CREATE TRIGGER broken BEFORE INSERT ON live BEGIN SELECT RAISE(ABORT,'test'); END")
	historyCheck(t, err)
	if err = b.finish(q, r); err == nil {
		t.Fatal("fault ignored")
	}
	prior, _, err := loadCursor(b.db, true)
	historyCheck(t, err)
	_, status, _, err := b.lookup(str(q["request_id"]))
	historyCheck(t, err)
	if prior.Branch != "b1" || status != "running" || !b.pending() {
		t.Fatal("partial commit")
	}
	_, err = b.db.Exec("DROP TRIGGER broken")
	historyCheck(t, err)
	historyCheck(t, b.finish(q, r))
	s, _, err = loadCursor(b.db, true)
	historyCheck(t, err)
	b.game = s
	if s.Branch != "b2" || b.pending() {
		t.Fatal("checkout not published")
	}
	q = merge(request("advance", M{"ticks": 10}), M{"session_id": sid, "at": position(s.B), "lease": token()})
	historyCheck(t, b.begin(q, sid, hash(q)))
	s.B = merge(s.B, M{"tick": 11, "state_version": 10})
	s.tipChanged = true
	r = M{"ok": true, "at": position(s.B), "request_id": q["request_id"]}
	historyCheck(t, b.finish(q, r))
	b.game, _, err = loadCursor(b.db, true)
	historyCheck(t, err)
	if hash(b.execute(q)) != hash(r) {
		t.Fatal("same request lost after reload")
	}
	rows, err := b.game.readBranches(1, 2)
	historyCheck(t, err)
	if num(asMap(rows[0]["tip"])["tick"]) != 1 || num(asMap(rows[1]["tip"])["tick"]) != 11 || num(asMap(rows[1]["root"])["tick"]) != 1 {
		t.Fatal("wrong branch changed")
	}
}
