package main

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestManagedAliasValidation(t *testing.T) {
	for _, tc := range []struct{ name, want string }{
		{strings.Repeat("a", 80), "checkpoint_name_taken"},
		{strings.Repeat("a", 81), "checkpoint_name_taken"},
		{strings.Repeat("实验", 4096), "checkpoint_name_taken"},
		{"   ", "invalid_checkpoint_name"},
		{"中\n文", "invalid_checkpoint_name"},
		{"cp-" + strings.Repeat("a", 81), "invalid_checkpoint_name"},
		{"bad\xff", "invalid_checkpoint_name"},
	} {
		x := cursor{Names: map[string]string{tc.name: "cp-1"}}
		if got := x.run(request("checkpoint.capture", M{}), tc.name)["error"]; got != tc.want {
			t.Fatalf("alias of %d bytes: got %v, want %s", len(tc.name), got, tc.want)
		}
	}
	if got := run([]string{"checkpoint", "capture", "--name", ""})["error"]; got != "invalid_arguments" {
		t.Fatal(got)
	}
}

func TestManagedLongAliasesRoundTrip(t *testing.T) {
	x := cursor{path: filepath.Join(t.TempDir(), "go-context.json"), Names: map[string]string{}}
	for i := 0; i < 16; i++ {
		// Printable JSON escapes can push the aggregate beyond the wire
		// limit even when each argument fits in a Linux command line.
		name := fmt.Sprintf("%d-%s", i, strings.Repeat("\\", 70000))
		x.Names[name] = fmt.Sprintf("cp-%d", i)
	}
	if len(encode(x)) <= limit {
		t.Fatal("fixture too small")
	}
	if err := x.save(); err != nil {
		t.Fatal(err)
	}
	var y cursor
	if err := readPrivate(x.path, &y); err != nil {
		t.Fatal(err)
	}
	for name, id := range x.Names {
		if y.Names[name] != id {
			t.Fatal("alias did not survive restart")
		}
	}
	if readPrivate(x.path, &config{}) == nil {
		t.Fatal("service files must remain bounded")
	}
	if err := os.Chmod(x.path, 0644); err != nil {
		t.Fatal(err)
	}
	if readPrivate(x.path, &y) == nil {
		t.Fatal("insecure cursor")
	}
}
