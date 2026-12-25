package main

import (
	"bytes"
	"compress/gzip"
	"database/sql"
	"errors"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
)

// Only this controller can supply a snapshot to the private game mailbox.
// The client supplies a reference, never a path or native bytes.
const vaultSchema = `
CREATE TABLE IF NOT EXISTS snapshots (
 ordinal INTEGER PRIMARY KEY AUTOINCREMENT,
 id TEXT NOT NULL UNIQUE, scope TEXT NOT NULL, automatic INTEGER NOT NULL,
 metadata TEXT NOT NULL, digest TEXT NOT NULL, payload BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS snapshot_scope ON snapshots(scope,automatic,ordinal);`

func (s *session) durable() bool { return s.Root["durable"] == true }

var errSnapshotCorrupt = errors.New("invalid stored snapshot")

func checkpointError(err error) M {
	var result M
	switch {
	case errors.Is(err, sql.ErrNoRows):
		result = failure("checkpoint_missing")
	case errors.Is(err, errSnapshotCorrupt):
		result = failure("snapshot_corrupt", err)
	default:
		result = failure("journal_error", err)
	}
	// Lookup always precedes publication to the worker mailbox.
	result["unknown"] = false
	return result
}

func checkpointMetadata(raw []byte, key string, automatic bool) (M, error) {
	cp, err := decode(raw)
	if err != nil {
		return nil, fmt.Errorf("%w: metadata JSON: %v", errSnapshotCorrupt, err)
	}
	if cp["checkpoint"] != key || cp["automatic"] != automatic ||
		asMap(cp["boundary"]) == nil || str(cp["state_hash"]) == "" || num(cp["snapshot_bytes"]) <= 0 {
		return nil, fmt.Errorf("%w: inconsistent checkpoint metadata", errSnapshotCorrupt)
	}
	return cp, nil
}

// Read one coherent row and retain the verified metadata through commit.
// Never turn a failed read into permission to forget or delete a snapshot.
func (s *session) checkpoint(key string) (M, []byte, error) {
	if !s.durable() {
		cp := s.Saved[key]
		if cp == nil {
			return nil, nil, sql.ErrNoRows
		}
		return cp, nil, nil
	}
	var meta, compressed []byte
	var digest string
	var automatic bool
	err := s.db.QueryRow("SELECT metadata,automatic,payload,digest FROM snapshots WHERE id=? AND scope=?", key, s.Scope).Scan(&meta, &automatic, &compressed, &digest)
	if err != nil {
		return nil, nil, err
	}
	cp, err := checkpointMetadata(meta, key, automatic)
	if err != nil {
		return nil, nil, err
	}
	if hash(M{"scope": s.Scope, "metadata": cp, "payload": sha(compressed)}) != digest {
		return nil, nil, fmt.Errorf("%w: checksum mismatch", errSnapshotCorrupt)
	}
	return cp, compressed, nil
}

func (s *session) stage(cp M, compressed []byte) error {
	rd, err := gzip.NewReader(bytes.NewReader(compressed))
	if err != nil {
		return fmt.Errorf("%w: gzip header", errSnapshotCorrupt)
	}
	defer rd.Close()
	size := num(cp["snapshot_bytes"])
	raw, err := io.ReadAll(io.LimitReader(rd, int64(size)+1))
	if err != nil || len(raw) != size || !bytes.HasPrefix(raw, []byte("PVZ1")) {
		return fmt.Errorf("%w: stream format, length or gzip checksum", errSnapshotCorrupt)
	}
	return atomicFile(s.W.path("load-"+strconv.Itoa(s.W.Seq+1)), raw)
}

// Page size bounds wire replies only. There is no cap on stored snapshots.
func (s *session) catalog(automatic bool, after int) M {
	info := s.info()
	if problem := str(info["worker_error"]); problem != "" {
		return merge(info, failure(problem))
	}
	rows, err := s.db.Query("SELECT ordinal,id,metadata FROM snapshots WHERE scope=? AND automatic=? AND ordinal>? ORDER BY ordinal LIMIT 129", s.Scope, automatic, after)
	if err != nil {
		return failure("journal_error", err)
	}
	defer rows.Close()
	out := []M{}
	last := after
	for rows.Next() {
		if len(out) == 128 {
			info["next_after"] = last
			break
		}
		var raw []byte
		var key string
		if err = rows.Scan(&last, &key, &raw); err != nil {
			return failure("journal_error", err)
		}
		m, e := checkpointMetadata(raw, key, automatic)
		if e != nil {
			return checkpointError(e)
		}
		out = append(out, m)
	}
	if err = rows.Err(); err != nil {
		return failure("journal_error", err)
	}
	info["checkpoints"] = out
	return info
}

