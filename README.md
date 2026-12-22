# PvZ API

通过命令行或 Python 控制原版《植物大战僵尸》。游戏会等你思考，只有显式推进才走时。下面用独立的雾夜两仪存档，从 **2022 旗、9990 阳光、随机种子** 开始一轮。

## 在 WSL2 安装

使用 **x86-64 WSL2 或 Linux**，在同一个 Linux 用户下操作。需要 Bash、curl、常用 Linux 命令和本机 Docker（`docker info` 可用）。准备好自己的原版英文 **1.0.0.1051 ZIP**，无需解压。发行包不含游戏。首次下载约 651 MiB，建议留出 5 GiB 空间。

```bash
curl -fsSL --retry 3 https://github.com/pvz-agent-lab/pvz-api/releases/download/v0.3.0/install.sh | bash
```

出现 `"ok":true` 和 `"version":"0.3.0"` 即安装完成。安装器会校验 CLI、Worker 镜像和场景，重复运行可复用同版安装。无需克隆仓库、编译、安装 Python 或手动启动服务。

## 开始第一局

把下面的 ZIP 换成实际的 WSL 绝对路径。**已有对局时跳过 play，直接 observe。** 每次新开终端或调用独立 shell，先回到这个目录。

```bash
cd "$HOME/pvz-0.3.0"
./pvz play --game "/mnt/c/Users/你的用户名/Downloads/Plants_vs._Zombies_1.0.0.1051_EN.zip" --scenario fe-liangyi/scenarios/2022/scenario.json --seed random
./pvz observe --brief
```

- `play` 返回 `ok=true`、`flags=2022`、`boundary.phase=fight`。记下 `seed` 和 `context`，场景已自动选卡。
- `observe --brief` 直接读顶层 `phase`、`wave`、`sun`、`cd`、`plant_hp`。`zombie_type_names` 是选卡时明牌，`preview_only_type_names` 是额外展示模型。用 `./pvz observe` 查看在场僵尸和植物实例。
- 目标是收到 **`outcome=round_complete` 且 `flags=2024`**。每步核对 JSON 再决策。结束时用 `./pvz close` 释放本局。关闭会失去内存检查点。

## 试招和回档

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
- 同时最多保存 16 份检查点。遇到 `checkpoint_limit`，先用 `./pvz checkpoint list` 核对，再显式释放不再需要的检查点。已记录的分支不会被删除。

## 遇到问题

| 现象 | 处理 |
| --- | --- |
| Docker 不可访问 | 在同一个 WSL 终端检查 `docker info`，确保本机引擎可以挂载 WSL 文件。 |
| 游戏包警告 | `archive_sha256_mismatch` 表示整包摘要不同。`ok=true` 时可继续。缺件、重复或不兼容的二进制会阻止开局。 |
| 找不到对局 | 回到原目录，用 `./pvz session show` 核对，或传 `./pvz --context DIR session show`。 |
| 其他客户端已推进 | 遇到 `stale_observation` 或 `stale_generation`，先观察再决策。 |
| 下载受限 | 从[发行页](https://github.com/pvz-agent-lab/pvz-api/releases/tag/v0.3.0)取得 install.sh、pvz-linux-amd64、fe-liangyi-2022.tar.gz 和 pvz-worker-wine-linux-amd64.tar.gz，放在同一目录执行 `PVZ_ASSETS="$PWD" bash install.sh`。 |

## 其他场景和开发

只需运行时可下载 [install.sh](install.sh) 后执行 `bash install.sh --runtime-only "$HOME/pvz-runtime"`，开局时自行传入 `--scenario`。升级请先用原版本结束旧局。

两个客户端分别连接同一局的会话控制器（Session Controller）。控制器管理写权限、分支和请求回执。游戏内的 [AvZ fork](https://github.com/pvz-agent-lab/avz) 负责在原版游戏线程执行操作、控制随机状态和恢复检查点。只用 CLI 无需安装 Python。详见[架构和协议边界](https://github.com/pvz-agent-lab/design/blob/main/repos/pvz-api/README.md)。

**更名兼容性**　仓库由 `pvz-control` 更名为 `pvz-api`。命令仍为 `pvz`，Python 发行包仍为 `pvz-control`（导入 `pvz_control`），协议仍为 `pvz-control.v1`。原来的上下文目录和 v0.2.0 下载校验值不变。

[场景与 SDK](scenarios.md) · [策略接口迁移](scenarios.md#调用者与事件解释) · [离线轨迹](trajectory.md) · [发行附件与校验值](https://github.com/pvz-agent-lab/pvz-api/releases/tag/v0.3.0)
