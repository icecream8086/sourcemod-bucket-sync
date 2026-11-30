# bucket-sync 并发/状态机形式化验证（修复后复跑）

**范围**：`src/extension.cpp` 的 `RunState` 状态机 + `src/base/async.cpp` 的队列/信号量。
**不改 C++**。三件套：TLA+（TLC 穷举）、Lean（远程 `dev-lean`）、Sage/调度枚举。

## 1. 修复前后对照（本文核心）

| # | 缺陷 | 修复 | 修复前验证 | 修复后验证 |
|---|---|---|---|---|
| **F2** | `Clean`/`Prune` 不置忙 ⇒ 与 run 并发 | 新增 `Maintenance` 态，锁内 `Idle→Maintenance`，结束 `FinishRun` 回 `Idle` | TLC `f2` ❌ 违规（29 状态） | ✅ **通过**（33 gen / 12 distinct） |
| **F3** | permit 泄漏（dequeue 失败/丢弃任务不归还） | `try_dequeue` 失败与丢弃分支都 `available_.release()` | TLC `leak` ❌ 违规（26 状态） | ✅ **通过**（33 gen / 11 distinct） |
| **F4** | stop 丢弃任务 ⇒ `FinishRun` 不被调用 ⇒ 卡在 Running/Cancelling | 卸载路径锁内清 token + 回 `Idle`（模型里 `Unload` 原子完成） | TLC `live` ❌ 违规（2129/692） | ✅ **通过**（33 gen / 12 distinct） |
| **F1** | `run_token_.reset()` 未持锁 | 移入 `state_mutex_` | 代码审查 | **仍属内存模型问题，见 §5** |
| **F5** | `Start` 提交失败不清 `run_token_` | 失败时 `run_token_.reset()` | 代码审查 | 已修（模型未覆盖：失败分支不在状态机里） |
| **F6** | `Native_Reload` 忽略 `TrySubmit` 返回值 | 返回真实结果 | 代码审查 | 已修（同上） |

**状态数变小是预期结果**：修复后 `Maintenance` 与 run 互斥，`WorkerMiss` 变成纯 stutter，
可达状态从 2129/692 降到 **33/11–12**——不是覆盖变少，而是**不可达的交错被证明不可达**。

## 2. 三个不依赖修复的结论（修复前后都成立）

| 性质 | 配置 | 结果 |
|---|---|---|
| `AtMostOneRunner` / `RunnerMatchesState` / `QueueBounded` / `PermitBound` | `safety` | ✅ 通过（33 gen / 11 distinct） |
| `NoStarvation`（队列有任务却无 permit） | `starve` | ✅ 通过（33 gen / 12 distinct） |
| 互斥的可达性归纳、Cancel→Finish 活性 | Lean `chain_inv` / `cancel_then_finish_idle` | ✅ `rc=0` |

`starve` 在修复前后**都通过**：`try_dequeue` 失败只可能发生在队列空时，因此 permit 泄漏
**不会饿死任务**（只会浪费 permit、把信号量退化成 100 ms 轮询）。这一点修复前就是正确结论。

## 3. 模型边界

| 建模 | 不建模（代码审查/其他工具） |
|---|---|
| `RunState{Idle,Running,Cancelling,Maintenance}` 转移 | `state_mutex_` 的真实互斥语义 |
| 有界队列长度、permit 计数 | 真实内存模型 / 数据竞争（**F1**） |
| 任务种类（`run`/`clean`）与执行计数 | `ChunkPool` 的 `unique_ptr` 所有权 |
| `Unload` 原子（stop + 清 token + 回 Idle） | `.part` 原子替换、bitmap 并发写 |

## 4. Lean 定理（8 条，`rc=0`）

| 定理 | 内容 |
|---|---|
| `inv_init` / `inv_preserved` / `chain_inv` | 互斥与队列有界，逐步 + 可达性归纳 |
| `cancel_then_finish_idle` | Cancel 后一跳 `FinishRun` 回 Idle |
| `finish_requires_runner` | 非 Idle 且 `runner=0` 时不存在回到 Idle 的一步 |
| `start_or_keep_running` | 终点 `running` ⇒ 起点是 `Idle` 或已 `running` |
| **`maint_never_running`** | 维护转移（`Idle ⇄ Maintenance`）**永不经过 `Running`**（F2 修复的形式化对应） |
| **`maint_keeps_runner`** | 维护转移不改变 runner 数 |

编译（`client-lean` → podmansh → `dev-lean`，沿用实体仓链路）：

```bash
tar czf - BucketSync/StateMachine.lean | sudo -u client-lean env XDG_RUNTIME_DIR=/run/user/1504 \
  podman exec -i podmansh sh -c 'ssh -F /home/agent/.ssh/config dev-lean \
  "mkdir -p /tmp/bsv && tar xzf - -C /tmp/bsv && cd /workspace/mathlib4 && \
   export LEAN_PATH=\$(lake env printenv LEAN_PATH) && cd /tmp/bsv && lean BucketSync/StateMachine.lean"'
```

