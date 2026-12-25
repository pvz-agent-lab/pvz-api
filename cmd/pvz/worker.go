package main

import (
	"bufio"
	"bytes"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

var gone = errors.New("worker no longer running")
var responseTimeout = errors.New("worker response timeout")

// The image supplies a reference fingerprint for reproducibility. Only the
// Worker knows which executable and libraries it can run.
type archiveIdentity struct {
	Actual    string `json:"archive_sha256"`
	Reference string `json:"reference_archive_sha256,omitempty"`
}

func (a archiveIdentity) report(reply M) {
	if a.Actual == "" {
		return
	}
	reply["archive_sha256"] = a.Actual
	if a.Reference != "" && a.Actual != a.Reference {
		reply["warnings"] = []M{{
			"code": "archive_sha256_mismatch", "expected": a.Reference, "actual": a.Actual,
			"message": "Game ZIP differs from the reference package. Keep this archive for replay.",
		}}
	}
}

type worker struct {
	SID, Container, Instance, Last string
	Seq                            int
	Archive                        archiveIdentity
	folder                         string
	exited                         bool
}

func (w *worker) name() string         { return "pvz-live-" + w.SID }
func (w *worker) box() string          { return filepath.Join("/var/tmp", w.name()) }
func (w *worker) path(s string) string { return filepath.Join(w.box(), s) }

// Only diagnose a missing response with Docker. Container presence by itself
// cannot attest to the game thread or its current boundary.
func (w *worker) failedProbe(err error) string {
	if errors.Is(err, responseTimeout) {
		_, err = dockerWithin(2*time.Second, "container", "inspect", w.Container, "--format", "{{.Id}}")
	}
	if errors.Is(err, gone) || exists(w.path("finished")) {
		w.exited = true
		return "worker_exited"
	}
	return "worker_unverified"
}

func docker(args ...string) (string, error) {
	return dockerWithin(50*time.Second, args...)
}

func dockerWithin(timeout time.Duration, args ...string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	p := exec.CommandContext(ctx, "docker", args...)
	out, e := p.Output()
	if e != nil {
		if ctx.Err() != nil {
			return "", ctx.Err()
		}
		var exit *exec.ExitError
		// A missing Docker socket or mount does not prove that the worker exited.
		if errors.As(e, &exit) && (bytes.Contains(exit.Stderr, []byte("No such container")) ||
			bytes.Contains(exit.Stderr, []byte("No such object"))) {
			return "", gone
		}
		return "", fmt.Errorf("docker %s: %w", args[0], e)
	}
	return strings.TrimSpace(string(out)), nil
}

func (w *worker) verify() error {
	ref := w.Container
	if ref == "" {
		ref = w.name()
	}
	raw, e := docker("container", "inspect", ref)
	if e != nil {
		return e
	}
	var x []struct {
		Id, Name string
		State    struct{ Running bool }
		Config   struct{ Labels map[string]string }
		Mounts   []struct{ Destination, Source string }
	}
	if json.Unmarshal([]byte(raw), &x) != nil || len(x) != 1 {
		return errors.New("invalid docker inspect")
	}
	inf := x[0]
	labels := inf.Config.Labels
	valid := false
	for _, m := range inf.Mounts {
		if m.Destination == "/out" && m.Source == w.box() {
			valid = true
		}
	}
	if !inf.State.Running || inf.Name != "/"+w.name() || labels["lab.pvz.session"] != w.SID || labels["lab.pvz.endpoint"] != "files-v2" ||
		!valid || len(inf.Id) != 64 || w.Container != "" && w.Container != inf.Id {
		return errors.New("worker identity mismatch")
	}
	if !exists(w.box()) {
		return errors.New("missing mailbox")
	}
	if e := private(w.box()); e != nil {
		return e
	}
	w.Container = inf.Id
	return nil
}

func (w *worker) wait(path string, timeout time.Duration) error {
	deadline := time.Now().Add(timeout)
	probe := time.Now().Add(2 * time.Second)
	for !exists(path) {
		if exists(w.path("finished")) {
			return gone
		}
		if time.Now().After(deadline) {
			return responseTimeout
		}
		// Before the first receipt a failed launch may leave no exit marker.
		// In battle a slow advance must not require the Docker CLI.
		if w.Instance == "" && time.Now().After(probe) {
			if e := w.verify(); e != nil {
				return e
			}
			probe = time.Now().Add(2 * time.Second)
		}
		time.Sleep(3 * time.Millisecond)
	}
	return nil
}
func (w *worker) inspect() (M, M, error) {
	// During recovery a command may still be executing.
	return w.challenge(60*time.Second, nil)
}
func (w *worker) challenge(timeout time.Duration, p M) (M, M, error) {
	nonce := token()
	file := w.path("status-" + nonce)
	message := nonce
	if p != nil {
		message += fmt.Sprintf(" %d %d %d", num(p["slot"]), num(p["row"]), num(p["col"]))
	}
	if e := atomicFile(w.path("inspect"), []byte(message)); e != nil {
		return nil, nil, e
	}
	if e := w.wait(file, timeout); e != nil {
		return nil, nil, e
	}
	raw, e := os.ReadFile(file)
	if e != nil {
		return nil, nil, e
	}
	os.Remove(file)
	lines := bytes.Split(bytes.TrimSpace(raw), []byte{'\n'})
	status, e := decode(lines[len(lines)-1])
	if e != nil || len(lines) > 2 || status["nonce"] != nonce || str(status["instance"]) == "" || w.Instance != "" && status["instance"] != w.Instance {
		return nil, nil, errors.New("invalid game instance")
	}
	w.Instance = str(status["instance"])
	var row M
	if len(lines) == 2 {
		row, e = decode(lines[0])
	}
	return status, row, e
}
func (w *worker) send(op string, b M, args [3]int, id string) error {
	if !validID.MatchString(id) {
		return errors.New("bad request ID")
	}
	seq := strconv.Itoa(w.Seq + 1)
	path := w.path("request-" + seq)
	if exists(path) || exists(w.path("reply-"+seq)) {
		return errors.New("pending native request")
	}
	msg := fmt.Sprintf("%s %s %d %d %d %d %d %d %s\n", seq, op, num(b["generation"]), num(b["state_version"]), num(b["tick"]), args[0], args[1], args[2], id)
	return atomicFile(path, []byte(msg))
}
func stateHash(row M) string {
	snap := merge(row)
	delete(snap, "n")
	delete(snap, "event")
	return hash(snap)
}

// Preserve each native line, including its original terminator. The final
// line is the receipt; it must never enter the hash of the state frames.
func (w *worker) receive(seq int, rid string) (M, M, error) {
	file := w.path(fmt.Sprintf("reply-%d", seq))
	if e := w.wait(file, 65*time.Second); e != nil {
		return nil, nil, e
	}
	f, e := os.Open(file)
	if e != nil {
		return nil, nil, e
	}
	defer f.Close()
	name := fmt.Sprintf("%06d.jsonl.gz", seq)
	tmp, e := os.CreateTemp(w.folder, ".trace-*")
	if e != nil {
		return nil, nil, e
	}
	defer os.Remove(tmp.Name())
	defer tmp.Close()
	gz, _ := gzip.NewWriterLevel(tmp, 2)
	sum := sha256.New()
	out := io.MultiWriter(gz, sum)
	in := bufio.NewReaderSize(f, 65536)
	var prev, last []byte
	count := 0
	for {
		line, err := in.ReadBytes('\n')
		if err == io.EOF && len(line) == 0 {
			break
		}
		if err != nil {
			return nil, nil, errors.New("incomplete worker reply")
		}
		if prev != nil {
			if _, e = out.Write(prev); e != nil {
				return nil, nil, e
			}
			count++
			last = prev
		}
		prev = line
	}
	if e = gz.Close(); e != nil {
		return nil, nil, e
	}
	if e = tmp.Sync(); e != nil {
		return nil, nil, e
	}
	if e = tmp.Close(); e != nil {
		return nil, nil, e
	}
	r, e := decode(prev)
	if e != nil || num(r["seq"]) != seq || r["request_id"] != rid || str(r["instance"]) == "" || w.Instance != "" && r["instance"] != w.Instance ||
		r["blocked"] != true && count != max(1, num(r["executed_ticks"])) {
		return nil, nil, errors.New("worker receipt mismatch")
	}
	r["trace"] = name
	r["trace_sha256"] = fmt.Sprintf("%x", sum.Sum(nil))
	r["frames"] = count
	var row M
	if last != nil {
		row, e = decode(last)
		if e != nil {
			return nil, nil, e
		}
		r["state_hash"] = stateHash(row)
	}
	if e = os.Rename(tmp.Name(), filepath.Join(w.folder, name)); e != nil {
		return nil, nil, e
	}
	w.Instance = str(r["instance"])
	w.Last = rid
	w.Seq = seq
	return r, row, nil
}
func (w *worker) ack() {
	for _, prefix := range []string{"request-", "reply-", "load-", "save-"} {
		os.Remove(w.path(prefix + strconv.Itoa(w.Seq)))
	}
}
func (w *worker) close() error {
	return w.closeAfter(nil)
}

func (w *worker) closeAfter(cause error) error {
	if !validSID(w.SID) {
		return errors.New("invalid worker name")
	}
	if w.Container != "" {
		e := w.verify()
		if e == nil {
			if w.send("close", nil, [3]int{}, "close") == nil {
				_ = w.wait(w.path("finished"), 3*time.Second)
			}
			if _, e = docker("stop", "-t", "2", w.Container); e != nil && !errors.Is(e, gone) {
				return e
			}
		} else if !errors.Is(e, gone) {
			return e
		} else if cause == nil {
			cause = gone
		}
		for i := 0; i < 60; i++ {
			_, e = docker("container", "inspect", w.Container)
			if errors.Is(e, gone) {
				break
			}
			if e != nil || i == 59 {
				return errors.New("worker not released")
			}
			time.Sleep(100 * time.Millisecond)
		}
	}
	return w.archiveMailbox(cause)
}
func validSID(id string) bool { return len(id) == 32 && strings.Trim(id, "0123456789abcdef") == "" }

func (w *worker) start(cfg config, seed int, sc *scenario) (M, M, error) {
	archive, e := os.Open(cfg.Game)
	if e != nil {
		return nil, nil, e
	}
	h := sha256.New()
	_, e = io.Copy(h, archive)
	archive.Close()
	if e != nil {
		return nil, nil, fmt.Errorf("read game archive: %w", e)
	}
	image, e := docker("image", "inspect", cfg.Image, "--format", "{{.Id}} {{json .Config.Labels}}")
	if e != nil {
		return nil, nil, fmt.Errorf("load worker image %s: %w", cfg.Image, e)
	}
	id, raw, _ := strings.Cut(image, " ")
	var labels map[string]string
	if !strings.HasPrefix(id, "sha256:") || json.Unmarshal([]byte(raw), &labels) != nil ||
		(labels["lab.pvz.runtime"] != "files-v2" && labels["lab.pvz.runtime"] != "files-v3" && labels["lab.pvz.runtime"] != "files-v4" && labels["lab.pvz.runtime"] != "files-v5") {
		return nil, nil, errors.New("incompatible worker image")
	}
	w.Archive = archiveIdentity{Actual: fmt.Sprintf("%x", h.Sum(nil)), Reference: labels["lab.pvz.archive-sha256"]}
	binaries := M{}
	for _, l := range strings.FieldsFunc(labels["lab.pvz.checksums"], func(c rune) bool { return c == '\n' || c == ';' }) {
		parts := strings.Fields(l)
		if len(parts) == 2 && len(parts[0]) == 64 {
			binaries[filepath.Base(parts[1])] = parts[0]
		}
	}
	if binaries["libavz.dll"] == nil || binaries["worker.sh"] == nil {
		return nil, nil, errors.New("missing worker checksums")
	}
	if e = os.MkdirAll(w.folder, 0700); e != nil {
		return nil, nil, e
	}
	root := filepath.Join(w.folder, "scenario")
	if e = sc.stage(root); e != nil {
		return nil, nil, e
	}
	profile := M{"runtime": labels["lab.pvz.runtime"], "session_id": w.SID, "worker_id": w.name(), "prefix_id": "prefix-" + w.SID, "seed": seed,
		"archive_sha256": w.Archive.Actual, "reference_archive_sha256": w.Archive.Reference,
		"image": id, "avz_revision": labels["lab.pvz.avz"], "binaries": binaries, "profile": "EN-1051/controlled-fight/2", "scenario": sc.identity,
		"launcher_sha256": binaries["worker.sh"], "fp": "masked-clear-v1", "base": "explicit-only"}
	if e = atomicFile(filepath.Join(w.folder, "profile.json"), encode(profile)); e != nil {
		return nil, nil, e
	}
	if e = os.Mkdir(w.box(), 0700); e != nil {
		return nil, nil, e
	}
	cid, e := docker("run", "--pull=never", "--rm", "--network", "none", "--user", fmt.Sprintf("%d:%d", os.Getuid(), os.Getgid()),
		"--env", "PVZ_INPUT_SHA256="+w.Archive.Actual,
		"--env", "HOME=/tmp/pvz", "--env", "USER=game", "--env", "LOGNAME=game", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
		"--detach", "--name", w.name(), "--label", "lab.pvz.session="+w.SID, "--label", "lab.pvz.endpoint=files-v2", "--shm-size", "256m",
		"-v", cfg.Game+":/input.zip:ro", "-v", w.box()+":/out", "-v", root+":/scenario:ro", id,
		"bash", "-c", `sha256sum --quiet -c /checksums && exec bash /worker.sh "$1"`, "pvz", strconv.Itoa(seed))
	if e != nil {
		return nil, nil, e
	}
	w.Container = cid
	var r, row M
	if e = w.verify(); e == nil {
		r, row, e = w.receive(0, "root")
	}
	if e != nil {
		if reason, err := os.ReadFile(w.path("archive-error")); err == nil {
			return nil, nil, fmt.Errorf("game archive: %s", strings.TrimSpace(string(reason)))
		}
		if reason, err := os.ReadFile(w.path("finished")); err == nil {
			return nil, nil, fmt.Errorf("root rejected: %s", strings.TrimSpace(string(reason)))
		}
		return nil, nil, e
	}
	if r["code"] != "ok" || (labels["lab.pvz.runtime"] == "files-v5") != (r["durable"] == true) || !sc.verify(r, row) {
		return nil, nil, errors.New("root rejected: root_mismatch")
	}
	return r, row, nil
}
