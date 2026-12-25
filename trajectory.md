# 公共轨迹协议 v0.1

[真实样例与导出命令](tests/fixtures/trajectory/README.md) · [事件解释](https://github.com/pvz-agent-lab/pvz-events) · [历史模型](https://github.com/pvz-agent-lab/design/issues/10) · [分叉回归](tests/test_trajectory.py)

一次记录有一个起点和多条可共享前缀的路线。文件只收录已确认的操作及其结果。Reader 打开时校验整份文件，随后从内存中的已校验分段读取。普通查询不会启动游戏、加载阵型策略或访问会话目录。

v0.3.0 导出器把已核实的无副作用拒绝写入可选的 `header.metadata.rejections`。每项包含原生序号、操作名、错误码、来源分支、tick、版本与摘要。它们不会产生动作帧、推进分支或建立检查点。只有已知的操作与拒绝码配对、请求和日志吻合、执行量为零、前后边界及状态摘要一致、逐帧记录通过核验时才允许继续。未知执行、意外错误和证据冲突仍然阻止封存。旧文件没有该字段，不能据此推出未发生试错。

运行时场景的原生导出会核对 profile、创建事件与请求回执中的场景身份。公共头部的 `root.scenario` 只包含模式、来源、配置摘要和可选存档摘要。种子、原档、路径、自由填写的场景 ID 和租约留在私有材料中。旧轨迹可缺少此对象。恢复与回放需要另外保留真实起点，单凭摘要无法重建游戏。

## files-v4 的新增记录

新导出器可识别 commit.collect，按目标物品实例 ID 核对前后状态。成功的拾取只改变物品的收集中标志，到账发生在后续推进。旧 Reader 不支持这种新动作。按文件头 coverage 判断是否存在 items、grid_items、mower_count，旧轨迹中缺失的字段不能直接补零。

原生卡槽增加费用与引擎判定后，导出卡片的 usable 表示实际可用性，ready 为原始卡槽状态。旧卡片仅有 usable 时该字段只表示槽位是否就绪。僵尸的 slow 与 freeze 保持独立。跨版本逐段回归同时保留旧版和 files-v4 的摘要，新增字段的证据不能由旧摘要替代。

## 从实录读取

```python
from pvz_api.trajectory import FrameRef, Recording

r = Recording.open("tests/fixtures/trajectory/recovery.pvz")
route = r.branch("b1")
assert r.frame(route.parent).tick == 4696
assert r.frame(FrameRef("recover02", "s72", 234)).tick == 6110
for f in route.actions():
    if f.tick == 4431:
        print(f.ref, f.params["slot"], f.state["sun"])  # 7 / 9465，然后 3 / 9340
print(r.diff("b0", "b1"))
```

| 接口 | 语义 |
| --- | --- |
| `r.header`、`r.branch_ids` | 文件身份、构建与起点、采样范围、分支名。 |
| `route.parent`、`route.tip`、`route.evidence` | 创建时固定的父边界、最后确认的边界、建立该分支的证据。根分支的父边界为空。 |
| `route.frames(start=ref)` | 按执行顺序读取，包括指定帧。省略起点则从根开始。越出本支历史的引用会被拒绝。每帧的 `branch_id` 指向写入它的原支路。 |
| `route.transitions()` | 有序的根帧、单动作或推进段，含前后引用、原参数、实际推进量、结果、回执和段摘要。 |
| `route.actions()` | 已实际执行的种植、铲壳动作，返回动作后帧，保留同 tick 顺序。 |
| `route.coverage()`、`route.events()` | 前者给出采集声明，后者只列直接记录的 `(FrameRef, event)`。解释规则另见 `pvz_events`。 |
| `r.diff(left, right)` | 按有序边界分别查 `action` 和 `state` 的第一处分歧。每次更新作为一个输入，拆分等价推进段不构成差异。动作比较操作及参数，状态比较 tick、phase 和已采集的状态投影，忽略分支名、代次与回执。 |

差异含 `left`、`right` 引用和 `reason`。`different` 表示观测值不同，`gap` 表示已出现采样缺口，`end` 表示一条支路先结束。返回 `None` 只表示在比较范围内未发现差异。`recovery.pvz` 的第一对分歧是 `s44/1` 和 `s59/1`，一支推进至 4697，另一支在 4696 先种模仿冰。

## 写入和段内引用

下面用合成数据说明写法。Writer 独占创建新路径，成功退出上下文时封存。显式调用 `abort()` 或异常退出会留下未封存文件。写入者串行提交，不得重用记录身份指代不同历史。

```python
from pvz_api.trajectory import FrameRef, Writer

with Writer("example.pvz", record_id="example", build={"id": "synthetic"},
            root={"id": "example-start"}, coverage={"state": ["sun"], "events": []}) as w:
    w.branch("A")
    root = w.append("A", "initial", op="root", frames=[{"tick": 5876, "state": {"sun": 100}}])
    w.append("A", "S", op="advance", params={"ticks": 500}, executed_ticks=500,
             expected_tip=root, frames=({"tick": t, "state": {"sun": 100}}
                                        for t in range(5877, 6377)))
    parent = FrameRef("example", "S", 234)
    w.branch("B", parent=parent)
    w.append("B", "ice", op="commit.plant", params={"slot": 1, "row": 1, "col": 1},
             expected_tip=parent, frames=[{"tick": 6110, "state": {"sun": 25}}])
```

`FrameRef(record_id, segment_id, boundary_index)` 指向一份记录内唯一的段和从 1 开始的边界。第 234 次更新后是 6110。B 沿 `before` 链只继承 S 的前 234 帧。B 的 `transitions()` 将这一段显示为 `outcome="prefix"`、`executed_ticks=234`，`params`、`receipt` 和 `sha256` 仍对应原段。A 保留全部 500 帧和自己的后续操作。分支可从任一已有帧建立，父分支追加不改变来源。

`expected_tip` 可用于校验调用方看到的前驱，值过旧会返回 `stale_tip`。Writer 只接受已确认事实，排队、超时和结果未知的请求应留在请求日志中。切换在线位置另需可用检查点或重建与核验，离线分叉不会恢复游戏。封存后如需新解释或补采，另存结果和原帧引用。

## 文件布局

`.pvz` 是 gzip 压缩的 UTF-8 JSON Lines。各行有 `kind` 和从 0 连续递增的整数 `seq`，以 LF 结束。Writer 使用排序键、紧凑分隔符。摘要按**解压后的原始行字节**计算，包含末尾 LF。接收方不应重新序列化后再校验。

| kind | 必需内容 |
| --- | --- |
| `header` | 首行。`format="pvz-trajectory/0.1"`，非空 `record_id`，非空对象 `build` 与 `root`，对象 `metadata`，`time_unit="cs"`，`sampling="after_operation"`，以及 `coverage`。真实样例用游戏包、AvZ 构建和起点状态的摘要标识来源。 |
| `branch` | 唯一 `branch_id`、`parent` 和 `evidence`。第一支 `parent=null`，随后必须给出已存在的帧引用对象。导出时通过 capture 请求回执与 checkout 对应，不能按状态相似性建立同父关系。 |
| `segment` | 唯一 `segment_id`、`branch_id`、当前 tip 对应的 `before`、`op`、`params`、`executed_ticks`、`outcome`、`receipt`、非空 `frames`。段摘要是整行 SHA-256，与原生回执的 `trace_sha256` 分开使用。 |
| `seal` | 唯一末行，`sha256` 为前面全部行的 SHA-256 十六进制文本。用来发现意外损坏，不证明发布者身份。 |

根段 `root` 只含起点观测，`before=null`。`commit.plant` 需要 `slot,row,col`，`commit.shovel-shell` 需要 `row,col`，从 1 开始。每个成功动作保留一个同 tick 的新边界。根和动作 `executed_ticks=0`，`outcome="ok"`。

`advance` 的 `params.ticks` 为计划更新量，`executed_ticks` 等于实际帧数。结果 `ok` 须跑满计划，`partial` 表示已确认的部分执行，`game_lost` 表示已确认判负。通常每次更新推进 1 cs，判负末帧允许时钟不动，`phase` 变为 `lost`。回执中的代次与版本只标识当时的在线边界。

一轮完成时，最后一个推进段的 `outcome` 和末帧的 `phase` 都是 `round_complete`。原生回执要求选卡界面、出怪波次归零、`flags = previous_flags + 2`，终帧仍推进 1 cs。判负与过轮后均不能在终点追加动作。开局导出可含 `root.flags`、`root.zombie_types` 与 `root.preview_only_types`。缺字段时不能从在场实体反推选卡明牌。读取包含过轮事件的新文件需要支持该结果的 Reader。

## 采样与兼容

每个边界保留整数 `tick`、`phase`（默认 `fight`）和对象 `state`。`coverage.state` 声明采集的字段组，未声明表示未采集。声明后某帧缺少整个字段表示观测缺口。保留对应帧和 tick，可用 `state={}` 表示完全漏采。完整采集的空数组表示当时没有对象。

| 状态组 | v0.1 字段 |
| --- | --- |
| `wave`、`refresh`、`sun` | 当前波次、刷新倒计时、阳光，均为整数。 |
| `cards` | 每槽一条，`slot, type, imitator, counter, limit, usable`。最后一项是布尔可用标志，不能仅凭计数到顶推断。 |
| `plants` | `id, row, col, type, hp, crushed`。最后一项是布尔压毁标记。 |
| `zombies` | `id, lane, type, hp, state, freeze, slow`。冻结和减速分别用剩余计数表示。 |

对象按记录、历史位置、对象类别与实例 ID 识别。单帧同类对象 ID 或卡槽唯一。不要以格子、行号或类型代替实例 ID，变身前后可能换 ID。样例只包含上表投影，不能用它恢复游戏内部状态。

`coverage.events` 列出已采集的原生事件种类。采集时帧上的 `events` 为有序 `{"kind": ..., "data": {...}}` 数组，`missing_events` 可逐帧声明漏采种类。若全部种类漏采，允许省略 `events`。只有采集声明和覆盖完整时才可用空列表排除对应事件。两份样例的命中和伤害来源通道均未采集。

同版本可增加不改变既有含义的可选元数据，消费者可忽略。改变必需字段、时间语义或操作种类需升级格式。本 Reader 对未知格式或行类型报 `unsupported_version`。`RecordingError.code` 另可区分 `unsealed`（无封存行）、`truncated`（压缩流或行被截断）、`missing_segment`（序号跳跃）和 `corrupt`（摘要、结构或边界不一致）。这些文件都不能当作已校验记录读取。

### 普通铲除

`commit.shovel` 的参数为 `plant_id`，取值 1 至 4294967295。导出时核对前帧存在该未压扁实例，后帧仅移除指定对象，保留其余植物及其状态。成功动作占一个同 tick 边界。明确且无变化的拒绝只进入拒绝审计。旧 Reader 不认识此操作，读取新轨迹需同步更新 Reader。区分命令导致的移除与自然消失，移除前的 HP 不计作一次伤害。

### files-v5 提交和重载

同一录制内，自动提交绑定成功动作后的实际帧。保存失败但已确认生效的动作仍保留为一次动作。commit.retry 对应同边界的 capture，不能新增游戏动作。若 checkout 引用的是此前另一个 Worker 的快照，当前文件中缺少那段历史，导出器把恢复边界作为独立根，保留 external_root 中的来源会话摘要、原生序号与状态摘要，并校验 checkout 证据。不会把新进程的临时开局当成原路线父帧。此类文件需要支持外部根的 Reader。恢复流、原始随机状态、原始会话 ID、写租约和检查点句柄均不作为轨迹内容导出。
