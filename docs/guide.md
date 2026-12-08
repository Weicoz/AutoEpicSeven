# AutoEpicSeven-plus 使用与二次开发指南

仓库：`https://github.com/Weicoz/AutoEpicSeven-plus.git`（上游：`Rea1-ms/AutoEpicSeven`；分支：`master` 镜像上游、`plus` 增强发布主干、`local-dev` 日常开发）。

## 1. 启动 WebUI 与本机控制面

```powershell
Set-Location C:\Users\weico\File\git\AutoEpicSeven
.\.venv\Scripts\python.exe gui.py --host 127.0.0.1 --port 22669
```

- WebUI 地址：`http://127.0.0.1:22669`
- 手机/远程访问（推荐使用 Tailscale 私有加密内网持久化转发，避免第三方 `app.pywebio.online` 502 不稳定）：
  ```powershell
  tailscale serve --bg --tcp=22669 tcp://127.0.0.1:22669
  ```
  启用后通过 `http://<你的Tailscale-IP>:22669` 永久固定访问。
- 本机控制 API：`http://127.0.0.1:22670`（仅本机回环，Bearer Token 存于 `config/backup/local_api.token`）

## 2. CLI（`aesctl.py`）常用命令

```powershell
$py = 'C:\Users\weico\File\git\AutoEpicSeven\.venv\Scripts\python.exe'
& $py C:\Users\weico\File\git\AutoEpicSeven\aesctl.py status
& $py C:\Users\weico\File\git\AutoEpicSeven\aesctl.py tasks --group Tool --schema
& $py C:\Users\weico\File\git\AutoEpicSeven\aesctl.py config get --task Episode
& $py C:\Users\weico\File\git\AutoEpicSeven\aesctl.py config set Episode.Episode.Mode=Side Episode.Episode.MaxStages=0
& $py C:\Users\weico\File\git\AutoEpicSeven\aesctl.py run Episode --replace
& $py C:\Users\weico\File\git\AutoEpicSeven\aesctl.py stop
& $py C:\Users\weico\File\git\AutoEpicSeven\aesctl.py logs --lines 50
& $py C:\Users\weico\File\git\AutoEpicSeven\aesctl.py upstream
```

## 3. MCP 接入（`aes_mcp.py`）

零第三方依赖，直接作为 stdio MCP Server 启动：

```text
command: C:\Users\weico\File\git\AutoEpicSeven\.venv\Scripts\python.exe
args:    ["C:\\Users\\weico\\File\\git\\AutoEpicSeven\\aes_mcp.py"]
```

提供 7 个数据驱动工具：`aes_status`、`aes_list_tasks`、`aes_config`、`aes_run_task`、`aes_stop`、`aes_logs`、`aes_upstream`。

## 4. 检查与同步上游更新（含新特殊活动脚本）

```powershell
# 只读检查上游是否有新提交或新活动脚本（高亮 tasks/activity/ 与 calendar.md）
.\.venv\Scripts\python.exe scripts\sync_upstream.py check

# 安全同步：自动 rebase upstream/master（遇冲突立即 abort 保护现场）→ 跑单测 → 推送 origin
.\.venv\Scripts\python.exe scripts\sync_upstream.py sync --push
```

## 5. 自写新功能与测试

1. 业务代码放独立目录 `tasks/<your_feature>/`；
2. 配置声明写 `module/config/argument/task.yaml`、`argument.yaml` 与 `i18n/zh-CN.json`，运行 `.\.venv\Scripts\python.exe -m module.config.config_updater` 同步生成文件；
3. 在 `aes.py` 的 `AutoEpicSeven` 类增加对应小写下划线方法（API/CLI/MCP 自动发现，无需改控制面代码）；
4. 运行统一验证（遵循 `AGENTS.md` 中的 `weicoz-verify` 验证约定）：
   ```powershell
   # 快检（敏感文件 + AutoUpdate + ty + ruff + 控制面/同步/属性单测 + 18 项严格不变量验证）
   .\.venv\Scripts\python.exe scripts\verify.py --tier quick

   # 全检（含支线/主线/手册/讨伐托管回归；可加 --live 探测运行中控制面，加 --all-offline 跑上游全量离线套件）
   .\.venv\Scripts\python.exe scripts\verify.py --tier full

   # 单独运行随机属性测试与形式化不变量验证
   .\.venv\Scripts\python.exe -m unittest tests.test_local_properties
   .\.venv\Scripts\python.exe scripts\verify_invariants.py --strict
   ```
