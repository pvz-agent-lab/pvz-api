package main

import (
	"bytes"
	"encoding/base64"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
)

const maxSave = (limit - 16384) / 4 * 3

type scenario struct {
	spec, identity M
	save           []byte
	input          []byte
}

func readLimited(path string, size int) ([]byte, error) {
	f, e := os.Open(path)
	if e != nil {
		return nil, e
	}
	defer f.Close()
	stat, e := f.Stat()
	if e != nil {
		return nil, e
	}
	if !stat.Mode().IsRegular() || stat.Size() > int64(size) {
		return nil, errors.New("invalid input file")
	}
	b, e := io.ReadAll(io.LimitReader(f, int64(size)+1))
	if len(b) > size {
		return nil, errors.New("input too large")
	}
	return b, e
}

// Resolve the path only on the client. The control server never opens client paths.
func readScenario(path string) (M, error) {
	path, e := filepath.EvalSymlinks(path)
	if e != nil {
		return nil, e
	}
	b, e := readLimited(path, 16384)
	if e != nil {
		return nil, e
	}
	m, e := decode(b)
	if e != nil {
		return nil, e
	}
	if _, ok := m["save_base64"]; ok {
		return nil, errors.New("use a relative save reference")
	}
	if ref, ok := m["save"]; ok {
		file := str(ref)
		if !filepath.IsLocal(file) {
			return nil, errors.New("invalid save reference")
		}
		f, e := filepath.EvalSymlinks(filepath.Join(filepath.Dir(path), file))
		if e != nil {
			return nil, e
		}
		rel, e := filepath.Rel(filepath.Dir(path), f)
		if e != nil || !filepath.IsLocal(rel) {
			return nil, errors.New("save escapes scenario directory")
		}
		save, e := readLimited(f, maxSave)
		if e != nil {
			return nil, e
		}
		delete(m, "save")
		m["save_base64"] = base64.StdEncoding.EncodeToString(save)
	}
	_, e = parseScenario(m)
	return m, e
}

func parseScenario(wire M) (*scenario, error) {
	bad := errors.New("invalid scene fields")
	spec := merge(wire)
	raw, saved := spec["save_base64"]
	delete(spec, "save_base64")
	allowed := " id mode profile deck waves start_flags sun "
	if saved {
		allowed += "sha256 "
	} else {
		allowed += "layout columns "
	}
	for k := range spec {
		if k == "" || strings.Contains(k, " ") || !strings.Contains(allowed, " "+k+" ") {
			return nil, bad
		}
	}
	for _, k := range []string{"id", "profile"} {
		if v, ok := spec[k]; ok && (str(v) == "" || len([]rune(str(v))) > 128) {
			return nil, bad
		}
	}
	mode, ok := integer(spec["mode"])
	if !ok || mode < 11 || mode > 15 {
		return nil, bad
	}
	rows := 5
	if mode == 13 || mode == 14 {
		rows = 6
	}
	if v, exists := spec["waves"]; exists && num(v) != 20 {
		return nil, bad
	}
	flags, sun := -1, -1
	if v, exists := spec["start_flags"]; exists || !saved {
		flags, ok = integer(v)
		if !ok || flags < 0 || flags > 2147483646 || flags%2 != 0 {
			return nil, bad
		}
	}
	if v, exists := spec["sun"]; exists || !saved {
		sun, ok = integer(v)
		if !ok || sun < 0 || sun > 9990 {
			return nil, bad
		}
	}
	cards := list(spec["deck"])
	if len(cards) != 10 {
		return nil, bad
	}
	var deck strings.Builder
	seen := map[int]bool{}
	imitator := false
	for _, v := range cards {
		n, ok := integer(v)
		if !ok || n < 0 || n == 48 || n > 88 || seen[n] || n >= 49 && imitator {
			return nil, errors.New("invalid deck")
		}
		seen[n] = true
		imitator = imitator || n >= 49
		fmt.Fprint(&deck, n, " ")
	}
	s := &scenario{spec: spec, identity: M{"mode": mode, "source": "layout", "sha256": hash(spec)}}
	if spec["id"] != nil {
		s.identity["id"] = spec["id"]
	}
	var tiles strings.Builder
	count := -1
	if saved {
		data, e := base64.StdEncoding.Strict().DecodeString(str(raw))
		if e != nil || len(data) < 0x5660 || len(data) > maxSave || sha(data) != str(spec["sha256"]) ||
			fmt.Sprintf("%x", data[:20]) != "0c000000addeedfe02000000a8f6efb74c560000" || binary.LittleEndian.Uint32(data[len(data)-4:]) != 0xfeeddead {
			return nil, errors.New("invalid EN 1051 save or SHA-256")
		}
		get := func(i int) int { return int(binary.LittleEndian.Uint32(data[i:])) }
		if get(0x5418) != 0 || get(0x542c) != 0 || get(0x5414) != 20 {
			return nil, errors.New("not_a_card_selection_save")
		}
		if get(0x53fc) != mode-11 || sun != -1 && get(0x5410) != sun {
			return nil, errors.New("root_mismatch")
		}
		s.save = data
		s.identity["source"] = "save"
		s.identity["save_sha256"] = spec["sha256"]
	} else {
		if cols, exists := spec["columns"]; exists && !bytes.Equal(encode(cols), encode([]string{"row", "col", "plant", "lily_pad", "pumpkin"})) {
			return nil, bad
		}
		layout, ok := spec["layout"].([]any)
		if !ok || len(layout) > 9*rows {
			return nil, bad
		}
		count = len(layout)
		occupied := map[int]bool{}
		for _, v := range layout {
			a := list(v)
			if len(a) != 5 {
				return nil, bad
			}
			for _, x := range a {
				if _, ok := integer(x); !ok {
					return nil, bad
				}
			}
			r, c, p, pad, shell := num(a[0]), num(a[1]), num(a[2]), num(a[3]), num(a[4])
			pos := 10*r + c
			if r < 1 || r > rows || c < 1 || c > 9 || p < 0 || p > 47 || pad < 0 || pad > 1 || shell < 0 || shell > 1 || occupied[pos] ||
				pad == 1 && (rows != 6 || r != 3 && r != 4 || p == 16) || shell == 1 && p == 30 {
				return nil, errors.New("invalid layout")
			}
			occupied[pos] = true
			fmt.Fprintln(&tiles, r, c, p, pad, shell)
		}
	}
	s.input = []byte(fmt.Sprintf("1 %d %d %d %d\n%s\n%s", mode, flags, sun, count, strings.TrimSpace(deck.String()), tiles.String()))
	return s, nil
}

