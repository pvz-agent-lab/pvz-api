package main

import (
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"syscall"
)

// These have historical consumers in the session directory. Everything else
// stays outside the trace namespace, including malformed and temporary replies.
var workerLogs = [...]string{"probe.log", "waves.bin", "selfcheck.log", "raw-fp.csv", "finished"}

type mailboxReport struct {
	Cause    string            `json:"cause,omitempty"`
	Complete bool              `json:"archive_complete"`
	Files    map[string]string `json:"files"`
}

func syncMailboxDir(dir string) error {
	d, err := os.Open(dir)
	if err != nil {
		return err
	}
	defer d.Close()
	return d.Sync()
}

// A single advance can leave a very large reply. Never follow a link, wait on
// a pipe, or replace a previous copy with an incomplete file.
func copyEvidence(src, dst string) error {
	in, err := os.OpenFile(src, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return err
	}
	defer in.Close()
	st, err := in.Stat()
	if err != nil {
		return err
	}
	if !st.Mode().IsRegular() {
		return errors.New("not a regular file")
	}
	tmp, err := os.CreateTemp(filepath.Dir(dst), ".evidence-*")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	n, err := io.Copy(tmp, in)
	if err == nil && n != st.Size() {
		err = io.ErrUnexpectedEOF
	}
	if err == nil {
		err = tmp.Sync()
	}
	closeErr := tmp.Close()
	if err != nil {
		return err
	}
	if closeErr != nil {
		return closeErr
	}
	return os.Rename(tmp.Name(), dst)
}

// Call only after the worker has stopped. Neither diagnostics nor their manifest
// constitute an acknowledged receipt. Only receive + journal commit can do that.
func (w *worker) archiveMailbox(cause error) error {
	if !validSID(w.SID) {
		return errors.New("invalid worker name")
	}
	if _, err := os.Lstat(w.box()); errors.Is(err, os.ErrNotExist) {
		return nil
	} else if err != nil {
		return err
	}
	diag := filepath.Join(w.folder, "diagnostics")
	files := filepath.Join(diag, "mailbox")
	for _, dir := range []string{w.box(), w.folder, diag, files} {
		if err := private(dir); err != nil {
			return err
		}
	}
	entries, err := os.ReadDir(w.box())
	if err != nil {
		return err
	}
	report := mailboxReport{Files: make(map[string]string)}
	if cause != nil {
		report.Cause = cause.Error()
	}
	for _, name := range workerLogs {
		report.Files[name] = "missing"
	}
	report.Complete = true
	for _, entry := range entries {
		name := entry.Name()
		dir, status := files, "quarantined"
		if _, log := report.Files[name]; log {
			dir, status = w.folder, "archived"
		}
		if err := copyEvidence(w.path(name), filepath.Join(dir, name)); err != nil {
			report.Complete = false
			status = "failed: " + err.Error()
		}
		report.Files[name] = status
	}
	// Commit file contents and directory entries before the manifest, and
	// do not remove the source until that manifest is durable too.
	for _, dir := range []string{files, w.folder} {
		if err := syncMailboxDir(dir); err != nil {
			return fmt.Errorf("sync worker evidence: %w", err)
		}
	}
	// A later successful retry replaces the current disposition. Preserve
	// the initial failure separately, without accumulating copies on retries.
	first := filepath.Join(diag, "first-failure.json")
	if !report.Complete && !exists(first) {
		if err := atomicFile(first, encode(report)); err != nil {
			return err
		}
	}
	if err := atomicFile(filepath.Join(diag, "archive.json"), encode(report)); err != nil {
		return fmt.Errorf("worker evidence manifest: %w", err)
	}
	if !report.Complete {
		return errors.New("worker evidence incomplete; mailbox retained for retry")
	}
	return os.RemoveAll(w.box())
}
