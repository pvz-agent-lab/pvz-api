//go:build linux

// Command pvz speaks pvz-control.v1 to either the managed game or a manual daemon.
package main

import (
	_ "embed"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
)

//go:embed VERSION
var releaseVersion string

var version = strings.TrimSpace(releaseVersion)
var usage = `pvz ` + version + ` | Linux x86-64 / WSL
  pvz play --game GAME.zip --scenario FILE [--seed random|N]
  pvz observe [--brief]           pvz advance N
  pvz collect ITEM_ID             pvz query can-plant SLOT ROW COL
  pvz plant SLOT ROW COL          pvz shovel-shell ROW COL
  pvz shovel PLANT_ID
  pvz checkpoint capture [--name NAME] | list [--after N] | release NAME_OR_ID
  pvz commit list [--after N] | retry
  pvz checkout NAME_OR_ID         pvz branch list [--cursor start|TOKEN]
  pvz session show | list         pvz request show ID
  pvz lease acquire | renew | release
  pvz close                       pvz version
  pvz daemon --game GAME.zip --state DIR [--scenario FILE] [--socket PATH]
  pvz --socket PATH session create --scenario FILE [--seed N]
  pvz record project ID [--target ID]
Global: --context DIR or PVZ_CONTEXT. Manual: --socket PATH, --session ID, --lease TOKEN, --at G:T:V.
Use GAME_ZIP, PVZ_SCENARIO and PVZ_IMAGE as defaults. Direct save: --save FILE --mode N --deck <10 IDs>.
Managed play: keep the same directory, check ok and boundary.phase, and use advance to move time.
If context_missing: observe, then lease acquire. If pending_request: request show ID before writing.
After game_lost only checkout if checkout_allowed. After round_complete observe or close.
All mutations accept --request-id.`

func env(key, def string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return def
}
func parse(args []string) ([]string, map[string]string, error) {
	words := []string{}
	opts := map[string]string{}
	for i := 0; i < len(args); i++ {
		k := args[i]
		if k == "-s" {
			k = "--session"
		}
		if !strings.HasPrefix(k, "--") {
			words = append(words, k)
			continue
		}
		key := k[2:]
		if _, dup := opts[key]; dup {
			return nil, nil, fmt.Errorf("duplicate option %s", k)
		}
		if key == "brief" {
			opts[key] = "yes"
			continue
		}
		n := 1
		if key == "deck" {
			n = 10
		}
		if i+n >= len(args) {
			return nil, nil, fmt.Errorf("missing value for %s", k)
		}
		value := strings.Join(args[i+1:i+n+1], " ")
		if value == "" || strings.HasPrefix(value, "--") {
			return nil, nil, fmt.Errorf("missing value for %s", k)
		}
		opts[key] = value
		i += n
	}
	return words, opts, nil
}
func loadInput(o map[string]string) (M, error) {
	path := o["scenario"]
	save := o["save"]
	if save == "" {
		if o["mode"] != "" || o["deck"] != "" {
			return nil, fmt.Errorf("--deck and --mode require --save")
		}
		if path == "" {
			path = os.Getenv("PVZ_SCENARIO")
		}
		if path == "" {
			return nil, nil
		}
		return readScenario(path)
	}
	if path != "" {
		return nil, fmt.Errorf("--save conflicts with --scenario")
	}
	data, e := readLimited(save, maxSave)
	if e != nil {
		return nil, e
	}
	mode, e := strconv.Atoi(o["mode"])
	if e != nil {
		return nil, fmt.Errorf("missing mode")
	}
	var deck []any
	for _, s := range strings.Fields(o["deck"]) {
		v, e := strconv.Atoi(s)
		if e != nil {
			return nil, e
		}
		deck = append(deck, v)
	}
	m := M{"mode": mode, "deck": deck, "save_base64": data, "sha256": sha(data)}
	return decode(encode(m))
}

