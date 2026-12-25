# 场景、会话与开发

## 本地候选版的物品与卡片接口

拾取和费用查询需要 0.4.0-dev 客户端与 files-v4 或更新的 Worker。普通铲除及持久提交请使用配套的 files-v5 构建。公开 v0.3.1 安装器仍安装对应的已发布版本。

```bash
./pvz observe
./pvz query can-plant 10 6 4
./pvz collect ITEM_ID
./pvz advance 100
./pvz observe --brief
```

用观察到的十进制实例 ID 替换 ITEM_ID。物品类型 1–3 为钱币和钻石，4–6 为普通、小、大阳光。仅支持这六类。拾取按实例执行，收集中的对象标记 collecting。回执成功只表示已开始收集。实际到账时间、额度及上限以游戏后续观察为准。相同请求 ID 的重试遵循原幂等规则。使用新 ID 重复拾取返回 already_collected，已消失或旧实例返回 item_missing。

query.can-plant 返回当前边界、卡槽、can_plant 及原生 plant_reject。查询成功不保证能种。它不需要租约，不推进时间，也不保留落点。实际提交会重新判定。ready 只表示卡槽标志，cost 为当前费用，affordable 比较余额，usable 为引擎可用性。cooldown、insufficient_sun 和 not_on_crater 等原因放在 reason 中，提交失败保留原来的 card_unavailable 或 invalid_target 错误码。旧 Worker 的 readiness_only=true 表示只知道卡槽状态。简报 cd 为剩余时间，同时看 unavailable。

SDK 对应 `client.can_plant(sid, slot, row, col)` 和 `client.collect(sid, item_id, at=boundary, lease=lease)`。完整观察新增 grid_items、mower_count、僵尸 slow、immobilized、eating、armor1_hp 和 armor2_hp。grid_items 的 value 随类型解释，核坑类型 2 的 value 为倒计时。小车为全场活跃数量。回档只恢复引擎与会话边界，策略的波首、已用卡和内部记忆由调用者同步恢复。

从源码构建后可用 `PVZ_BIN="$PWD/pvz" python3 -B tests/pickup.py "$GAME_ZIP" "$proof/pickup"` 复核。proof 应指向 Linux 私有测试目录。设置 PVZ_IMAGE 可指定独立构建的镜像，重连和故障恢复测试也使用该变量。拾取测试在 tick 1038 分别选择同一屏幕像素内的两颗阳光，核对每次只有指定实例进入收集中状态。

使用新 CLI 对旧镜像运行 `PVZ_IMAGE=pvz-worker-wine:0.3.1 python3 -B tests/pickup.py --legacy "$GAME_ZIP" "$proof/legacy"`，核对旧卡片只报告就绪状态、查询和拾取返回 unsupported_worker，随后仍可推进。

## 输入

`pvz play` 支持 `--scenario FILE` 或直接传入 `--save FILE --mode MODE --deck ID1 … ID10`。前者也可由 PVZ_SCENARIO 提供，游戏包来自 --game 或 GAME_ZIP。每次创建根局面时指定正整数种子（1 到 2147483647）或使用默认 random。按相同请求 ID 重投只产生一个种子。复现需保留场景来源、文件摘要、种子、执行程序与镜像版本。

- 存档型使用受信任的 EN 1051 选卡前原生文件。必须 tick 0、波次 0、无在场僵尸，使用相对路径 `save`、`sha256`、`mode` 和 `deck`。可选 `start_flags`、`sun` 用来核验已有棋盘。调用端验证目录范围并发送内容，服务端重新校验，原文件不写入。每个会话的副本只读挂载。
- 布局型直接声明 `mode`、`deck`、`start_flags`、`sun`、`layout`。每格为行、列、本体类型、是否垫荷叶、是否加南瓜，最后两项取 0 或 1。参考[泳池样例](tests/fixtures/scenarios/pool.json)。逐株摆阵和原生读档可能具有不同的随机状态和对象分配键，不保证跨来源重放一致。
- 无尽模式编号 11–15 为白天、黑夜、泳池、雾夜、屋顶。每局 10 个不同卡号，普通卡 0–47，至多一个模仿者，编码为 49 加目标 ID（0–39）。运行时核对实际选卡。明牌在选第一张卡之前取得，本版不等待外部手动选卡。

