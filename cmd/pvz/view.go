package main

import (
	"fmt"
	"math"
	"strconv"
	"strings"
)

func cardView(row M, slot int) M {
	c := list(list(row["cards"])[slot-1])
	ready := num(c[4]) != 0
	cd := 0
	if !ready {
		cd = max(1, num(c[3])-num(c[2])+1)
	}
	result := M{"slot": slot, "type": c[0], "imitator": c[1], "cooldown": cd, "ready": ready, "usable": ready}
	if len(c) < 7 {
		// Pre-v4 workers expose only the historical packet readiness flag.
		result["readiness_only"] = true
		return result
	}
	cost := num(c[5])
	result["usable"] = num(c[6]) != 0
	switch {
	case cost < 0:
		result["reason"] = "not_in_fight"
	case !ready:
		result["reason"] = "cooldown"
	case num(row["sun"]) < cost:
		result["reason"] = "insufficient_sun"
	case result["usable"] != true:
		result["reason"] = "card_unavailable"
	}
	if cost >= 0 {
		result["cost"] = cost
		result["affordable"] = num(row["sun"]) >= cost
	}
	return result
}

func rejectName(n int) string {
	names := strings.Fields("ok not_here only_on_graves only_in_pool only_on_ground needs_pot not_on_art not_passed_line needs_upgrade not_on_grave not_on_crater not_on_water needs_ground needs_sleeping")
	if n < 0 || n >= len(names) {
		return "invalid_target"
	}
	return names[n]
}

func (s *session) canPlant(p M) M {
	status, problem := s.probe(p)
	if problem != "" {
		return merge(s.describe(problem), failure(problem))
	}
	info := s.describe("")
	if s.B["phase"] != "fight" {
		return merge(info, failure("game_over"))
	}
	if num(p["row"]) > num(s.Root["rows"]) {
		return merge(info, failure("invalid_row"))
	}
	reject, ok := integer(status["plant_reject"])
	if !ok {
		return merge(info, failure("unsupported_worker"))
	}
	card := cardView(s.Row, num(p["slot"]))
	info["card"] = card
	info["plant_reject"] = reject
	info["can_plant"] = reject == 0 && card["usable"] == true
	if card["usable"] != true {
		info["reason"] = card["reason"]
	} else if reject != 0 {
		info["reason"] = rejectName(reject)
	}
	return info
}

func coord(v any) float64 { return float64(math.Float32frombits(uint32(num(v)))) }

func observe(s *session) M {
	row := s.Row
	cards, plants, zombies := []M{}, []M{}, []M{}
	for i := range list(row["cards"]) {
		cards = append(cards, cardView(row, i+1))
	}
	items := []M{}
	var grid []M
	if row["grid_items"] != nil {
		grid = []M{}
	}
	for _, v := range list(row["items"]) {
		x := list(v)
		items = append(items, M{"id": x[0], "type": x[1], "x": coord(x[2]), "y": coord(x[3]), "collecting": num(x[4]) != 0})
	}
	for _, v := range list(row["grid_items"]) {
		x := list(v)
		grid = append(grid, M{"id": x[0], "type": x[1], "row": x[2], "col": x[3], "value": x[4]})
	}
	for _, v := range list(row["plants"]) {
		p := list(v)
		plants = append(plants, M{"id": p[0], "row": p[1], "col": p[2], "type": p[3], "hp": p[4], "shoot_countdown": p[7], "crushed": num(p[9]) != 0})
	}
	for _, v := range list(row["zombies"]) {
		z := list(v)
		zombie := M{"id": z[0], "lane": z[1], "type": z[2], "x": coord(z[3]), "hp": z[6], "state": z[9], "freeze": z[11], "armor1_hp": z[7], "armor2_hp": z[8]}
		if len(z) >= 15 {
			zombie["slow"] = z[12]
			zombie["immobilized"] = z[13]
			zombie["eating"] = num(z[14]) != 0
		}
		zombies = append(zombies, zombie)
	}
	return M{"items": items, "grid_items": grid, "mower_count": row["mower_count"], "wave": row["wave"], "sun": row["sun"], "refresh": row["refresh"], "zombie_types": s.Root["zombie_types"], "preview_only_types": s.Root["preview_only_types"], "cards": cards, "plants": plants, "zombies": zombies}
}

