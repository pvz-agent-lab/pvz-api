package main

import (
	"strconv"
	"strings"
)

const branchBatch = 256

// Pin the end of this scan to the number of branches seen on its first
// request. Branch IDs are append-only. A live tip may still advance.
func (s *session) branchPage(id, cursor string) M {
	start, end := 0, s.branchCount()
	paged := cursor != ""
	if paged && cursor != "start" {
		fields := strings.SplitN(cursor, ":", 3)
		if len(fields) != 3 || fields[0] != s.W.SID {
			return failure("invalid_cursor")
		}
		next, err1 := strconv.Atoi(fields[1])
		stop, err2 := strconv.Atoi(fields[2])
		if err1 != nil || err2 != nil || next <= 0 || next >= stop || stop > end {
			return failure("invalid_cursor")
		}
		start, end = next, stop
	}
	info := s.info()
	out := []M{}
	// Include the dispatch envelope and the actual escaped UTF-8 length.
	// The two array delimiters are already in this base cost.
	size := len(encode(merge(info, M{"ok": true, "protocol": protocol, "request_id": id, "branches": out})))
	if size > limit {
		return failure("branch_header_too_large")
	}
	for pos := start; pos < end; {
		n := min(branchBatch, end-pos)
		rows, err := s.readBranches(pos, n)
		if err != nil || len(rows) != n {
			return failure("branch_history_unavailable")
		}
		for _, row := range rows {
			addition := len(encode(row))
			if len(out) > 0 {
				addition++
			}
			next := pos + 1
			extra := 0
			var continuation string
			if paged && next < end {
				continuation = s.W.SID + ":" + strconv.Itoa(next) + ":" + strconv.Itoa(end)
				// Replace the braces around this field with one comma.
				extra = len(encode(M{"next_cursor": continuation})) - 1
			}
			if size+addition+extra > limit {
				if !paged {
					return failure("branch_pagination_required", "use branch list --cursor start")
				}
				if len(out) == 0 {
					return failure("branch_entry_too_large")
				}
				info["branches"] = out
				return info
			}
			out = append(out, row)
			size += addition
			pos = next
			if paged && pos < end {
				info["next_cursor"] = continuation
			} else {
				delete(info, "next_cursor")
			}
		}
		if paged {
			break
		}
	}
	info["branches"] = out
	return info
}