## 游戏包校验

0.3.1 的 Worker 镜像用 `lab.pvz.archive-sha256` 声明参考 ZIP 摘要。Daemon 计算本次输入的真实 SHA-256，写入私有 profile 和开局回执，导出轨迹沿用该值。重新压缩或改外层目录名不影响识别。实际摘要与参考值不同，`play`、`session create` 和 `session show` 会返回 `warnings`，其中 `code=archive_sha256_mismatch`，`expected` 和 `actual` 是两个摘要。警告不改变成功退出码。不要仅凭这个警告推断文件内容相同。

只使用可信游戏包。[Worker 启动程序](pvz_control/workers/wine/game.py)会检查只读挂载的输入与本次记录一致，定位唯一的 `PlantsVsZombies.exe`，核对它与 `bass.dll` 的受支持版本。它只读取同一目录中的指定文件，不导入用户档。缺件、歧义、不支持的二进制或启动时输入变化会失败。旧镜像仍会拒绝整包摘要不同的 ZIP，升级需同时更新 CLI、服务和 Worker。

## 请求走哪条路径

- **启动。** Go CLI 在受管模式下寻找或启动私有 Daemon，手动模式下使用指定的 socket。Python SDK 独立连接同一个 Unix socket。Daemon 将存档字节保存为 `game.dat`，把卡组等参数写为 `root.txt`，由 Docker 只读挂载。Worker 启动 Wine 和游戏，在线桥读取起点。
- **动作。** 受管 CLI 同步会话和写租约，再经 socket 提交 `commit.plant`。Daemon 核对边界、控制权和请求 ID 并登记意图。[Go Worker 适配器](cmd/pvz/worker.go)在 Daemon 进程内把动作写入 `request-N`。宿主私有目录映射到容器内的 `/out`，游戏线程上的在线桥直接读取请求并写回 `reply-N`。Daemon 核对并保存结果后回复客户端。[worker.sh](pvz_control/workers/wine/worker.sh)负责拉起和看护进程，不逐条转发动作。
- **查询。** 常规 `observe` 核对实例可用性，返回最近确认的游戏帧。读取不推进时钟。每次核验都用新随机标识向游戏线程查询，只有启动、异常诊断、恢复和关闭等管理操作需要 Docker。任何客户端写入都经过会话仲裁。

## 控制权

普通 play 在每个工作目录自动发现一个私有上下文。默认保存在 `$XDG_STATE_HOME/pvz-control-go`，未设置时位于 `~/.local/state/pvz-control-go`。显式使用 `--context DIR` 或 `PVZ_CONTEXT` 可切换，目录必须仅自己可读写。单个上下文仅交给一个操作者。名称映射只在当前受管会话有效。files-v5 将自动提交和手动检查点写入同一上下文的私有数据库。早期 Worker 的内存句柄仍限本进程。

受管 CLI 的 `checkpoint capture --name NAME` 在本地保存名称，`checkout NAME` 和 `checkpoint release NAME` 先解析为检查点 ID。名称支持长文本和中文，须为可打印的有效 UTF-8，不能全为空白、以 `cp-` 开头或与现有名称重复。受操作系统命令行和本地存储可用性约束。名称映射的总大小独立于单次 RPC 的帧上限。调用者可用 `python3 tests/managed_names.py "$GAME_ZIP" "$NEW_PRIVATE_STATE"` 在全新 Linux 私有目录中复测。

`session show` 只查状态，`observe` 会同步本地边界。写前核对缓存位置，30 秒租约过期且无人占用、局面未变时按需重新领取。主动 `lease release` 交接后，请显式 `lease acquire`。关闭后保留私有历史。不要公开上下文目录、原始 RNG 或原始 journal。旧系统活动状态不自动迁移，继续使用旧版本结束原局并选择新的空目录。

## Python 客户端和手动模式

手动服务使用单独的 Linux 私有目录。示例中的服务在前台运行，在另一个终端运行 SDK 或 CLI。请勿与受管上下文混用。

