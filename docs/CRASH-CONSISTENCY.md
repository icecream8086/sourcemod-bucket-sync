# 下载/断点/崩溃一致性：TLA+ 模型与结论

**范围**：`src/base/downloader.cpp` 的 `.part` / `.part.bitmap` / `.part.sha256` / `rename` 协议。
**不改 C++**。模型：`verify/tla/BucketSyncCrash.tla`（5 个 cfg）。**不含并发状态机**（那是
`BucketSyncState.tla` / `BucketSyncLocks.tla`）。

## 1. 被建模的状态（NCHUNK=2，逐 chunk）

| 变量 | 取值 | 含义 |
|---|---|---|
| `data[c]` | `none` / `full` | `.part` 里该 chunk 的数据 |
| `dig[c]` | `none` / `ok` / `corrupt` | `.part.sha256` 里该 chunk 的 32B digest |
| `bit[c]` | `clear` / `set` | `.part.bitmap` 该字节 |
| `target` | `old` / `new` | 目标文件（rename 前/后） |
| `shaOk` | BOOL | 全文件 SHA/VPK 校验通过 |
| `renamedValid` | BOOL | rename 时**所有校验都通过**（历史事实，不会被后续崩溃改写） |
| `crashPoint` | 0/1/2 | 未崩溃 / 已崩溃 / 已恢复 |

写序：**data → digest → bitmap**；完成：`shaOk` → `Rename`。`Crash` 可在任意状态发生
（`crashPoint=0` 时），`Resume` 按实现规则重验。

## 2. 崩溃点清单与结论

| 崩溃点 | 磁盘上的状态 | 恢复行为（实现规则） | 结论 |
|---|---|---|---|
| 数据写一半 | `data=full`（模型不区分半写，见 §6） | 该 chunk 无 digest ⇒ 重下 | ✅ 不会被当作完整 |
| 数据写完、digest 未写 | `data=full, dig=none, bit=clear` | 重下 | ✅ |
| digest 写一半 / 截断 | `dig=corrupt` | 与 bitmap 不一致 ⇒ 重下 | ✅ |
| digest 写完、bitmap 未置位 | `dig=ok, bit=clear` | 扫 digest + 重验 data，重建 bitmap | ✅ 安全且不丢进度 |
| bitmap 置位前后 | 见 §3 灵敏度 | 置位要求 `data=full ∧ dig=ok` | ✅ 顺序保证 |
| fsync 前后 | 模型假设"写即持久"，`LOSE_WRITE` 模拟丢写 | 丢写 ⇒ 重下 | ✅ 通过（`lose` 配置） |
| 完成（shaOk）后、rename 前 | `target=old`，`.part` 完整 | 下次 `fsync`+校验后 rename | ✅ 旧 target 保留 |
| rename 之后 | `target=new`，sidecar 可能残留 | 不得再动 target | ✅ `NoHalfTarget` |

## 3. 不变量与结果

| 不变量 | 含义 |
|---|---|
| `RenameRequiresValid` | `target=new` ⇒ rename 时**所有校验都通过**（用 `renamedValid` 记录历史，不随后续崩溃失效） |
| `ResumeOnlyVerified` | 恢复时被保留的 chunk 必须通过 digest 重验（不信任 bitmap） |
| `NoUnverifiedKeep` | `kept` 里的每个 chunk 都满足 `dig=ok ∧ data=full` |
| `NoHalfTarget` | `target ∈ {old,new}`，不存在半新半旧 |
| `NoWastedRedownload` | digest 有效 + data 完整的 chunk 未被重下（进度不丢） |

