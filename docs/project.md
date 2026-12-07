# AutoEpicSeven 个人开发仓总导航

## 目标

在完整追踪官方上游（尤其是国际服限时/特别活动脚本与时间表）的前提下，维护个人定制功能、稳定性优化以及 AI 统一控制面（本机 API / CLI / stdio MCP）。

## 关键决定

- **仓位与分支**：迁移至 `C:\Users\weico\File\git\AutoEpicSeven` 并接入 Orca 项目；`origin` 指向 `Weicoz/AutoEpicSeven`，`upstream` 指向 `Rea1-ms/AutoEpicSeven`，日常开发与运行在 `local-dev` 分支。
- **防覆盖 + 防漏更**：关闭 `config/deploy.yaml` 的 `AutoUpdate: false`；通过 GitHub Actions（`.github/workflows/sync-upstream-master.yml`）每日同步上游 `master`，并经 `scripts/sync_upstream.py` 一键检查新活动脚本与安全 rebase。
- **AI 控制面**：采用「WebUI 同进程隔离端口 `127.0.0.1:22670` + 零依赖 `aesctl.py` / `aes_mcp.py`」架构，零新增第三方依赖，与 WebUI 共享 `ProcessManager` 互斥锁，不暴露至公网穿透端口 `22669`。

## 当前已落地改动（相对 `upstream/master`）

1. `2c0a0c99`：扩大主界面「名助手艾莲西亚的事件手册」入口 `MAIN_GOTO_ALENCIA_HUB` 纵向搜索框至 `y=620`，兼容 6 图标布局。
2. `e8300375`：支线剧情推进优化（10s 无扣体安全重试防动画吞点、三位数 OCR 噪点拦截 + 低体力双帧确认、网络重连重置超时；127/127 回归测试通过）。
3. `7277bc57`：同进程本机控制 API（`module/local_api/server.py`）、零依赖 CLI（`aesctl.py`）与 stdio MCP（`aes_mcp.py`）。
4. `ce0854b6`：上游同步与新活动检测（`scripts/sync_upstream.py` + `GET /api/v1/upstream` + `aesctl.py upstream` + `aes_upstream` 第 7 个 MCP 工具 + 每日自动同步 `master` workflow）。
5. `934dd8b0`：补充 Tailscale Serve 固定远程访问方案说明。
6. 控制面加固与标准验证门禁：修复 IPv6 `Host` 校验、`replace_running` 停止超时防误报、配置键白名单与类型校验、并发写锁；新增 `tests/webui/test_sync_upstream.py` 与 `scripts/verify.py`（`weicoz-verify` 快检/全检与标准结论行）。
7. 讨伐异界服务端托管上限修复：在 `tasks/dungeon/repeat.py` 按步长放宽服务端托管配置上限（普通 `50` / 异界 `100`）与计数器 OCR 安全上界（普通 `100` / 异界 `200`），解决 `2/74` 等高上限讨伐异界计数器被 `<= 50` 误拒导致 30s 超时的问题，并补齐单测。

## 相关文档

- 使用与二开指南：[docs/guide.md](guide.md)
- 上游同步脚本：[scripts/sync_upstream.py](../scripts/sync_upstream.py)
- 统一验证脚本：[scripts/verify.py](../scripts/verify.py)
- 项目级 Agent 规则：[AGENTS.md](../AGENTS.md)