```bash
run=$(mktemp -d /var/tmp/pvz-api-XXXXXXXX)
echo "$run/control.sock"
./pvz daemon --socket "$run/control.sock" --state "$run/state" --game "$GAME_ZIP"
```

手动客户端设置 PVZ_SOCKET 或传 --socket，执行 `session create --scenario FILE --seed random`。按创建回执设置 PVZ_SESSION、PVZ_LEASE 并对每次写传 --at。只读查询不需要写租约。命令标准输出是一个 JSON 对象，成功退出 0，已拒绝或待核退出 2。完整观察中，`zombie_types` 是可见模型与出怪标志的交集，额外展示模型列在 `preview_only_types`，与实际在场的 `zombies` 分开。

可选开发工具使用 Python 3.10+，从仓库根目录安装 `python3 -m pip install .`。下面示例假定服务空闲，PVZ_SOCKET 指向刚才的 socket，PVZ_SCENARIO 指向自己的场景清单。SDK 能与 Go CLI 共享一局。客户端使用私有 Unix socket、4 字节小端长度和 UTF-8 JSON，单帧最多 2 MiB。

```python
import os
from pvz_api import Client

with Client() as client:
    r = client.create(1773310299, scenario=os.environ["PVZ_SCENARIO"])
    sid, lease = r["session_id"], r["lease"]
    parent = client.advance(sid, 10, at=r["at"], lease=lease)
    cp = client.capture(sid, at=parent["at"], lease=lease)
    trial = client.advance(sid, 100, at=cp["at"], lease=lease)
    back = client.checkout(sid, cp["checkpoint"], at=trial["at"], lease=lease)
    assert back["state_hash"] == parent["state_hash"]
    end = client.release(sid, cp["checkpoint"], at=back["at"], lease=lease)
    client.close(sid, at=end["at"], lease=lease)
```

这是成功路径。遇到 ControlError 时先检查实际边界和请求状态，未知执行结果不能直接重投或自动回退。

## 分支历史分页

`pvz branch list` 及 `Client.request("branch.list", session=sid)` 沿用原有整表语义。完整响应超过 v1 的 2 MiB 帧上限时，新服务返回 `branch_pagination_required`，不会返回截断的成功列表。旧服务不支持分页参数，可能返回 `invalid_params`，请使用配套版本。

从 `pvz branch list --cursor start` 开始，每次把返回的 `next_cursor` 原样传给下一条 `pvz branch list --cursor TOKEN`，没有该字段时结束。每次命令只输出一份 JSON。SDK 可逐页读取或遍历全部引用。

```python
page = client.branches(sid)
while True:
    for branch in page["branches"]:
        print(branch["branch"], branch["tip"])
    if "next_cursor" not in page:
        break
    page = client.branches(sid, cursor=page["next_cursor"])

# 也可以从头开始一次新的遍历
for branch in client.iter_branches(sid):
    print(branch["branch"])
```

`branch.list` 的可选参数 `cursor` 只在同一会话内使用。第一页固定本次遍历的分支总数，按创建顺序读取。分页期间追加的分支留待下一次遍历，活动分支的 tip 和会话状态以读取该页时为准。每页最多 256 条，按实际 UTF-8 JSON 字节数计算，包含协议、请求号与后续游标。列表读取不推进游戏。无效游标返回 `invalid_cursor`。单条记录或会话头部无法放入一帧时分别返回 `branch_entry_too_large` 或 `branch_header_too_large`，历史读取不完整时返回 `branch_history_unavailable`。

在 Linux 仓库根目录复测，需 Go 和 Python 3。测试只启动临时 Unix socket，使用合成历史，无需 Worker。第二条命令逐页启动独立 CLI 进程并通过 SDK 读取同一批 18,000 条分支。

```sh
go build -o ./pvz ./cmd/pvz
PVZ_BRANCH_TEST_BINARY="$PWD/pvz" go test -count=1 ./cmd/pvz -run TestBranch -v
```

## Python 包与版本

