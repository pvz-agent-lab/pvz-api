# pvz-control · CLI 与可执行基准策略

LLM 用 `./pvz`，Python 程序用 `pvz_control.Client`。二者连接同一个 Linux Daemon。每个 Daemon 同时管理一个独立的 Wine 测试实例。CLI 退出不会终止游戏。空闲时停在战斗边界，只有显式命令推进。

## 启动

使用 Linux 或 WSL、Docker、Git 和 Python 3.10 以上版本。Python 仅用标准库。游戏文件需自行提供，当前夹具只接受指定的英文 1.0.0.1051 压缩包。按 [worker.py](pvz_control/worker.py) 中的 SHA-256 校验。以下命令从本仓库根目录执行，使用同一位有 Docker 权限的用户。

```bash
git clone --single-branch -b feat/live-checkpoints https://github.com/pvz-agent-lab/avz.git ../avz
git -C ../avz checkout --detach c49e5211b9a2c2be15dba529ea2536bf0b0f1297
docker build -t liangyi:local - < Dockerfile
export GAME_ZIP=/path/to/Plants_vs._Zombies_1.0.0.1051_EN.zip
./pvz daemon --game "$GAME_ZIP" --state "$PWD/runs/manual"
```

首次自动编译，标准错误出现 `pvz-control ready` 时即可调用。默认 socket 位于 `/tmp/pvz-<uid>/control.sock`，可用环境变量 `PVZ_SOCKET` 指向私有 Linux 目录。关闭 Daemon 用 Ctrl+C。关闭前先结束不用的 session。每个新 session 创建临时用户档、独立 WINEPREFIX 和禁网容器，游戏包只读挂载。

在另一个同用户 WSL 终端进入同一目录，以下命令创建专用副本，按程序读取每次返回的边界和租约。若已有活动会话，创建会失败。

```bash
set -e
field() { python3 -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"; }
created=$(./pvz session create --seed 1773310299)
export PVZ_SESSION=$(field session_id <<<"$created")
export PVZ_LEASE=$(field lease <<<"$created")
parent=$(./pvz advance 1100 --at "$(field at <<<"$created")")
./pvz observe
result=$(./pvz compare --at "$(field at <<<"$parent")" \
  --plan examples/ice-doom-puff.json --target 3749576708)
echo "$result"
./pvz session close --at "$(field at <<<"$result")"
```

目标 ID 取自这套起点。其他起点先用 `observe` 查父状态，或省略 `--target` 只看整体结果。`examples/shovel-shell.json` 演示单独铲 5-2 南瓜。额外干预不会隐式补回。

## 交接与回执

- `./pvz observe --brief` 只读。各路每类威胁用 [最左 x, 数量] 表示，白眼与红眼另列 ID、行、种类、x、血量、冻结剩余和举锤标志。x 是位置，判负由游戏确认。查单体细节用完整 observe。

- `session create` 返回 `session_id`、`lease` 和 `at`。也可用 `-s` 和 `--lease` 传入。`at` 依次为 generation、tick、state_version。单动作改变版本，推进改变时钟和版本，checkout 换代。每次使用刚收到的 `at`。
- 写租约有效 30 秒。用 `./pvz lease renew --at "$at"` 续租。过期后重新读取当前边界并用 `./pvz lease acquire --at "$at"` 取得新租约。`lease release` 可以主动交接。客户端断开与租约失效均不代表游戏动作被撤销。
- 基础变更支持 `--request-id`。同一有效代次内，相同请求重投返回原回执。ID 与请求内容冲突会被拒绝。过旧代次先拒绝。通信中断后用 `./pvz request show ID` 查询，结果不明时不要用新 ID 重试。
- `checkpoint capture` 保存同进程检查点，`checkout CP` 明确使用 native_restore 且禁止回退，每次产生子分支。`checkpoint release CP` 释放材料，`branch list` 仍可看历史。单局至多 16 个 live checkpoint。后端没有实现从任意持久轨迹重算，独立重算仍通过 AvZ 对照夹具进行。
- `commit plant --slot 8 --row 5 --col 7` 和 `commit shovel-shell --row 5 --col 2` 是单动作，需带 `--at`。槽位和行列从 1 开始。第 2 槽现支持固定夹具的模仿冰，提交时还是模仿者，变身与生效由游戏推进。`advance N` 支持 1–5000 次更新。已确认 UI 4 且有终局边界时返回 `game_lost`、`unknown=false` 与实际完成量，其余未确认结果单独处理。
- **已确认判负可以恢复。** 收到 `game_lost` 后，读取终局回执的 `at`。如果 `checkout_allowed` 为真，用 `./pvz checkout "$cp" --at "$lost_at"` 回到同一实例的有效快照。旧代次无法出牌。无法确认的执行结果仍禁止恢复写入。`compare` 会把明确判负记为该支路的 `outcome=loss`，保留终局记录，继续下一条支路。
- `compare` 在 SDK 层组合多条有独立请求 ID 的命令。两条路线分别从同一快照启动。正常结束或已确认的动作拒绝后回到父局面并释放快照，返回新 `at`。中断和结果未知时不会盲目回退。它没有整条命令级的事务保证。

## 轨道与教师数据

