# 两仪实录 · 离线验收

两份文件是独立副本的真实状态投影，各自有构建标识、起点和分支树。直接从 `pvz-control` 仓库根目录运行 `python -B tests/test_trajectory_export.py`，无需游戏、Daemon、原始会话或策略包。

```python
from pvz_control.trajectory import FrameRef, Recording

record = Recording.open("tests/fixtures/trajectory/recovery.pvz")
route = record.branch("b1")
assert record.frame(route.parent).tick == 4696
assert record.frame(FrameRef(record.record_id, "s72", 234)).tick == 6110
print([(f.params["slot"], f.state["sun"]) for f in route.actions() if f.tick == 4431])
print(record.diff("b0", "b1"))
```

## recovery.pvz

原始 `recover02` 的第 0 至 110 号回执，含首尾。记录 ID 为 `recover02`，共 12,390 个不同边界。分支读数包含根帧和共享前缀。

| 位置 | 预期读数 |
| --- | --- |
| `b0` 及 `b1` 前缀 | W2 起点 tick 3192。4431 同格先荷叶再核，卡槽依次为 7、3，两次种下后阳光分别为 9465、9340。4530 至 4531 刷新倒计时由 1440 跳到 200 |
| `b0` 失败路线 | 共 7280 帧。末段 `s57` 请求 70 次，实际 31 次。边界 30、31 同为 7267，分别为战斗和判负 |
| `b1` 的父边界 | `s42` 第 265 次更新后，tick 4696。原生 capture 43 和 checkout 58 对应同一检查点。原分支继续保留至判负 |
| 第一个分歧 | 按实际执行顺序，`b0` 在 `s44` 更新至 4697，`b1` 在 `s59` 于 4696 种模仿冰。这对边界也是首个可见状态差异 |
| `b1` 调整路线 | 共 9813 帧，W3 起点 4731，W2 长 1539 cs。第 1 槽计数在 6281 达到上限，6282 才可用，6976 种下。到 9796 已进入 W5 |

[原始判负恢复记录](https://github.com/pvz-agent-lab/design/blob/main/evidence/loss-restore/README.md)给出同一 worker 的验证范围。另有 [playback.json](../../playback.json) 可逐段比对 42 个前缀、13 个失败路线和 52 个调整路线的操作与原生轨迹哈希。该清单本身不能证明同父关系。

## hammer.pvz

原始 `llm01` 中[铲壳对照](https://github.com/pvz-agent-lab/design/blob/main/evidence/llm-20261217/hammer.json)的第 173 至 178 号回执。记录 ID 为 `hammer`，共 262 个不同边界。窗口外的早期状态未导出。

| 分支 | 预期读数 |
| --- | --- |
| `root`（原 b21） | `s173` 在 5306 捕获。僵尸 3749380103 已处于状态 70，HP 20。2-2 南瓜 3697541123 有 3460 HP |
| `keep`（原 b22） | 130 次更新后到 5436，南瓜还剩 3436 HP，净减少 24 |
| `shovel`（原 b23） | 5306 主动铲除该南瓜，随后推进到 5436 |

两支在 5331 均首次观察到该白眼 HP 为 0、状态为 1。窗口起点只能确认正在举锤。落锤是否命中、24 点伤害来自谁均未知。

## 复现导出

只有重新导出才需要原会话。将下列两个变量分别指向归档中对应的 `runs/<run>/sessions/<id>` 文件夹，在新输出路径执行。导出器以只读模式关联同一 run 根目录中的 `journal.sqlite`。首段默认从 0 开始，非零起点必须是成功的 capture，末段默认取日志末尾。

```bash
python -m pvz_control.trajectory.export_native "$RECOVERY_SESSION" recovery.pvz --record-id recover02 --last 110
python -m pvz_control.trajectory.export_native "$HAMMER_SESSION" hammer.pvz --record-id hammer --first 173 --last 178 --rename b21 root --rename b22 keep --rename b23 shovel
```

- 第 N 号原生回执对应段名 `sN`。段内位置从 1 开始。capture、checkout 和 release 不额外制造游戏动作或更新。窗口开头的 capture 提供根帧。
- 导出前逐项核对日志、SQLite 回执、解压后 JSONL 的 SHA-256、帧数和末帧状态摘要。checkout 参数必须能关联到窗口内有效 capture 的 SQLite 响应，恢复后的状态摘要也须一致。证据保留在 `branch.evidence`，源会话和请求仅保留规范 JSON 字符串的摘要。输出不包含租约、检查点令牌、随机数状态或游戏文件。
- 每次更新或成功动作后均保留波次、刷新、阳光及全体卡片、植物和僵尸的约定字段。卡片含原始计数和可用标志，僵尸含冻结和减速倒计时。未保留坐标浮点位模式、弹体、掉落物及完整内部状态。没有直接的命中、逐击伤害或归因通道，`coverage.events` 为空。
- 仅接受已确认的支持范围内操作和明确判负。无法关联父边界、原始材料不一致、结果未知或其他失败都会中止导出。若中止时目标文件已创建，它将保留为未封存记录，Reader 会拒绝读取。