func run(args []string) M {
	if len(args) == 2 && args[0] == "_serve" {
		var c config
		if e := readPrivate(filepath.Join(args[1], "service.json"), &c); e != nil {
			return failure("invalid_service_config", e)
		}
		if c.State != filepath.Join(args[1], "state") || !validSID(c.Owner) || c.Socket != socketName(args[1]) {
			return failure("invalid_service_config")
		}
		if e := serve(c, nil); e != nil {
			return failure("service_start_failed", e)
		}
		return nil
	}
	words, o, e := parse(args)
	if e != nil {
		return failure("invalid_arguments", e)
	}
	bad := func() M { return failure("invalid_arguments", "see pvz --help") }
	if len(words) == 0 {
		return bad()
	}
	op := words[0]
	words = words[1:]
	play := op == "play"
	long := op == "commit"
	switch op {
	case "version":
		return M{"ok": true, "version": version, "protocol": protocol, "worker_image": imageTag}
	case "session", "lease", "checkpoint", "branch", "request", "record", "commit", "query":
		if len(words) == 0 {
			return bad()
		}
		op += "." + words[0]
		words = words[1:]
	case "play":
		op = "session.create"
	case "plant", "shovel", "shovel-shell", "collect":
		op = "commit." + op
	case "close":
		op = "session.close"
	}
	if _, ok := params[op]; !ok && op != "daemon" {
		return bad()
	}
	keys := " context socket request-id "
	if needsSession(op) {
		keys += "session "
	}
	if !readOnly(op) {
		keys += "at lease "
	}
	var p = M{}
	var fields []string
	if op == "daemon" || play {
		keys += "game image "
	}
	switch op {
	case "daemon":
		keys = " game image socket state scenario "
	case "session.create":
		keys += "seed scenario save mode deck "
	case "branch.list":
		keys += "cursor "
		if cursor := o["cursor"]; cursor != "" {
			p["cursor"] = cursor
		}
	case "commit.list", "checkpoint.list":
		keys += "after "
		if raw := o["after"]; raw != "" {
			n, e := strconv.Atoi(raw)
			if e != nil || n < 0 {
				return bad()
			}
			p["after"] = n
		}
	case "checkpoint.capture":
		keys += "name "
	case "observe":
		keys += "brief "
	case "record.project":
		keys += "target "
		fields = []string{"id"}
		target, e := strconv.Atoi(first(o["target"], "0"))
		if e != nil {
			return bad()
		}
		p["target"] = target
	case "request.show":
		fields = []string{"id"}
	case "advance":
		fields = []string{"ticks"}
	case "commit.collect":
		fields = []string{"item_id"}
	case "commit.plant", "query.can-plant":
		fields = []string{"slot", "row", "col"}
	case "commit.shovel":
		fields = []string{"plant_id"}
	case "commit.shovel-shell":
		fields = []string{"row", "col"}
	case "checkout", "checkpoint.release":
		fields = []string{"checkpoint"}
	}
	if long {
		for _, field := range fields {
			keys += field + " "
		}
	}
	for k := range o {
		if k == "" || !strings.Contains(keys, " "+k+" ") {
			return bad()
		}
	}
	if op == "checkout" {
		p["fork_strategy"] = "native_restore"
		p["fallback_policy"] = "deny"
	}
	for _, f := range fields {
		val := o[f]
		if val == "" {
			if len(words) == 0 {
				return bad()
			}
			val = words[0]
			words = words[1:]
		}
		if f == "id" || f == "checkpoint" {
			p[f] = val
			continue
		}
		v, e := strconv.Atoi(val)
		if e != nil {
			return bad()
		}
		p[f] = v
	}
	if len(words) != 0 {
		return bad()
	}
	socket := first(o["socket"], os.Getenv("PVZ_SOCKET"), fmt.Sprintf("/tmp/pvz-%d/control.sock", os.Getuid()))
	explicit := o["socket"] != "" || o["session"] != "" || o["lease"] != ""
	if o["context"] != "" && explicit {
		return bad()
	}
	var cfg *config
	if play || op == "daemon" {
		game := first(o["game"], os.Getenv("GAME_ZIP"))
		if game == "" {
			return failure("invalid_arguments", "provide --game or GAME_ZIP")
		}
		game, e = filepath.Abs(game)
		if e != nil {
			return failure("invalid_arguments", e)
		}
		cfg = &config{Game: game, Image: first(o["image"], env("PVZ_IMAGE", imageTag))}
	}
	if op == "daemon" {
		if o["state"] == "" {
			return bad()
		}
		cfg.Socket = socket
		cfg.State, e = filepath.Abs(o["state"])
		if e != nil {
			return bad()
		}
		var sc M
		if o["scenario"] != "" {
			sc, e = readScenario(o["scenario"])
			if e != nil {
				return failure("invalid_scenario", e)
			}
		}
		if e = serve(*cfg, sc); e != nil {
			return failure("daemon_start_failed", e)
		}
		return nil
	}
	if op == "session.create" {
		seed := first(o["seed"], "random")
		if seed == "random" {
			p["seed"] = seed
		} else {
			v, e := strconv.Atoi(seed)
			if e != nil || v < 1 || v >= 1<<31 {
				return failure("invalid_seed")
			}
			p["seed"] = v
		}
		sc, e := loadInput(o)
		if e != nil {
			return failure("invalid_scenario", e)
		}
		if sc != nil {
			if _, e := parseScenario(sc); e != nil {
				return failure("invalid_scenario", e)
			}
			p["scenario"] = sc
		} else if play {
			return failure("scenario_required")
		}
	}
	q := request(op, p)
	if id := o["request-id"]; id != "" {
		q["request_id"] = id
	}
	if o["at"] != "" {
		q["at"] = o["at"]
	}
	ctx := first(o["context"], os.Getenv("PVZ_CONTEXT"))
	manual := explicit || ctx == "" && (op == "session.create" && !play || os.Getenv("PVZ_SOCKET") != "" || os.Getenv("PVZ_SESSION") != "" || os.Getenv("PVZ_LEASE") != "")
	var result M
	if manual {
		if play || o["name"] != "" {
			return bad()
		}
		if needsSession(op) {
			q["session_id"] = first(o["session"], os.Getenv("PVZ_SESSION"))
		}
		if !readOnly(op) && needsSession(op) && op != "lease.acquire" {
			q["lease"] = first(o["lease"], os.Getenv("PVZ_LEASE"))
		}
		if code := validate(q); code != "" {
			return failure(code)
		}
		result = rpc(socket, q)
	} else {
		if op == "session.create" && !play {
			return failure("invalid_arguments", "use play for a managed session")
		}
		dir, e := contextPath(ctx)
		if e != nil {
			return failure("invalid_context", e)
		}
		result = managed(dir, cfg, q, o["name"])
	}
	if o["brief"] != "" && result["ok"] == true {
		result = brief(result)
	}
	return result
}
func first(values ...string) string {
	for _, v := range values {
		if v != "" {
			return v
		}
	}
	return ""
}
func main() {
	syscall.Umask(0077)
	args := os.Args[1:]
	if len(args) == 0 || args[0] == "--help" || args[0] == "-h" {
		fmt.Println(usage)
		return
	}
	if args[0] == "--version" {
		args = []string{"version"}
	}
	result := run(args)
	if result == nil {
		return
	}
	json.NewEncoder(os.Stdout).Encode(result)
	if result["ok"] != true {
		os.Exit(2)
	}
}
