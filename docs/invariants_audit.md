# AutoEpicSeven 形式化不变量审计报告

本报告对 AutoEpicSeven（分支 `local-dev`）四大核心子系统的隐式数值、配置契约、并发安全与协议不变量进行形式化梳理与证明，并配套纯标准库可执行验证脚本 [`scripts/verify_invariants.py`](../scripts/verify_invariants.py)。

## 总览与验证状态

| 编号 | 领域 | 不变量摘要 | 结论 | 验证方式 |
| :--- | :--- | :--- | :--- | :--- |
| `I-R1` | `repeat.py` | 步长对齐与预算双边界 $s \le \text{out} \le 50s \land s \mid \text{out}$ | 已验证 | 穷举 + 随机（11,796 用例） |
| `I-R2` | `repeat.py` | OCR 计数器向下取整保序与目标值闭区间对齐 | 已验证 | 数论证明 + 79,071 迁移检查 |
| `I-R3` | `repeat.py` | 快捷按钮路由点击最优性、二阶段终止与 `step <= 0` 守卫 | 已验证 | Lyapunov 证明 + 3,269 轨迹仿真 |
| `I-R4` | `repeat.py` | 体力预算守恒 `reserved + fast == max(stamina, 0)` 与异界零扣体力 | 已验证 | 代数证明 + 1,083 用例（含负 `maximum` 回归） |
| `I-R5` | `repeat.py` | 双上限解耦（配置预算 `50*s` vs OCR 计数 `100*s`）与异界不误拒 | 已验证 | 边界验证（`maximum=74/75/100/150/200` 及 `2200`） |
| `I-C1` | `Combat` 参数 | `args.json` 全部 10 项 `RepeatCombat*` 与运行时默认值双射 | 已验证 | 结构化静态校验 + 运行时回读 |
| `I-C2` | `Combat` 参数 | `REPEAT_SLIDER_GEOMETRY` 档位（`6/3/4`）与选项严格一致及像素边界安全 | 已验证 | 几何公式证明 + 像素包围盒碰撞检测 |
| `I-C3` | `Combat` 参数 | 配置层与运行时校验契约边界（`RepeatCombatLeifCount` 为 `input` 类型） | 已验证 | 契约边界实测与设计取舍记录 |
| `I-A1` | `local_api` | 回环绑定、代理头拒绝、`Host` 校验与常量时间 `hmac.compare_digest` | 已验证（`A-OPEN-1` 已修） | 实时 HTTP 探针 + AST 检查 |
| `I-A2` | `local_api` | 全局锁偏序 `_RUN_LOCK -> _CONFIG_LOCK` 无环（无死锁） | 已验证 | AST 调用图锁边抽取 + 3 色 DFS 判环 |
| `I-A3` | `local_api` | 原子读写、空嵌套拒绝、预校验先于 `mgr.stop()`、幂等性 | 已验证 | 24 并发读写压测 + 隔离临时实例验证 |
| `I-A4` | `local_api` | `client.run_task(updates={})` 透传一致与 `parse_kv_pairs` 保真 | 已验证 | 实时 HTTP 端到端回归 + 边界解析 |
| `I-A5` | `local_api` | 路径穿越防护、请求体类型/1 MiB 上限与日志 `[1, 500]` 钳制 | 已验证（`A-OPEN-2` 已修） | 恶意输入探针 + 尾行读取测试 |
| `I-A6` | `local_api` | 进程冲突与停机超时 Fail-Closed（绝不假报启动或写脏配置） | 已验证 | 卡死进程替身状态机验证 |
| `I-M1` | `aes_mcp` | 通知静默、非 dict `params` 报 `-32602`、工具类型错结构化 `isError=True` | 已验证（`A-OPEN-2` 已修） | JSON-RPC 流测试 + 异常类型矩阵 |
| `I-M2` | `aes_mcp` | `aes_mcp`/`aesctl`/`client`/`cli` 零 `module.logger` 导入与 stdio 零污染 | 已验证 | 静态 AST 导入审计 + 洁净子进程 0 字节输出 |

