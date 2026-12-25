package main

import (
	"database/sql"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

type session struct {
	db                *sql.DB
	Offset            int
	Scope, Head       string
	Unsaved           M
	W                 worker
	B, Root, Scenario M
	Hash, Branch      string
	Branches          []M `json:"Branches,omitempty"` // pre-index journal, migration only
	newBranch         M
	tipChanged        bool
	Saved             map[string]M
	LogEnd            int64
	Blocked           bool
	Row               M `json:"-"`
	lease, grantID    string
	expires           time.Time
}

func (s *session) active() bool { return s.lease != "" && time.Now().Before(s.expires) }
func (s *session) info() M {
	return s.describe(s.unavailable())
}

// Verify the same physical facts on normal probes and on daemon recovery.
// Logical branch names belong to the journal and are not native identifiers.
func (s *session) matchNative(status, row M) error {
	seq, okSeq := integer(status["seq"])
	generation, okGen := integer(status["generation"])
	version, okVersion := integer(status["version"])
	tick, okTick := integer(row["tick"])
	if !okSeq || !okGen || !okVersion || !okTick ||
		status["instance"] != s.W.Instance || seq != s.W.Seq || status["last_request"] != s.W.Last ||
		generation != num(s.B["generation"]) || version != num(s.B["state_version"]) ||
		tick != num(s.B["tick"]) || stateHash(row) != s.Hash || status["blocked"] != (s.B["phase"] != "fight") {
		return fmt.Errorf("live worker differs from journal")
	}
	handles, ok := status["handles"].([]any)
	if !ok || len(handles) != len(s.Saved) {
		return fmt.Errorf("checkpoint count mismatch")
	}
	expected := make(map[int]bool, len(s.Saved))
	for _, cp := range s.Saved {
		expected[num(cp["handle"])] = true
	}
	for _, v := range handles {
		id, valid := integer(v)
		if !valid || id <= 0 || !expected[id] {
			return fmt.Errorf("checkpoint mismatch")
		}
		delete(expected, id)
	}
	return nil
}

func (s *session) unavailable() string {
	_, problem := s.probe(nil)
	return problem
}

// A tile query rides the same identity challenge as a read. Only expose
// its result after verifying the complete native boundary.
func (s *session) probe(query M) (M, string) {
	w := &s.W
	if w.exited || exists(w.path("finished")) {
		return nil, "worker_exited"
	}
	if s.Blocked {
		return nil, "worker_blocked"
	}
	if w.Container == "" || w.Instance == "" {
		return nil, "worker_unverified"
	}
	status, row, err := w.challenge(time.Second, query)
	if err != nil {
		return nil, w.failedProbe(err)
	}
	if s.matchNative(status, row) != nil {
		return nil, "worker_unverified"
	}
	return status, ""
}

func (s *session) describe(problem string) M {
	phase := s.B["phase"]
	alive := problem == ""
	m := M{"session_id": s.W.SID, "worker_id": s.W.name(), "instance_id": s.W.Instance, "container_id": s.W.Container, "prefix_id": "prefix-" + s.W.SID,
		"branch": s.Branch, "at": position(s.B), "boundary": s.B, "scenario": s.Scenario, "flags": s.Root["flags"], "state_hash": s.Hash,
		"lease_active": s.active(), "worker_alive": alive, "blocked": !alive || s.Blocked || phase != "fight", "checkout_allowed": alive && !s.Blocked && phase != "round_complete" && (len(s.Saved) > 0 || s.Head != "") && s.Unsaved == nil}
	if s.Head != "" {
		m["position"] = M{"commit_id": s.Head, "advance_offset": s.Offset}
	}
	m["durable_commits"] = s.durable()
	if s.Unsaved != nil {
		delete(m, "position")
		m["unsaved"] = s.Unsaved
	}
	if !alive {
		m["worker_error"] = problem
	}
	if phase == "round_complete" {
		m["outcome"] = phase
		m["previous_flags"] = s.Root["flags"]
		m["flags"] = num(s.Root["flags"]) + 2
	}
	return m
}
func (s *session) grant(id string) M {
	s.grantID = id
	s.lease = token()
	s.expires = time.Now().Add(30 * time.Second)
	return M{"lease": s.lease, "lease_seconds": 30}
}
func (s *session) auth(q M) string {
	op := str(q["op"])
	if q["at"] != position(s.B) {
		return "stale_observation"
	}
	if op != "session.close" && !strings.HasPrefix(op, "lease.") {
		if s.Unsaved != nil && op != "commit.retry" {
			return "commit_required"
		}
		if s.Blocked {
			return "worker_blocked"
		}
		if s.B["phase"] != "fight" && !(s.B["phase"] == "lost" && op == "checkout") {
			return "game_over"
		}
	}
	if op == "lease.acquire" {
		if s.active() {
			return "lease_busy"
		}
		return ""
	}
	if s.lease == "" || q["lease"] != s.lease {
		return "lease_required"
	}
	if !s.active() {
		return "lease_expired"
	}
	return ""
}
func (s *session) read(op string) M {
	info := s.info()
	if problem := str(info["worker_error"]); problem != "" && (op == "observe" || op == "checkpoint.list") {
		return merge(info, failure(problem))
	}
	switch op {
	case "session.show":
		s.W.Archive.report(info)
	case "observe":
		info["observation"] = observe(s)
	case "checkpoint.list":
		out := make([]M, 0, len(s.Saved))
		for _, cp := range s.Saved {
			out = append(out, cp)
		}
		sort.Slice(out, func(i, j int) bool { return num(out[i]["handle"]) < num(out[j]["handle"]) })
		info["checkpoints"] = out
	}
	return info
}

func (s *session) run(q M) M {
	op, id, p := str(q["op"]), str(q["request_id"]), asMap(q["params"])
	var args [3]int
	var command string
	var cp M
	var compressed []byte
	switch op {
	case "lease.acquire":
		g := s.grant(id)
		return merge(s.info(), g)
	case "lease.renew":
		s.expires = time.Now().Add(30 * time.Second)
		return merge(s.info(), M{"lease_seconds": 30})
	case "lease.release":
		s.lease = ""
		s.grantID = ""
		return s.info()
	case "session.close":
		if err := s.W.close(); err != nil {
			return s.unknown(err)
		}
		return M{"closed": true, "session_id": s.W.SID}
	case "advance":
		command = "advance"
		args[0] = num(p["ticks"])
	case "commit.shovel":
		if s.Root["shovel_plant"] != true {
			return failure("unsupported_worker")
		}
		command = "shovel_plant"
		args[0] = int(int32(num(p["plant_id"])))
	case "commit.collect":
		if s.Root["collect"] != true {
			return failure("unsupported_worker")
		}
		command = "collect"
		// The private mailbox carries three signed 32-bit words.
		args[0] = int(int32(num(p["item_id"])))
	case "commit.plant", "commit.shovel-shell":
		command = "plant"
		if op == "commit.shovel-shell" {
			command = "shovel"
		}
		args = [3]int{num(p["slot"]), num(p["row"]), num(p["col"])}
	case "commit.retry":
		if !s.durable() {
			return failure("unsupported_worker")
		}
		if s.Unsaved == nil {
			return failure("nothing_to_commit")
		}
		command = "capture"
	case "checkpoint.capture":
		command = "capture"
	case "checkout", "checkpoint.release":
		var err error
		cp, compressed, err = s.checkpoint(str(p["checkpoint"]))
		if err != nil {
			return checkpointError(err)
		}
		args[0] = num(cp["handle"])
		command = "restore"
		if op == "checkpoint.release" {
			if cp["automatic"] == true {
				return failure("immutable_commit")
			}
			command = "release"
		}
	default:
		return failure("unknown_method")
	}
	if problem := s.unavailable(); problem != "" {
		// Nothing has been published to the mailbox. Keep close and lease
		// operations available so an expired owner can still clean up.
		return merge(s.describe(problem), failure(problem), M{"unknown": false})
	}
	if op == "checkout" && s.durable() {
		if err := s.stage(cp, compressed); err != nil {
			if errors.Is(err, errSnapshotCorrupt) {
				return checkpointError(err)
			}
			return failure("snapshot_unavailable", err)
		}
	}
	if err := s.W.send(command, s.B, args, id); err != nil {
		return s.unknown(err)
	}
	r, row, err := s.W.receive(s.W.Seq+1, id)
	if err != nil {
		return s.unknown(err)
	}
	return s.commit(q, r, row, false, cp)
}
func (s *session) unknown(e error) M {
	s.Blocked = true
	return merge(failure("execution_unknown", e), M{"session_id": s.W.SID, "unknown": true})
}
func (s *session) event(q, before, r M) error {
	file := filepath.Join(s.W.folder, "events.jsonl")
	f, e := os.OpenFile(file, os.O_CREATE|os.O_WRONLY, 0600)
	if e != nil {
		return e
	}
	defer f.Close()
	stat, e := f.Stat()
	if e != nil {
		return e
	}
	if stat.Size() < s.LogEnd {
		return fmt.Errorf("missing committed event")
	}
	// Remove only an uncommitted tail left by an interrupted journal commit.
	if stat.Size() > s.LogEnd {
		if e = f.Truncate(s.LogEnd); e != nil {
			return e
		}
	}
	line := M{"request_id": q["request_id"], "op": q["op"], "params": q["params"], "session_id": s.W.SID, "branch": s.Branch, "before": before, "after": s.B, "native": r}
	n, e := f.WriteAt(append(encode(line), '\n'), s.LogEnd)
	if e != nil {
		return e
	}
	if e = f.Sync(); e != nil {
		return e
	}
	s.LogEnd += int64(n)
	return nil
}

// Validate the native result before moving the authoritative cursor.
func (s *session) commit(q, r, row M, recovered bool, cp M) M {
	op, p, code := str(q["op"]), asMap(q["params"]), str(r["code"])
	before := s.B
	gen, tick, v, n := num(r["generation"]), num(row["tick"]), num(r["version"]), num(r["executed_ticks"])
	oldGen, oldTick, oldV := num(before["generation"]), num(before["tick"]), num(before["state_version"])
	phase := "fight"
	extra := M{}
	valid := row != nil && r["state_hash"] == stateHash(row) && num(row["ui"]) == num(r["ui"])
	if r["blocked"] == true || code == "round_complete" || code == "game_lost" {
		valid = valid && op == "advance" && r["blocked"] == true && row["event"] == code && n > 0 && n <= num(p["ticks"]) && n == num(r["frames"]) && gen == oldGen && v == oldV+n
		switch code {
		case "game_lost":
			valid = valid && num(row["ui"]) == 4 && (tick == oldTick+n-1 || tick == oldTick+n)
			phase = "lost"
			extra = M{"ok": false, "error": code, "outcome": "loss", "unknown": false}
		case "round_complete":
			start := num(s.Root["flags"])
			valid = valid && num(row["ui"]) == 2 && num(row["wave"]) == 0 && tick == oldTick+n && num(row["previous_flags"]) == start && num(r["previous_flags"]) == start && num(row["flags"]) == start+2 && num(r["flags"]) == start+2
			phase = code
			extra["unknown"] = false
		default:
			valid = false
		}
	} else {
		valid = valid && num(row["ui"]) == 3
		switch {
		case op == "session.create":
			valid = valid && code == "ok" && gen == 1 && v == 0 && n == 0 && num(row["wave"]) == 0
			s.Root = r
			if s.durable() {
				var profile M
				if err := readPrivate(filepath.Join(s.W.folder, "profile.json"), &profile); err != nil {
					return s.unknown(err)
				}
				for _, key := range []string{"session_id", "worker_id", "prefix_id"} {
					delete(profile, key)
				}
				s.Scope = hash(profile)
			}
			s.Scenario = asMap(p["scenario"])
			extra["seed"] = p["seed"]
			s.W.Archive.report(extra)
			if !recovered {
				extra = merge(extra, s.grant(str(q["request_id"])))
			}
		case op == "checkout" && code == "ok":
			valid = valid && cp != nil && gen == oldGen+1 && v == 0 && r["state_hash"] == cp["state_hash"] && tick == num(asMap(cp["boundary"])["tick"])
		default:
			steps, change := 0, 0
			if code == "ok" {
				if op == "advance" {
					steps = num(p["ticks"])
					change = steps
				}
				if strings.HasPrefix(op, "commit.") && op != "commit.retry" {
					change = 1
				}
			}
			valid = valid && gen == oldGen && n == steps && tick == oldTick+steps && v == oldV+change && (change > 0 || r["state_hash"] == s.Hash)
		}
	}
	if !valid {
		s.Blocked = true
		reason := "boundary_mismatch"
		if code == "partial_advance" || code == "unconfirmed_action" {
			reason = code
		}
		return merge(failure(reason), M{"unknown": true, "receipt": r, "session_id": s.W.SID})
	}
	s.B = M{"session_id": s.W.SID, "generation": gen, "tick": tick, "state_version": v, "phase": phase}
	s.Hash = str(r["state_hash"])
	s.Row = row
	if op == "advance" && s.durable() {
		s.Offset += n
	}
	if code == "ok" {
		switch op {
		case "session.create", "checkout":
			var parent M
			if op == "checkout" {
				parent = M{"branch": cp["branch"], "boundary": cp["boundary"], "checkpoint": cp["checkpoint"]}
				if s.durable() {
					parent["session_id"] = cp["session_id"]
					parent["state_hash"] = cp["state_hash"]
					parent["seq"] = cp["seq"]
					s.Head = str(cp["base"])
					s.Offset = num(cp["offset"])
					if cp["automatic"] == true {
						s.Head = str(cp["checkpoint"])
						s.Offset = 0
					}
					extra["restore_source"] = parent
				}
				extra["fork_strategy"] = "native_restore"
				extra["fallback_used"] = false
			}
			s.Branch = fmt.Sprint("b", gen-1)
			s.newBranch = M{"branch": s.Branch, "root": s.B, "parent": parent}
		case "commit.shovel":
			extra["plant_id"] = p["plant_id"]
		case "checkpoint.capture":
			if s.durable() {
				break
			}
			key := "cp-" + token()[:12]
			s.Saved[key] = M{"checkpoint": key, "branch": s.Branch, "boundary": s.B, "state_hash": s.Hash, "handle": r["handle"]}
			extra["checkpoint"] = key
		case "checkpoint.release":
			if !s.durable() {
				delete(s.Saved, str(p["checkpoint"]))
			}
		}
	} else if phase == "fight" {
		extra = failure(code)
		if strings.HasPrefix(op, "commit.") && op != "commit.retry" {
			extra["action_applied"] = false
			extra["checkpoint_saved"] = false
		}
		if op == "commit.plant" && len(list(row["cards"])) >= num(p["slot"]) && num(p["slot"]) > 0 {
			card := cardView(row, num(p["slot"]))
			extra["card"] = card
			extra["reason"] = card["reason"]
			if reason, ok := integer(r["plant_reject"]); ok {
				extra["plant_reject"] = reason
				extra["reason"] = rejectName(reason)
			}
		}
	}
	s.tipChanged = tick != oldTick || v != oldV || phase != before["phase"]
	if e := s.event(q, before, r); e != nil {
		return s.unknown(e)
	}
	// The just-verified native reply attests to this boundary. A cached
	// receipt must describe that instant, not a later Docker probe.
	return merge(s.describe(""), M{"before": before, "receipt": r}, extra)
}