TLC 运行（tla2tools 2.19）：

```bash
java -cp /opt/tla/tla2tools.jar tlc2.TLC -deadlock \
  -config BucketSyncState.<safety|f2|leak|starve|live>.cfg BucketSyncState.tla
```

## 5. F1 仍是内存模型问题（建议 TSAN）

TLA/Lean 都不建模 C++ 内存模型，所以 `run_token_` 的 `shared_ptr` 读写即使都在 `state_mutex_`
内，也只能由**代码审查**保证。建议：

1. 在 `build-san` 上加 **TSAN**（`-fsanitize=thread`）跑 `Start`/`Cancel`/`Unload` 交错的
   `tests/test_async.cpp` 场景；
2. 若 TSAN 报 `shared_ptr` 竞争，改为 `std::atomic<std::shared_ptr<CancellationToken>>`
   或把 token 访问全部收敛到一个 `RunContext` 结构里（一个锁一个对象）；
3. `permit` 与 `queue` 的计数一致性同样值得 TSAN/单元测试覆盖（模型只证明了抽象层）。

## 6. 未覆盖项

1. `ChunkPool::TryAcquire` 返回 `nullptr` 的忙等路径；
2. downloader 的 `.part` 保留 / 原子替换 / bitmap 并发写（需文件系统 + 崩溃模型）；
3. `config_mutex_` 与 `state_mutex_` 的加锁顺序（未见反序，但未形式化）；
4. `Start` 提交失败分支（F5）——模型只覆盖成功路径；
5. Apalache 未运行：修复后状态空间只有 33 个生成状态，TLC 穷举已充分。

## 7. 读写动作级模型（`verify/tla/BucketSyncLocks.tla`）

把共享状态的每次读/写提升成**显式动作**，并区分"持锁原子"与"未持锁分步"。用 `BUGGY` 常量
打开/关闭修复前的分步写法，**fixed 必须通过、buggy 必须被抓到**（后者是模型的灵敏度自检）。

### 7.1 共享状态读写访问表

| 变量 | 位置 | 锁 / 原子 | 动作（模型里） | 结果 |
|---|---|---|---|---|
| `state_` | `extension.cpp` Start:137-165 / Cancel:178-186 / Finish:188-191 / Clean:114-133 / Prune:242 / Unload:96-98 | `state_mutex_` | `Start` / `CancelLocked` / `FinishRun` / `Clean` / `MaintDone` / `Unload`（均原子） | ✅ 覆盖 |
| `run_token_` | Start:148(assign) / Cancel:181-182(read+use) / Unload:93(reset) | `state_mutex_`（F1 修复后） | `Start` / `CancelLocked` / `Unload` | ✅ 覆盖 |
| `run_token_`（**未持锁变体**） | 修复前 Unload:93 | 无 | `UnloadUnlocked`（仅 `BUGGY`） | ❌ 可产生 stale cancel（模型可检出） |
| `config_` | `TakeConfig` / `LoadConfigSync`（`config_mutex_`） | `config_mutex_` | `PublishAtomic`（整体发布） | ✅ 覆盖 |
| `config_`（**分步发布变体**） | 假设场景：先 size 后 data | 无 | `PublishSize` / `PublishData` / `ReadConfig`（仅 `BUGGY`） | ❌ 检出 `NoTornConfig` 违规 |
| `last_error_` | `extension.cpp:268`(read) / `:327`(write) | `log_mutex_` | 未单独建模（见 §9） | ⚠️ 审查为覆盖 |
| `queue_` / `available_` / `stop_` / `token_` | `async.cpp:157-196` | 无锁，靠 `ConcurrentQueue` + 信号量 | 上一版 `BucketSyncState.tla`（`WorkerTake/WorkerMiss/WorkerDrop`） | ✅ 覆盖 |
| `free_`（`ChunkPool`） | `async.cpp:33-52` | `mutex_` | 未建模（`unique_ptr` 保证不泄漏，见 §9） | ⚠️ 未覆盖 |
| `ProgressTracker` 原子字段 | `include/bucket_sync/progress.h` | atomic | 未建模（只建模原子读/写、不建模内存序） | ⚠️ 抽象掉 |
| `.part` / bitmap | `downloader.cpp` | 无（靠 rename 语义） | 未建模（需文件系统模型） | ⚠️ 未覆盖 |

### 7.2 灵敏度**隔离**实验（每个配置只注入一类缺陷、只查一个不变量）

`BUGGY \in {"NONE","TORN","STALE","UNLOCKED"}`；隔离后每个缺陷都有独立的检出证据，
不会出现"先撞 A 导致 B 的通过无证明力"的问题。