> **审计新发现的 2 项真实反例均已修复并经 `--strict` 18/18 回归通过**：
> - `A-OPEN-1`（已修复）：`_extract_host` 已改为严格正则 `^(127\.0\.0\.1|localhost|\[::1\])(?::(\d{1,5}))?$` 并校验端口 `1..65535`，畸形 `Host: [::1]evil.com` 与 `Host: 127.0.0.1:notaport` 均返回 `403 Forbidden`。
> - `A-OPEN-2`（已修复）：在 `module/local_api/client.py` 新增共享严格 `require_bool`，并在 `server.py` 与 `mcp_server.py` 全部布尔控制参数启用；字符串 `"false"` 等非原生 `bool` 均被拒绝（HTTP `400` / MCP `isError=True`），不再误触发全停机或抢占中断。

---

## 一、`repeat.py` 与 `prepare.py` 数值与状态机不变量

涉及源码：`tasks/dungeon/repeat.py`、`tasks/dungeon/prepare.py`、`tasks/dungeon/burnout.py:14`（`SERVER_REPEAT_LEIF_STAMINA = 80`）。

核心常量定义（`tasks/dungeon/repeat.py:101-102, 180-189`）：
- `SERVER_REPEAT_LEIF_MAX = 50`
- `SERVER_REPEAT_COUNTER_MAX_PER_STEP = 100`
- 步长 $s = \text{\_repeat\_leif\_step}() \in \{1, 2\}$：仅当 `_dungeon_domain() == "Hunt"` 且 `_combat_grade() == "Dimensional"` 时 $s = 2$，其余副本 $s = 1$。
- 配置预算上限：$\text{\_repeat\_leif\_budget\_max}() = 50s$。
- OCR 计数器上限：$\text{\_repeat\_leif\_counter\_max}() = 100s$。

### `I-R1` 步长对齐与预算双边界定理

**源码位置**：`tasks/dungeon/repeat.py:191-204`（`_repeat_combat_leif_count`）、`tasks/dungeon/prepare.py:69-84`（`_sanitize_combat_count`）。

**定理**：对任意正整数步长 $s \ge 1$ 及任意可由 `int()` 转换或触发 `(TypeError, ValueError)` 的配置值 $v$，输出 $\text{out} = \lfloor \max(\text{count}, s) / s \rfloor \cdot s$ 恒满足：
$$s \le \text{out} \le 50s \quad \land \quad s \mid \text{out}$$

**证明**：
1. `_sanitize_combat_count(v, default=1, max_value=50s)` 处理三种分支：
   - `int(v)` 抛出 `TypeError` 或 `ValueError`：返回 $\text{count} = 1 \in [1, 50s]$；
   - `int(v) <= 0`：钳制为 $\text{count} = 1 \in [1, 50s]$；
   - `int(v) > 50s`：钳制为 $\text{count} = 50s \in [1, 50s]$；
   - 其余情况保持原整数，仍有 $1 \le \text{count} \le 50s$。
2. 因 $s \ge 1$ 且 $s \le 50s$，记 $u = \max(\text{count}, s)$，必有 $s \le u \le 50s$。
3. 对正整数 $s$ 做整数下取整除法，得 $1 = \lfloor s/s \rfloor \le \lfloor u/s \rfloor \le \lfloor 50s/s \rfloor = 50$。
4. 两边同乘 $s > 0$，即得 $s \le \text{out} \le 50s$，且 $\text{out}$ 为 $s$ 的整数倍（$s \mid \text{out}$）。
5. 特别地，当 $s = 2$（讨伐异界）且配置值为奇数 $2k+1 \in [3, 99]$ 时，$\text{out} = 2k < 2k+1$，严格向下取整，绝不会超出用户预算多消耗 1 组（2 叶子）。$\square$

*边界备注*：JSON 配置不包含非有限浮点；若内存被直接篡改为 `float("inf")`，`int(v)` 会抛出未被 `(TypeError, ValueError)` 捕获的 `OverflowError`，属非 JSON 输入边界。

### `I-R2` 计数器向下取整保序定理

**源码位置**：`tasks/dungeon/repeat.py:419-436`（`_ensure_repeat_leif_count`）。

**前置守卫**（`repeat.py:422-426`）：OCR 返回 `(current, maximum)` 记为 $(c, m)$，仅当满足
$$s \le c \le m \le 100s \quad \land \quad s \mid c$$
时继续执行；否则直接 `return False` 且不触发任何点击。

**定理**：在上述前置条件下，令 $m' = \lfloor m / s \rfloor \cdot s$，$\text{target} = \lfloor \min(\max(\text{requested}, s), m') / s \rfloor \cdot s$（对任意 $\text{requested} \in \mathbb{Z}$），必有：
1. $s \le c \le m' \le m \le 100s$ 且 $s \mid m'$；
2. $s \le \text{target} \le m'$ 且 $s \mid \text{target}$。

