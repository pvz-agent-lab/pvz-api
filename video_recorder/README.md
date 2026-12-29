# 离线重放与 MP4

从封存记录的一个分支取出有序输入，用相同游戏包、场景与种子重跑。每次执行占用一个隔离的 Wine / Xvfb 容器。默认输出无声 800×600 H.264，20 fps，保留游戏自己的雾、卡槽和界面。录像模块不进入 Go CLI、常规 Worker 镜像或 Python SDK 的发行包。

## 录制边界

AvZ 的 `AFightDraw::Poll` 核对原绘制是否成功、棋盘与 tick 是否保持不变，每次主循环返回都检查浮点环境。以下代码只在 `PVZ_OFFLINE_VIDEO` 构建中启用。

- [replay.h](../native/video/replay.h) 负责在游戏线程切换纤程，继承引擎 CRT 初值，处理等待、重试和超时。获得绘制回执后，录像模式通过 GDI 读取 800×600 客户区。
- [layers.h](../native/video/layers.h) 在原绘制调用前暂存雾场透明度和选中物品的可见标志，调用返回时立即恢复。显示规则和 EN 1051 的字段偏移只供离线桥使用。
- [present.inc](../native/video/present.inc) 执行取样计划，记录每次主循环返回和像素复制后的浮点诊断，把帧送入有界队列。由本目录的 Python 进程核验路线、建立时间轴并编码。

## 复现

以下命令从并列检出 `pvz-api`、`AsmVsZombies`、`fe-liangyi` 的工作区根运行，使用 Bash、Python 3.11+、Docker 和本机已有的 `pvz-worker-wine:0.4.0-rc.1`。AvZ 取本目录 [avz.lock](avz.lock) 第一列指定的版本，构建时校验源码摘要。在线发布继续使用自己的锁。使用自备的可信 EN 1051 游戏包和轨迹。先加载本机私有环境文件，确保 `GAME_ZIP` 可读。将 `RECORDS` 指向输入文件所在目录。构建、计划和输出参数均指定尚不存在的目录。

```bash
set -euo pipefail
test -r "$GAME_ZIP"
export PYTHONPATH=pvz-api
FE=fe-liangyi/scenarios/2022/scenario.json
bash pvz-api/video_recorder/build.sh AsmVsZombies video-core
python3 -B -m unittest video_recorder.test_video

python3 -B -m video_recorder.loader \
  "$RECORDS/liangyi-teacher-420221-part2.pvz" b8 "$FE" teacher-plan \
  --prefix "$RECORDS/liangyi-teacher-420221-part1.pvz" b17
for mode in logic loop video; do
  bash pvz-api/video_recorder/run.sh video-core teacher-plan 420221 "teacher-$mode" "$mode"
done
python3 - <<'PY'
import json
from pathlib import Path
reports = [json.loads((Path('teacher-' + mode)/'verified.json').read_bytes())
           for mode in ('logic','loop','video')]
assert len({r['trace_sha256'] for r in reports}) == 1
assert all(r['native_mismatches'] == r['public_mismatches'] == 0 for r in reports)
assert all((r['tick'], r['outcome']) == (61637, 'round_complete') for r in reports)
PY
```

只有 `video` 编码。普通单文件路线省略 `--prefix`。对旧会话，先用已有导出器核对请求日志和游戏记录。下面的 `SESSION` 是已关闭的原生会话目录，`SEED` 为该会话原始种子。聊天记录只能用来查找会话。

```bash
python3 -B -m pvz_api.trajectory.export_native "$SESSION" fe-gemini.pvz --record-id fe-gemini
python3 -B -m video_recorder.loader fe-gemini.pvz b65 "$FE" gemini-plan
bash pvz-api/video_recorder/run.sh video-core gemini-plan "$SEED" gemini-video
```

## 画面选项

同一份计划可以多次使用。默认保留所有图层。在 `video` 或 `loop` 后独立加选项。

| 参数 | 只在绘制期间隐藏 |
| --- | --- |
| `--hide-fog` | 雾夜的迷雾，保留雾后原始画面 |
| `--hide-drops` | 银币、金币和钻石 |
| `--hide-sun` | 场上及飞行中的阳光，保留阳光余额和卡槽 |

```bash
bash pvz-api/video_recorder/run.sh video-core gemini-plan "$SEED" gemini-clean video \
  --hide-fog --hide-drops --hide-sun
```

不执行额外拾取，不改阳光结算或点击判定。原录里的拾取动作仍要重放。成片的 `verified.json` 以 `hidden` 标记设置。去雾画面包含玩家当时看不到的信息，作为复盘视角单独标记。首帧先在同一 tick 预绘制，避免残留开局画面。

## 同父回档

```bash
for branch in b0 b1; do
  python3 -B -m video_recorder.loader "$RECORDS/fe2022-search-520002.pvz" "$branch" "$FE" "plan-$branch"
  bash pvz-api/video_recorder/run.sh video-core "plan-$branch" 520002 "film-$branch"
done
docker run --rm --pull=never --network none -u "$(id -u):$(id -g)" \
  -v "$PWD/pvz-api/video_recorder:/video:ro" -v "$PWD/film-b0:/a:ro" -v "$PWD/film-b1:/b:ro" \
  -v "$PWD:/result" --entrypoint python3 pvz-worker-wine:0.4.0-rc.1 \
  -B /video/branches.py /a /b /result/rewind
```

A 播放到末尾，接入 B 的首个不同采样。两支共享前缀只播一次。此例第 381 帧（从 0 计）回到 tick 1401。第 280 帧是 b0 的 s6/1，381 帧是 b1 的 s10/1。两帧 tick 相同，代次分别为 1 和 2。拼接仅表示所选两支的播放顺序。

## 边界与诊断

- 计划按 Reader 的原始 FrameRef 和 receipt 构建。外部根要求前缀会话摘要、回执序号、状态摘要、tick 与公开状态均匹配。只保留到接点的输入。拒绝缺场景身份、仅有局中快照、推进段内部截断或不完整回执的路径。
- 原生轨迹按记录时的字段范围核验。旧卡只保留前五项。早期 Reader 还省略了物品与部分僵尸字段。逐帧比较公开状态，同时对原版本的原生行计算逐段 SHA-256。对照三组的总摘要始终来自本次完整原始行。首次不一致即停止，失败目录中的 `pending.mp4` 不能用作成片。
- `logic` 只执行输入，`loop` 在采样点交还主循环，`video` 再读客户区。按 `--fps` 取样，须能整除 100。同一 tick 选最后一次成功操作后的状态。每行 `timeline.jsonl` 的 media 从 0 开始，时间为 media / fps。route 是所选路线，branch 是写入该帧的分支。索引用 session_sha256、generation、branch、tick 和 (record_id, segment_id, boundary_index)。末次战斗采样后仍验证结算回执，不补造选卡界面帧。
- 游戏进程写入有界的八槽队列。漏帧、错 tick、超时和编码中断可查 `failure.json`。FP 原始异常位在 `fp.csv.gz` 按阶段记录。成功后用 ffprobe 解码计数，再发布 `replay.mp4`、映射和 `verified.json`。样张 `sample.png` 来自第 floor(帧数 / 2) 帧的编码前像素。
- 计划目录包含私有起点副本与动作，勿提交或发布。测试分支使用本地源码单独构建，未更新发行锁。仅在支持的 EN 1051 窗口模式验证，不保证与其他渲染后端逐像素相同。