计划包含 `version`、`horizon`、`base` 和 `intervention`。默认轨道语义只有 base。A 执行基准策略，B 用同一策略加显式干预。每次决策都读取本支路的实际观察，操作后重新观察。干预引起的后续动作差异也是对照结果的一部分。计划以父边界后的更新次数为单位。同 tick 先 base 后干预。允许 base 使用 1–5 槽的冰、模仿冰、核、樱、椒。补壳、铲壳、小喷等仅作显式干预。

### 运行有状态策略

[pepper-watch](examples/pepper-watch.json) 是可执行基准的首个例子。`base` 指向已注册的 Python 策略并给出版本和参数。[程序](pvz_control/policies.py) 每隔指定更新数观察场面，从指定路选最靠左、未冻结且达到血量与位置条件的巨人，检查辣椒是否可用、格子是否空闲，每波最多成功执行一次。没有隐式补壳或救场。该样例只负责辣椒时机，未实现完整双冰 C2。

以下两种用法均从一局新副本、种子 1773310299、已推进 1100 次的父边界开始。`compare` 对照后返回父局面，`policy run` 直接改变当前支路。

```bash
trial=$(./pvz compare --at "$(field at <<<"$parent")" --plan examples/pepper-watch.json --target 3749576708)
first=$(./pvz policy run --at "$(field at <<<"$trial")" --plan examples/pepper-watch.json --steps 963)
printf '%s\n' "$first" > first-run.json
./pvz policy run --at "$(field at <<<"$first")" --plan examples/pepper-watch.json --resume first-run.json
```

`--arm A` 是默认值，`--arm B` 加上干预。`--steps` 只限制这一段，`horizon` 始终相对原父边界。续算令牌保存已用步数、下次决策点、程序记忆和计划身份。它绑定会话、tick 与已观察状态摘要。只对仍在同一边界或已经独立恢复到该边界的实例有效。它不能恢复游戏，不能跨进程迁移。动作清单仍可传给旧版 compare，需要独立执行和续算请使用策略对象。

输出把 `observation_now` 与 `teacher_futures` 分开。学生输入只能使用任务许可的当前观察。`selected_action` 和 `rationale` 留空。目标死亡判据为 AvZ 状态 1、2、3，举锤判据为 70，消失不自动算死。`hammer_at_parent` 表示起点已举锤，首次看到的时刻可能晚于真实起手。主动铲南瓜记入 `explicit_shell_removals`，只统计父对象在移除前的血量损失。`end_lanes` 供检查预测窗口外仍未解决的威胁。未采集逐次曾伤，相关字段返回 null。

## Python SDK

Python 直接接受 `BasePolicy` 实例。例如 `plan["base"] = PepperWatch(every=50,x=630)`，然后调用 `sdk.compare(...)` 或 `sdk.run_policy(...)`。自定义策略实现 `parameters()`、`initial()`、`decide(observation, elapsed, memory)`。每次返回一个 `Decision`，包含一个动作或正等待长度，以及提议的新记忆。只在回执确认后推进记忆。实现变更需更新版本号，策略身份按名称、版本及规范参数计算。自定义 Python 在受信任的调用端运行，CLI 只接受已注册策略。参见 [自定义示例和测试](tests/test_policies.py)。

```python
import json
from pathlib import Path
from pvz_control import Client

with Client() as sdk:
    c = sdk.create(1773310299)
    sid, lease = c["session_id"], c["lease"]
    parent = sdk.advance(sid, 1100, at=c["at"], lease=lease)
    plan = json.loads(Path("examples/ice-doom-puff.json").read_text())
    reply = sdk.compare(sid, plan, at=parent["at"], lease=lease, target=3749576708)
    print(reply["teacher_futures"]["B"]["target"])
    sdk.close(sid, at=reply["at"], lease=lease)
```

## 复核

```bash
python3 -B -m unittest discover -s tests -v
python3 -B tests/loss_restore.py "$GAME_ZIP" runs/defeat-check
(cd ../avz && python3 -B tests/branch/run.py "$GAME_ZIP" build/cross09 --seed 1773310299 --prefix 1100 --horizon 2700 --base ice-doom-v2)
python3 -B tests/live.py "$GAME_ZIP" runs/another-check
python3 -B tests/audit.py runs/another-check
```

在线验收需新目录，默认对照 `../avz/build/cross09`。`tests/audit.py` 可在本机或证据包中离线核对当前记录，原 P0 对照数由在线验收产生。[独立副本离线查询](tactics/README.md) 使用相同的对照材料。

另有两条真实 LLM 实操路线。使用同一用户的空闲 Daemon，分别运行 `python3 -B tests/playback.py wave5.json` 和 `python3 -B tests/playback.py loss.json --route loss`。它们创建独立新局，仅执行选中的动作与推进，逐段比对全部边界的哈希，随后关闭新局。

## 已知范围

当前是一套 EN 1051 雾夜两仪战斗测试夹具。公开协议采用私有 UDS、4 字节小端长度与 UTF-8 JSON。Daemon 到游戏线程暂用隔离目录原子发布文件，保留完整状态投影及回执。每条原生请求对应一份 gzip 记录。请求关联见 `sessions/<id>/events.jsonl`。`record project ID --target N` 可在活动会话中校验并投影指定请求。SQLite 日志可跨 Daemon 重启查询，活动游戏与快照不跨重启恢复。未实现多会话并行、异步任务、自动清理历史或完整轨迹封存。状态目录包含内部证据和请求信息，按私有数据保存。
