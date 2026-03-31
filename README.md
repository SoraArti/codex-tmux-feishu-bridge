# Codex Tmux Feishu Bridge

一个最小可部署项目，用来把 tmux 里的 Codex 会话和飞书会话桥接起来。
目标是做到：

- clone 仓库
- 配 `.env`
- 启 bridge
- 启 watchers
- 直接用飞书和 `x1/x2/x3` 交互

支持两条链路：

- `Codex -> watcher -> bridge -> 飞书`
- `飞书 -> bridge -> tmux -> Codex`

当前默认支持：

- 监听多个 tmux session，例如 `x1,x2,x3`
- 从 `~/.codex/sessions/.../rollout-*.jsonl` 提取 `final_answer`
- 飞书主动轮询单个 `chat_id`
- 消息里识别 `x1/x2/x3`，路由回对应 tmux pane
- 飞书里先收到 `busy`，完成后再收到最终答复


## 文件结构

- `codex_tmux_watcher.py`
  - 监听 tmux Codex pane
  - 检测 `busy/done/error`
  - 提取本轮 `final_answer`
  - POST 到 bridge

- `feishu_codex_bridge.py`
  - 接收 watcher 事件
  - 把结果发回飞书
  - 轮询飞书消息
  - 把消息路由回 tmux

- `start_bridge.sh`
  - 启 bridge 后台进程

- `start_watchers.sh`
  - 按 `.env` 里的 `WATCH_SESSIONS` 启多个 watcher

- `stop_bridge.sh`
- `stop_watchers.sh`
- `.env.example`


## 依赖

只依赖：

- `python`
- `tmux`

当前版本不要求第三方 Python 包。

运行前提：

- 本机已经安装并可运行 `codex`
- 目标会话在 `tmux` 中运行
- `codex` 会正常写入 `~/.codex/sessions/.../rollout-*.jsonl`


## 快速开始

### 1. 安装

```bash
cd codex_watcher
./install.sh
```

### 2. 配置

编辑 `.env`，最少填这些：

```bash
FEISHU_APP_ID=...
FEISHU_APP_SECRET=...
FEISHU_POLL_CHAT_ID=...
WATCH_SESSIONS=x1,x2,x3
```

可选：

```bash
BRIDGE_PORT=28791
FEISHU_POLL_INTERVAL=3
FEISHU_API_TIMEOUT=15
```

如果你同时拥有飞书机器人 webhook，也可以补：

```bash
FEISHU_WEBHOOK_URL=...
```

没有 webhook 时，bridge 会直接用飞书官方消息 API 把结果发回 `FEISHU_POLL_CHAT_ID`。

### 3. 启动

```bash
./start_bridge.sh
./start_watchers.sh
```

### 4. 停止

```bash
./stop_watchers.sh
./stop_bridge.sh
```


## 飞书发消息格式

当前规则比较宽：

- 只要消息里出现 `x1`，就会尝试路由到 `x1`
- 只要消息里出现 `x2`，就会尝试路由到 `x2`
- 只要消息里出现 `x3`，就会尝试路由到 `x3`

例如：

```text
x1 继续
x2 看这个报错
x3你是什么模型
```


## 日志与状态

默认写到：

- 状态：
  - `~/.cache/codex_tmux_watcher/`
- 日志：
  - `~/.cache/codex_tmux_watcher/logs/`
- pid 文件：
  - `~/.cache/codex_tmux_watcher/run/`

查看状态：

```bash
./status.sh
```


## 测试

```bash
python -m unittest test_codex_tmux_watcher.py test_feishu_codex_bridge.py
```


## 说明

- `README_bridge.md` 保留了更偏开发过程的说明
- 当前桥接更适合你这种本机 tmux + 本机 Codex 的部署方式
- 可用 `./status.sh` 查看 bridge 和 watchers 当前状态


## systemd（可选）

如果你想让这套服务随系统长期运行，可以参考：

- [codex-bridge.service.example](/mnt/shared-storage-user/yangjie/codex_watcher/systemd/codex-bridge.service.example)
- [codex-watchers.service.example](/mnt/shared-storage-user/yangjie/codex_watcher/systemd/codex-watchers.service.example)

使用前要把其中的工作目录改成你自己的仓库路径。
