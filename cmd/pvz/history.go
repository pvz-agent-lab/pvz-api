package main

import (
	"database/sql"
	"errors"
	"fmt"
)

// A successful restore starts exactly one new generation, including
// repeated restores of the same checkpoint. Ordinals are zero based.
const historySchema = `
CREATE TABLE IF NOT EXISTS branches(
 session_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
 origin TEXT NOT NULL, tip TEXT NOT NULL,
 PRIMARY KEY(session_id, ordinal)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS running_requests ON requests(status) WHERE status='running';`

func (s *session) branchCount() int {
	if s.Branches != nil {
		return len(s.Branches)
	}
	return num(s.B["generation"])
}

func (s *session) readBranches(start, limit int) ([]M, error) {
	count := s.branchCount()
	if start < 0 || limit < 0 {
		return nil, errors.New("invalid branch range")
	}
	if start >= count || limit == 0 {
		return []M{}, nil
	}
	size := min(limit, count-start)
	if s.Branches != nil {
		return s.Branches[start : start+size], nil
	}
	rows, err := s.db.Query("SELECT ordinal,origin,tip FROM branches WHERE session_id=? AND ordinal>=? ORDER BY ordinal LIMIT ?", s.W.SID, start, size)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	result := []M{}
	for rows.Next() {
		var ordinal int
		var origin, tip []byte
		if err := rows.Scan(&ordinal, &origin, &tip); err != nil {
			return nil, err
		}
		branch, err := decode(origin)
		if err != nil {
			return nil, err
		}
		boundary, err := decode(tip)
		if err != nil {
			return nil, err
		}
		if ordinal != start+len(result) || branch["branch"] != fmt.Sprint("b", ordinal) || !s.validBoundary(branch["root"], ordinal) || !s.validBoundary(boundary, ordinal) {
			return nil, errors.New("invalid branch history")
		}
		branch["tip"] = boundary
		result = append(result, branch)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	if len(result) != size {
		return nil, errors.New("missing branch history")
	}
	return result, nil
}

func (s *session) validBoundary(raw any, ordinal int) bool {
	b := asMap(raw)
	return b["session_id"] == s.W.SID && num(b["generation"]) == ordinal+1
}

func (s *session) insertBranch(tx *sql.Tx, ordinal int, branch M, tip M) error {
	if branch["branch"] != fmt.Sprint("b", ordinal) || !s.validBoundary(branch["root"], ordinal) || !s.validBoundary(tip, ordinal) {
		return errors.New("invalid branch entry")
	}
	origin := M{"branch": branch["branch"], "root": branch["root"], "parent": branch["parent"]}
	_, err := tx.Exec("INSERT INTO branches(session_id,ordinal,origin,tip) VALUES(?,?,?,?)", s.W.SID, ordinal, string(encode(origin)), string(encode(tip)))
	return err
}

// Called inside the same transaction as receipt publication and pending
// removal. A failed commit stops dispatch; recovery uses the preceding cursor.
func (s *session) writeLive(tx *sql.Tx) error {
	last := s.branchCount() - 1
	if s.newBranch != nil {
		if err := s.insertBranch(tx, last, s.newBranch, s.B); err != nil {
			return err
		}
	} else if s.tipChanged {
		result, err := tx.Exec("UPDATE branches SET tip=? WHERE session_id=? AND ordinal=?", string(encode(s.B)), s.W.SID, last)
		if err != nil {
			return err
		}
		n, err := result.RowsAffected()
		if err != nil {
			return err
		}
		if n != 1 {
			return errors.New("missing current branch")
		}
	}
	_, err := tx.Exec("INSERT OR REPLACE INTO live VALUES(1,?)", string(encode(s)))
	return err
}

// Upgrade the old embedded array once, atomically with its replacement.
// On subsequent opens only the current row is needed, even for a pending
// checkout. Never infer a fresh history if the journal has lost that row.
func (s *session) restoreHistory() error {
	last := s.branchCount() - 1
	if last < 0 || num(s.B["generation"]) != last+1 || s.Branch != fmt.Sprint("b", last) || !s.validBoundary(s.B, last) {
		return errors.New("invalid branch cursor")
	}
	page, err := s.readBranches(last, 1)
	if err != nil {
		return err
	}
	if hash(page[0]["tip"]) != hash(s.B) {
		return errors.New("branch tip differs from live cursor")
	}
	if s.Branches == nil {
		return nil
	}
	tx, err := s.db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	for i, branch := range s.Branches {
		if err := s.insertBranch(tx, i, branch, asMap(branch["tip"])); err != nil {
			return err
		}
	}
	s.Branches = nil
	if err := s.writeLive(tx); err != nil {
		return err
	}
	return tx.Commit()
}
