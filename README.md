# 账户证据的独立来源与降级恢复

对账户授权审查的声明（证据）做无状态复核：按独立来源组选证据、按策略事件
重算降级与恢复、用单用途担保补级别差额，并在同等级下选出最少且编号最小的
证据集，同时解释每个无效/未选候选。

## 目录结构

```
account_review/
  model.py     不可变记录：Evidence / PolicyEvent / Guarantee，级别与原因代码
  engine.py    无状态复核引擎：重算级别、重算担保范围、子集枚举选优
tests/
  test_account_review.py   16 个用例，含独立朴素枚举器对拍
examples/
  demo.py      端到端可读报告示例
runner.py      python -I -B runner.py 运行全部测试
```

## 判定语义

### 1. 级别与两道独立门槛

级别取整数 0..3：`0 无 / 1 基础 / 2 增强 / 3 强`。授予等级 L 必须**同时**满足：

- **来源门槛（独立来源，单独判定）**：至少使用 L 个不同的 `source_group`，
  同一来源组最多选一条证据。来源缺口**不能**由担保弥补。
- **级别门槛**：入选证据在查询时点的有效级别最小值（下限）达到 L；不足的
  差额可由**至多一张**用途指向本对象、且在查询时点在效的单用途担保补足
  （担保明确覆盖差额 `cover_gap >= 实际差额`）。

取可达到的最高 L；无任何可达正等级时结果为 0。

### 2. 降级与恢复（查询时点重算）

对证据 e 在查询时点 `at`：

1. `e.registered_at > at`：尚未登记，有效级别 0（原因 `not_yet_registered`）。
2. 对每个策略事件 p，当其已生效（`at >= p.effective_at`）、匹配条件命中 e，
   且不处于恢复豁免时，计一次降级；每事件降一级，多事件叠加，最低降到 0
   （触底 0 即失效，原因 `downgraded_to_none`）。
3. **恢复以新证明登记时刻为界**：当 `p.recover_at` 非空时，
   `e.registered_at < p.recover_at` 的旧证明仍受降级影响；
   `e.registered_at >= p.recover_at` 的新证明不再受该事件影响。

时间用单调整数 tick 表示，因此“恢复当天”可精确表达为恢复前、恢复时刻、
恢复后三个 tick；等号归恢复一侧（新证明在恢复时刻登记即不再降级）。

### 3. 单用途担保范围（查询时点重算）

担保 g 对对象 o 在 `at` 可用，当且仅当：

- `g.object_id == o`（否则 `guarantee_wrong_object`，**不得跨对象**）；
- `g.registered_at <= at`（否则 `guarantee_not_yet_registered`）；
- `g.expires_at` 为空或 `at < g.expires_at`（否则 `guarantee_expired`，开区间）。

担保只补级别差额，不增加独立来源组数量。多张可行担保中取编号最小者。

### 4. 同等级下的最优证据集

枚举“每个来源组至多取一条”的全部合法选法，排序键依次为：

1. 等级最高；
2. 入选证据数最少；
3. 证据编号元组字典序最小；
4. 动用担保的编号最小。

未入选候选的解释：同组已选另一条 → `same_source_not_chosen`；其组未被
需要 → `not_needed`。`level_blockers` 逐等级记录更高等级被阻断的原因
（`independence_gap` 或 `guarantee_gap_too_small`），来源缺口优先判定。

### 5. 无状态复核

`recompute_level` 与 `recompute_guarantee_scope` 只读取传入的原始记录，
引擎不缓存任何派生级别；同一查询重复调用结论一致，记录变更后立即反映。

## 上限

账户 ≤ 6、证据 ≤ 12、策略事件 ≤ 5（`model.py` 中常量），超限或编号重复
在 `review()` 入口抛出 `ValueError`。

## 运行

```powershell
python -I -B runner.py            # 全部测试（隔离模式）
python -I -B examples\demo.py     # 可读审查报告
```

测试覆盖：同源多签（同组择优/编号平局）、担保跨对象、恢复当天边界、
可逐子集检查的小案例（独立朴素枚举器对拍 + 逐子集性质）、来源独立缺口、
降级叠加触底、无状态重算、上限与编号唯一性校验。