var zNames = strings.Fields("普僵 旗帜 路障 撑杆 铁桶 读报 铁门 橄榄 舞王 伴舞 鸭子 潜水 冰车 雪橇 海豚 小丑 气球 矿工 跳跳 雪人 蹦极 扶梯 投篮 白眼 小鬼 僵博 豌豆 坚果 火爆 机枪 窝瓜 高坚果 红眼")
var pNames = strings.Fields("豌豆 向日葵 樱 坚果 土豆雷 寒冰豌豆 大嘴花 双发 小喷 阳光菇 大喷 墓碑吞噬者 魅惑菇 胆小菇 冰 核 荷叶 窝瓜 三线 缠绕海草 椒 地刺 火炬 高坚果 海蘑菇 路灯花 仙人掌 三叶 裂荚 杨桃 南瓜 磁力菇 卷心菜 花盆 玉米 咖啡豆 大蒜 叶子保护伞 金盏花 西瓜 机枪 双子向日葵 忧郁菇 香蒲 冰瓜 吸金磁 地刺王 玉米炮")

func nameOf(names []string, v any) string {
	n := num(v)
	if n >= 0 && n < len(names) {
		return names[n]
	}
	return fmt.Sprint(v)
}
func rosterNames(v any) any {
	if v == nil {
		return nil
	}
	names := []string{}
	for _, k := range list(v) {
		names = append(names, nameOf(zNames, k))
	}
	return names
}
func brief(reply M) M {
	result := M{}
	for _, key := range []string{"protocol", "ok", "session_id", "branch", "at", "flags", "request_id", "lease_active", "pending_request_id", "worker_alive", "checkout_allowed", "blocked", "outcome", "context_missing"} {
		if v, exists := reply[key]; exists {
			result[key] = v
		}
	}
	result["phase"] = asMap(reply["boundary"])["phase"]
	obs := asMap(reply["observation"])
	for _, k := range []string{"sun", "items", "mower_count", "wave", "refresh", "zombie_types", "preview_only_types"} {
		result[k] = obs[k]
	}
	result["zombie_type_names"] = rosterNames(obs["zombie_types"])
	result["preview_only_type_names"] = rosterNames(obs["preview_only_types"])
	hp, cd := M{}, M{}
	unavailable := M{}
	for _, x := range list(obs["plants"]) {
		p := asMap(x)
		if p["crushed"] != true {
			hp[fmt.Sprintf("%v-%v:%v", p["row"], p["col"], p["type"])] = p["hp"]
		}
	}
	for _, x := range list(obs["cards"]) {
		c := asMap(x)
		label := nameOf(pNames, c["type"])
		if num(c["type"]) == 48 {
			label = "模仿" + nameOf(pNames, c["imitator"])
		}
		key := fmt.Sprint(c["slot"], "-", label)
		cd[key] = c["cooldown"]
		if c["reason"] != nil {
			unavailable[key] = c["reason"]
		}
	}
	threats := map[string]map[string][2]int{}
	for _, x := range list(obs["zombies"]) {
		z := asMap(x)
		st := num(z["state"])
		if num(z["hp"]) <= 0 || st >= 1 && st <= 3 {
			continue
		}
		lane := fmt.Sprint(z["lane"])
		kind := num(z["type"])
		label := nameOf(zNames, kind)
		f, _ := strconv.ParseFloat(fmt.Sprint(z["x"]), 64)
		pos := int(math.RoundToEven(f))
		if threats[lane] == nil {
			threats[lane] = map[string][2]int{}
		}
		pair := threats[lane][label]
		if pair[1] == 0 || pos < pair[0] {
			pair[0] = pos
		}
		pair[1]++
		threats[lane][label] = pair
	}
	result["plant_hp"] = hp
	result["cd"] = cd
	result["unavailable"] = unavailable
	result["lanes_nearest_x_count"] = threats
	return result
}