**数论证明**：
1. 由 $s \mid c$ 且 $c \ge s > 0$，存在整数 $k \ge 1$ 使 $c = ks$。
2. 因 $ks = c \le m$ 且 $s > 0$，两边除以 $s$ 得 $k \le m / s$。
3. 因为 $k \in \mathbb{Z}$，根据下取整定义必有 $k \le \lfloor m / s \rfloor$。
4. 两边同乘 $s > 0$，得 $c = ks \le \lfloor m / s \rfloor s = m' \le m \le 100s$；又因 $s \le c$，故 $s \le c \le m'$ 且 $s \mid m'$。
5. 对任意整数 $\text{requested}$，因 $s \le m'$，记 $x = \min(\max(\text{requested}, s), m')$，恒有 $s \le x \le m'$。
6. 令 $m' = q s$（$q \in \mathbb{Z}_{\ge 1}$），则 $1 \le \lfloor x / s \rfloor \le \lfloor q s / s \rfloor = q$，乘以 $s$ 即得 $s \le \text{target} \le m'$ 且 $s \mid \text{target}$。$\square$

### `I-R3` 快捷按钮路由最优性与二阶段终止定理

**源码位置**：`tasks/dungeon/repeat.py:126-140`（`plan_server_repeat_counter_action`）与 `repeat.py:442-462`。

**历史反例已修复**：此前未校验 `step <= 0`，传入 `step=0` 触发 `ZeroDivisionError`，传入 `step < 0` 产生负代价与错误路由。现已在 `repeat.py:133-134` 增加守卫，对 `step <= 0` 显式抛出 `ValueError`。

**定理（最优性、非负性与零振荡二阶段终止）**：在合法对齐域 $s > 0$、$s \le c, t \le m$、$s \mid c, t, m$ 下：
1. 三条路由代价均为精确非负整数：
   - $C_{\text{adjust}}(c) = |t - c| / s \ge 0$
   - $C_{\text{min}} = 1 + (t - s) / s = t / s \ge 1$
   - $C_{\text{max}} = 1 + (m - t) / s \ge 1$
2. `min(costs, key=costs.get)` 选中全局点击数最小路由；且按字典插入顺序 `("adjust", "minimum", "maximum")` 打破平局，即仅当快捷按钮**严格少于**直调步数时才会选择 `"minimum"` 或 `"maximum"`。
3. **二阶段终止（Lyapunov 势函数证明）**：定义势函数
   $$\Phi(c) = \min\bigl(C_{\text{adjust}}(c),\; C_{\text{min}},\; C_{\text{max}}\bigr) \in \mathbb{Z}_{\ge 0}$$
   - 若 $c = t$：`_ensure_repeat_leif_count` 在 `repeat.py:433` 立即返回 `True`（0 次点击）。
   - 若选 `"adjust"`：执行 `multi_click(+/-, n=|t-c|/s)`，一次批次直接跃迁 $c \to t$，$\Phi(t) = 0$ 终止。
   - 若选 `"minimum"`：由严格最优性必有 $C_{\text{min}} < C_{\text{adjust}}(c)$ 且 $C_{\text{min}} \le C_{\text{max}}$。点击 `MINIMUM` 耗时 1 次使 $c' = s$。新状态下：
     - $C_{\text{adjust}}(s) = (t - s)/s = C_{\text{min}} - 1 < C_{\text{min}} = \Phi(c)$；
     - 显有 $C_{\text{adjust}}(s) < C_{\text{min}}$；且 $C_{\text{adjust}}(s) = C_{\text{min}} - 1 < C_{\text{max}}$（否则 $C_{\text{max}} \le C_{\text{min}} - 1 < C_{\text{min}}$，与选中 `"minimum"` 矛盾）。
     - 故下一帧必定要么 $s = t$ 直接结束，要么选择 `"adjust"` 完成剩余 $(t-s)/s$ 次点击，总点击数恰等于 $C_{\text{min}}$。
   - 若选 `"maximum"`：完全对称，点击 `MAX` 后 $c' = m$，$C_{\text{adjust}}(m) = (m - t)/s = C_{\text{max}} - 1$ 严格小于 $C_{\text{max}}$ 且严格小于 $C_{\text{min}}$（因为平局优先 `"minimum"`，选中 `"maximum"` 必有 $C_{\text{max}} < C_{\text{min}}$），下一帧必直接完成或走 `"adjust"`，总点击数恰等于 $C_{\text{max}}$。