| 配置 | `FAULT` | 检查 | 状态数 | 结果 |
|---|---|---|---|---|
| `BucketSyncCrash.all` | `OK`（**含 digest 重建 bitmap**） | 全部 5 条 | **487 gen / 80 distinct** | ✅ 通过 |
| `BucketSyncCrash.norebuild` | `NO_REBUILD`（**修复前**的恢复行为） | `NoWastedRedownload` | 396 / 69 | ❌ **违规（灵敏度）** |
| `BucketSyncCrash.lose` | `LOSE_WRITE`（崩溃丢最后一次写） | `NoWastedRedownload` / `NoUnverifiedKeep` | 587 / 88 | ✅ **通过** |
| `BucketSyncCrash.trust` | `TRUST_BITMAP`（恢复信任 bitmap） | `NoUnverifiedKeep` | 159 / 49 | ❌ **违规（灵敏度）** |
| `BucketSyncCrash.early` | `EARLY_RENAME`（未校验就 rename） | `RenameRequiresValid` | 26 / 16 | ❌ **违规（灵敏度）** |
| `BucketSyncCrash.corrupt` | `CORRUPT_DIGEST`（digest 截断/magic 错） | `NoUnverifiedKeep` / `ResumeOnlyVerified` | 109 / 27 | ✅ **通过** |

**读法**：

- `lose` 与 `corrupt` **通过**是实质结论：丢写和 digest 损坏都不会导致"把坏数据当完整"，
  因为恢复必须重验 digest、失败即重下；
- `trust` 与 `early` **违规**是灵敏度证明：如果实现信任 bitmap（不重验）或提前 rename，
  模型立刻抓到。所以 `all` 的通过不是模型太弱。

## 4. 建模过程中修正的三处（都是模型 bug，不是代码 bug）

1. `RenameRequiresValid` 最初写成"当前状态里所有 chunk 都完整"——rename 之后再崩溃
   （丢写/损坏 sidecar）会**假违规**。改成用 `renamedValid` 记录"rename 那一刻"的历史事实。
2. `Crash` 动作漏了 `UNCHANGED <<data, dig, bit, shaOk>>`，TLC 报"未完全指定后继状态"。
3. `TRUST_BITMAP` 一开始不可达（`SetBitmap` 要求 `dig=ok`，没人会制造损坏的 digest）——
   补 `CorruptDigest(c)` 动作，让"bitmap 置位但 digest 损坏"这个真实场景可达。

## 5. 发现的真实缺口

没有发现"实现会破坏正确性"的缺口。两个**性能/一致性**层面的观察：

1. ~~digest 写完但 bitmap 未置位 ⇒ 重下~~ **已修**：恢复现在扫描所有非空 digest，
   重验 data 后重建 bitmap；`test_downloader` 故意丢掉第二个 bitmap bit，仍能跳过已下载 chunk。
2. **rename 后 sidecar 残留**：模型允许 `target=new` 且 `bitmap/digest` 仍在；实现正常完成会删除
   sidecar，若在 rename 与删除之间崩溃则可能残留。恢复不信任残留 sidecar，target 不会被破坏。

## 6. 模型边界（不假装覆盖）

1. **真实磁盘/文件系统语义**：不建模扇区原子性、不建模目录项 fsync、不建模 journal/写屏障；
   `LOSE_WRITE` 只是"最后一个写丢失"的抽象。
2. **半写粒度**：`data[c]` 只有 `none`/`full`，不建模"写了 70% 的 chunk"（§2 第一行据此标注）。
3. **digest 自身完整性**：SHA-256 不建模碰撞，`BSH1` 头的部分写只用 `corrupt` 抽象。
4. **并发恢复**：不建模两个进程同时恢复同一 `.part`（那是 `BucketSyncLocks.tla` 的范围）。
5. **`.vpk` 结构校验**：模型里只有布尔 `shaOk`，不建模 VPK 解析细节。
6. **进程级崩溃 vs 机器掉电**：模型两者同构，未区分。

## 7. Lean / Sage

本轮**未新增 Lean 与 Sage**：崩溃语义的核心是"状态机 + 存在性量化"（任意崩溃点），
TLC 的穷举正好匹配；Lean 证"任意崩溃点"要引入执行序列量词，收益低于 TLA，且
`BucketSync` 已有 8 条并发定理不重复。
