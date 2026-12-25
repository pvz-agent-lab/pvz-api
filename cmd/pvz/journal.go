package main

import (
	"context"
	"crypto/rand"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"math/big"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	_ "modernc.org/sqlite"
)

// One controller owns each directory. Only intent and committed receipts
// survive restart; write grants stay in process memory.
type backend struct {
	sync.Mutex
	cfg          config
	db           *sql.DB
	game         *session
	stopped      bool
	defaultScene M
}

func openBackend(cfg config) (*backend, error) {
	file := filepath.Join(cfg.State, "journal.sqlite")
	marker := filepath.Join(cfg.State, "engine")
	if exists(file) && !exists(marker) {
		return nil, errors.New("legacy state directory: finish the old game and use a new --state")
	}
	const indexedMarker = "pvz-go-v2\n"
	indexed := false
	if exists(marker) {
		data, e := os.ReadFile(marker)
		indexed = string(data) == indexedMarker
		if e != nil || (!indexed && string(data) != "pvz-go-v1\n") || !exists(file) {
			return nil, errors.New("incomplete or incompatible state directory")
		}
	}
	db, e := sql.Open("sqlite", file)
	if e != nil {
		return nil, e
	}
	db.SetMaxOpenConns(1)
	_, e = db.Exec(`PRAGMA synchronous=FULL;
 CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY,fingerprint TEXT,operation TEXT,session_id TEXT,started REAL,ended REAL,status TEXT,response TEXT);
 CREATE TABLE IF NOT EXISTS live(slot INTEGER PRIMARY KEY,data TEXT);
 CREATE TABLE IF NOT EXISTS pending(slot INTEGER PRIMARY KEY,data TEXT);
 UPDATE requests SET status='unknown' WHERE status='running';` + vaultSchema + historySchema)
	// Fence older daemons before compacting the live cursor. A failed
	// conversion remains retryable because we accept either live format.
	if e == nil && !indexed {
		e = atomicFile(marker, []byte(indexedMarker))
	}
	b := &backend{cfg: cfg, db: db}
	if e == nil {
		e = b.recover()
	}
	if e != nil {
		db.Close()
		return nil, e
	}
	return b, nil
}
func (b *backend) folder(sid string) string { return filepath.Join(b.cfg.State, "sessions", sid) }
func (b *backend) pending() bool {
	var n int
	return b.db.QueryRow("SELECT count(*) FROM pending").Scan(&n) != nil || n != 0
}
func (b *backend) begin(q M, sid, fingerprint string) error {
	tx, e := b.db.Begin()
	if e != nil {
		return e
	}
	defer tx.Rollback()
	op := str(q["op"])
	_, e = tx.Exec("INSERT INTO requests VALUES(?,?,?,?,?,NULL,'running',NULL)", q["request_id"], fingerprint, op, sid, float64(time.Now().UnixMilli())/1000)
	if e != nil {
		return e
	}
	if !strings.HasPrefix(op, "lease.") && op != "session.close" {
		intent := merge(q, M{"session_id": sid})
		delete(intent, "lease")
		_, e = tx.Exec("INSERT INTO pending VALUES(1,?)", string(encode(intent)))
		if e != nil {
			return e
		}
	}
	return tx.Commit()
}
func (b *backend) finish(q, r M) error {
	tx, e := b.db.Begin()
	if e != nil {
		return e
	}
	defer tx.Rollback()
	if b.game != nil && b.game.durable() && r["ok"] == true {
		if err := b.game.publish(tx, q, r); err != nil {
			return err
		}
	}
	status := "succeeded"
	if r["ok"] != true {
		status = "failed"
	}
	if r["unknown"] == true {
		status = "unknown"
	}
	safe := merge(r)
	delete(safe, "lease")
	_, e = tx.Exec("UPDATE requests SET status=?,ended=?,response=? WHERE id=?", status, float64(time.Now().UnixMilli())/1000, string(encode(safe)), q["request_id"])
	if e != nil {
		return e
	}
	if !strings.HasPrefix(str(q["op"]), "lease.") && status != "unknown" {
		if _, e = tx.Exec("DELETE FROM pending"); e != nil {
			return e
		}
		if b.game == nil {
			_, e = tx.Exec("DELETE FROM live")
		} else {
			e = b.game.writeLive(tx)
		}
		if e != nil {
			return e
		}
	}
	if e = tx.Commit(); e == nil && b.game != nil && status != "unknown" {
		b.game.newBranch = nil
		b.game.tipChanged = false
		if !b.pending() {
			b.game.W.ack()
		}
	}
	return e
}