4. 综上，在理想点击语义下绝不发生 `minimum <-> maximum` 振荡，至多 2 个阶段收敛至 $c = t$。$\square$

*调用前提注记*：`plan_server_repeat_counter_action` 假设调用方保证 $s \le c, t \le m$（由 `_ensure_repeat_leif_count` 在调用前通过 `I-R2` 强制建立）。

### `I-R4` 体力预算守恒与异界不扣常规体力不变量

**源码位置**：`tasks/dungeon/repeat.py:105-123, 216-238`。

**历史反例已修复**：`calculate_server_repeat_leif_count(stamina, maximum)` 在传入负 `maximum` 时曾返回负值；现已在 `repeat.py:110` 修复为 `min(max(int(stamina), 0) // 80, max(int(maximum), 0))`，恒满足：
$$0 \le \text{leifs} \le \max(\text{maximum}, 0) \quad \land \quad 80 \cdot \text{leifs} \le \max(\text{stamina}, 0)$$

**守恒定理**：记 $S = \max(\text{int}(\text{stamina}), 0) \ge 0$。
1. 对 `calculate_server_repeat_stamina_budget(stamina, leif_count, prioritize_stamina)`：
   - 当 `prioritize_stamina=False`：返回 $(0, S)$，显然 $0 + S = S$ 且两项非负。
   - 当 `prioritize_stamina=True`：$R = \min(S, \max(\text{int}(\text{leif\_count}), 0) \cdot 80) \in [0, S]$，$F = S - R \in [0, S]$，恒满足 $R + F = S$。
2. 对 `_server_repeat_stamina_budget`（`repeat.py:224-238`）：当 `_repeat_leif_step() == 2`（讨伐异界）时，无条件直接返回 $(0, S)$。既保持体力总量守恒 $0 + S = S$，又保证异界副本（消耗次元核/叶子）**永不按 80 体力/叶子比率预扣常规体力**。
3. 同步地，`_server_repeat_target_leif_count`（`repeat.py:216-222`）在 `step == 2` 时绕过燃尽换算与世界 Boss 体力预留分支，直接返回 `_repeat_combat_leif_count()`。$\square$

### `I-R5` 双上限解耦不变量（预算 `50*step` vs OCR 计数 `100*step`）

**源码位置**：`tasks/dungeon/repeat.py:101-102, 185-189, 422-426`。

**设计语义区分**：
- **配置预算上限 `50 * step`**（`_repeat_leif_budget_max()`）：约束用户可配置的单次托管预算（常规副本 50 叶子；讨伐异界 50 组 = 100 叶子）。
- **OCR 计数器上限 `100 * step`**（`_repeat_leif_counter_max()`）：约束游戏界面 `current/maximum` 分母的合法性验收上界（常规副本 100；讨伐异界 100 组 = 200 叶子），反映账号实际可持有资源上限而非配置预算上限。

**为何必须解耦**：若 OCR 校验错误复用了预算上限 `50` 或 `50 * step`，讨伐异界账号显示 `current/74`、`current/100`、`current/150` 或 `current/200` 时会被判定为非法 OCR 而丢弃，导致托管配置卡死超时。解耦后：
- 异界 `step=2` 下 `maximum ∈ {74, 75, 100, 150, 199, 200}` 全部通过守卫（奇数分母经 `I-R2` 自动下取整为偶数，绝不误拒）；
- 常见漏斜杠 OCR 错读（如 `"2/200"` 识别成 `2200 > 200`）仍被 `maximum <= 200` 严格拦截。

---

## 二、`Combat` 自动整理参数不变量（`I-C1 ~ I-C3`）

### `I-C1` 全部 10 项 `RepeatCombat*` 参数跨层双射

核对 `module/config/argument/args.json:1206-1268`、`module/config/config_generated.py:146-155` 与 `tasks/dungeon/repeat.py` 运行时读取点，10 项参数一一对应且默认值完全一致：

