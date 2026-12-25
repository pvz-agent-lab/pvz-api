package main

import (
	"os"
	"path/filepath"
	"strings"
	"unicode"
	"unicode/utf8"
)

type cursor struct {
	Session, At, Lease, Last string
	Names                    map[string]string
	Pending                  M
	Released                 bool
	path                     string
	cfg                      config
}

func (x *cursor) save() error { return atomicFile(x.path, encode(x)) }
func (x *cursor) clear()      { *x = cursor{path: x.path, cfg: x.cfg, Names: map[string]string{}} }
func (x *cursor) query(op string) M {
	m := request(op, M{})
	if needsSession(op) {
		m["session_id"] = x.Session
	}
	return rpc(x.cfg.Socket, m)
}
func (x *cursor) finish(r M) M {
	intent := x.Pending
	if r["unknown"] == true || r["error"] == "transport_unknown" {
		r["pending_request_id"] = intent["id"]
		return r
	}
	// A failed publication does not put the plant back. Persist the
	// actual cursor so the next command can retry only the save.
	applied := r["error"] == "checkpoint_save_failed" && (r["action_applied"] == true || intent["op"] == "session.create")
	if r["ok"] == true || applied || r["error"] == "game_lost" && r["unknown"] == false {
		x.At = str(r["at"])
		x.Last = str(intent["id"])
		switch intent["op"] {
		case "session.create":
			x.Session = str(r["session_id"])
			x.Lease = str(r["lease"])
			x.Names = map[string]string{}
			if x.Lease == "" {
				status := x.query("session.show")
				if status["error"] == "session_not_found" {
					x.clear()
					r = failure("session_not_found")
				} else if status["ok"] != true {
					return status
				}
			}
		case "session.close":
			x.clear()
		case "checkpoint.capture":
			if name := str(intent["name"]); name != "" {
				x.Names[name] = str(r["checkpoint"])
				r["name"] = name
			}
		case "checkpoint.release":
			for k, v := range x.Names {
				if v == intent["checkpoint"] {
					delete(x.Names, k)
				}
			}
		}
	}
	delete(r, "lease")
	if intent["op"] == "session.close" && r["ok"] == true {
		x.Pending = nil
	} else {
		x.Pending = asMap(intent["interrupted"])
	}
	if e := x.save(); e != nil {
		return merge(failure("context_save_failed", e), M{"pending_request_id": intent["id"]})
	}
	return r
}

