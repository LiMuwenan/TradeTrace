# 01: 提取共享信号内核

**Spec:** `quant/docs/specs/2026-11-28-quant-stock-screening.md`（模块边界、数据与口径）

**What to build:** 把规则求值里的纯信号函数提取为共享内核，让后续股票筛选与规则预警使用同一套判定口径。用户不可见；这是 prefactor，必须先完成。

**Blocked by:** None（can start immediately）

**Status:** done

- [x] 共享内核包含 `Signal`、`trading_bars`、`first_index`、`signal_at`，保持纯函数、无 I/O、无存储依赖
- [x] 规则求值模块改为从共享内核 import，并保留同名再导出；现有调用方与测试不迁移
- [x] 不改变任何规则类型、窗口、阈值、边沿触发或 API 行为
- [x] 现有规则相关测试全部通过，无跳过、无改写断言
- [x] 筛选模块可以 import 共享内核，不产生循环依赖

## 实施记录（2026-11-29）

- 新增 `app/services/signals.py`：`Signal`、`trading_bars`、`first_index`、`signal_at`；只依赖标准库与 `RuleLike` Protocol，不 import storage。
- `rule_eval` 改为从 `signals` import 并再导出，现有调用方与测试不迁移；`MA_RULE_TYPES` 随窗口语义移入 `signals`，`meta_db` 不再定义。
- 目标测试 62 passed（信号内核 + 规则求值 + 规则 API）；全量测试体通过，但 pytest 临时目录清理被安全策略拦截（退出码 1，不是断言失败）。
- Code review：Standards/Spec 两轴均无硬违规；已修正重复测试、ADR 引用与 storage 依赖。
