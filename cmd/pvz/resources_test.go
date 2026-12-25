//go:build linux

package main

import "testing"

func TestResourceRequestScope(t *testing.T) {
	for _, tc := range []struct {
		id    int
		valid bool
	}{{0, false}, {-1, false}, {3748200448, true}, {4294967295, true}, {4294967296, false}} {
		shovel := request("commit.shovel", M{"plant_id": tc.id})
		shovel["session_id"], shovel["lease"], shovel["at"] = token(), token(), "1:10:1"
		if (validate(shovel) == "") != tc.valid || readOnly("commit.shovel") {
			t.Fatalf("plant %d", tc.id)
		}
		q := request("commit.collect", M{"item_id": tc.id})
		q["session_id"], q["lease"], q["at"] = token(), token(), "1:10:1"
		if (validate(q) == "") != tc.valid || readOnly("commit.collect") {
			t.Fatalf("item %d", tc.id)
		}
	}
	p := M{"slot": 1, "row": 1, "col": 1}
	q := request("query.can-plant", p)
	q["session_id"] = token()
	if validate(q) != "" || !readOnly("query.can-plant") {
		t.Fatal("tile query should not require a lease")
	}
	p["slot"] = 11
	if validate(q) != "invalid_slot" {
		t.Fatal("invalid slot accepted")
	}
}

func TestCardReadinessAndCost(t *testing.T) {
	c := []any{17, -1, 0, 3000, 1, 50, 0}
	row := M{"sun": 15, "cards": []any{c}}
	card := cardView(row, 1)
	if card["ready"] != true || card["usable"] != false || card["cooldown"] != 0 || card["reason"] != "insufficient_sun" {
		t.Fatal(card)
	}
	c[2], c[4] = 2900, 0
	if v := cardView(row, 1); v["reason"] != "cooldown" || v["cooldown"] != 101 {
		t.Fatal(v)
	}
	c[4], c[6], row["sun"] = 1, 1, 50
	if v := cardView(row, 1); v["usable"] != true || v["reason"] != nil {
		t.Fatal(v)
	}
	if rejectName(10) != "not_on_crater" || rejectName(999) != "invalid_target" {
		t.Fatal("bad terrain rejection")
	}
}