| 配置 | `BUGGY` | 注入的缺陷 | 检查的不变量 | 状态数 | 结果 |
|---|---|---|---|---|---|
| `BucketSyncLocks.none` | `NONE` | 无（修复后的代码） | 全部 5 条 | **85 gen / 24 distinct** | ✅ 通过 |
| `BucketSyncLocks.torn` | `TORN` | `config_` 分裂发布（先 size 后 data） | `NoTornConfig` | 32 / 16 | ❌ **违规**（检出） |
| `BucketSyncLocks.stale` | `STALE` | `Cancel` 拆 read→apply，中间 `Unload` 清 token | `NoStaleCancel` | 68 / 29 | ❌ **违规**（检出） |
| `BucketSyncLocks.unlocked` | `UNLOCKED` | 未持锁 `Unload` 清 token | `NoTokenResetDuringRun` | 12 / 10 | ❌ **违规**（检出） |
| `BucketSyncLocks.err` | `UNLOCKED` | `last_error_` 半写（只写 stage 不写 message） | `NoTornError` | 7 / 6 | ❌ **违规**（检出） |

**这才是灵敏度证明**：`stale` 配置下 `NoStaleCancel` **确实违规**（68 状态），说明"`none`
配置通过"不是因为模型看不见 stale cancel，而是锁纪律真的消除了它。同理 `torn`/`unlocked`/`err`
各自在自己的配置里被检出。

**建模修正记录**：`NoTokenResetDuringRun` 初版写成 `tokenId = 0 ⇒ state = "Idle"`，
被 `Clean`（`Idle→Maintenance` 且 token 本就为 0）误判为违规 ⇒ 改为
`state ∈ {"Idle","Maintenance"}`。这是模型 bug，不是代码 bug。

### 7.2b `last_error_` 的读写（补进模型）

`extension.cpp:327` 写、`:268` 读，均持 `log_mutex_`。模型里 `ErrWriteLocked`/`ErrReadLocked`
都是**持锁原子**动作，`NoTornError == errStage = 1 ⇒ lastErr = 1` 在 `none` 配置下**通过**；
在 `err` 配置下（注入半写）**违规**——说明模型能检出这类问题。

**结论：`last_error_` 没有新的未加锁访问。** 但若将来把 error 拆成"code + message"两个字段
分别发布，就会退化成 `err` 配置的形态（半写可读），届时需要原子发布或整体替换。
### 7.3 丢失更新（lost update）与"整体发布"

- **lost update 的具体形态**：`Cancel` 读 `run_token_` → `Unload` 重置 → `Cancel` 用到已失效的
  shared_ptr。这是 **F1 的原子性版本**（不涉及内存序）：即使 `shared_ptr` 是原子的，
  "读指针后再解引用"与"reset"交错仍然是悬垂引用。修复后两者都在 `state_mutex_` 内，
  动作合并成 `CancelLocked` / `Unload` 两个原子步 ⇒ 交错被消除。
- **整体发布**：`config_` 只在 `config_mutex_` 内整体替换；读者要么看到旧对象、要么看到新对象，
  不存在"半构造"。模型用 `PublishAtomic` 表示（一次动作同时写 `cfg` 和 `cfgStage`）。

## 8. 新发现的未加锁访问

**没有新的未加锁访问**。逐条核对后，`state_`/`run_token_`/`config_`/`last_error_` 的读写
都落在对应锁内（F1 修复后）；`queue_`/`available_`/`stop_` 是设计上的 lock-free（`ConcurrentQueue`
+ 信号量）。唯一遗留的**非原子读依赖**是 §7.3 的 lost update 形态，已由锁消除。

## 9. 仍然无法建模的边界（不要假装覆盖）

1. **C++ 内存序**：不建模 `acquire/release` 语义、不建模编译器重排；`std::atomic` 的可见性
   只按"原子读/写"抽象；
2. **`shared_ptr` 引用计数的原子性**：模型里 token 是整数 id，不建模控制块竞争；
3. **`ChunkPool::free_`**：`unique_ptr` 保证不重复释放/不泄漏，但"归还到错误池"这类语义错误
   模型不覆盖；
4. **`.part` / bitmap**：需要文件系统 + 崩溃一致性模型；
5. **`last_error_`**：`log_mutex_` 覆盖，但模型未单独建模（低风险，读写在两处、无 read-modify-write）。

## 10. Lean 侧（未改）

Lean 只证"锁覆盖的抽象不变量"（8 条定理，`rc=0`）：互斥、Cancel→Idle 活性、
`FinishRun` 不能凭空发生、维护态永不经过 `Running`。**读写交错不重复在 Lean 里证**——
那是 TLA 模型的工作，重复建模只会增加不一致风险。