func (s *scenario) stage(dir string) error {
	if e := os.Mkdir(dir, 0700); e != nil {
		return e
	}
	manifest := merge(s.spec)
	if s.save != nil {
		manifest["save"] = "game.dat"
		if e := atomicFile(filepath.Join(dir, "game.dat"), s.save); e != nil {
			return e
		}
	}
	if e := atomicFile(filepath.Join(dir, "manifest.json"), encode(manifest)); e != nil {
		return e
	}
	return atomicFile(filepath.Join(dir, "root.txt"), s.input)
}

func (s *scenario) verify(r, row M) bool {
	mode := num(s.spec["mode"])
	rows := 5
	if mode == 13 || mode == 14 {
		rows = 6
	}
	if num(r["mode"]) != mode || num(r["scene"]) != mode-11 || num(r["rows"]) != rows || num(row["ui"]) != 3 || num(row["wave"]) != 0 || num(row["sun"]) != num(r["sun"]) {
		return false
	}
	if x, ok := s.spec["start_flags"]; ok && num(r["flags"]) != num(x) {
		return false
	}
	if x, ok := s.spec["sun"]; ok && num(r["sun"]) != num(x) {
		return false
	}
	cards := list(row["cards"])
	if len(cards) != 10 {
		return false
	}
	for i, c := range cards {
		fields := list(c)
		if len(fields) < 2 {
			return false
		}
		plant := num(fields[0])
		if plant == 48 {
			plant = 49 + num(fields[1])
		}
		if plant != num(list(s.spec["deck"])[i]) {
			return false
		}
	}
	if s.save == nil {
		expected := map[[3]int]bool{}
		for _, x := range list(s.spec["layout"]) {
			a := list(x)
			r, c := num(a[0]), num(a[1])
			expected[[3]int{r, c, num(a[2])}] = true
			if num(a[3]) == 1 {
				expected[[3]int{r, c, 16}] = true
			}
			if num(a[4]) == 1 {
				expected[[3]int{r, c, 30}] = true
			}
		}
		for _, x := range list(row["plants"]) {
			p := list(x)
			if len(p) < 10 || num(p[9]) != 0 {
				return false
			}
			key := [3]int{num(p[1]), num(p[2]), num(p[3])}
			if !expected[key] {
				return false
			}
			delete(expected, key)
		}
		if len(expected) != 0 {
			return false
		}
	}
	return true
}