| 参数键（`Combat.Combat.*`） | `args.json` 类型 | 默认值 | 允许选项 `option` | `repeat.py` 读取入口与行号 |
| :--- | :--- | :--- | :--- | :--- |
| `RepeatCombatLeifCount` | `input` | `1` | 无（运行时钳制） | `_repeat_combat_leif_count` (`:191-204`) |
| `RepeatCombatPrioritizeStamina` | `checkbox` | `true` | — | `_repeat_prioritize_stamina` (`:206-209`) |
| `RepeatCombatGearMode` | `select` | `"Extract"` | `["Sell", "Extract"]` (2) | `_repeat_gear_mode` (`:240-247`) |
| `RepeatCombatEquipmentScore` | `select` | `28` | `[22, 24, 26, 28, 30, 32]` (6) | `_repeat_equipment_score` (`:249-250`) |
| `RepeatCombatHeroSpeedFilter` | `checkbox` | `true` | — | `_prepare_repeat_combat` (`:714-724`) |
| `RepeatCombatHeroSpeed` | `select` | `4` | `[2, 3, 4]` (3) | `_repeat_hero_speed` (`:252-253`) |
| `RepeatCombatLegendarySpeedFilter` | `checkbox` | `true` | — | `_prepare_repeat_combat` (`:737-749`) |
| `RepeatCombatLegendarySpeed` | `select` | `4` | `[2, 3, 4, 5]` (4) | `_repeat_legendary_speed` (`:255-256`) |
| `RepeatCombatFlatMainStatExceptSpeed` | `checkbox` | `true` | — | `_prepare_repeat_combat` (`:762-774`) |
| `RepeatCombatExcludeOtherworldLegendary` | `checkbox` | `false` | — | `_prepare_repeat_combat` (`:777-790`) |

### `I-C2` 滑块几何档位一致与像素防误触证明

**源码位置**：`tasks/dungeon/repeat.py:171-175, 348-366`、`tasks/dungeon/assets/assets_dungeon_repeat_gear.py:6-155`。

1. **档位数严格一一对应**：
   - `equipment_score`: `REPEAT_SLIDER_GEOMETRY` 档位 = **6** == `len([22, 24, 26, 28, 30, 32])`；
   - `hero_speed`: `REPEAT_SLIDER_GEOMETRY` 档位 = **3** == `len([2, 3, 4])`；
   - `legendary_speed`: `REPEAT_SLIDER_GEOMETRY` 档位 = **4** == `len([2, 3, 4, 5])`；
   - `RepeatCombatGearMode`: `_repeat_gear_mode()` 白名单 `("Sell", "Extract")` == `args.json` `option`。
2. **端点精确与严格单调证明**：对 `count` $n \ge 2$，记 $d = n - 1 \ge 1$，`_repeat_slider_points` 计算
   $$x_i = \text{start} + \left\lfloor \frac{(\text{end} - \text{start}) \cdot i + \lfloor d/2 \rfloor}{d} \right\rfloor,\quad i \in \{0,\dots,n-1\}$$
   - 当 $i = 0$：因 $0 \le \lfloor d/2 \rfloor < d$，得 $x_0 = \text{start}$；
   - 当 $i = d$：得 $x_d = \text{start} + (\text{end} - \text{start}) + \lfloor \lfloor d/2 \rfloor / d \rfloor = \text{end}$；
   - 经资源坐标实测：三条轨道宽度分别为 `583px / 135px / 135px` 均远大于 $d$，故 $x_0 < x_1 < \dots < x_{n-1}$ 严格单调；所有 `5×5` 点击框 `(x-2, cy-2, x+3, cy+3)` 严格落在 `slider.area` 内，且与左侧筛选复选框 `HERO_SPEED_FILTER_ON/OFF`（`x2 <= 330 < 418`）和 `LEGENDARY_SPEED_FILTER_ON/OFF`（`x2 <= 687 < 775`）零重叠，绝不误触筛选开关。$\square$

### `I-C3` 配置层与运行时校验契约边界（设计取舍记录）

1. **`select` 与 `checkbox` 项（双层防线）**：
   - 通过 `local_api` 写入时，`_coerce_value`（`module/local_api/server.py:162-200`）强校验布尔格式与 `coerced in options`，非法值（如 `RepeatCombatEquipmentScore=29`）返回 `400` 拒绝入盘；
   - 若配置文件被外部手工篡改：`_repeat_gear_mode` 降级至 `"Extract"`；`_repeat_setting_int` 非整型降级至默认值；若为合法整型但不在滑块可选档位，`_ensure_repeat_slider`（`repeat.py:390-395`）扫描 `count * REPEAT_SLIDER_MAX_PASSES` 轮后抛出 `RequestHumanTakeover` 安全停机，无死循环风险；且当对应速度筛选开关为 `False` 时，状态机直接跳过滑块调节（`repeat.py:723, 748`）。
