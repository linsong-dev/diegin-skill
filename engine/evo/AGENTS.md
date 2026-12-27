# engine/evo 权威边界（模块专属指令）

> 作用域：`engine/evo/` 全部源码与规则资产。本文件就近约束核心进化引擎；根 AGENTS.md 仍是全域预检规则，两者不冲突，冲突时以根 AGENTS.md 的裁决律/去伪存真为准。

## 1. 规则库 / Shalou 一致性（不可破坏）

- 规则与模式写入后必须保持**双库一致**：`engine/evo/rules/*.json` 与 Shalou 记忆库（264=264 基线）同步，禁止只写一边。
- 全量同步（`_shalou_sync_all`）为**单向归档保护**：旧进程内存覆盖不得复活已归档单元；只允许新增/修改 active 与 staging。
- 归档（archived）单元默认不再注入 pre_check 上下文；如需复活必须走 `_force_reopen` 人工入口（见 §3）。
- 每次规则/模式变更后运行 `diegin_self_check.py`（13 项）确认 `dual_store_consistent` 与 `shalou_rule_units == json_rules`。

## 2. 触发器表达式约束（安全求值器）

- 裸字段引用会被 BareWordToConstant 转字符串常量导致恒 False → 禁止使用上下文不存在的字段名（如 `shell_type`、`op`、`file_write`）。
- `op_contains` 参数是**字面 token**（非字段引用），字段白名单为：`domain`、`error_type`、`op_contains`、`prechecked`；字段名撞名禁止。
- NOT 标准化：触发器一律写 `NOT IN` / `NOT`，求值器自动归一为 `not in` / `not`，不得混用大小写变体。
- 提交规则前必须用 `test_all.py` 的 op_contains 用例（命中/不命中/短 token 拒绝/空参数拒绝/撞名拒绝）验证。
- **新增上下文字段必须同时登记**：字段要进 `_BUILTIN_FIELDS` **和** `HOOK_CONTEXT_TEMPLATES`。漏登记不会报错 ——
  `validate_trigger_live` 的 P0 字段审计会把它判为「引用不存在字段 = 永不命中」，并把用到它的规则**自动归档**（实测踩到过：
  active 109→99、archive 205→215，且**无告警提示**）。
- **判定面必须与被判对象匹配**：命令类规则不要对整条命令做子串匹配 —— 注释、here-string 正文、引号内文本、
  乃至 `rg` 搜索该命令名都会命中（拦截理由与被拦行为不对应）。可用 `engine/shell_lex.py`（**单点实现**）产出的
  `cmdlets_invoked`（调用位命令名）或 `cmd_code`（剥离注释/here-string 正文的代码文本）。见 ACC-OPS-019。
- **求值器不得「静默退化」（ACC-OPS-022 元教训）**：`_safe_evaluate` 的 AST 路径是**唯一**正确判定通路。
  一旦它抛异常，`_match_condition` 会落到回退路径，**全库规则同时失真**（实测：`_re` 未定义 ⇒ 16 条规则
  对**任意命令**恒命中，连 `[DGEN] echo ok` 都中；同时 `in cmd_code` 类精确规则静默漏报）。故：
  ① 求值器内只用模块级 `re`（不得依赖已被单点化移走的局部 `import re as _re`）；
  ② 回退路径**一律保守判否 + 留痕**（`_audit_eval_failure`），绝不凭残缺信息拦截；
  ③ `test_all.py::test_rule_eval_no_silent_degradation` 为回归锁 —— 判据是「任意命令不得命中同一组规则」。
- **判定面治理前必须先证明求值通路是活的**：迁移 `in command` → `in cmd_code` 这类收紧，若求值器已死，
  实际效果是把规则**关掉**（漏报）而非收紧（ACC-OPS-020 的迁移即踩此坑）。
- **建议型规则不得阻断**：`action` 首段为 `audit_only` / `suggest` / `建议` / `warn_and_suggest_*` / `remind` 的规则
  一律不参与阻断裁决（`arbiter.resolve` 在 P0 前剔除）—— **命中 ≠ 该阻断**；其正文仍经 `matched_actions`/`inject`
  送达 AI，提示不丢。实测依据：这类规则曾参与 P4「置信度持平」分支胜出即 BLOCK（`rule_ps_stdin_bom_guard` 累计 45 次）。
- **话题词与写入动作须合取**：机制类规则要拦「写入动作」时，话题词子句须与写命令名合取
  （如 `('计划任务' in cmd_code or 'daemon' in cmd_code) and ('set-content' in cmdlets_invoked or ...)`），
  否则任何提及/搜该词的命令都会被拦。

## 3. 人工入口与审计留痕

- `_force_reopen` 是复活 archived 规则/模式的**唯一人工入口**，调用必须写审计日志（`[RULE_ENGINE][AUDIT] _force_reopen pattern=<id> <from_status>-><to_status>`），禁止绕过。
- 一二不过三升级/熔断/override 属于运行态自保护：override 中对应错误类型若在 `strikes_db.json` 已 `fix_status=verified`，自动跳过（72h TTL 残留闭环），不得人为恢复过期 override 阻断。

## 4. 归档护栏

- 删除/归档规则必须保留证据轨迹（pre_ 备份文件或归档记录），禁止静默删除后无痕。
- 死规则（active 超期零触发）应归档而非删除，归档后重生成索引并同步 Shalou。

## 4.5 自动提取质量门（ACC-QRY-005）

- `_noise_reason`（rule_engine.py）在 auto_sandwich 建模式 / generalize_from_patterns 派生规则 / promote_pattern 提升 三处强制生效：乱码路径、疑似测试样本、只读查询命令一律拒绝自动固化。
- 误伤个案按「人工复核」处理：人工确认后转 source=manual 并更新判定，不静默放行。

## 5. 变更流程

- 修改 `engine/evo/` 任何文件后：`test_all.py`（23 项）→ `diegin_self_check.py`（13 项）→ 全绿后才算完成。
- 运行版为权威，改动先落运行版，再经 `sync.ps1` 同步源码库，最后走 checkpush 审推。
