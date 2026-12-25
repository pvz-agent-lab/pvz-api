package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func evidenceWorker(t *testing.T) *worker {
	t.Helper()
	w := &worker{SID: token(), folder: filepath.Join(t.TempDir(), "session")}
	if err := os.Mkdir(w.box(), 0700); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(w.box()) })
	if err := os.Mkdir(w.folder, 0700); err != nil {
		t.Fatal(err)
	}
	return w
}

func putEvidence(t *testing.T, path, value string) {
	t.Helper()
	if err := os.WriteFile(path, []byte(value), 0600); err != nil {
		t.Fatal(err)
	}
}

func wantEvidence(t *testing.T, path, value string) {
	t.Helper()
	data, err := os.ReadFile(path)
	if err != nil || string(data) != value {
		t.Fatalf("missing or altered evidence %s: %v", filepath.Base(path), err)
	}
	if st, err := os.Stat(path); err != nil || st.Mode().Perm()&0077 != 0 {
		t.Fatal("evidence permissions")
	}
}

func evidenceReport(t *testing.T, folder string) mailboxReport {
	t.Helper()
	var r mailboxReport
	if err := readPrivate(filepath.Join(folder, "diagnostics", "archive.json"), &r); err != nil {
		t.Fatal(err)
	}
	return r
}

func TestMailboxNormalClose(t *testing.T) {
	w := evidenceWorker(t)
	for _, filename := range workerLogs {
		putEvidence(t, w.path(filename), filename)
	}
	for i := 0; i < 2; i++ {
		if err := w.close(); err != nil || exists(w.box()) {
			t.Fatal("close failed", err)
		}
		report := evidenceReport(t, w.folder)
		if !report.Complete {
			t.Fatal("incomplete archive")
		}
		for _, filename := range workerLogs {
			if report.Files[filename] != "archived" {
				t.Fatal("missing log status")
			}
			wantEvidence(t, filepath.Join(w.folder, filename), filename)
		}
	}
}

func TestMailboxIncompleteReplyAndLogReadFailure(t *testing.T) {
	w := evidenceWorker(t)
	putEvidence(t, w.path("reply-0"), "private fragment")
	putEvidence(t, w.path("reply.tmp"), "partial")
	if _, _, err := w.receive(0, "root"); err == nil {
		t.Fatal("accepted truncated reply")
	}
	if err := os.Mkdir(w.path("probe.log"), 0700); err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 2; i++ {
		if err := w.close(); err == nil {
			t.Fatal("read error ignored")
		}
		r := evidenceReport(t, w.folder)
		if r.Complete || !strings.HasPrefix(r.Files["probe.log"], "failed:") || r.Files["waves.bin"] != "missing" ||
			r.Files["reply-0"] != "quarantined" {
			t.Fatal("incorrect disposition")
		}
		wantEvidence(t, w.path("reply-0"), "private fragment")
		wantEvidence(t, filepath.Join(w.folder, "diagnostics", "mailbox", "reply.tmp"), "partial")
	}
	if err := os.Remove(w.path("probe.log")); err != nil {
		t.Fatal(err)
	}
	if err := w.close(); err != nil || exists(w.box()) {
		t.Fatal("retry failed", err)
	}
	wantEvidence(t, filepath.Join(w.folder, "diagnostics", "mailbox", "reply-0"), "private fragment")
	var failed mailboxReport
	if err := readPrivate(filepath.Join(w.folder, "diagnostics", "first-failure.json"), &failed); err != nil || failed.Complete || !strings.HasPrefix(failed.Files["probe.log"], "failed:") {
		t.Fatal("lost original failure after retry")
	}
	if exists(filepath.Join(w.folder, "000000.jsonl.gz")) || w.Instance != "" || w.Last != "" {
		t.Fatal("promoted evidence")
	}
}

func TestMailboxDestinationFailure(t *testing.T) {
	for _, dst := range []string{"probe.log", "diagnostics/mailbox/reply-0", "diagnostics/archive.json"} {
		t.Run(dst, func(t *testing.T) {
			w := evidenceWorker(t)
			putEvidence(t, w.path("probe.log"), "log")
			putEvidence(t, w.path("reply-0"), "private")
			blocked := filepath.Join(w.folder, dst)
			if err := os.MkdirAll(blocked, 0700); err != nil {
				t.Fatal(err)
			}
			if err := w.close(); err == nil {
				t.Fatal("ignored destination failure")
			}
			wantEvidence(t, w.path("probe.log"), "log")
			wantEvidence(t, w.path("reply-0"), "private")
			if err := os.Remove(blocked); err != nil {
				t.Fatal(err)
			}
			if err := w.close(); err != nil || exists(w.box()) {
				t.Fatal("cleanup retry", err)
			}
			wantEvidence(t, filepath.Join(w.folder, "diagnostics", "mailbox", "reply-0"), "private")
			wantEvidence(t, filepath.Join(w.folder, "probe.log"), "log")
		})
	}
}

