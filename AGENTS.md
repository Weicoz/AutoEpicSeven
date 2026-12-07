# AutoEpicSeven（个人开发与运行仓）项目规则

本仓库位于 `C:\Users\weico\File\git\AutoEpicSeven`，是 `Rea1-ms/AutoEpicSeven` 的个人 Fork 与唯一运行/开发目录：
- `origin`：`https://github.com/Weicoz/AutoEpicSeven.git`（个人仓，主开发分支 `local-dev`）
- `upstream`：`https://github.com/Rea1-ms/AutoEpicSeven.git`（官方上游 `master`）

## 核心约束

1. **绝不丢失上游新功能与活动脚本**：
   - `config/deploy.yaml` 保持 `AutoUpdate: false`（防止官方 `git reset --hard` 抹掉本地代码）。
   - 每次开始新开发、活动换期或例行巡检前，先执行：
     ```powershell
     .\.venv\Scripts\python.exe scripts\sync_upstream.py check
     ```
     检查上游是否新增了特殊活动/限时活动脚本（`tasks/activity/`、`tasks/activity/calendar.md`）。
   - 上游有更新时执行 `.\.venv\Scripts\python.exe scripts\sync_upstream.py sync --push`（遇冲突会自动 `rebase --abort` 保护工作区，由 Agent 人工解决冲突并重跑测试后推送）。
2. **最小侵入上游文件**：
   - 新增自研功能放独立目录（如 `tasks/<custom>/`、`module/local_api/`、`scripts/`），尽量少改上游公共文件，保持 `local-dev` 可干净 `rebase upstream/master`。
   - 严禁破坏 `pyproject.toml` / `uv.lock` 中锁定的 `starlette==0.14.2`。
3. **凭据与 `.gitignore` 安全红线**：
   - `config/deploy.yaml`（含 `Webui.Password` 与 `SSHUser`）、`config/backup/local_api.token`、`config/e7_global.json` **严禁入库**。
   - 所有配置备份必须放 `config/backup/`（已被 `.gitignore` 忽略），不得放 `config/` 根目录（`.gitignore` 放行 `!config/deploy.*.yaml` 且不忽略 `.bak-*`）。
4. **AI 调用入口**：
   - 优先使用同进程本机控制 API（`127.0.0.1:22670`，与 WebUI `22669` 物理隔离）及零依赖 CLI `aesctl.py` / stdio MCP `aes_mcp.py`，不要用浏览器脚本模拟点击 WebUI。
5. **维护文档**：
   - 修改功能、配置契约或工作流时，同步更新 `docs/project.md` 与 `docs/guide.md`。
