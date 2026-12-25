package main

import (
	"database/sql"
	"fmt"
	"os"
	"os/exec"
	"runtime"
	"strings"
	"testing"
	"time"
)

// Each sample runs in a fresh process so migration/setup allocations from the
// fixture generator cannot set the high-water mark. No Worker or branch.list.
func TestHistoryCost(t *testing.T) {
	if os.Getenv("PVZ_HISTORY_COST") != "1" {
		t.Skip("opt in to synthetic storage measurements")
	}
	fmt.Println("layout branches op json_bytes alloc_bytes maxrss_KiB elapsed_us")
	for _, n := range []int{10, 1000, 10000} {
		for _, layout := range []string{"embedded", "indexed"} {
			for _, op := range []string{"advance", "checkout", "restart"} {
				t.Run(fmt.Sprintf("%s-%d-%s", layout, n, op), func(t *testing.T) {
					b := oldJournal(t, n)
					if layout == "indexed" {
						historyCheck(t, b.game.restoreHistory())
					}
					historyCheck(t, b.db.Close())
					exe, err := os.Executable()
					historyCheck(t, err)
					child := exec.Command(exe, "-test.run=^TestHistoryCostSample$", "--", layout, op, b.game.W.SID)
					child.Dir = b.cfg.State
					out, err := child.CombinedOutput()
					if err != nil {
						t.Fatalf("%v: %s", err, out)
					}
					fmt.Print(string(out))
				})
			}
		}
	}
}

// Exercise the real finish transaction. The embedded baseline leaves the
// old Branches field populated, with no incremental write staged.
func TestHistoryCostSample(t *testing.T) {
	if os.Getenv("PVZ_HISTORY_COST") != "1" || len(os.Args) != 6 || os.Args[2] != "--" {
		t.Skip("child only")
	}
	layout, op, sid := os.Args[3], os.Args[4], os.Args[5]
	indexed := layout == "indexed"
	db, err := sql.Open("sqlite", "file:journal.sqlite?mode=rw")
	historyCheck(t, err)
	defer db.Close()
	db.SetMaxOpenConns(1)
	_, err = db.Exec("PRAGMA synchronous=FULL")
	historyCheck(t, err)
	var before, after runtime.MemStats
	var start time.Time
	measure := func() {
		runtime.GC()
		runtime.ReadMemStats(&before)
		start = time.Now()
	}
	if op == "restart" {
		measure()
	}
	s, size, err := loadCursor(db, indexed)
	historyCheck(t, err)
	if s.W.SID != sid {
		t.Fatal("foreign fixture")
	}
	count := s.branchCount()
	if op != "restart" {
		b := &backend{db: db, game: s}
		q := merge(request(op, M{}), M{"session_id": sid})
		historyCheck(t, b.begin(q, sid, hash(q)))
		if op == "checkout" {
			next := syntheticBranch(sid, count)
			s.B = asMap(next["root"])
			s.Branch = str(next["branch"])
			if indexed {
				s.newBranch = next
			} else {
				s.Branches = append(s.Branches, next)
			}
		} else {
			s.B = merge(s.B, M{"tick": 2, "state_version": 1})
			if indexed {
				s.tipChanged = true
			} else {
				s.Branches[count-1]["tip"] = s.B
			}
		}
		receipt := M{"ok": true, "at": position(s.B), "branch": s.Branch}
		measure()
		historyCheck(t, b.finish(q, receipt))
	}
	elapsed := time.Since(start)
	runtime.ReadMemStats(&after)
	// getrusage can inherit an earlier high-water mark across exec.
	status, err := os.ReadFile("/proc/self/status")
	historyCheck(t, err)
	_, value, found := strings.Cut(string(status), "VmHWM:")
	if !found {
		t.Fatal("missing process high-water mark")
	}
	peak := strings.Fields(value)[0]
	if op != "restart" {
		historyCheck(t, db.QueryRow("SELECT length(data) FROM live").Scan(&size))
	}
	if indexed {
		var origin, tip int
		historyCheck(t, db.QueryRow("SELECT length(origin),length(tip) FROM branches WHERE session_id=? AND ordinal=?", sid, s.branchCount()-1).Scan(&origin, &tip))
		size += tip
		if op != "advance" {
			size += origin
		}
	}
	fmt.Printf("%s %d %s %d %d %s %d\n", layout, count, op, size, after.TotalAlloc-before.TotalAlloc, peak, elapsed.Microseconds())
}
