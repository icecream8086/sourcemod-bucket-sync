# Target 组事务：幂等性 + 高性能调度（形式化说明）

状态：`verify/tla/BucketSyncTargetGroup.tla`（PlusCal）+ `verify/lean/BucketSync/TargetGroup.lean`，
本机 gate 与远程 TLC/Lean 实际运行。**模型先于实现；当前实现已落地，见
[`docs/TARGET-GROUP-TRANSACTION.md`](../docs/TARGET-GROUP-TRANSACTION.md)。**

## 1. 要解决的问题

旧实现把 `DownloadJob` 定义为“一个 key → 一个 target”，每个 job 独立 publish，
archive manifest 按 target 存。于是同一 target 下多个 key（例如同一目录展开的多个归档）
会互相覆盖：后发布的 job 只写自己的文件，manifest 只记自己，前一个 job 的文件变成
“无主文件”。用户认可的 **Target 组事务** 把“同一 target 的多个 key”当成一个事务：

```
group = (target, [ (key, files(key), source-identity) ... ])
prepare: 每个 key 在自己的 staging 里完成下载/解压/校验
commit : 全部 key 成功后，用整棵 staging 树一次替换 target
```

## 2. 同类模型怎么同时满足“原子 + 幂等 + 高性能”

| 领域 | 做法 | 对本设计的约束 |
|---|---|---|
| 数据库 group commit（如 MySQL binlog group commit / 分布式 GROUP COMMIT） | 把多个事务的刷盘合并成一次 durability 动作，**先 durable 再 visible**；提交点唯一 | 组内所有 key 的 staging 必须先全部 fsync/完成，target 才能发布；发布顺序必须是“durability → visibility” |
| 两阶段提交（2PC / MySQL redo+binlog） | prepare 阶段全部成功才进入 commit；commit 点唯一，恢复时按 commit 点重放/回滚，因此可重试 | 崩溃恢复后要么回滚到旧组，要么重放到完整新组；重试必须收敛到同一结果 |
| 原子目录交换（`rename` / `renameat2(RENAME_EXCHANGE)`） | 一次 syscall 完成命名空间切换，并发读者只会看到完整旧树或完整新树，不会看到“半棵树”[PR14775] | target 的发布必须是一个原子操作；组内文件必须先全部就位 |
| 幂等安装（content-addressed store / 带 journal 的 pack install） | 先检查“已安装且完整”，否则重新 stage；install journal 与内容地址让重复执行安全[packstore, pack_install_journal] | `apply` 的结果必须只由组规范决定（规范状态），而不是“在旧状态上追加” |
| 有界生产者/消费者 + 预取（现有 `SequentialCopy`/`ArchiveSink` 已经这样） | reader 预取、stage 消费、背压保证内存有界 | 组提交必须是“最后一个 stage 完成后”的汇合点；预取不能无限增长 |

结论（本设计采用的三条规则）：

1. **规范状态（canonical state）**：`apply(s, g)` 在组合法时返回 `canonical(g)`，
   与 `s` 无关；非法组确定性拒绝（`s` 不变）。这是幂等的来源。
2. **单点可见**：只有 `staged(g) = keys(g)` 且无失败时才发布 `specFiles(g)`；
   崩溃后只可能是旧状态或 `canonical(g)`。
3. **只信完整状态**：skip 必须同时校验 state 记录与 target 文件集；
   state 落后/超前或被部分修改时重装，不能 skip。

## 3. TLA+ 模型（`BucketSyncTargetGroup.tla`）

抽象：

- `Keys ⊆ {1,2}`、`Owns(k)`：key 拥有的文件；`Overlap` 让两个 key 争同一文件；
- `GroupFiles = UNION {Owns(k)}`：组规范文件集；
- 流水线：`readAhead`（预取）、`staged`（完成 staging）、`failed`；
  `Buffered = |readAhead \ (staged ∪ failed)| ≤ Cap`（有界背压）；
- `publish` 一次把 `visible := GroupFiles`；`stateOwned` 记录 state 清单；
- `prune(k)` 只删 `Owns(k)`；
- `publishes` 计数用于幂等；`skipped` 用于 skip 判定；
- 缺陷开关 1..6（partial publish / state-before-publish / overlap accept /
  append / stale skip / unbounded buffer）；`CrashAt` 固定崩溃点。

不变量（`TARGET-GROUP`）：

| 不变量 | 含义 |
|---|---|
| `TargetAtomic` | 未 prune 时 `visible ∈ {OldVisible, GroupFiles}`：不会看到部分组 |
| `StateImpliesTarget` | `stateOwned = Keys ⇒ visible = GroupFiles`：state 不能领先 target |
| `CrashStateImpliesTarget` | 崩溃后 durable 视图同样成立 |
| `NoDuplicateOwnership` | 需要拒绝的组（重复 key/重叠所有权）必须 `rejected` |
| `IdempotentApply` | `publishes ≤ 1`：重复 apply 不再发布 |
| `NoFalseSkip` | `skipped ⇒ visible = GroupFiles` |
| `PruneOnlyOwned` | prune 后 `visible = GroupFiles \ ⋃{Owns(k) : k∈pruned}` 且 `stateOwned = Keys\pruned` |
| `BufferBounded` | `Buffered ≤ Cap` |
| `GroupPublished`（PROPERTY） | 弱公平 + 无持久失败时 `<>(done ∨ rejected)` |