2. **`RepeatCombatLeifCount` 未在配置层设上下界（刻意取舍）**：
   - `args.json:1206-1209` 中该项为 `type="input"` 且无 `option`/`min`/`max` 元数据。配置层仅校验其可转为整数（拒绝 `"abc"` / `True` / `1.5`），**允许写入 `<= 0` 或 `> 100`（如 `-5`、`0`、`150`）**。
   - **取舍原因**：合法上限 `50 * step` 取决于运行时选定的副本与难度（普通 `50` vs 讨伐异界 `100`），静态单字段 schema 无法脱离 `Combat_Dungeon` / `Combat_Grade` 决定固定上界。
   - **安全兜底**：运行时 `_repeat_combat_leif_count()` 经 `_sanitize_combat_count` 与步长向下取整保证 `I-R1` 恒成立，写入越界整数不会引发运行时越界或超买。

---

## 三、`local_api` 并发、原子性与安全不变量（`I-A1 ~ I-A6`）

涉及源码：`module/local_api/server.py`、`module/local_api/client.py`、`deploy/Windows/atomic.py`。

### `I-A1` 回环隔离、代理头拒绝、Host 校验与常量时间 Token 鉴权

**源码位置**：`module/local_api/server.py:40-42, 402-404, 427-441, 509-514`。

- **绑定隔离**：`LocalApiServer.__init__` 仅允许 `host in {"127.0.0.1", "localhost", "::1"}` 且拒绝空 Token。
- **代理头拒绝**：`_check_auth` 对任意命中 `_PROXY_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP", "Forwarded")` 的请求直接返回 `403`（此前 `X-Forwarded-Host` 绕过反例已修复）。
- **Host 校验**：空/缺失 `Host` 与外部域名 `Host`（如 `evil.example:22670`）返回 `403`（此前空 `Host` 放行反例已修复）；`127.0.0.1`、`localhost`、`[::1]:port` 放行。
- **常量时间 Token 校验**：使用 `hmac.compare_digest(auth[7:].strip(), expected)` 防时序侧信道；缺失或错误 Bearer Token 返回 `401`。
- **遗留开放边界**：见下文 `A-OPEN-1`（`_extract_host` 端口尾缀畸形绕过）。

### `I-A2` 全局锁偏序与无死锁定理

**源码位置**：`module/local_api/server.py:46, 62, 67, 80, 91, 223, 322, 554, 571`、`module/local_api/client.py:106, 137`。

枚举服务端全部 4 把全局锁及其嵌套关系（经 `verify_invariants.py` AST 静态抽取核实）：
1. `_CACHE_LOCK`：仅包裹 `_META_CACHE` / `_RUNNABLE_CACHE` 的纯内存读写，内部零函数调用，为**叶锁**；`get_runnable_task_names` 中 `_load_meta()` 调用在锁外（`server.py:87`）。
2. `_CONFIG_LOCK`：仅在 `_apply_prepared_updates`（`server.py:223`）获取，内部仅做文件原子读写与 `deep_set`，不获取其他锁，为**叶锁**。
3. `_RUN_LOCK`：仅在 `run_task_action`（`server.py:322`）获取；`_prepare_config_updates` 与 `_load_meta` 在获取 `_RUN_LOCK` **之前**执行（`server.py:321`）；持锁期间仅调用 `_apply_prepared_updates` 获取 `_CONFIG_LOCK`。
4. `_SERVER_LOCK`：仅包裹 `start_local_api` / `stop_local_api`，HTTP Handler 永不获取 `_SERVER_LOCK`（`stop_local_api` 内 `shutdown()` 等待在途请求结束，形成单向等待边 `_SERVER_LOCK -> {Handler 锁}`，无回边）。
5. 客户端 `LocalApiClient._lock` 仅序列化单实例 HTTP 连接复用，内部仅调用无锁 `self.close()`。

**结论**：全局锁获取与等待图严格为有向无环图（唯一直接锁嵌套边 `_RUN_LOCK -> _CONFIG_LOCK`），按 Coffman 循环等待必要条件，**绝无死锁**。$\square$

