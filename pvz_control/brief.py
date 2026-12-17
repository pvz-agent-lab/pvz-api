"""Compact CLI view of the current observation only. Never feeds policy decisions."""
from collections import defaultdict

NAMES = ('普僵 旗帜 路障 撑杆 铁桶 读报 铁门 橄榄 舞王 伴舞 鸭子 潜水 冰车 雪橇 海豚 小丑 气球 矿工 '
         '跳跳 雪人 蹦极 扶梯 投篮 白眼 小鬼 僵博 豌豆 坚果 火爆 机枪 窝瓜 高坚果 红眼').split()
CARDS={14:'冰',48:'模仿冰',15:'核',2:'樱',20:'椒',30:'南瓜',16:'荷叶',8:'小喷',27:'三叶',17:'窝瓜'}


def brief(reply):
    obs=reply['observation']
    lanes=defaultdict(lambda:defaultdict(list))
    giants=[]
    for z in obs['zombies']:
        if z['hp']<=0 or z['state'] in (1,2,3):
            continue
        kind=z['type']
        name=NAMES[kind] if 0<=kind<len(NAMES) else str(kind)
        lanes[z['lane']][name].append(round(z['x']))
        if kind in (23,32):
            giants.append([z['id'],z['lane'],name,round(z['x']),z['hp'],z['freeze'],int(z['hammering'])])
    threats={row:{k:[min(xs),len(xs)] for k,xs in sorted(types.items(),key=lambda kv:min(kv[1]))}
             for row,types in sorted(lanes.items())}
    hp={f"{p['row']}-{p['col']}:{p['type']}":p['hp'] for p in obs['plants']
        if p['type'] in (30,37,41,42) and not p['crushed']}
    return {**{k:reply[k] for k in ('protocol','ok','request_id','session_id','branch','at','lease_active')},
            'wave':obs['wave'],'refresh':obs['refresh'],'sun':obs['sun'],
            'cd':{f"{c['slot']}-{CARDS.get(c['type'],c['type'])}":c['cooldown'] for c in obs['cards']},
            'lanes_nearest_x_count':threats,'giants_id_lane_type_x_hp_freeze_hammer':giants,
            'core_and_shell_hp':hp}