## 4. Lean 模型（`BucketSync/TargetGroup.lean`）

纯函数抽象：

```
State   = (targetFiles, ownership, records, publishCount)
Group   = (target, [(key, files, digest)])
Valid g = keys 不重复 ∧ 不同 key 的文件两两 disjoint
apply s g = if Valid g then canonical g else s
canonical g = (specFiles g, ownershipOf g, recordsOf g, 1)
applySkip s g = if upToDate s g then s else apply s g
crashState s g after = if after then apply s g else s
```

证明：`apply_idem`（幂等）、`apply_crash_retry`（崩溃后重试收敛）、
`apply_publish_atomic`（合法组发布即完整规范文件集）、`invalid_group_unchanged`
（非法组确定性拒绝）、`apply_ownership_disjoint`（NoDuplicateOwnership）、
`no_false_skip`（skip 只在 target 已是规范状态时发生）。
缺陷反例（存在性定理）：`append_not_idempotent`、`stale_skip_counterexample`、
`duplicate_owner_counterexample`、`partial_not_atomic`。

## 5. 能证明什么 / 不能证明什么

**能证明（结构性，与 MB/s 无关）**：

- 组事务原子可见：不存在“只含部分 key”的可见 target；
- 幂等：相同组重复 apply（含崩溃重试）不改变最终状态、不重复发布；
- 所有权：合法组内同一文件不会有两个 owner；prune 只删该 key 的文件；
- stale state 不会导致 false skip（必须同时匹配 target）；
- 有界流水线：预取缓冲 ≤ Cap（背压）；
- 活性（弱公平、无持久失败）：组最终发布，不会死锁/饥饿。

**不能证明（模型外）**：

- 真实 MB/s、CPU/磁盘/网络带宽、调度器与内核行为；
- “重叠能带来多少加速”——模型只证明**结构上允许重叠**（reader 与 stage 可独立推进，
  `readAhead` 不必等 `staged` 完成），不量化收益；
- 磁盘不是瓶颈这一前提：本设计不依赖它；性能来自流水线重叠与背压，而不是磁盘速度假设；
- 真实 fsync/rename 的崩溃语义（由 `BucketSync.DirFsync` 单独建模）；
- libarchive/网络错误的具体分类与重试策略（`BucketSyncDirectStream` 等覆盖）。

## 6. 设计建议（不改代码）

1. **组事务边界**：把“同 target 的多个 key”显式建模为 group spec，组内 key 列表 +
   每 key 的 source identity；组级别 target 规范（`specFiles`）。
2. **canonical 发布**：target 内容只由组规范决定；不要“在旧 target 上继续追加”。
   建议维护 `target -> {key -> files}` manifest，组发布时整体替换。
3. **state 两段式**：发布（rename/exchange + 目录 fsync）成功后再写 state；
   state 记录组规范摘要（target、keys、每个 key 的 identity/文件集）。
4. **skip 判定**：state 与 target 必须同时匹配（target manifest 逐文件 size/hash），
   任何一个不匹配就重装；不要只看 state 时间戳。
5. **所有权冲突**：组内重复 key 或不同 key 同一相对文件必须**确定性拒绝**
   （或明确“后者覆盖”并写进 manifest 规则）；不要依赖 map 迭代顺序。
6. **并发**：reader 预取与 stage 交错、`Buffered ≤ Cap` 背压；组提交是唯一的汇合点，
   失败/取消时丢弃整组 staging，不留下半组。
7. **重试**：组级重试从组规范重新计算，不依赖上一次执行到哪一步；已完成 staging
   可复用，但必须校验 identity/digest，避免“重用旧 staging”变成 stale publish。

## 7. 参考

- group commit（durability → visibility，合并刷盘）：<https://www.enterprisedb.com/docs/pdfs/pgd/5.7/pgd_v5.7.0_documentation.pdf>
- MySQL redo/binlog 两阶段提交与组提交（提交点唯一、崩溃恢复）：<https://developer.cloud.tencent.cn/article/2663095>
- 原子目录交换（RENAME_EXCHANGE，读者只看到旧树或新树）：<https://github.com/Extra-Chill/homeboy/pull/14775>
- FAT `RENAME_EXCHANGE` 讨论（非日志文件系统上的崩溃语义）：<https://lkml.org/lkml/2022/5/23/792>
- 幂等安装（内容地址 + journal）：<https://pkg.go.dev/go.kenn.io/kit@v0.8.0/packstore>、<https://github.com/HeddleCo/heddle/blob/d0242a9d8d8c82b16d37bccac06834489bd860e7/crates/objects/src/store/fs/pack_install_journal.rs>
- 跨文件系统/数据库的原子性讨论（单一 source of truth）：<https://stackoverflow.com/questions/2525821/how-to-guarantee-atomicity-across-two-databases-the-filesystem-and-your-rdbms>