func (x *cursor) read(q M) M {
	r := rpc(x.cfg.Socket, q)
	if r["ok"] != true {
		return r
	}
	switch q["op"] {
	case "session.show":
		r["last_request_id"] = x.Last
	case "observe":
		x.At = str(r["at"])
		if e := x.save(); e != nil {
			return failure("context_save_failed", e)
		}
	case "checkpoint.list":
		live := map[string]string{}
		for _, c := range list(r["checkpoints"]) {
			cp := asMap(c)
			for k, v := range x.Names {
				if cp["checkpoint"] == v {
					cp["name"] = k
					live[k] = v
				}
			}
		}
		if _, paged := asMap(q["params"])["after"]; !paged && r["next_after"] == nil && len(live) != len(x.Names) {
			x.Names = live
			if e := x.save(); e != nil {
				return failure("context_save_failed", e)
			}
		}
	case "request.show":
		previous := asMap(r["response"])
		if x.Pending != nil && asMap(q["params"])["id"] == x.Pending["id"] && (r["status"] == "succeeded" || r["status"] == "failed") &&
			previous["request_id"] == x.Pending["id"] && previous["unknown"] != true && (x.Pending["op"] == "session.create" || previous["session_id"] == x.Session) {
			result := x.finish(previous)
			if result["error"] == "context_save_failed" {
				return result
			}
			r["recovered"] = x.Pending == nil
		}
	}
	if x.Pending != nil {
		r["pending_request_id"] = x.Pending["id"]
	}
	return r
}
func stale(expected, actual string) M {
	code := "stale_observation"
	if strings.Split(expected, ":")[0] != strings.Split(actual, ":")[0] {
		code = "stale_generation"
	}
	return merge(failure(code, "observe the board and decide again"), M{"expected_at": expected, "at": actual})
}
func (x *cursor) lease(op, id string) M {
	q := request(op, M{})
	q["session_id"] = x.Session
	q["at"] = x.At
	if id != "" {
		q["request_id"] = id
	}
	if op != "lease.acquire" {
		if x.Lease == "" {
			return failure("lease_required")
		}
		q["lease"] = x.Lease
	}
	r := rpc(x.cfg.Socket, q)
	if r["ok"] == true {
		switch op {
		case "lease.acquire":
			if str(r["lease"]) == "" {
				return failure("lease_revoked")
			}
			x.Lease = str(r["lease"])
			x.Released = false
		case "lease.release":
			x.Lease = ""
			x.Released = true
		}
		if op != "lease.renew" {
			if e := x.save(); e != nil {
				return failure("context_save_failed", e)
			}
		}
	}
	delete(r, "lease")
	return r
}
func (x *cursor) run(q M, name string) M {
	op, id, p := str(q["op"]), str(q["request_id"]), asMap(q["params"])
	if needsSession(op) {
		q["session_id"] = x.Session
	}
	if readOnly(op) {
		return x.read(q)
	}
	if x.Pending != nil && (op != "session.close" || x.Pending["op"] == "session.close" || x.Session == "") {
		return merge(failure("pending_request", "query the original request"), M{"pending_request_id": x.Pending["id"]})
	}
	if op != "session.create" {
		if supplied := str(q["at"]); supplied != "" && supplied != x.At {
			return stale(supplied, x.At)
		}
		if name != "" {
			// The alias stays in the local cursor. Only its checkpoint ID
			// goes over the socket. Invalid UTF-8 would change on JSON save.
			if !utf8.ValidString(name) || strings.TrimSpace(name) == "" || strings.HasPrefix(name, "cp-") || strings.IndexFunc(name, func(r rune) bool { return !unicode.IsPrint(r) }) != -1 {
				return failure("invalid_checkpoint_name")
			}
			if x.Names[name] != "" {
				return failure("checkpoint_name_taken")
			}
		}
		if key := str(p["checkpoint"]); key != "" && !strings.HasPrefix(key, "cp-") {
			if x.Names[key] == "" {
				return failure("checkpoint_missing")
			}
			p["checkpoint"] = x.Names[key]
		}
		state := x.query("session.show")
		if state["ok"] != true {
			if op == "session.close" && state["error"] == "session_not_found" {
				empty := x.query("session.list")
				if empty["ok"] == true && len(list(empty["sessions"])) == 0 {
					x.clear()
					if e := x.save(); e != nil {
						return failure("context_save_failed", e)
					}
					return M{"ok": true, "protocol": protocol, "closed": true, "already_closed": true}
				}
			}
			return state
		}
		if x.At != state["at"] {
			return stale(x.At, str(state["at"]))
		}
		if strings.HasPrefix(op, "lease.") {
			return x.lease(op, id)
		}
		leaseOp := "lease.renew"
		if state["lease_active"] != true {
			if x.Released {
				return failure("lease_required", "explicitly acquire the lease after handoff")
			}
			leaseOp = "lease.acquire"
		} else if x.Lease == "" {
			return failure("lease_busy")
		}
		if r := x.lease(leaseOp, ""); r["ok"] != true {
			return r
		}
		q["lease"] = x.Lease
		q["at"] = x.At
	}
	if code := validate(q); code != "" {
		return failure(code)
	}
	intent := M{"id": id, "op": op}
	if name != "" {
		intent["name"] = name
	}
	if op == "checkpoint.release" {
		intent["checkpoint"] = p["checkpoint"]
	}
	if x.Pending != nil {
		intent["interrupted"] = x.Pending
	}
	x.Pending = intent
	if e := x.save(); e != nil {
		return failure("context_save_failed", e)
	}
	return x.finish(rpc(x.cfg.Socket, q))
}

func contextPath(explicit string) (string, error) {
	if explicit != "" {
		return filepath.Abs(explicit)
	}
	base := os.Getenv("XDG_STATE_HOME")
	if base == "" {
		home, e := os.UserHomeDir()
		if e != nil {
			return "", e
		}
		base = filepath.Join(home, ".local/state")
	}
	cwd, e := os.Getwd()
	if e != nil {
		return "", e
	}
	dir, e := filepath.EvalSymlinks(cwd)
	if e != nil {
		return "", e
	}
	return filepath.Abs(filepath.Join(base, "pvz-control-go", sha([]byte(dir))[:24]))
}

