"""Compact CLI view of the current observation only. Never feeds policy decisions."""
from collections import defaultdict

NAMES = ('普僵 旗帜 路障 撑杆 铁桶 读报 铁门 橄榄 舞王 伴舞 鸭子 潜水 冰车 雪橇 海豚 小丑 气球 矿工 '
         '跳跳 雪人 蹦极 扶梯 投篮 白眼 小鬼 僵博 豌豆 坚果 火爆 机枪 窝瓜 高坚果 红眼').split()
CARDS=('豌豆 向日葵 樱 坚果 土豆雷 寒冰豌豆 大嘴花 双发 小喷 阳光菇 大喷 墓碑吞噬者 '
       '魅惑菇 胆小菇 冰 核 荷叶 窝瓜 三线 缠绕海草 椒 地刺 火炬 高坚果 海蘑菇 路灯花 '
       '仙人掌 三叶 裂荚 杨桃 南瓜 磁力菇 卷心菜 花盆 玉米 咖啡豆 大蒜 叶子保护伞 '
       '金盏花 西瓜 机枪 双子向日葵 忧郁菇 香蒲 冰瓜 吸金磁 地刺王 玉米炮').split()


def card_name(card):
    kind = card['type']
    imitator = kind == 48
    if imitator:
        kind = card['imitator']
    label = CARDS[kind] if 0 <= kind < len(CARDS) else str(kind)
    return ('模仿' if imitator else '') + label


def zombie_name(kind):
    return NAMES[kind] if 0<=kind<len(NAMES) else str(kind)


def brief(reply):
    obs=reply['observation']
    roster=obs.get('zombie_types')
    extras=obs.get('preview_only_types')
    lanes=defaultdict(lambda:defaultdict(list))
    giants=[]
    for z in obs['zombies']:
        if z['hp']<=0 or z['state'] in (1,2,3):
            continue
        kind=z['type']
        name=zombie_name(kind)
        lanes[z['lane']][name].append(round(z['x']))
        if kind in (23,32):
            giants.append([z['id'],z['lane'],name,round(z['x']),z['hp'],z['freeze'],int(z['hammering'])])
    threats={row:{k:[min(xs),len(xs)] for k,xs in sorted(types.items(),key=lambda kv:min(kv[1]))}
             for row,types in sorted(lanes.items())}
    hp={f"{p['row']}-{p['col']}:{p['type']}":p['hp'] for p in obs['plants']
        if not p['crushed']}
    return {**{k:reply[k] for k in ('protocol','ok','request_id','session_id','branch','at','lease_active')},
            'phase':reply.get('boundary',{}).get('phase'),'flags':reply.get('flags'),
            'wave':obs['wave'],'refresh':obs['refresh'],'sun':obs['sun'],
            'zombie_types':roster,
            'zombie_type_names':None if roster is None else [zombie_name(k) for k in roster],
            'preview_only_types':extras,
            'preview_only_type_names':None if extras is None else [zombie_name(k) for k in extras],
            'cd':{f"{c['slot']}-{card_name(c)}":c['cooldown'] for c in obs['cards']},
            'lanes_nearest_x_count':threats,'giants_id_lane_type_x_hp_freeze_hammer':giants,
            'plant_hp':hp,'core_and_shell_hp':hp}
