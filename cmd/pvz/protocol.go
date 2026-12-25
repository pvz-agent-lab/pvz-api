package main

import (
	"bytes"
	"crypto/rand"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"regexp"
	"strconv"
	"strings"
	"time"
)

const protocol = "pvz-control.v1"
const limit = 2 << 20

type M = map[string]any

func token() string { var b [16]byte; rand.Read(b[:]); return hex.EncodeToString(b[:]) }
func encode(x any) []byte {
	var b bytes.Buffer
	enc := json.NewEncoder(&b)
	enc.SetEscapeHTML(false)
	if e := enc.Encode(x); e != nil {
		panic(e)
	}
	return bytes.TrimSuffix(b.Bytes(), []byte{'\n'})
}
func sha(b []byte) string { return fmt.Sprintf("%x", sha256.Sum256(b)) }
func hash(x any) string   { return sha(encode(x)) }
func asMap(x any) M       { m, _ := x.(M); return m }
func str(x any) string    { s, _ := x.(string); return s }
func list(x any) []any    { a, _ := x.([]any); return a }
func integer(v any) (int, bool) {
	switch n := v.(type) {
	case int:
		return n, true
	case json.Number:
		i, e := strconv.Atoi(n.String())
		return i, e == nil
	case float64:
		return int(n), float64(int(n)) == n
	}
	return 0, false
}
func num(x any) int { n, _ := integer(x); return n }
func merge(parts ...M) M {
	out := M{}
	for _, p := range parts {
		for k, v := range p {
			out[k] = v
		}
	}
	return out
}
func failure(code string, detail ...any) M {
	m := M{"ok": false, "protocol": protocol, "error": code}
	if len(detail) > 0 {
		m["detail"] = fmt.Sprint(detail...)
	}
	return m
}
func decode(data []byte) (M, error) {
	var m M
	d := json.NewDecoder(bytes.NewReader(data))
	d.UseNumber()
	if e := d.Decode(&m); e != nil {
		return nil, e
	}
	if m == nil || d.Decode(new(any)) != io.EOF {
		return nil, errors.New("invalid JSON object")
	}
	return m, nil
}
func send(w io.Writer, msg M) error {
	data := encode(msg)
	if len(data) > limit {
		return errors.New("oversized message")
	}
	frame := make([]byte, len(data)+4)
	binary.LittleEndian.PutUint32(frame, uint32(len(data)))
	copy(frame[4:], data)
	n, e := w.Write(frame)
	if e == nil && n != len(frame) {
		return io.ErrShortWrite
	}
	return e
}
func receive(r io.Reader) (M, error) {
	var h [4]byte
	if _, e := io.ReadFull(r, h[:]); e != nil {
		return nil, e
	}
	size := binary.LittleEndian.Uint32(h[:])
	if size == 0 || size > limit {
		return nil, errors.New("invalid frame size")
	}
	buf := make([]byte, size)
	if _, e := io.ReadFull(r, buf); e != nil {
		return nil, e
	}
	return decode(buf)
}
func rpc(path string, m M) M {
	id := str(m["request_id"])
	c, e := net.DialTimeout("unix", path, 5*time.Second)
	if e != nil {
		return merge(failure("connection_failed", e), M{"request_id": id})
	}
	defer c.Close()
	e = c.SetDeadline(time.Now().Add(240 * time.Second))
	if e == nil {
		e = send(c, m)
	}
	var r M
	if e == nil {
		r, e = receive(c)
	}
	if e == nil {
		_, ok := r["ok"].(bool)
		if r["protocol"] == protocol && r["request_id"] == id && ok {
			return r
		}
		e = errors.New("invalid response envelope")
	}
	return merge(failure("transport_unknown", e), M{"request_id": id, "unknown": true})
}

var validID = regexp.MustCompile(`^[0-9a-zA-Z_.-]{1,96}$`)
var validAt = regexp.MustCompile(`^[1-9][0-9]{0,9}:[0-9]{1,10}:[0-9]{1,10}$`)
var params = map[string]string{
	"session.list": "", "session.create": "seed", "session.show": "", "session.close": "",
	"request.show": "id", "record.project": "id target", "observe": "", "advance": "ticks",
	"lease.acquire": "", "lease.renew": "", "lease.release": "",
	"commit.retry": "", "commit.list": "", "checkpoint.capture": "", "checkpoint.list": "", "checkpoint.release": "checkpoint",
	"branch.list": "", "checkout": "checkpoint fork_strategy fallback_policy",
	"commit.collect": "item_id", "commit.shovel": "plant_id", "query.can-plant": "slot row col",
	"commit.plant": "slot row col", "commit.shovel-shell": "row col",
}

func readOnly(op string) bool {
	return op == "query.can-plant" || op == "observe" || op == "record.project" || strings.HasSuffix(op, ".list") || strings.HasSuffix(op, ".show")
}
func needsSession(op string) bool {
	return op != "session.list" && op != "session.create" && op != "request.show"
}

var ranges = map[string][2]int{"plant_id": {1, 4294967295}, "item_id": {1, 4294967295}, "seed": {1, 2147483647}, "ticks": {1, 5000}, "slot": {1, 10}, "row": {1, 6}, "col": {1, 9}, "target": {0, 4294967295}}

func validate(m M) string {
	if m["protocol"] != protocol {
		return "bad_protocol"
	}
	if !validID.MatchString(str(m["request_id"])) {
		return "invalid_id"
	}
	op := str(m["op"])
	spec, ok := params[op]
	if !ok {
		return "unknown_method"
	}
	count := 4
	if needsSession(op) {
		count++
		if str(m["session_id"]) == "" {
			return "invalid_session"
		}
		if !readOnly(op) {
			count++
			if !validAt.MatchString(str(m["at"])) {
				return "invalid_boundary"
			}
			if op != "lease.acquire" {
				count++
				if str(m["lease"]) == "" {
					return "lease_required"
				}
			}
		}
	}
	p := asMap(m["params"])
	names := strings.Fields(spec)
	size := len(names)
	if cursor, exists := p["cursor"]; exists && op == "branch.list" {
		if str(cursor) == "" {
			return "invalid_cursor"
		}
		size++
	}
	if _, exists := p["after"]; exists && (op == "commit.list" || op == "checkpoint.list") {
		if n, ok := integer(p["after"]); !ok || n < 0 {
			return "invalid_after"
		}
		size++
	}
	if _, exists := p["scenario"]; op == "session.create" && exists {
		size++
	}
	if p == nil || len(m) != count || len(p) != size {
		return "invalid_params"
	}
	for _, k := range names {
		v, exists := p[k]
		if !exists {
			return "invalid_params"
		}
		if k == "seed" && v == "random" {
			continue
		}
		if span, ok := ranges[k]; ok {
			n, ok := integer(v)
			if !ok || n < span[0] || n > span[1] {
				return "invalid_" + k
			}
		} else if !validID.MatchString(str(v)) {
			return "invalid_" + k
		}
	}
	if op == "checkout" && (p["fork_strategy"] != "native_restore" || p["fallback_policy"] != "deny") {
		return "unsupported_strategy"
	}
	return ""
}
func request(op string, p M) M {
	return M{"protocol": protocol, "request_id": token(), "op": op, "params": p}
}
func position(b M) string {
	return fmt.Sprintf("%d:%d:%d", num(b["generation"]), num(b["tick"]), num(b["state_version"]))
}
