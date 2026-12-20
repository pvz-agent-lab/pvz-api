package main

import (
	"bufio"
	"compress/gzip"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
)

func project(dir string, receipt M, target int) M {
	name := fmt.Sprintf("%06d.jsonl.gz", num(receipt["seq"]))
	if receipt["trace"] != name {
		return failure("record_corrupt")
	}
	f, e := os.Open(filepath.Join(dir, name))
	if e != nil {
		return failure("record_missing")
	}
	defer f.Close()
	gz, e := gzip.NewReader(f)
	if e != nil {
		return failure("record_corrupt")
	}
	defer gz.Close()
	sum := sha256.New()
	sc := bufio.NewScanner(io.TeeReader(gz, sum))
	sc.Buffer(make([]byte, 65536), limit)
	changes := [][]any{}
	last := ""
	frames := 0
	size := 0
	for sc.Scan() {
		var row struct {
			Tick, Wave      int
			Plants, Zombies [][]int64
		}
		if json.Unmarshal(sc.Bytes(), &row) != nil {
			return failure("record_corrupt")
		}
		frames++
		var subject any
		for _, z := range row.Zombies {
			if len(z) > 9 && int(z[0]) == target {
				subject = []int64{z[1], z[2], z[6], z[9]}
				break
			}
		}
		plants := [][2]int64{}
		for _, p := range row.Plants {
			if len(p) > 9 && p[9] == 0 {
				plants = append(plants, [2]int64{p[0], p[4]})
			}
		}
		key := string(encode([]any{subject, plants, row.Wave}))
		if key != last {
			size += len(key) + 16
			if size > 1800000 {
				return failure("projection_too_large")
			}
			changes = append(changes, []any{row.Tick, subject, plants, row.Wave})
			last = key
		}
	}
	digest := fmt.Sprintf("%x", sum.Sum(nil))
	if sc.Err() != nil || frames != num(receipt["frames"]) || digest != receipt["trace_sha256"] {
		return failure("record_corrupt")
	}
	return M{"changes": changes, "trace_sha256": digest, "frames": frames, "target": target}
}
