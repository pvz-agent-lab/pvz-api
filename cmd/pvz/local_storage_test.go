package main

import (
	"database/sql"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"reflect"
	"testing"
)

func TestCheckpointLookupFailures(t *testing.T) {
	db, err := sql.Open("sqlite", ":memory:")
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	db.SetMaxOpenConns(1)
	if _, err = db.Exec(vaultSchema); err != nil {
		t.Fatal(err)
	}
	s := session{db: db, Root: M{"durable": true}, Scope: "current", Hash: "unchanged", W: worker{SID: token()},
		B: M{"generation": 2, "tick": 100, "state_version": 7, "phase": "fight"}}
	if err = os.Mkdir(s.W.box(), 0700); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(s.W.box()) })
	insert := func(id, scope, meta string) {
		t.Helper()
		if _, err := db.Exec("INSERT INTO snapshots(id,scope,automatic,metadata,digest,payload) VALUES(?,?,0,?,'bad',x'FF')", id, scope, meta); err != nil {
			t.Fatal(err)
		}
	}
	insert("cp-foreign", "another", "{")
	insert("cp-corrupt", "current", "{")
	insert("cp-mismatch", "current", `{"checkpoint":"cp-wrong","automatic":false,"state_hash":"a","boundary":{},"snapshot_bytes":10}`)
	insert("cp-digest", "current", `{"checkpoint":"cp-digest","automatic":false,"state_hash":"a","boundary":{},"snapshot_bytes":10}`)
	verify := func(id, want string) {
		t.Helper()
		for _, op := range []string{"checkout", "checkpoint.release"} {
			before := hash(&s)
			result := s.run(request(op, M{"checkpoint": id}))
			if result["error"] != want || result["unknown"] != false || hash(&s) != before {
				t.Fatalf("%s %s: got %v, want %s with unchanged session", op, id, result, want)
			}
			if entries, e := os.ReadDir(s.W.box()); e != nil || len(entries) > 0 {
				t.Fatal("unexpected mailbox activity", e)
			}
		}
	}
	verify("cp-absent", "checkpoint_missing")
	verify("cp-foreign", "checkpoint_missing")
	for _, key := range []string{"cp-corrupt", "cp-mismatch", "cp-digest"} {
		verify(key, "snapshot_corrupt")
	}
	if err = db.Close(); err != nil {
		t.Fatal(err)
	}
	verify("cp-absent", "journal_error")
}

func TestLargeCursorPrivacyAndWireLimit(t *testing.T) {
	path := filepath.Join(t.TempDir(), "go-context.json")
	x := cursor{path: path, Names: map[string]string{}, Session: token(), At: "1:1:0"}
	for i := 0; i < 23000; i++ {
		x.Names[fmt.Sprintf("%080d", i)] = fmt.Sprintf("cp-%012d", i)
	}
	if len(encode(x)) <= limit {
		t.Fatal("fixture too small")
	}
	if err := x.save(); err != nil {
		t.Fatal(err)
	}
	var got cursor
	if err := readPrivate(path, &got); err != nil || !reflect.DeepEqual(got.Names, x.Names) {
		t.Fatal("cursor round trip", err)
	}
	if readPrivate(path, &config{}) == nil || send(io.Discard, M{"names": x.Names}) == nil {
		t.Fatal("cursor exemption leaked into service files or RPC")
	}
	link := path + ".link"
	if err := os.Symlink(path, link); err != nil {
		t.Fatal(err)
	}
	if readPrivate(link, &cursor{}) == nil {
		t.Fatal("symlink accepted")
	}
	if err := os.Chmod(path, 0644); err != nil {
		t.Fatal(err)
	}
	if readPrivate(path, &cursor{}) == nil {
		t.Fatal("unsafe cursor permissions accepted")
	}
}