func TestMailboxNoSymlink(t *testing.T) {
	w := evidenceWorker(t)
	if err := os.Symlink("/dev/null", w.path("reply.tmp")); err != nil {
		t.Fatal(err)
	}
	if err := w.close(); err == nil || !exists(w.path("reply.tmp")) {
		t.Fatal("followed mailbox link")
	}
}

// Only this temporary executable is on PATH. It simulates a detached startup
// failure and "No such container" during recovery, without reaching Docker.
func absentWorker(t *testing.T) {
	t.Helper()
	dir := t.TempDir()
	script := `#!/bin/sh
case "$1" in
 image) printf 'sha256:fixture {"lab.pvz.runtime":"files-v3","lab.pvz.checksums":"%064d libavz.dll;%064d worker.sh"}\n' 0 0 ;;
 run)
    for arg do
        case "$arg" in /var/tmp/pvz-live-*:/*) printf 'startup failed' > "${arg%:/out}/archive-error" ;; esac
    done
    exit 1 ;;
 container) echo 'No such container' >&2; exit 1 ;;
 *) exit 2 ;;
esac
`
	if err := os.WriteFile(filepath.Join(dir, "docker"), []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", dir)
}

func TestMailboxStartupFailure(t *testing.T) {
	absentWorker(t)
	dir := t.TempDir()
	game := filepath.Join(dir, "test.zip")
	putEvidence(t, game, "fixture")
	b, err := openBackend(config{State: dir, Game: game})
	if err != nil {
		t.Fatal(err)
	}
	defer b.db.Close()
	spec, err := decode([]byte(`{"mode":13,"start_flags":24,"sun":750,"deck":[0,1,3,2,20,30,16,8,27,57],"layout":[[2,1,0,0,0]]}`))
	if err != nil {
		t.Fatal(err)
	}
	result := b.dispatch(request("session.create", M{"seed": 42, "scenario": spec}))
	sid := str(result["session_id"])
	if result["error"] != "worker_start_failed" || result["unknown"] != false || !validSID(sid) || b.pending() || b.game != nil {
		t.Fatal("incorrect startup disposition", result["error"])
	}
	w := worker{SID: sid, folder: b.folder(sid)}
	r := evidenceReport(t, w.folder)
	if !r.Complete || r.Cause == "" || exists(w.box()) || strings.Contains(string(encode(result)), "startup failed") {
		t.Fatal("invalid startup archive")
	}
	wantEvidence(t, filepath.Join(w.folder, "diagnostics", "mailbox", "archive-error"), "startup failed")
}

func TestMailboxGoneRecovery(t *testing.T) {
	absentWorker(t)
	w := evidenceWorker(t)
	b, err := openBackend(config{State: t.TempDir()})
	if err != nil {
		t.Fatal(err)
	}
	defer b.db.Close()
	w.folder = b.folder(w.SID)
	q := request("session.create", M{})
	if err = b.begin(q, w.SID, hash(q)); err != nil {
		t.Fatal(err)
	}
	putEvidence(t, w.path("reply-0"), "not committed")
	if err = os.Mkdir(w.path("probe.log"), 0700); err != nil {
		t.Fatal(err)
	}
	if err = b.recover(); err == nil || !b.pending() {
		t.Fatal("lost recovery intent")
	}
	wantEvidence(t, w.path("reply-0"), "not committed")
	if err = os.Remove(w.path("probe.log")); err != nil {
		t.Fatal(err)
	}
	if err = b.recover(); err != nil || b.pending() || b.game != nil || exists(w.box()) {
		t.Fatal("recovery retry failed", err)
	}
	if err = b.recover(); err != nil {
		t.Fatal(err)
	}
	if evidenceReport(t, w.folder).Cause != gone.Error() {
		t.Fatal("missing exit cause")
	}
	wantEvidence(t, filepath.Join(w.folder, "diagnostics", "mailbox", "reply-0"), "not committed")
}

func TestMailboxUnconfirmedExit(t *testing.T) {
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, "docker"), []byte("#!/bin/sh\necho 'No such file or directory' >&2\nexit 1\n"), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", dir)
	w := evidenceWorker(t)
	w.Container = token()
	putEvidence(t, w.path("reply-1"), "pending")
	if err := w.close(); err == nil {
		t.Fatal("mistook a missing file for a released container")
	}
	wantEvidence(t, w.path("reply-1"), "pending")
	absentWorker(t)
	if err := w.close(); err != nil || exists(w.box()) {
		t.Fatal("gone worker not cleaned", err)
	}
	if evidenceReport(t, w.folder).Cause != gone.Error() {
		t.Fatal("missing disappearance reason")
	}
	wantEvidence(t, filepath.Join(w.folder, "diagnostics", "mailbox", "reply-1"), "pending")
}