*设计边界说明*：`stop_task_action`（`server.py:338-351`）刻意不获取 `_RUN_LOCK`，以避免停机指令被 `replace_running=True` 的 5 秒停机轮询阻塞；因此在极窄窗口下并发调用 `stop` 与 `run` 不互斥，属响应性优先的工程取舍。

### `I-A3` 配置更新原子性、预校验先行与幂等性

**源码位置**：`module/local_api/server.py:137-230, 310-335`、`deploy/Windows/atomic.py:261-278, 374-402`。

- **Windows 并发读写修复**：写路径走 `atomic_write`（随机 `.tmp` + `flush` + `os.fsync` + `os.replace` 指数退避重试 5 次），读路径 `_read_config_raw` 改用 `atomic_read_text`（遇 Windows 并发替换 `PermissionError` 自动退避重试 5 次），修复了 Windows 并发读抛 `PermissionError` 的历史反例，保证读者只见完整旧版或完整新版 JSON，无半写撕裂。
- **空嵌套与非法键预拒绝**：`_flatten_updates` 在 `server.py:151-152` 显式拒绝空嵌套字典（如 `{"Combat": {}}` 历史反例已修复）；整批 `updates` 全部通过 `_prepare_config_updates` 后才持 `_CONFIG_LOCK` 落盘，保证 All-or-Nothing。
- **失败不中断运行中任务**：`run_task_action` 在进入 `with _RUN_LOCK:` 和调用 `mgr.stop()` 之前完成任务合法性校验与 `_prepare_config_updates`（`server.py:316-321`），非法 `updates` 绝不误停运行中实例。
- **幂等性**：对同一组有效 `updates` 连续执行多次，磁盘 JSON 内容与返回 `updated` 字典完全一致。

### `I-A4` `client.py` `run_task(updates={})` 透传一致性

**源码位置**：`module/local_api/client.py:67-92, 183-187`。

- **历史反例已修复**：`LocalApiClient.run_task` 现使用 `if updates is not None: body["updates"] = updates`（`client.py:185-186`），不再用真值判断丢弃空字典 `{}`，确保 `client.run_task("Episode", updates={})` 与直接 HTTP `POST /api/v1/run {"updates": {}}` 一致返回 `400 Bad Request` 且不启动任务。
- **键值解析保真**：`parse_kv_pairs` 保留前导零字符串（`"007"`）、非有限字面量（`"nan"`、`"inf"`）及畸形数字（`"--1"`）为 `str`。
- **代理绕过**：基于 `http.client.HTTPConnection` 直连回环地址，不受系统 `HTTP_PROXY` 劫持。

### `I-A5` 路径穿越防护、请求体上限与日志钳制

**源码位置**：`module/local_api/server.py:37, 125-128, 354-370, 389-390, 443-455`。

- `VALID_CONFIG_RE = ^[A-Za-z0-9_-]{1,64}$` 叠加实例白名单 `_list_instances()`，彻底拦截 `../deploy`、`..\deploy`、超长或含空白配置名。
- `_read_json_body` 拒绝非 `dict` JSON（`400`）及超过 `1 MiB` 的请求体（`400`）。
- `get_logs_data` 强制 `lines = max(1, min(int(lines), 500))`，既防 OOM 又规避 Python `list[-0:]` 返回全文件陷阱。
- **遗留开放边界**：见下文 `A-OPEN-2`（HTTP `replace_running`/`all` 字符串 `"false"` 布尔误判）。

### `I-A6` 任务停机超时 Fail-Closed 不变量

**源码位置**：`module/local_api/server.py:324-335`。

- 未传 `replace_running=True` 时，若 `mgr.alive` 为真则直接抛出 `RuntimeError`（HTTP `409`），不写配置、不停止原任务。
- 传 `replace_running=True` 且原任务在 5 秒超时后仍 `mgr.alive`，抛出 `RuntimeError`（HTTP `409`），**不落盘 `updates` 且不调用 `mgr.start(task)`**，杜绝双进程脑裂与假报 `started=True`。

---

## 四、`aes_mcp` 协议与类型安全不变量（`I-M1 ~ I-M2`）

### `I-M1` JSON-RPC 2.0 通知静默、参数校验与结构化错误隔离

**源码位置**：`module/local_api/mcp_server.py:48-123`。

