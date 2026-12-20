# 场景、会话与开发

## 输入

`pvz play` 支持 `--scenario FILE` 或直接传入 `--save FILE --mode 14 --deck 14 63 15 2 20 30 16 8 27 17`。前者也可由 PVZ_SCENARIO 提供，游戏包来自 --game 或 GAME_ZIP。每次创建根局面时指定正整数种子（1 到 2147483647）或使用默认 random。按相同请求 ID 重投只产生一个种子。复现需保留场景来源、文件摘要、种子、执行程序与镜像版本。

- 存档型使用受信任的 EN 1051 选卡前原生文件。必须 tick 0、波次 0、无在场僵尸，使用相对路径 `save`、`sha256`、`mode` 和 `deck`。可选 `start_flags`、`sun` 用来核验已有棋盘。调用端验证目录范围并发送内容，服务端重新校验，原文件不写入。每个会话的副本只读挂载。示例档为隔离副本生成，不代表正式成绩。
- 布局型直接声明 `mode`、`deck`、`start_flags`、`sun`、`layout`。每格为行、列、本体类型、是否垫荷叶、是否加南瓜，最后两项取 0 或 1。参考[泳池样例](tests/fixtures/scenarios/pool.json)。逐株摆阵和原生读档可能具有不同的随机状态和对象分配键，不保证跨来源重放一致。
- 无尽模式编号 11–15 为白天、黑夜、泳池、雾夜、屋顶。每局 10 个不同卡号，普通卡 0–47，至多一个模仿者，编码为 49 加目标 ID（0–39）。运行时核对实际选卡。明牌在选第一张卡之前取得，本版不等待外部手动选卡。

## 控制权

普通 play 在每个工作目录自动发现一个私有上下文。默认保存在 `$XDG_STATE_HOME/pvz-control-go`，未设置时位于 `~/.local/state/pvz-control-go`。显式使用 `--context DIR` 或 `PVZ_CONTEXT` 可切换，目录必须仅自己可读写。单个上下文仅交给一个操作者。名称映射保存在本地，快照属于同一游戏进程。最多同时保存 16 份。游戏或宿主进程消失后，日志不能代替内存快照。

`session show` 只查状态，`observe` 会同步本地边界。写前核对缓存位置，30 秒租约过期且无人占用、局面未变时按需重新领取。主动 `lease release` 交接后，请显式 `lease acquire`。关闭后保留私有历史。不要公开上下文目录、原始 RNG 或原始 journal。旧系统活动状态不自动迁移，继续使用旧版本结束原局并选择新的空目录。

## Python 客户端和手动模式

手动服务使用单独的 Linux 私有目录。示例中的服务在前台运行，在另一个终端运行 SDK 或 CLI。请勿与受管上下文混用。

```bash
run=$(mktemp -d /var/tmp/pvz-control-XXXXXXXX)
echo "$run/control.sock"
./pvz daemon --socket "$run/control.sock" --state "$run/state" --game "$GAME_ZIP"
```

手动客户端设置 PVZ_SOCKET 或传 --socket，执行 `session create --scenario FILE --seed random`。按创建回执设置 PVZ_SESSION、PVZ_LEASE 并对每次写传 --at。只读查询不需要写租约。命令标准输出是一个 JSON 对象，成功退出 0，已拒绝或待核退出 2。完整观察中，`zombie_types` 是可见模型与出怪标志的交集，额外展示模型列在 `preview_only_types`，与实际在场的 `zombies` 分开。

可选开发工具使用 Python 3.10+，从仓库根目录安装 `python3 -m pip install .`。下面示例假定服务空闲，PVZ_SOCKET 指向刚才的 socket。SDK 能与 Go CLI 共享一局。客户端使用私有 Unix socket、4 字节小端长度和 UTF-8 JSON，单帧最多 2 MiB。

```python
import json
from pathlib import Path
from pvz_control import Client

with Client() as client:
    r = client.create(1773310299, scenario="tests/fixtures/scenarios/fe-2022.json")
    sid, lease = r["session_id"], r["lease"]
    p = client.advance(sid, 1100, at=r["at"], lease=lease)
    plan = json.loads(Path("examples/ice-doom-puff.json").read_text())
    report = client.compare(sid, plan, at=p["at"], lease=lease)
    print(report["teacher_futures"]["B"]["end_wave"])
    client.close(sid, at=report["at"], lease=lease)
```

`compare` 和 `run_policy` 是 Python 侧多请求组合，不在 Go 程序里启动解释器。对照由调用者指定基准和干预。过轮、拒绝和中断必须检查实际回执，不能假定全部回退。轨迹导出见[公共轨迹说明](trajectory.md)。

## 镜像与构建

首选 README 中的已验收镜像。若仅大文件下载受限，可从同一 Release 下载可执行文件、场景、worker-kit.tar.gz 和 SHA256SUMS，核对摘要后手动部署。备选镜像从 Debian 源安装 Wine 环境，原生产物已经预编译。该镜像的 ID 和依赖可能不同，复现实验请记录实际镜像。

```bash
grep -E '  (pvz-linux-amd64|fe-liangyi-2022.tar.gz|worker-kit.tar.gz)$' SHA256SUMS | sha256sum -c -
install -m755 pvz-linux-amd64 pvz
tar -xzf fe-liangyi-2022.tar.gz
docker build -t pvz-worker-wine:local-kit - < worker-kit.tar.gz
PVZ_IMAGE=pvz-worker-wine:local-kit ./pvz play --game "$GAME_ZIP" --scenario fe-liangyi/scenarios/2022/scenario.json
```

开发构建需要 Linux amd64、Go 1.24+。只有重建原生 Worker 才需要另备发布页中的 avz-source.tar.gz 和 i686 MinGW 工具镜像。

```bash
CGO_ENABLED=0 go build -trimpath -buildvcs=false -ldflags '-s -w' -o pvz ./cmd/pvz
go test ./...
python3 -B -m unittest discover -s tests
# 可选，重编 Worker
tar -xzf avz-source.tar.gz
docker build -t pvz-worker-wine:local - < Dockerfile
bash tools/build_worker.sh ./avz-source pvz-worker-wine:rebuilt
```

## 实机复核

使用已下载的镜像、自己的游戏包以及上面构建的 pvz。每次选择新目录。重连测试会在临时目录强制中断它自己启动的 Daemon，等待 31 秒核对租约。结算测试使用有利种子和合成防线，不是雾夜两仪实战结果。

```bash
proof=$(mktemp -d /var/tmp/pvz-tests-XXXXXXXX)
export PVZ_BIN="$PWD/pvz"
python3 -B tests/reconnect.py "$GAME_ZIP" fe-liangyi/scenarios/2022/scenario.json "$proof/reconnect"
python3 -B tests/round_complete.py "$GAME_ZIP" "$proof/end"
python3 -B tests/loss_restore.py "$GAME_ZIP" "$proof/restore"
```
