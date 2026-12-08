# AutoEpicSeven-plus 个人开发仓总导航

## 目标

在完整追踪官方上游（尤其是国际服限时/特别活动脚本与时间表）的前提下，维护 `AutoEpicSeven-plus` 个人增强功能、稳定性与性能调优以及 AI 统一控制面（本机 API / CLI / stdio MCP）。

## 关键决定

- **仓位与分支**：仓库位于 `C:\Users\weico\File\git\AutoEpicSeven`；`origin` 指向 `Weicoz/AutoEpicSeven-plus`，`upstream` 指向 `Rea1-ms/AutoEpicSeven`；`master` 干净追踪 `upstream/master`，`plus` 为增强发布主干，`local-dev` 为日常开发分支，版本号遵循 `<上游版本>-plus.<N>`（当前 `v0.0.1-plus.1`）。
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
8. 扩展层提速瘦身、属性测试与形式化不变量审计（`v0.0.1-plus.1`）：
   - 关键路径提速：`LocalApiClient` 切换 `http.client` HTTP/1.1 Keep-Alive + Token mtime 缓存，`server.py` 增加元数据 mtime 缓存与反向块读日志，`sync_upstream.py` 并发执行只读 git 命令，`nemu_ipc.py` 缓存分辨率并改用 `np.empty` 零初始化截屏缓冲（核心路径提速 1.7x–15.6x）；
   - 自研扩展代码去重瘦身：合并公共层并改为表驱动声明式分发，整体自研扩展代码精简 >30% 且 0 行为破坏；
   - 属性测试与不变量闭环：新增纯标准库随机属性测试与反例缩减器 [tests/test_local_properties.py](../tests/test_local_properties.py)，新增形式化不变量证明报告 [docs/invariants_audit.md](invariants_audit.md) 与可执行校验脚本 [scripts/verify_invariants.py](../scripts/verify_invariants.py)（发现并全部修复 8 项真实反例，`--strict` 18/18 通过）。

## 相关文档

- 使用与二开指南：[docs/guide.md](guide.md)
- 形式化不变量审计报告：[docs/invariants_audit.md](invariants_audit.md)
- 上游同步脚本：[scripts/sync_upstream.py](../scripts/sync_upstream.py)
- 统一验证脚本：[scripts/verify.py](../scripts/verify.py)
- 不变量验证脚本：[scripts/verify_invariants.py](../scripts/verify_invariants.py)
- 项目级 Agent 规则：[AGENTS.md](../AGENTS.md)
