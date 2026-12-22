# PvZ API

PvZ API 为原版《植物大战僵尸》增加进程外编程接口。人和 LLM Agent 可以用 Go CLI（`pvz`）开局、观察、种植、推进和回档。程序和强化学习环境可以用 Python SDK 操作同一局。CLI 退出后，游戏停在上一次确认的边界，等待下一次操作。

两个客户端分别连接同一局的会话控制器（Session Controller）。控制器管理写权限、分支和请求回执。游戏内的 [AvZ fork](https://github.com/pvz-agent-lab/avz) 负责在原版游戏线程执行操作、控制随机状态和恢复检查点。只用 CLI 无需安装 Python。详见[架构和协议边界](https://github.com/pvz-agent-lab/design/blob/main/repos/pvz-api/README.md)。

**更名兼容性**　仓库由 `pvz-control` 更名为 `pvz-api`。命令仍为 `pvz`，Python 发行包仍为 `pvz-control`（导入 `pvz_control`），协议仍为 `pvz-control.v1`。原来的上下文目录和 v0.2.0 下载校验值不变。

**[下载 v0.2.0](https://github.com/pvz-agent-lab/pvz-api/releases/tag/v0.2.0)** · [安装脚本](install.sh) · [场景、交接与开发说明](scenarios.md) · [离线轨迹](trajectory.md)

## 1. 准备

- 使用 **Linux x86-64** 或 Windows 下的 **WSL2 x86-64**。以下命令在同一个 Linux 用户下运行，Windows 用户先打开 WSL 终端。需要 Bash、curl、tar、sha256sum、install 和可用的本机 Docker Engine。用 `docker info` 确认可访问引擎。建议在 Linux 家目录操作。
- 请自行提供受支持的原版 PC 英文 1.0.0.1051 游戏压缩包。程序校验压缩包及游戏版本，游戏只读挂载，另建临时用户档。发布物不含游戏、个人存档或游戏获取工具。
- 宿主无需安装 Python、Go、Wine、MinGW 或 AvZ。安装脚本下载约 7.7 MiB 的可执行文件、约 643 MiB 的预构建镜像和独立的雾夜两仪场景。已有同版本镜像时会复用，建议预留 5 GiB 磁盘空间及额外的对局记录空间。

## 2. 安装并开始第一局

先将 `GAME_ZIP` 改为自己的实际路径。Windows 的 C 盘路径在 WSL 中通常以 `/mnt/c/` 开头。校验通过后再运行安装脚本。安装目录必须是新目录。

```bash
export GAME_ZIP="/mnt/c/Users/你的用户名/Downloads/Plants_vs._Zombies_1.0.0.1051_EN.zip"
printf '952094b4692b32b00430ced621b76271753cbec731d6d395c812046551f7120e  %s\n' "$GAME_ZIP" | sha256sum -c -
```

```bash
curl -fLsS --retry 3 https://github.com/pvz-agent-lab/pvz-api/releases/download/v0.2.0/install.sh -o install-pvz.sh
echo '1a50bb7c244b56d99871f28ca19c3df2c798f7d4dbbd2aa6385fcc64429c3e03  install-pvz.sh' | sha256sum -c - && bash install-pvz.sh "$HOME/pvz-0.2.0"
```

进入安装目录，运行程序。每条命令都输出 JSON。开局后看到 `ok=true`、`flags=2022` 和 `boundary.phase=fight` 即可操作。保存返回的 `seed` 和 `context`，方便复现和跨目录接回。

```bash
cd "$HOME/pvz-0.2.0"
./pvz version
./pvz play --game "$GAME_ZIP" --scenario fe-liangyi/scenarios/2022/scenario.json --seed random
./pvz observe --brief
```

`play` 自动启动私有服务和独立游戏。当前场景从雾夜无尽 2022 旗、9990 阳光开始，按清单自动选卡。开局明牌看 `zombie_type_names`，额外预览对象看 `preview_only_type_names`，在场威胁看 `lanes_nearest_x_count`。完整 `observe` 提供每株植物、僵尸实例和卡槽状态。

## 3. 让 Agent 接着打

给 Agent 安装目录和下列任务即可。若已经创建会话，请它从 observe 开始。独立进程只要使用同一用户和工作目录就能继续，不用手动保管写租约。切换目录时可设置 `PVZ_CONTEXT` 为开局返回的绝对路径。

> 从当前开局尽量守住 12 格核心，尝试完成一轮。只通过 pvz 操作游戏。可以保存、试招和回退。注意区分试算与实际选定的路线，每步检查 JSON。遇到未知回执先核对原请求。结束时报告种子、实际旗数、波次、阳光、阵损和关键选择，显式关闭专用会话。

例如从新局试一次冰。前一步成功且仍在战斗时才能继续。时间只随显式推进变化，种植本身不推进时钟。

```bash
./pvz advance 1100
./pvz checkpoint capture --name opening
./pvz plant 1 1 4
./pvz advance 300
./pvz observe --brief
```

`plant` 的参数依次为 **槽位、行、列**，都从 1 开始。示例卡组依次为冰、模仿冰、核、樱、椒、南瓜、荷叶、小喷、三叶、窝瓜。要保留这次试招就继续推进；要另试一条路线时执行下列命令。

```bash
./pvz checkout opening
./pvz branch list
./pvz checkpoint release opening
```

- 每次 `advance` 可请求 1–5000 次更新，实际完成量见 `receipt.executed_ticks`。确认判负会返回 `game_lost` 和 `unknown=false`，任务允许且 `checkout_allowed=true` 时才能用已有快照回退。
- 从 2022 旗进入第 20 波仍在战斗。确认完成一轮时返回 `outcome=round_complete`、`previous_flags=2022`、`flags=2024`。此时可以观察或关闭，暂不支持继续下一轮或回退上一轮。
- 控制服务退出后下一次调用会尝试接回仍存活的 Worker。遇到 `pending_request`，用 `./pvz session show` 或 `./pvz session list` 取得 `pending_request_id`，再运行 `./pvz request show ID` 核对。不要换 ID 重试结果不明的写操作。
- 用 `./pvz close` 结束本局并释放自己的服务，`./pvz session list` 应为空。关闭终端不会自动回收游戏。

## 4. 版本与安装问题

| 现象 | 处理 |
| --- | --- |
| Docker 不可访问 | 在当前 Linux 终端检查 `docker info`，使用本机可访问同一文件系统的 Docker Engine。 |
| 游戏压缩包校验失败 | 对照上面的 SHA-256。程序只接受指定的英文 1051 包，其他版本或重新打包的文件不会通过。 |
| 找不到当前局 | 回到开局时的目录，或显式传 `./pvz --context DIR session show`。先检查会话，避免误开新局。 |
| 其他客户端已推进 | `stale_observation` 或 `stale_generation` 表示旧决定不能直接提交。先 `observe` 再决策。 |
| 下载大文件受限 | 在其他机器下载 release 中的 install.sh、pvz-linux-amd64、fe-liangyi-2022.tar.gz 和 pvz-worker-wine-linux-amd64.tar.gz 放在同一目录，再运行 `PVZ_ASSETS="$PWD" bash install.sh "$HOME/pvz-0.2.0"`。另有 [Worker 构建备选方案](scenarios.md#镜像与构建)。 |

Go 版使用独立状态目录，不自动升级旧服务的活动局。请在原服务上完成或关闭旧局再切换。显式场景输入、单动作、回档、请求查询和会话管理均在 Go 中运行。可选的 Python SDK 保留 `Client.compare`、`Client.run_policy` 和离线轨迹工具，详见[接口说明](scenarios.md)。