从 0.4 开发版开始，Python 发行名为 `pvz-api`，新代码使用 `pvz_api`。旧版 v0.3.1 随附的发行包为 `pvz-control 0.2.0`。新包兼容原有公共导入路径，两种写法使用相同的 Client、异常和轨迹对象。安装器将两个发行名视作不同的包。请在新虚拟环境中安装，或先移除旧发行包，避免覆盖同名兼容文件。依赖声明也需要改用新发行名。仅需要 CLI 时不用安装 Python 包。

在配套源码目录中运行以下命令。开发版使用本地源码或已核对的 wheel。

```sh
python -m pip install .
python -m pip check
python -c "from importlib.metadata import version; print(version('pvz-api'))"
```

```python
from pvz_api import Client
from pvz_api.trajectory import Recording
```

CLI 和 Python 构建共用 [VERSION](cmd/pvz/VERSION)。开发版 CLI 显示 `0.4.0-dev`，Python 构建工具规范化为 `0.4.0.dev0`。正式版使用同一发布号。两者可分别安装。客户端按 `pvz-control.v1` 与 Daemon 通信，旧会话仍在原来的状态目录。额外功能以 Worker 实际声明为准。离线读档无需启动游戏。轨迹格式、事件规则版本和 Worker 文件通信版本分别维护。

## 调用者与事件解释

从旧的 Python 包 0.1.1 迁入 0.2.0 时，以下入口已有不兼容改动。公共控制帧仍使用 `pvz-control.v1`。

| 原有依赖 | 现在的入口 |
| --- | --- |
| `Client.compare` 和 `Client.run_policy` | 调用者用公开方法编排。自行保存试验计划与策略记忆 |
| 顶层策略类与注册表 | 辣椒规则和计划由阵型仓或调用者管理，基础包不再加载或分发策略 |
| `hammering` 和简报的巨人列表 | 完整观察保留每个实例的 `id/type/state`。调用端可用 pvz-events 的 `hammering(type, state)` 或根据封存轨迹提取有证据的事件 |
| 比较结果中的阵损 | 调用者可比较同一目标的公开 `record.project` 样本。按实例报告观测 HP 降幅、消失和主动铲壳。保护对象与评分由任务定义 |

`record.project` 是只读的记录投影。与执行回执核对 target、帧数和 trace_sha256 后，按请求顺序消费 `changes`。每行包含 tick、指定僵尸的 [路、类型、HP、状态] 或 null、在场植物的 [实例 ID、HP] 列表以及波次。连续相同投影仅保留第一次，不能当作完整帧序列或伤害来源证据。离线读取和导出见[公共轨迹](trajectory.md)。

## 镜像与构建

首选 README 中的已验收镜像。若仅大文件下载受限，可从同一 Release 下载可执行文件、worker-kit.tar.gz 和 SHA256SUMS，核对摘要后手动部署。备选镜像从 Debian 源安装 Wine 环境，原生产物已经预编译。该镜像的 ID 和依赖可能不同，复现实验请记录实际镜像。

```bash
grep -E '  (pvz-linux-amd64|worker-kit.tar.gz)$' SHA256SUMS | sha256sum -c -
install -m755 pvz-linux-amd64 pvz
docker build -t pvz-worker-wine:local-kit - < worker-kit.tar.gz
PVZ_IMAGE=pvz-worker-wine:local-kit ./pvz play --game "$GAME_ZIP" --scenario "$PVZ_SCENARIO"
```