- **通知静默与假值 ID 兼容**：`handle_message` 检查 `if msg_id is None: return None`，保证缺失 `id` 或 `id=null` 的通知永不回复；同时 `id=0` 与 `id=""` 正常返回响应。
- **协议级参数校验**：非 `dict` 的 `params`（`[]`、整数、字符串、布尔）统一返回 `-32602`；非法 JSON 行返回 `-32700`；未知方法返回 `-32601`；非对象顶层 JSON 在 `serve()` 中安全忽略不崩溃。
- **工具参数类型错误隔离（历史反例已修复）**：
  - `_call_tool` 对非 `dict` `arguments`（如 `[]`、`"bad"`、`42`）抛出 `TypeError`；
  - `_parse_lines` 显式拒绝 `lines=None`、`lines=True/False`、`lines="50"`、`lines=12.5` 抛出 `TypeError`；
  - `tools/call` 外层统一捕获 `(LocalApiError, ValueError, KeyError, TypeError)` 并封装为 `{"content": [...], "isError": True}`，绝不崩溃为 JSON-RPC `-32603`。
- **遗留开放边界**：见下文 `A-OPEN-2`（MCP 工具布尔参数 `"false"` 误转 `True`）。

### `I-M2` Stdio 通道零污染与零 `module.logger` 依赖不变量

**源码位置**：`aes_mcp.py`、`aesctl.py`、`module/local_api/__init__.py`、`module/local_api/client.py`、`module/local_api/cli.py`、`module/local_api/mcp_server.py`。

- 原因：`module/logger/logger.py:15` 在导入期执行 `sys.stdout.reconfigure(encoding='utf-8')` 并打印 `START` 横幅，一旦被 MCP 进程导入将直接破坏 stdio JSON-RPC 帧边界。
- 经静态 AST 导入树校验与洁净子进程实测：上述 6 个文件仅依赖 Python 标准库及包内纯标准库模块，导入全部入口后 `'module.logger' not in sys.modules`、`'module.local_api.server' not in sys.modules`，且 `stdout == ""`、`stderr == ""`。

---

## 五、本次审计新发现的反例与修复闭环（已全部修复并验证）

### `A-OPEN-1`（已修复）：`_extract_host` 未校验端口尾缀，放行畸形 `Host` 头

- **原问题**：`_extract_host` 仅按 `]` 或 `:` 截断，未校验端口尾缀，导致 `Host: [::1]evil.com` / `Host: 127.0.0.1:notaport` 命中 `_LOOPBACK_HDR_HOSTS` 返回 `200 OK`。
- **修复实现**：`module/local_api/server.py` 引入 `_HOST_HDR_RE = re.compile(r"^(127\.0\.0\.1|localhost|\[::1\])(?::(\d{1,5}))?$")`，并校验端口范围 `1 <= port <= 65535`，非法尾缀返回 `""` -> `403 Forbidden`。
- **回归结果**：`scripts/verify_invariants.py --strict` 中 `A-OPEN-1` `PASS`。

### `A-OPEN-2`（已修复）：HTTP 与 MCP 布尔控制参数使用 `bool(...)` 导致字符串 `"false"` 触发破坏性动作

- **原问题**：`server.py` 与 `mcp_server.py` 对 `replace_running`/`all`/`include_schema`/`fetch` 直接使用 `bool(...)`，Python 下 `bool("false") is True`，导致 `aes_stop(config="cfg_a", all="false")` 误停全部实例。
- **修复实现**：`module/local_api/client.py` 新增严格 `require_bool(args, key, default)`（仅接受 `None` 或原生 `bool`，拒绝 `str`/`int` 等并抛 `TypeError` -> HTTP `400` / MCP `isError=True`），并在 `server.py` 与 `mcp_server.py` 全量替换。
- **回归结果**：`scripts/verify_invariants.py --strict` 中 `A-OPEN-2` `PASS`（总计 `18/18 invariants passed`）。

---

## 六、可执行验证命令

```powershell
# 运行全部 18 条形式化不变量（含 A-OPEN-1 / A-OPEN-2 严格回归，退出码 0）
.\.venv\Scripts\python.exe scripts\verify_invariants.py --strict

# 静态代码与类型检查
.\.venv\Scripts\ruff.exe check scripts/verify_invariants.py
.\.venv\Scripts\ty.exe check scripts/verify_invariants.py
```