func (s *session) storeSnapshot(tx *sql.Tx, cp M, receipt M) error {
	if receipt["snapshot"] != "ready" {
		return fmt.Errorf("native snapshot: %v", receipt["snapshot"])
	}
	raw, err := os.ReadFile(s.W.path("save-" + strconv.Itoa(s.W.Seq)))
	if err != nil {
		return err
	}
	if len(raw) <= num(receipt["bytes"]) || !bytes.HasPrefix(raw, []byte("PVZ1")) {
		return errors.New("invalid staged snapshot")
	}
	var compressed bytes.Buffer
	z, _ := gzip.NewWriterLevel(&compressed, gzip.BestSpeed)
	if _, err = z.Write(raw); err != nil {
		return err
	}
	if err = z.Close(); err != nil {
		return err
	}
	cp["snapshot_bytes"] = len(raw)
	cp["stored_bytes"] = compressed.Len()
	_, err = tx.Exec("INSERT INTO snapshots(id,scope,automatic,metadata,digest,payload) VALUES(?,?,?,?,?,?)",
		cp["checkpoint"], s.Scope, cp["automatic"], string(encode(cp)), hash(M{"scope": s.Scope, "metadata": cp, "payload": sha(compressed.Bytes())}), compressed.Bytes())
	return err
}

// A native success and publication of its durable reference are separate.
// The observed action stays in events.jsonl and the request journal even
// when persisting its snapshot fails. Never repeat the action to retry.
func (s *session) publish(tx *sql.Tx, q, r M) error {
	op := str(q["op"])
	if op == "checkpoint.release" {
		_, err := tx.Exec("DELETE FROM snapshots WHERE id=? AND scope=? AND automatic=0", asMap(q["params"])["checkpoint"], s.Scope)
		return err
	}
	auto := strings.HasPrefix(op, "commit.") || op == "session.create"
	if !auto && op != "checkpoint.capture" {
		return nil
	}
	origin := M{"operation": op, "request_id": q["request_id"], "seq": s.W.Seq}
	if op == "commit.retry" {
		origin = s.Unsaved
	}
	cp := merge(origin, M{
		"base": s.Head, "offset": s.Offset, "checkpoint": "cp-" + token(),
		"boundary": s.B, "state_hash": s.Hash, "branch": s.Branch,
		"automatic": auto, "session_id": s.W.SID,
	})
	if err := s.storeSnapshot(tx, cp, asMap(r["receipt"])); err != nil {
		r["ok"], r["unknown"], r["error"] = false, false, "checkpoint_save_failed"
		r["detail"] = err.Error()
		r["checkpoint_saved"] = false
		if auto {
			s.Unsaved = origin
			delete(r, "position")
			r["checkout_allowed"] = false
			r["unsaved"] = origin
			r["action_applied"] = strings.HasPrefix(str(origin["operation"]), "commit.")
			r["retry"] = "commit.retry"
			r["message"] = "Do not repeat the action. Repair storage and run pvz commit retry or Client.retry_commit at the returned boundary."
		}
		return nil
	}
	r["checkpoint_saved"] = true
	r["checkpoint"] = cp["checkpoint"]
	if auto {
		s.Unsaved = nil
		s.Head = str(cp["checkpoint"])
		s.Offset = 0
		r["position"] = M{"commit_id": s.Head, "advance_offset": 0}
		r["commit_id"] = s.Head
		r["action_applied"] = strings.HasPrefix(str(origin["operation"]), "commit.")
		r["commit_request_id"] = origin["request_id"]
		delete(r, "unsaved")
	}
	r["checkout_allowed"] = true
	return nil
}