开发构建需要 Linux amd64、Go 1.24+。只有重建原生 Worker 才需要预备固定的 AvZ 源码和 i686 MinGW 工具镜像。v0.3.1 的 avz-source.tar.gz 含旧版在线入口，只供该版回退。当前构建见[构建与发布](native/online/README.md#构建与发布)。

```bash
CGO_ENABLED=0 go build -trimpath -buildvcs=false -ldflags '-s -w' -o pvz ./cmd/pvz
go test ./...
python3 -B -m unittest discover -s tests
# 可选，重编 Worker
git clone https://github.com/pvz-agent-lab/AsmVsZombies.git ../AsmVsZombies
docker build -t pvz-worker-wine:local - < Dockerfile
bash tools/build_worker.sh ../AsmVsZombies pvz-worker-wine:rebuilt
```

## 实机复核

在 Linux 或 WSL 中用同一个镜像验证两个独立游戏。脚本使用仓内泳池和雾夜布局、临时私有上下文和指定的本机游戏包，退出时仅关闭自己创建的对局。

```bash
python3 -B tools/verify_isolation.py --pvz ./pvz --game "$GAME_ZIP" --image pvz-worker-wine:rebuilt
```

先拒绝重复卡组，再核对两份场景的模式、卡组、阳光、初始旗数和选卡明牌。重开 A 后按能力验证旧 ID。files-v5 在兼容上下文可恢复，释放后再用必须被拒，另一上下文始终不能恢复。两局使用同名检查点，先只推进 A，再并行推进 13 和 27 tick。回退和关闭 A 后，B 的实例、观察、边界和状态摘要应保持不变，B 还须能推进和回退。本检查覆盖公开状态与恢复行为，未直接读取隐藏随机流。

在源码目录执行 `python3 -B tests/quickstart.py "$GAME_ZIP"`，按 README 从 GitHub 安装两次，检查目录只有 CLI，再用仓内泳池测试布局随机开局、推进、回档并关闭。测试使用独立的临时 HOME。离线测试可追加 `--assets DIR` 指定已下载的发行目录。

以下原生回归使用独立的固定测试输入，`REGRESSION_SCENE` 指向经过核对的雾夜 2022 旗选卡前存档清单。这些回归有特定的卡槽和事件前提，通用安装测试无需此输入。使用已下载的镜像、自己的游戏包以及上面构建的 pvz。每次选择新目录。重连测试会在临时目录强制中断它自己启动的 Daemon，等待 31 秒核对租约。结算测试使用有利种子和合成防线，只验证结算语义。

```bash
proof=$(mktemp -d /var/tmp/pvz-tests-XXXXXXXX)
export PVZ_BIN="$PWD/pvz"
python3 -B tests/reconnect.py "$GAME_ZIP" "$REGRESSION_SCENE" "$proof/reconnect"
python3 -B tests/round_complete.py "$GAME_ZIP" "$proof/end"
python3 -B tests/loss_restore.py "$GAME_ZIP" "$proof/restore"
```

## v0.3.1 独立验收

默认 Worker 为 `pvz-worker-wine:0.3.1`。使用同一发行版的镜像和 CLI，另选空目录验收。

- 受管上下文的游标丢失但服务配置仍存在时，`session list` 从服务查询。看到 `context_missing`，用 `observe` 同步唯一活动局，再显式 `lease acquire`。先前的持有者仍可能占用租约。快照名称无法从服务找回，改用 `checkpoint list` 返回的 ID。
- `worker_exited` 表示已确认退出。`worker_unverified` 表示暂时不能核实实例，先检查 Docker 和服务。两者均禁止把旧观察和旧句柄当作当前可用。已确认退出后用 `close` 清理原会话，不能拿历史摘要直接重建游戏。
- `observe --brief` 返回 `plant_hp`，去掉与其完全重复的 `core_and_shell_hp`。核心范围由任务定义。控制端不再计算 `core_and_shell_damage`。
- 下列测试用新建的隔离局验证明确拒绝、游标丢失、租约交接和离线分支。它会在核验身份后强制终止自己启动的测试容器。

```bash
export PVZ_BIN="$PWD/pvz"
proof=$(mktemp -d /var/tmp/pvz-qa-XXXXXXXX)
python3 -B tests/cli_resilience.py "$GAME_ZIP" "$REGRESSION_SCENE" "$proof/test"
# 以下测试以参考 ZIP 为输入，在临时目录另制重打包与二进制不匹配的副本。
python3 -B tests/repacked_game.py "$GAME_ZIP" "$REGRESSION_SCENE"
```

另有同父恢复回归。填入实际镜像标签，使用上面的 `PVZ_BIN` 与临时目录。

```bash
PVZ_IMAGE=pvz-worker-wine:0.3.1 python3 -B tests/checkpoint_consistency.py \
  "$GAME_ZIP" "$REGRESSION_SCENE" "$proof/fork"
```

跨场景回归用 `python3 -B tests/restore_matrix.py "$GAME_ZIP" "$REGRESSION_SCENE" "$proof/matrix"`。程序用专用容器各生成一份白天和黑夜选卡前原生档，雾夜直接读取指定存档。每组使用两台独立 Worker，核对直接推进、捕获后推进和两次恢复后的摘要。可用 `--case day`、`--case night` 或 `--case fog` 单独复测。新生成的原生档身份只在各自实验内部比较。

冻结小丑用例从固定种子运行到 tick 30883，再对相同输入执行一次直接推进和两次回档推进。三段都要匹配种植后状态、520 次更新的逐帧摘要与末帧状态。已发布的 v0.2.0 镜像在冻结小丑解冻时出现过偏差，运行此用例需要区分 CLI 与 Worker 的构建。仅升级 CLI 无法修复原生恢复行为。

## 布局随机性与普通铲除

`--seed` 是单局控制输入。布局在创建棋盘前设置游戏的全局 MT，首个自然阳光倒计时由原生初始化抽取。选卡阶段在生成生存出怪表之前，按既有协议设置棋盘种子、全局 MT 和当前线程 CRT。读档保留原有棋盘计时器。checkout 从检查点恢复，不重新设种。上述规则仅适用于本候选构建。跨构建、跨输入来源或丢失操作前缀时不能直接假定局面一致。

普通铲除使用完整观察中 `plants[].id` 给出的十进制实例 ID。CLI 使用 `pvz shovel PLANT_ID`，SDK 使用 `client.shovel(sid, plant_id, at=at, lease=lease)`。成功回执返回 plant_id，同 tick 增加一次状态版本。仍需核对返回边界。底座、南瓜、咖啡豆、玉米炮、变身中的模仿者不接受普通铲除。铲南瓜继续使用 `shovel-shell ROW COL`。目标失效返回 plant_missing，特殊目标或重叠歧义分别返回 unsupported_plant 或 ambiguous_plant。旧 Worker 没有 shovel_plant 能力时返回 unsupported_worker。明确拒绝后可重新观察。执行未确认时先查原请求。

```bash
GAME_ZIP="$GAME_ZIP" python3 -B tests/layout_seed.py
python3 -B tests/shovel.py "$GAME_ZIP" "$NEW_PRIVATE_STATE"
```

回归使用 24 旗泳池布局，同种子独立四局比较前 900 次更新，并从同一局的检查点按 234 和 666 分段重放。额外对照种子 101。铲除检查覆盖单层、带壳、带壳加荷叶、同 tick 操作及轨迹读回。为旧镜像显式设置 PVZ_IMAGE，使用另一个全新目录并追加 --legacy。

## 本地预览包

使用独立标签构建时，把同一标签写入 CLI 默认值。打包脚本按 CLI 的 version 输出选择镜像并核对套件、构建标识和摘要。仅用于可信的本地构建。先进入干净的 API 源码目录，提供已固定的 AvZ 仓库、独有镜像标签和新的输出目录。

```bash
PVZ_NATIVE_OUTPUT="$PWD/kit.tar.gz" bash tools/build_worker.sh "$AVZ" "$TAG"
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -buildvcs=false -ldflags "-X main.imageTag=$TAG" -o pvz ./cmd/pvz
python3 tools/package_preview.py ./pvz kit.tar.gz "$OUT"
python3 tests/quickstart.py "$GAME_ZIP" --assets "$OUT" --version 0.4.0-dev --image "$TAG" --bridge files-v5
```

最后一条命令中的 --image 只用于断言编译期默认值。安装和开局不覆盖镜像。需要验证首次载入时，在隔离的空 Docker 引擎上执行最后一步。预览安装使用 `PVZ_ASSETS="$OUT" bash "$OUT/install.sh" "$NEW_DIR"`。仓库根目录的发布安装器仍指向 v0.3.1。

## 持久提交与手动保存

适用条件为匹配的 files-v5 CLI 与 Worker，创建回执中 `durable_commits=true`。旧版能力沿用原约定。成功建局以及种植、普通铲除、铲壳、拾取成功后，游戏暂停在已确认边界，控制器自动保存完整恢复材料。成功返回的 `commit_id` 可直接交给 `checkout`。一次推进只增加实际完成的更新数，`position` 中的 `commit_id` 与 `advance_offset` 分开表示来源及偏移。回档后 generation 变化。没有新增通用 FrameRef 加载或自动分叉合并。

```bash
export PVZ_CONTEXT="$HOME/my-pool-run"
./pvz play --game "$GAME_ZIP" --scenario "$SCENE" --seed 42
./pvz plant 1 1 2
./pvz commit list
./pvz close
./pvz play --game "$GAME_ZIP" --scenario "$SCENE" --seed 42
./pvz checkout COMMIT_ID
```

将 COMMIT_ID 换成之前回执里的完整 ID。必须保留同一上下文和相同的游戏包、Worker 镜像、场景及种子。随机开局请留存回执的实际 seed。新的 Worker 会使用自己的进程身份、租约和代次。只能向已建立的兼容战斗实例加载，判负后允许恢复。已经结算的旧实例只能观察或关闭，此时可另开兼容实例读回此前保存点。不能导入任意外部二进制，也不承诺跨构建重放。

| 情况 | 结果及处理 |
|---|---|
| 确认动作成功并保存 | checkpoint_saved=true，commit_id 与 checkpoint 均指向该动作的新保存点 |
| 游戏明确拒绝 | 保留原请求结果与已确认的拒绝证据，不产生提交。按错误码调整操作 |
| 动作已执行，快照写入失败 | CLI 退出 2，SDK 抛 ControlError。checkpoint_save_failed、action_applied=true、unknown=false，返回新 at 和原回执。查询和续租仍可用，新的游戏写入被 commit_required 拦截。修复存储后调用 `pvz commit retry` 或 `client.retry_commit(sid, at=err.reply["at"], lease=lease)`，仅重存当前边界。请勿重发游戏动作。重启 Daemon 可恢复待保存状态，前提是 Worker 存活。若此时关闭或丢失游戏，仍有动作记录，但没有这次的已保存快照 |
| 开局自动保存失败 | 使用异常回执的 session_id、at、lease 进行同样的保存重试。手动 capture 失败直接重试该 capture |
| 请求结果未知、日志本身无法写入或连接中断 | 不假定拒绝或成功，先恢复服务并用 `pvz request show ID` 核对。顺利完成数据库提交之前，无法承诺断电后仍可读回 |
| 当前范围内没有该 ID | checkpoint_missing。先检查上下文、构建、场景、种子及 ID |
| 快照查找失败 | SQLite 读取失败返回 journal_error。元数据无法解码、身份不符或内容摘要错误返回 snapshot_corrupt。向 Worker 暂存文件失败返回 snapshot_unavailable。以上均在发送恢复命令前停止，保留原记录。若已执行恢复而原生读回不一致，则阻止继续写入，不自动降级到重算 |

`commit list` 和 `Client.commits(sid, after=0)` 列出兼容的自动提交。手动存档用 `checkpoint capture` 和 `checkpoint list`。每页至多 128 条，存在 next_after 时用 `--after N` 获取下一页。分页不限制保存点总数。受管客户端的名称映射保存在私有 go-context.json 中，文件总大小不受单条 RPC 的 2 MiB 限制。文件仍须归当前用户所有，其他用户不得有访问权限。手动存档可以 release。自动提交随历史保留，不能被手动 release 删除。没有隐式淘汰，磁盘占用随提交增加，删除手动记录释放的 SQLite 空间可被后续写入复用。

状态目录中的 journal.sqlite 含私有快照、原生状态和请求，不可公开分发。快照以 gzip 压缩，按 ID 加载。快照、请求结果和当前边界在同一 SQLite 事务发布。原生执行与这次事务之间仍有故障窗口，使用请求意图和原生回执恢复。测试仅在全新的私有 Linux 目录执行 `python3 -B tests/durable.py "$GAME_ZIP" "$NEW_PRIVATE_STATE"`，脚本会在该测试数据库主动注入存储故障。