func (b *backend) recover() error {
	var live, intent []byte
	get := func(table string, raw *[]byte) error {
		e := b.db.QueryRow("SELECT data FROM " + table + " WHERE slot=1").Scan(raw)
		if e == sql.ErrNoRows {
			return nil
		}
		return e
	}
	if e := get("live", &live); e != nil {
		return e
	}
	if e := get("pending", &intent); e != nil {
		return e
	}
	if live == nil && intent == nil {
		return nil
	}
	s := &session{db: b.db, Saved: map[string]M{}}
	var q M
	if live != nil {
		if e := json.Unmarshal(live, s); e != nil {
			return e
		}
	}
	if intent != nil {
		var e error
		q, e = decode(intent)
		if e != nil {
			return e
		}
		if live == nil && q["op"] == "session.create" {
			s.W.SID = str(q["session_id"])
		}
		if s.W.SID != str(q["session_id"]) {
			return errors.New("pending session mismatch")
		}
	}
	if !validSID(s.W.SID) {
		return errors.New("bad session ID")
	}
	if live != nil {
		if e := s.restoreHistory(); e != nil {
			return e
		}
	}
	w := &s.W
	w.folder = b.folder(w.SID)
	if e := w.verify(); e != nil {
		if !errors.Is(e, gone) {
			return e
		}
		// A missing container cannot be resurrected by a log. Old requests stay unknown.
		// Keep the pending/live pointer until its private evidence is safe to retry.
		if err := w.archiveMailbox(gone); err != nil {
			return err
		}
		_, e = b.db.Exec("DELETE FROM pending;DELETE FROM live;")
		return e
	}
	status, row, e := w.inspect()
	if e != nil {
		return e
	}
	var reply M
	if q != nil {
		seq, rid := w.Seq+1, str(q["request_id"])
		if live == nil {
			seq = 0
			rid = "root"
		}
		if num(status["seq"]) == seq && status["last_request"] == rid && exists(w.path(fmt.Sprintf("reply-%d", seq))) {
			receipt, last, e := w.receive(seq, rid)
			if e != nil {
				return e
			}
			if live == nil {
				// The game path may already point to a different file. Bind the
				// recovered creation receipt to the originally staged provenance.
				if e := readPrivate(filepath.Join(w.folder, "profile.json"), &w.Archive); e != nil {
					return e
				}
				sc, e := readScenario(filepath.Join(w.folder, "scenario/manifest.json"))
				if e != nil {
					return e
				}
				scene, e := parseScenario(sc)
				if e != nil || !scene.verify(receipt, last) || hash(scene.identity) != hash(asMap(q["params"])["scenario"]) {
					return errors.New("unverified opening")
				}
			}
			// A recovered checkout has already executed. On lookup failure
			// leave the intent and reply intact for recovery after repair.
			var cp M
			if q["op"] == "checkout" && receipt["code"] == "ok" {
				cp, _, e = s.checkpoint(str(asMap(q["params"])["checkpoint"]))
				if e != nil {
					return fmt.Errorf("verify pending checkout: %w", e)
				}
			}
			reply = merge(M{"protocol": protocol, "request_id": q["request_id"], "ok": true}, s.commit(q, receipt, last, true, cp))
		} else if live == nil {
			return errors.New("could not verify opening receipt")
		} else {
			s.Blocked = true
		}
	}
	if !s.Blocked {
		// Branch identity lives in the controller journal. The game only
		// attests to the native boundary, request sequence and handles.
		if e := s.matchNative(status, row); e != nil {
			return e
		}
	}
	s.Row = row
	b.game = s
	if reply != nil {
		return b.finish(q, reply)
	}
	if !s.Blocked {
		w.ack()
	}
	return nil
}
func (b *backend) lookup(id string) (fingerprint, status string, r M, e error) {
	var raw []byte
	e = b.db.QueryRow("SELECT fingerprint,status,response FROM requests WHERE id=?", id).Scan(&fingerprint, &status, &raw)
	if e == nil && len(raw) > 0 {
		r, e = decode(raw)
	}
	return
}
func (b *backend) dispatch(q M) M {
	b.Lock()
	defer b.Unlock()
	id := str(q["request_id"])
	base := M{"protocol": protocol, "request_id": id, "ok": true}
	if b.stopped {
		return merge(base, failure("daemon_stopping"))
	}
	if code := validate(q); code != "" {
		return merge(base, failure(code))
	}
	return merge(base, b.execute(q))
}
func (b *backend) execute(q M) M {
	op, p, id := str(q["op"]), asMap(q["params"]), str(q["request_id"])
	s := b.game
	switch op {
	case "session.list":
		sessions := []M{}
		if s != nil {
			sessions = append(sessions, s.info())
		}
		return M{"sessions": sessions}
	case "request.show":
		_, status, r, e := b.lookup(str(p["id"]))
		if e != nil {
			return failure("request_not_found")
		}
		return M{"status": status, "response": r}
	}
	if op != "session.create" && (op != "session.close" || s != nil) {
		if s == nil || q["session_id"] != s.W.SID {
			return failure("session_not_found")
		}
		if op == "record.project" {
			_, _, entry, e := b.lookup(str(p["id"]))
			if e != nil || entry["session_id"] != s.W.SID || asMap(entry["receipt"]) == nil || entry["ok"] != true && entry["error"] != "game_lost" {
				return failure("record_missing")
			}
			return project(s.W.folder, asMap(entry["receipt"]), num(p["target"]))
		}
		if op == "query.can-plant" {
			return s.canPlant(p)
		}
		if op == "commit.list" || op == "checkpoint.list" && s.durable() {
			if !s.durable() {
				return failure("unsupported_worker")
			}
			return s.catalog(op == "commit.list", num(p["after"]))
		}
		if op == "branch.list" {
			return s.branchPage(id, str(p["cursor"]))
		}
		if readOnly(op) {
			return s.read(op)
		}
		if strings.Split(str(q["at"]), ":")[0] != fmt.Sprint(s.B["generation"]) {
			return failure("stale_generation")
		}
	}
	var sc *scenario
	if op == "session.create" {
		input := b.defaultScene
		if v, ok := p["scenario"]; ok {
			input = asMap(v)
			if input == nil {
				return failure("invalid_scenario")
			}
		}
		if input == nil {
			return failure("scenario_required")
		}
		var e error
		sc, e = parseScenario(input)
		if e != nil {
			return failure("invalid_scenario", e)
		}
		p = M{"seed": p["seed"], "scenario": sc.identity}
		q = merge(q, M{"params": p})
	}
	fp := hash(q)
	prior, status, cached, err := b.lookup(id)
	if err == nil {
		if prior != fp {
			return failure("request_conflict")
		}
		if status == "unknown" || cached == nil {
			return merge(failure("execution_unknown"), M{"unknown": true})
		}
		if (op == "session.create" || op == "lease.acquire") && cached["ok"] == true {
			if s != nil && s.grantID == id && s.active() {
				cached["lease"] = s.lease
			} else {
				cached["lease_revoked"] = true
				cached["lease_active"] = false
			}
		}
		return cached
	}
	if err != sql.ErrNoRows {
		return failure("journal_error", err)
	}
	sid := str(q["session_id"])
	if op == "session.create" {
		if s != nil {
			return failure("session_busy")
		}
		if b.pending() {
			return failure("pending_start")
		}
		sid = token()
		if p["seed"] == "random" {
			n, e := rand.Int(rand.Reader, big.NewInt(2147483647))
			if e != nil {
				return failure("entropy_error")
			}
			p["seed"] = int(n.Int64()) + 1
		}
	} else {
		if s == nil {
			return failure("session_not_found")
		}
		if code := s.auth(q); code != "" {
			if code == "commit_required" {
				return merge(failure(code), M{"unsaved": s.Unsaved, "retry": "commit.retry"})
			}
			return failure(code)
		}
	}
	if err = b.begin(q, sid, fp); err != nil {
		return failure("journal_error", err)
	}
	var result M
	if op == "session.create" {
		s = &session{db: b.db, W: worker{SID: sid, folder: b.folder(sid)}, Saved: map[string]M{}}
		receipt, row, e := s.W.start(b.cfg, num(p["seed"]), sc)
		if e != nil {
			result = merge(failure("worker_start_failed", e), M{"session_id": sid, "unknown": false})
			if strings.Contains(e.Error(), "root rejected") {
				result["error"] = "invalid_scenario"
			}
			if s.W.Container == "" && exists(s.W.box()) {
				if check := s.W.verify(); check != nil && (!errors.Is(check, gone) || errors.Is(e, context.DeadlineExceeded)) {
					result = s.unknown(e)
				}
			}
			if result["unknown"] != true {
				if cleanup := s.W.closeAfter(e); cleanup != nil {
					result = s.unknown(cleanup)
				}
			}
		} else {
			b.game = s
			result = s.commit(q, receipt, row, false, nil)
		}
	} else {
		result = s.run(q)
		if result["closed"] == true {
			b.game = nil
		}
	}
	result = merge(M{"protocol": protocol, "request_id": id, "ok": true}, result)
	if err = b.finish(q, result); err != nil {
		b.stopped = true
		return merge(failure("execution_unknown", err), M{"unknown": true})
	}
	return result
}
