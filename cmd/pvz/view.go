package main

import (
	"fmt"
	"math"
	"strconv"
	"strings"
)

func observe(s *session) M {
	row := s.Row
	cards, plants, zombies := []M{}, []M{}, []M{}
	for i, v := range list(row["cards"]) {
		c := list(v)
		usable := num(c[4]) != 0
		cd := 0
		if !usable {
			cd = max(1, num(c[3])-num(c[2])+1)
		}
		cards = append(cards, M{"slot": i + 1, "type": c[0], "imitator": c[1], "usable": usable, "cooldown": cd})
	}
	for _, v := range list(row["plants"]) {
		p := list(v)
		plants = append(plants, M{"id": p[0], "row": p[1], "col": p[2], "type": p[3], "hp": p[4], "shoot_countdown": p[7], "crushed": num(p[9]) != 0})
	}
	for _, v := range list(row["zombies"]) {
		z := list(v)
		zombies = append(zombies, M{"id": z[0], "lane": z[1], "type": z[2], "x": float64(math.Float32frombits(uint32(num(z[3])))), "hp": z[6], "state": z[9], "hammering": num(z[9]) == 70, "freeze": z[11]})
	}
	return M{"wave": row["wave"], "sun": row["sun"], "refresh": row["refresh"], "zombie_types": s.Root["zombie_types"], "preview_only_types": s.Root["preview_only_types"], "cards": cards, "plants": plants, "zombies": zombies}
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
	for _, key := range []string{"protocol", "ok", "session_id", "branch", "at", "flags", "request_id", "lease_active", "pending_request_id"} {
		if v, exists := reply[key]; exists {
			result[key] = v
		}
	}
	result["phase"] = asMap(reply["boundary"])["phase"]
	obs := asMap(reply["observation"])
	for _, k := range []string{"sun", "wave", "refresh", "zombie_types", "preview_only_types"} {
		result[k] = obs[k]
	}
	result["zombie_type_names"] = rosterNames(obs["zombie_types"])
	result["preview_only_type_names"] = rosterNames(obs["preview_only_types"])
	hp, cd := M{}, M{}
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
		cd[fmt.Sprint(c["slot"], "-", label)] = c["cooldown"]
	}
	threats := map[string]map[string][2]int{}
	giants := [][]any{}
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
		if kind == 23 || kind == 32 {
			hammer := 0
			if z["hammering"] == true {
				hammer = 1
			}
			giants = append(giants, []any{z["id"], z["lane"], label, pos, z["hp"], z["freeze"], hammer})
		}
	}
	result["plant_hp"] = hp
	result["core_and_shell_hp"] = hp
	result["cd"] = cd
	result["lanes_nearest_x_count"] = threats
	result["giants_id_lane_type_x_hp_freeze_hammer"] = giants
	return result
}
