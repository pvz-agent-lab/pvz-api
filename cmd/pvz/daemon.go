package main

import (
	"errors"
	"fmt"
	"net"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"
)

// A preview build can bind its own tag with -X main.imageTag=...
var imageTag string

func init() {
	if imageTag == "" {
		imageTag = "pvz-worker-wine:" + version
	}
}

type config struct {
	Game, Image, State, Socket, Owner string
}

func serve(c config, defaultScene M) error {
	if len(c.Socket) > 107 {
		return errors.New("Unix socket path exceeds 107 bytes")
	}
	if e := private(c.State); e != nil {
		return e
	}
	if e := private(filepath.Dir(c.Socket)); e != nil {
		return e
	}
	lock, e := lockFile(filepath.Join(c.State, "daemon.lock"))
	if e != nil {
		return e
	}
	defer lock.Close()
	sockLock, e := lockFile(c.Socket + ".lock")
	if e != nil {
		return e
	}
	defer sockLock.Close()
	if exists(c.Socket) {
		st, e := os.Lstat(c.Socket)
		if e != nil || st.Mode()&os.ModeSocket == 0 {
			return errors.New("occupied socket path")
		}
		if conn, err := net.DialTimeout("unix", c.Socket, time.Second); err == nil {
			conn.Close()
			return errors.New("socket already in use")
		} else if !errors.Is(err, syscall.ECONNREFUSED) {
			return err
		}
		if e = os.Remove(c.Socket); e != nil {
			return e
		}
	}
	b, e := openBackend(c)
	if e != nil {
		return e
	}
	defer b.db.Close()
	b.defaultScene = defaultScene
	listener, e := net.Listen("unix", c.Socket)
	if e != nil {
		return e
	}
	defer listener.Close()
	sig := make(chan os.Signal, 1)
	signal.Notify(sig, syscall.SIGINT, syscall.SIGTERM)
	defer signal.Stop(sig)
	go func() { <-sig; listener.Close() }()
	fmt.Fprintln(os.Stderr, "PvZ API session controller ready", c.Socket)
	for {
		conn, err := listener.Accept()
		if err != nil {
			b.Lock()
			b.stopped = true
			b.Unlock()
			if errors.Is(err, net.ErrClosed) {
				return nil
			}
			return err
		}
		go b.handle(conn, listener)
	}
}

func (b *backend) handle(c net.Conn, l net.Listener) {
	defer c.Close()
	for {
		c.SetDeadline(time.Now().Add(300 * time.Second))
		q, err := receive(c)
		if err != nil {
			return
		}
		op := str(q["op"])
		if strings.HasPrefix(op, "managed.") {
			r := M{"protocol": protocol, "request_id": q["request_id"], "ok": false}
			if b.cfg.Owner == "" || asMap(q["params"])["owner"] != b.cfg.Owner || q["protocol"] != protocol {
				r["error"] = "service_conflict"
			} else if op == "managed.stop" {
				b.Lock()
				if b.stopped || b.game != nil || b.pending() {
					r["error"] = "service_busy"
				} else {
					b.stopped = true
					r["ok"] = true
				}
				b.Unlock()
			} else if op == "managed.status" {
				r["ok"] = true
			} else {
				r["error"] = "unknown_method"
			}
			r["pid"] = os.Getpid()
			_ = send(c, r)
			if op == "managed.stop" && r["ok"] == true {
				l.Close()
			}
			return
		}
		response := b.dispatch(q)
		if e := send(c, response); e != nil {
			return
		}
	}
}

func socketName(dir string) string {
	name := filepath.Join(dir, "control.sock")
	if len(name) > 107 {
		name = fmt.Sprintf("/tmp/pvz-%d/%s.sock", os.Getuid(), sha([]byte(dir)))
	}
	return name
}

func serviceProbe(c config, stop bool) (bool, error) {
	st, e := os.Lstat(c.Socket)
	if os.IsNotExist(e) {
		return false, nil
	}
	if e != nil {
		return false, e
	}
	if st.Mode()&os.ModeSocket == 0 || st.Sys().(*syscall.Stat_t).Uid != uint32(os.Getuid()) {
		return false, errors.New("occupied socket")
	}
	conn, e := net.DialTimeout("unix", c.Socket, time.Second)
	if errors.Is(e, syscall.ECONNREFUSED) || os.IsNotExist(e) {
		return false, nil
	}
	if e != nil {
		return false, e
	}
	defer conn.Close()
	conn.SetDeadline(time.Now().Add(10 * time.Second))
	op := "managed.status"
	if stop {
		op = "managed.stop"
	}
	q := request(op, M{"owner": c.Owner})
	if e = send(conn, q); e != nil {
		return false, e
	}
	response, e := receive(conn)
	if e != nil {
		return false, e
	}
	if response["request_id"] != q["request_id"] || response["protocol"] != protocol || response["ok"] != true {
		return false, fmt.Errorf("managed service refused: %s", str(response["error"]))
	}
	return true, nil
}

func stopService(c config) error {
	up, e := serviceProbe(c, true)
	if e != nil || !up {
		return e
	}
	for i := 0; i < 100; i++ {
		if !exists(c.Socket) {
			return nil
		}
		time.Sleep(50 * time.Millisecond)
	}
	return errors.New("timed out waiting for managed service shutdown")
}

func ensureService(dir string, open *config) (config, error) {
	file := filepath.Join(dir, "service.json")
	var c config
	if exists(file) {
		if e := readPrivate(file, &c); e != nil {
			return c, e
		}
		if c.State != filepath.Join(dir, "state") || c.Socket != socketName(dir) || !validSID(c.Owner) {
			return c, errors.New("invalid service configuration")
		}
		if open != nil && (open.Game != c.Game || open.Image != c.Image) {
			if e := stopService(c); e != nil {
				return c, e
			}
			c = config{}
		}
	}
	if c.Owner == "" {
		if open == nil {
			return c, errors.New("no managed service")
		}
		c = *open
		c.Owner = token()
		c.Socket = socketName(dir)
		c.State = filepath.Join(dir, "state")
		if e := atomicFile(file, encode(c)); e != nil {
			return c, e
		}
	}
	up, e := serviceProbe(c, false)
	if e != nil || up {
		return c, e
	}
	exe, e := os.Executable()
	if e != nil {
		return c, e
	}
	log, e := os.OpenFile(filepath.Join(dir, "daemon.log"), os.O_CREATE|os.O_APPEND|os.O_WRONLY|syscall.O_NOFOLLOW, 0600)
	if e != nil {
		return c, e
	}
	defer log.Close()
	child := exec.Command(exe, "_serve", dir)
	child.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	child.Stdout = log
	child.Stderr = log
	for _, item := range os.Environ() {
		if !strings.HasPrefix(item, "PVZ_") {
			child.Env = append(child.Env, item)
		}
	}
	if e = child.Start(); e != nil {
		return c, e
	}
	ended := make(chan error, 1)
	go func() { ended <- child.Wait() }()
	deadline := time.Now().Add(100 * time.Second)
	for time.Now().Before(deadline) {
		select {
		case <-ended:
			return c, fmt.Errorf("startup failed; inspect %s", log.Name())
		case <-time.After(50 * time.Millisecond):
			up, e = serviceProbe(c, false)
			if e != nil || up {
				return c, e
			}
		}
	}
	return c, errors.New("service startup timed out")
}
