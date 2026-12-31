# EN 1051 在线游戏线程接口

本目录的 `bridge.cpp`、`live.inc`、`scenario.inc` 和 `save_check.h` 以 [v0.3.1 发布包](https://github.com/pvz-agent-lab/pvz-api/releases/tag/v0.3.1) 中 AvZ 提交 `351c58dff7c03c8e69c7ce7bfcae7afec696eb15` 的 `runtime/online` 源码为基础，保留[原许可](LICENSE)。本仓维护游戏线程入口、files-v5 文件通信、场景适配及最终 DLL。AvZ 提供通用键控、随机性、推进和恢复能力。构建不读取游戏、存档、测试代码或阵型。

## files-v5 持久化

根回执声明 `durable=true`。游戏线程在建局、成功操作及显式 capture 时生成一份短命的私有快照，将流写到 `save-N`，关闭后再发布该序号的回执。回执的 code 表示游戏结果，snapshot 表示暂存结果。只有控制器完成数据库事务才能返回 checkpoint_saved。DLL 不常驻保存快照集合，inspect 的 handles 为空。控制器核对同一构建、输入、完整性和来源，在发布 restore 请求前原子写入 `load-N`。恢复后核对读回状态与原边界，再公布新代次。确认日志落盘后清理本次请求的临时文件。客户端不能指定流文件路径。使用见[持久提交与手动保存](../../scenarios.md#持久提交与手动保存)。

PVZ1 在音效所有者列表后保存必需的 `FX01` 和五个小端 uint32，共 24 字节，用于恢复特效池的下一代际。

## 同父中局恢复与空槽检验

构建使用 [avz.lock](avz.lock) 中的 AvZ 提交和源码摘要。私有流在 FX01 后新增必需的 RF01 和 112 个小端 uint32，共 452 字节。游戏棋盘长度、files-v5 回执和原生棋盘流布局保持原义。**与发布版 RC2 不互读**。区域中含进程私有的定位数据，禁止上传。格式和字段归属见配套 AvZ 的 `tools/en1051/checkpoint-1051.md`。外层仍应验证整个输入的来源、完整性及构建。

在 WSL/Linux 下使用独立仓库、可信本机输入和一次性目录。准备同级的 pvz-tracecheck `c81297362460d80ed3fa5a4268cc050193d6f359`，仅使用其计划和离线解码器。脚本不需要无头库。普通采集器保留原始差异时退出 2，退出 1 表示失败。下面的函数只为原始不同的实验继续执行复核。

```bash
set -e
umask 077
D=$(mktemp -d)
export TMPDIR="$D"
TC=../pvz-tracecheck
PVZ_NATIVE_OUTPUT="$D/kit.tar.gz" bash tools/build_worker.sh ../AsmVsZombies --kit-only
record() {
    local rc=0
    python3 -B "$@" || rc=$?
    test "$rc" -eq 0 || test "$rc" -eq 2
}
record tests/native_slots.py "$GAME_ZIP" "$TC" "$D/stock-fog"
record tests/native_slots.py "$GAME_ZIP" "$TC" "$D/stock-pool" --case pool
for case in fog pool denied prewave early late no-pad no-shell remove; do
    record tests/native_slots.py "$GAME_ZIP" "$TC" "$D/fix-$case" --case "$case" --kit "$D/kit.tar.gz"
done
# 有匹配的 2022 旗私有场景时另执行下列命令。缺失则不得计入十条全覆盖。
if [[ -n ${SAVE_SPEC:-} ]]; then
    record tests/native_slots.py "$GAME_ZIP" "$TC" "$D/fix-save" --case save \
        --save-spec "$SAVE_SPEC" --kit "$D/kit.tar.gz"
fi
python3 -B tests/verify_slots.py "$TC" "$D"/{stock-fog,stock-pool,fix-*}/
bash tests/run_slot_preflight.sh "$D" ../AsmVsZombies
record tests/native_handoff.py "$GAME_ZIP" "$D/baseline" --rc2
record tests/native_handoff.py "$GAME_ZIP" "$D/burst" --rc2 --kit "$D/kit.tar.gz"
record tests/native_handoff.py "$GAME_ZIP" "$D/single" --rc2 --kit "$D/kit.tar.gz" --single 1046
PYTHONPATH="$TC" PVZ_SLOT_DIR="$D" PVZ_HANDOFF_DIR="$D/single" python3 -B -m unittest discover -s tests -p 'test_*.py'
# 有 Capstone 5 和 pefile 的宿主机上只读核验 EN 1051 指令和 AvZ 调用点
python3 -B tests/check_slot_layout.py "$GAME_ZIP" ../AsmVsZombies
```

每条路径独立生成一份 R。C 连续推进，在父 P 处把同一输入交给 A、B，再对三组配对逐边核查。接收进程启动时的资源表只用于核实进程内身份。每次回读都保留原始文件，按单独验证的 RF01 角色比较，不以两个地址相同作为依据。离线工具按输入语义逐字解析，核验父链及载荷摘要，随后复用 FX01 解析器定位剩余差异。报告的 `binding` 只针对已核验的槽引用，`full` 保留不可比。输出仅供本机可信实验，切勿把测试加载器用作公共导入入口。

## 跨进程交接回归

使用已授权的 EN 1051 ZIP 和本机预置镜像。运行时固定使用 stock `pvz-worker-wine:0.4.0-rc.1` 的镜像 ID。候选组仅将本地可信套件中校验过的 `libavz.dll` 只读挂入两个一次性容器，不安装或更新镜像。需要 Python 3.10+、Docker 和仓库外的新空目录。以下各条会返回独立结果，请逐条执行。

```bash
# WSL/Linux，pvz-api 根目录，已加载环境文件，AvZ 仓内已有 avz.lock 锁定的提交
umask 077
PRIVATE=$(mktemp -d)
PVZ_NATIVE_OUTPUT="$PRIVATE/kit.tar.gz" bash tools/build_worker.sh ../AsmVsZombies --kit-only

# 单次交接与反例。旧版退出 1，修复版完整快照仍有原始差异时退出 2
python3 -B tests/native_handoff.py "$GAME_ZIP" "$PRIVATE/old-one" --single 1046
python3 -B tests/native_handoff.py "$GAME_ZIP" "$PRIVATE/near" --single 1058
python3 -B tests/native_handoff.py "$GAME_ZIP" "$PRIVATE/new-one" --kit "$PRIVATE/kit.tar.gz" --single 1046
PVZ_HANDOFF_DIR="$PRIVATE/old-one" python3 -B tests/test_native_handoff.py
PVZ_HANDOFF_DIR="$PRIVATE/new-one" python3 -B tests/test_native_handoff.py

# 两条连续基准，两个计划各跑正向、互补、同进程 A 与同进程 B
python3 -B tests/native_handoff.py "$GAME_ZIP" "$PRIVATE/old"
python3 -B tests/native_handoff.py "$GAME_ZIP" "$PRIVATE/new" --kit "$PRIVATE/kit.tar.gz"
```

`--single` 从两份新进程开始。A 到 tick 1169，B 到指定 tick，再将 A 的完整快照交给 B 一次，两端各推进 85 步。专项测试核对槽位再利用与过期引用，在旧版 1046 样本失败，在候选 1046 样本通过。旧版 1058 样本仍有特效代际偏移，未触发同一碰撞。

完整运行按 burst/contact 的游戏 seed 1371，从 tick 1 开始每步执行一次 advance 和 capture。先连续运行两份独立基准，再依次运行掩码种子/最大段长 139/49、241/23。每个计划先跑两条互补路线，最后在两个进程内各自按原切点恢复。各路线仅开始时从连续基准取根，此后交接刚产出的完整快照。跨进程路线在最后一步后再交还一次。各个请求独立核对序号、进程、代次、版本、执行步数与回执。每次交接立即重存并比对，动作结果逐步与连续基准比对。全程不需要 Go 服务、数据库、事件采集器或无头端。

`report.json` 分开记录回归结果和完整比较。观察、回执、完整补充区、十二个池的槽位与代际、植物粒子引用或长度发生差异时，回归失败，退出 1。若只剩原始字节差异，完整结果为 `incomparable`，退出 2。仅所有比较逐字节相同才返回 0。运行中断或输入错误没有完整报告。私有目录下的 `snapshots.zip` 含未裁剪的快照，`A/` 和 `B/` 保留原始请求、回执与本机日志。不要上传该目录或向游戏回放外部存档。

## files-v4 增量

卡槽行前五项保持，末尾追加实际费用和原生可用标志。非战斗阶段费用为 -1。新增 grid_items 和 mower_count。只读 inspect 可在 nonce 后附加槽、行、列，返回原生 plant_reject。普通探测仍只需 nonce。

collect 的 x 按 32 位实例 ID 的位模式传递。游戏线程校验存活、类型与收集中状态，调用原生 Coin::Collect，避免同位置物品被误选。只接受类型 1–6，不代替游戏写入余额。动作成功不推进时钟，状态版本加一，物品飞行和到账随原版推进。新增字段会改变完整快照与轨迹摘要，跨版比较应单独核对共同字段。

现有 commit.shovel-shell 只移除南瓜壳。普通铲除尚未提供，后续需要明确叠种时的目标层、空格拒绝与动作后校验，并验证重试和回档。

## 构建与发布

在 Linux amd64 或 WSL2 的 Git 仓库根目录运行。脚本从提交导出源码，不使用未提交的桥或 AvZ 修改。Git 仓库应包含 [avz.lock](avz.lock) 指定的完整提交，无需切换分支。锁的第二项是指定目录中按路径排序的 `sha256sum` 清单的 SHA-256。也可提供保留原始字节的 AvZ 源码目录，脚本会核对同一摘要。

```bash
docker build -t pvz-worker-wine:local - < Dockerfile
PVZ_NATIVE_OUTPUT="$PWD/worker-kit.tar.gz" bash tools/build_worker.sh ../AsmVsZombies --kit-only
tar -xOf worker-kit.tar.gz native-manifest.json
sha256sum worker-kit.tar.gz
```

[发布脚本](../../tools/build_worker.sh)解析 `PVZ_BUILD_IMAGE`（默认 `pvz-worker-wine:local`）的实际镜像 ID 后禁网编译。[链接步骤](build.sh)使用 AvZ 的正式构建入口和自检，工具链限定为 i686 MinGW GCC 14-posix。套件内 `native-manifest.json` 记录双方提交、源码位置、架构、游戏版本、工具镜像、桥协议、自检及文件摘要。发布时同时提供两方对应源码、构建脚本、许可证及套件的外部 SHA-256。若从已核实的本仓 Git 归档构建，需显式传入该归档的 `PVZ_API_REVISION` 完整提交号，由发布方确保来源对应。

组装时只需要[组装脚本](../../tools/assemble_worker.sh)、可信套件及本地 Wine 基础镜像。使用独立取得的发布摘要，组装过程禁网，无源码挂载。也可按[用户安装说明](../../scenarios.md#镜像与构建)直接把归档交给 Docker 在线安装运行时依赖。

```bash
bash tools/assemble_worker.sh worker-kit.tar.gz "$TRUSTED_SHA256" pvz-worker-wine:rebuilt pvz-worker-wine:local
```

升级时先审阅 AvZ 差异，再运行 `bash tools/pin_avz.sh ../AsmVsZombies "$FULL_COMMIT"`，将新锁和配套改动一起提交。用 `python3 -B -m unittest discover -s tests -p test_native_build.py` 检查锁和损坏输入，另以真实游戏执行多场景、并行与恢复测试。回退时使用同一历史版本的 CLI、套件、锁和镜像。普通 AvZ 脚本继续使用自身的脚本入口和 SaveGame。

## 检查点的音效状态

[EN 1051 恢复契约](https://github.com/pvz-agent-lab/AsmVsZombies/blob/cc2feb7b89025442ccb6d403a5e7e358c62705c7/tools/en1051/checkpoint-1051.md) 列出棋盘流、时钟、随机流、分配键、浮点状态及音效的来源和验证方式。脚本文件读档和在线快照共享音效字段访问。文件读档需要重新接入脚本调度，在线恢复保留捕获时的真实状态。私有 `probe.log` 记录每次恢复的阶段和发生变化的状态类别。

## 开局

在临时用户档中从主菜单进入指定生存无尽模式。[选卡前](bridge.cpp)仅执行一次[初始化](scenario.inc)。`config.txt` 的首项为 1 到 2147483647 的实际种子。只读挂载的 `/scenario/root.txt` 由控制层生成，使用 ASCII 十进制整数。

```text
1 mode flags sun count
slot1 slot2 ... slot10
row col plant lily_pad pumpkin
...
```

- `mode` 为 EN 1051 的 11–15。13、14 各有 6 路，其余 5 路。每轮 20 波。
- 卡组按槽位排列，共 10 个不同的 AvZ 卡号。普通卡 0–47，最多一张模仿者，编码为 49 加上目标卡号 0–39。提交按当前槽位的实际类型和模仿目标核对。
- `count >= 0` 时按序提供恰好 count 格，行列从 1 开始，荷叶和南瓜分别取 0 或 1。旗数取非负偶数，阳光范围 0–9990。这个简化入口用于合成局面，不能表达任意历史状态。
- `count = -1` 时加载只读的 `/scenario/game.dat`，没有后续阵位。旗数与阳光用于核对，分别允许 -1 表示读取实际值。要求可信 EN 1051 开局存档，时间和波次均为 0，无在场僵尸，场景匹配。板面读取使用与 `AAsm::LoadGame` 相同的 `LawnLoadGame`，保留新建选卡器，不执行跳过选卡的继续战斗流程。读取失败即终止，不会回退到合成开局。
- 仅供准备材料的独立进程可设置 `PVZ_EXPORT_ROOT=1`，将合成局面在首次选卡前通过原生存档函数写到 `/out/game.dat` 后退出。正常服务不设置此变量。导出的文件需重新以存档模式载入核对后再使用。

游戏按指定种子重新生成出怪表。进入战斗前校验卡槽、场景与波次。首个回执带 `mode`、`scene`、`flags`、`rows`、`sun`。复现必须固定输入来源、存档内容、卡组、种子、游戏与运行环境。即使出怪表相同，原生读档和逐株摆阵也可能消耗不同的 RNG 或对象分配键。跨来源不能假定后续行为一致。

### 选卡预览

选卡器就位、尚未选第一张卡时，[bridge.cpp](bridge.cpp) 同时读取 `ZombieTypeList()` 的类型标志与当前选卡界面的预览僵尸对象。首回执中的 `zombie_types` 是两者交集，`preview_only_types` 列出额外展示的模型类型，例如水路的鸭子。均为去重升序的类型编号。这样可以保留可见信息，又避免将未展示的旗帜或雪人标记带入观察。两项都不需要读取逐波的 `ZombieList()`。

这份预览只属于本次开局，不随在场僵尸、检查点恢复或重连变化。记录放在首回执中，逐帧状态及其哈希格式保持原样。卡组仍由任务预先确定。

### 存档边界检查

控制端负责传输大小和内容摘要。在线桥在调用 `LawnLoadGame` 前对只读存档做[版本预检](save_check.h)。文件不可读时报 `missing_save`，长度不在 0x5660 字节到 16 MiB 范围内或头尾不符时报 `invalid_save_framing`。时钟、波次、总波数不符合选卡起点时报 `not_a_card_selection_save`，场景或声明的阳光不符时报 `root_mismatch`。传输协议可能另有更小的帧上限。

EN 1051 的这类存档从文件偏移 0x14 开始对应主对象偏移 0x164。以下是已核对的小端 32 位字段。原生加载后仍核对实际棋盘、选卡器和在场僵尸数。仅预检不能证明任意存档可安全加载，只接受可信来源。

| 字段 | [主对象](https://github.com/pvz-agent-lab/AsmVsZombies/blob/cc2feb7b89025442ccb6d403a5e7e358c62705c7/inc/avz_pvz_struct.h) | 文件 |
| --- | --- | --- |
| 场景 | 0x554c | 0x53fc |
| 阳光 | 0x5560 | 0x5410 |
| 总波数 | 0x5564 | 0x5414 |
| 战斗时钟 | 0x5568 | 0x5418 |
| 波次 | 0x557c | 0x542c |

例如 `tutorial/scripts/dsl_jing_dian_4/game1_14.dat` 虽为第 0 波，战斗时钟已为 477374。重新选卡会破坏已有战斗状态，因此应拒绝。普通存档不包含确定性执行所需的全部边界信息；普通存档接口仅接受选卡前起点。files-v5 自己生成的私有快照另有匹配构建下的重载路径。

## 战斗和生命周期

[在线请求循环](live.inc)只在原游戏线程处理命令。每局的控制进程是私有文件通道的唯一命令发送者。DLL 写入逐帧记录与回执后原子改名。控制端断开时，游戏完成已收到的有界命令，然后在命令边界等待。实例发现、租约、请求去重、逻辑分支与策略由游戏外部处理。

只读 `inspect` 在命令之间应答，不推进游戏或占用命令序号。状态行回显挑战值 `nonce`，并提供原生 `instance`、`seq`、`last_request`、`generation`、`version`、`blocked` 和旧版进程内检查点 `handles`。可读的棋盘还提供状态行之前的一帧观测。控制进程应核对实例、请求、边界、摘要和句柄集合，逻辑分支身份从该局已确认的日志取得。多次恢复同一快照也要换代，防止旧决定写入。

空闲时沿用命令循环的 5 ms 休眠，每两次循环探测挑战文件是否出现，仅在有文件时尝试原子改名。约 10 ms 是空闲探测间隔，不保证响应时限。推进期间先完成已接收的命令，再响应挑战。

**兼容性**　旧桥 files-v2 曾把恢复次数拼成 `branch`。files-v3 移除了这个推断字段，原生命令、逐帧格式和动作回执保持不变。旧控制端若要求 `inspect.branch`，将无法接回新桥。先升级控制端或配套安装，读取旧桥时忽略该字段。公开 CLI 和 SDK 仍由控制进程提供分支名称。

快照仅在同一游戏进程有效。明确观察到判负、保留原棋盘并持有有效句柄时可使用 `RestoreAfterLoss`。执行结果未知时不得自动恢复或重试。

### 一轮结算

无尽模式的第 20 波仍属战斗。若关卡结束倒计时为 1，在线桥在这次原版战斗更新后调用 `AAsm::CheckFightExit()`，沿用 AvZ 跳帧循环处理转场的方式，不额外增加推进量。实测若省略此调用，游戏可能停留于第 20 波，游戏时钟继续增加，轮数却没有变化。

当且仅当结算前后为同一场景和棋盘，更新后回到选卡界面、波次归零、倒计时归零、游戏时钟加一且原版已完成轮数增加一时，返回 `round_complete`。最终帧和回执都保留 `previous_flags` 与 `flags`。其余未确认转场沿用 `partial_advance`。一轮完成后保留可观察和重连的结算状态，不继续选卡、推进或恢复战斗快照。调用者显式关闭会话。

在本仓运行 `python3 -B tests/round_complete.py "$GAME_ZIP" "$NEW_STATE"`，使用特意准备的高火力测试阵与有利种子，原版自然出怪。验收涵盖第 20 波不误报、2022 到 2024 旗的实际转场、长请求提前停止、幂等回执、重连和关闭。该测试不衡量两仪策略水平。
