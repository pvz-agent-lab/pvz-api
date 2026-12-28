# PvZ API

PvZ API 为原版《植物大战僵尸》提供进程外编程接口。Go CLI 和 Python SDK 可以独立连接同一局游戏，观察、操作、推进和回档。游戏会等你思考。

## 安装运行时

在 x86-64 Linux 或 WSL2 中确认本机 `docker info` 可用。需要 Bash、curl 和常用 Linux 命令。首次下载约 651 MiB，建议预留 5 GiB 空间。无需克隆仓库、安装 Python 或手动启动服务。

```bash
curl -fsSL --retry 3 https://github.com/pvz-agent-lab/pvz-api/releases/download/v0.3.1/install.sh | bash
```

看到 `"ok":true` 和 `"version":"0.3.1"` 表示安装完成。安装器只取得 CLI 和 Worker 镜像，校验摘要并复用已有同版安装。游戏和场景由调用者提供。

如需试用 `files-v5`（持久提交、普通铲除、拾取与只读种植查询），可安装预发布版 [v0.4.0-rc.1](https://github.com/pvz-agent-lab/pvz-api/releases/tag/v0.4.0-rc.1)（不覆盖正式版目录）：`curl -fsSL --retry 3 https://github.com/pvz-agent-lab/pvz-api/releases/download/v0.4.0-rc.1/install.sh | bash`。

## 加载场景

准备原版英文 1.0.0.1051 ZIP 和一个[场景清单](scenarios.md#输入)。如果清单引用原生存档，请保留它的相对路径。把以下两个路径换成实际的 Linux 绝对路径。

```bash
cd "$HOME/pvz-0.3.1"
./pvz play --game "/path/to/game.zip" --scenario "/path/to/scenario.json" --seed random
./pvz observe --brief
```

每次独立调用都回到同一工作目录。已有对局时跳过 `play`。开局后检查 `ok=true` 和 `boundary.phase=fight`，记下 `seed` 与 `context`。简报用顶层 `phase`、`wave`、`sun`、`cd` 和 `plant_hp`，完整的 `./pvz observe` 提供场上实例和卡槽。

## 操作与回档

`./pvz plant SLOT ROW COL` 的槽位、行、列从 1 开始。种植本身不推进时钟。以下示例在当前局面保存检查点，推进后观察并回退。每步检查 JSON 回执。

```bash
./pvz checkpoint capture --name before
./pvz advance 100
./pvz observe --brief
./pvz checkout before
./pvz checkpoint release before
```

- 每次 `advance` 可请求 1–5000 次更新，实际完成量见 `receipt.executed_ticks`。确认判负会返回 `game_lost` 和 `unknown=false`，任务允许且 `checkout_allowed=true` 时才能用已有快照回退。
- 一轮结算时返回 `outcome=round_complete`、结算前旗数 `previous_flags` 和新旗数 `flags`。此时可以观察或关闭，暂不支持继续下一轮或回退上一轮。
- 控制服务退出后下一次调用会尝试接回仍存活的 Worker。遇到 `pending_request`，用 `./pvz session show` 或 `./pvz session list` 取得 `pending_request_id`，再运行 `./pvz request show ID` 核对。不要换 ID 重试结果不明的写操作。
- 用 `./pvz close` 结束本局并释放自己的服务，`./pvz session list` 应为空。关闭终端不会自动回收游戏。
- 已发布的 v0.3.1 仍有旧版 16 份内存检查点限制。开发版 files-v5 使用[持久提交与手动保存](scenarios.md#持久提交与手动保存)，取消此数量限制。使用开发版前检查创建回执中的 durable_commits。

## 遇到问题

| 现象 | 处理 |
| --- | --- |
| Docker 不可访问 | 在同一个 WSL 终端检查 `docker info`，确保本机引擎可以挂载 WSL 文件。 |
| 游戏包警告 | `archive_sha256_mismatch` 表示整包摘要不同。`ok=true` 时可继续。缺件、重复或不兼容的二进制会阻止开局。 |
| 找不到对局 | 回到原目录，用 `./pvz session show` 核对，或传 `./pvz --context DIR session show`。 |
| 其他客户端已推进 | 遇到 `stale_observation` 或 `stale_generation`，先观察再决策。 |
| 下载受限 | 从[发行页](https://github.com/pvz-agent-lab/pvz-api/releases/tag/v0.3.1)取得 install.sh、pvz-linux-amd64 和 pvz-worker-wine-linux-amd64.tar.gz，放在同一目录执行 `PVZ_ASSETS="$PWD" bash install.sh`。 |

Worker 退出后，可在私有状态目录的 `sessions/<会话 ID>/diagnostics/archive.json` 查看归档结果。常规日志保留在会话目录，未确认的回执和临时文件隔离在 `diagnostics/mailbox/`，不能用于确认执行、投影轨迹或恢复游戏。若归档失败，保留原邮箱，检查日志读权限、目标目录和剩余空间。修复后重启原服务重试清理，勿重发结果未知的操作。若有 `first-failure.json`，可据此核对首次复制失败。请勿公开这些目录或文件。

## 开发与协议

[场景、SDK 与构建](scenarios.md) · [离线轨迹](trajectory.md) · [架构](https://github.com/pvz-agent-lab/design/blob/main/repos/pvz-api/README.md) · [发行附件与校验值](https://github.com/pvz-agent-lab/pvz-api/releases/tag/v0.3.1)

会话控制器管理写权限、分支和请求回执。本仓的[在线桥](native/online/README.md)在游戏线程上调用 [AvZ](https://github.com/pvz-agent-lab/AsmVsZombies) 执行操作、精确推进和恢复检查点。开发版的 Python 发行包改名为 `pvz-api`，新代码使用 `from pvz_api import Client`。旧脚本仍可导入 `pvz_control`。公开协议保持 `pvz-control.v1`。安装和升级见[Python 包与版本](scenarios.md#python-包与版本)。