func managed(dir string, open *config, q M, name string) M {
	if e := private(dir); e != nil {
		return failure("unsafe_context", e)
	}
	f, e := lockFile(filepath.Join(dir, "context.lock"))
	if e != nil {
		return failure("context_busy", e)
	}
	defer f.Close()
	x := cursor{path: filepath.Join(dir, "go-context.json"), Names: map[string]string{}}
	if exists(filepath.Join(dir, "context.json")) {
		return failure("incompatible_context", "use a fresh directory for Go")
	}
	if exists(x.path) {
		if e = readPrivate(x.path, &x); e != nil || x.Names == nil || x.Session != "" && (!validSID(x.Session) || !validAt.MatchString(x.At)) || x.Pending != nil && str(x.Pending["id"]) == "" {
			return failure("invalid_context")
		}
	}
	op := str(q["op"])
	if open != nil {
		if x.Pending != nil {
			return merge(failure("pending_request"), M{"pending_request_id": x.Pending["id"]})
		}
		if x.Session != "" {
			return merge(failure("session_busy"), M{"session_id": x.Session, "context": dir})
		}
	} else if x.Session == "" && x.Pending == nil {
		if !exists(filepath.Join(dir, "service.json")) {
			if exists(filepath.Join(dir, "state", "engine")) {
				return failure("service_unavailable", "missing managed service configuration")
			}
			if op == "session.list" {
				return M{"ok": true, "protocol": protocol, "request_id": q["request_id"], "sessions": []M{}}
			}
			return failure("no_active_session")
		}
		if op != "session.list" && op != "session.show" && op != "observe" && op != "request.show" {
			return failure("no_active_session")
		}
	} else if x.Session == "" && needsSession(op) && op != "session.close" {
		return merge(failure("pending_request"), M{"pending_request_id": x.Pending["id"]})
	}
	c, e := ensureService(dir, open)
	if e != nil {
		return failure("service_unavailable", e)
	}
	x.cfg = c
	// The cursor is a client cache. An existing service may still own a game
	// even if the local file was lost. Discovery never takes a write lease.
	if open == nil && x.Session == "" && x.Pending == nil {
		listing := q
		if op != "session.list" {
			listing = request("session.list", M{})
		}
		r := rpc(c.Socket, listing)
		if r["ok"] != true {
			return r
		}
		games, valid := r["sessions"].([]any)
		if !valid {
			return failure("invalid_session_list")
		}
		if len(games) == 0 {
			if op == "request.show" {
				r = x.read(q)
			} else if op != "session.list" {
				r = failure("no_active_session")
			}
			if e := stopService(c); e != nil {
				r["service_cleanup_error"] = e.Error()
			}
			return r
		}
		if op == "request.show" {
			return x.read(q)
		}
		if op != "session.list" {
			if len(games) != 1 || !validSID(str(asMap(games[0])["session_id"])) {
				return failure("ambiguous_session")
			}
			x.Session = str(asMap(games[0])["session_id"])
			x.Released = true
			q["session_id"] = x.Session
			// Only a successful observe persists the boundary. A subsequent
			// explicit lease.acquire is required, even after lease expiry.
			r = x.read(q)
		}
		return merge(r, M{"context": dir, "socket": c.Socket, "context_missing": true})
	}
	if op == "session.close" && x.Pending != nil && (x.Session == "" || x.Pending["op"] == "session.close") {
		if e := stopService(c); e != nil {
			return merge(failure("pending_request"), M{"pending_request_id": x.Pending["id"]})
		}
		x.clear()
		if e = x.save(); e != nil {
			return failure("context_save_failed", e)
		}
		return M{"ok": true, "protocol": protocol, "closed": true, "already_closed": true}
	}
	r := x.run(q, name)
	if open != nil || op == "session.show" {
		r["context"] = dir
		r["socket"] = c.Socket
	}
	if x.Session == "" && x.Pending == nil {
		if e := stopService(c); e != nil {
			r["service_cleanup_error"] = e.Error()
		}
	}
	return r
}
