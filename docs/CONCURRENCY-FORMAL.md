# bucket-sync 并发/状态机形式化验证

**范围**：`src/extension.cpp` 的 `RunState` 状态机 + `src/base/async.cpp` 的队列/信号量/
`ChunkPool`。**不改 C++**。三件套：TLA+（TLC 穷举）、Lean（远程 `dev-lean` 编译）、Sage（调度枚举）。

## 1. 交付物与结果

| 件 | 文件 | 结果 |
|---|---|---|
| TLA+ | `verify/tla/BucketSyncState.tla` + 5 个 `.cfg` | TLC 4 组：见 §3 |
| Lean | `verify/lean/BucketSync/StateMachine.lean`（5 定理） | **`rc=0`**（远程编译通过） |
| Sage | `verify/model/concurrency_sim.sage` | 28 状态 / 56 转移 / 0 违规 |

TLA 运行命令（tla2tools 2.19，容器内）：

```bash
java -cp /opt/tla/tla2tools.jar tlc2.TLC -deadlock \
  -config BucketSyncState.<safety|f2|starve|leak|live>.cfg BucketSyncState.tla
```

Lean 编译（`client-lean` → `dev-lean`，沿用实体仓的 podmansh 链路）：

```bash
tar czf - BucketSync/StateMachine.lean | sudo -u client-lean env XDG_RUNTIME_DIR=/run/user/1504 \
  podman exec -i podmansh sh -c 'ssh -F /home/agent/.ssh/config dev-lean \
  "mkdir -p /tmp/bsv && tar xzf - -C /tmp/bsv && cd /workspace/mathlib4 && \
   export LEAN_PATH=\$(lake env printenv LEAN_PATH) && cd /tmp/bsv && lean BucketSync/StateMachine.lean"'
```

**cslib**：`import Cslib` 在远程/ MCP 环境**可用**（模块存在），但本模型只需 `Fin`/`Finset`/
转移关系，Mathlib 足够，**未使用 cslib**（不硬套）。文档不引用其模块名，因为我探测的两个猜测名
（`Cslib.Logic`/`Cslib.Program`）都不存在，未进一步枚举。

## 2. 模型边界（重要）

| 建模 | 不建模（靠代码审查） |
|---|---|
| `RunState` 转移关系（Start/Cancel/Finish） | `state_mutex_` 的真实互斥语义 |
| 有界队列长度、permit 计数 | 真实内存模型 / 数据竞争（F1） |
| 任务种类（`run`/`clean`）与执行计数 | `ChunkPool` 的 `unique_ptr` 所有权 |
| stop 后丢弃任务 | `.part` 原子替换、bitmap 写入（需文件系统模型） |

抽象掉了 worker 线程数（只保留 permit 与执行计数）；队列元素只区分 `run`/`clean`。

## 3. TLC 结果

| 配置 | 检查 | 状态数 | 结果 |
|---|---|---|---|
| `safety` | `AtMostOneRunner` / `RunnerMatchesState` / `QueueBounded` | 2129 gen / **692 distinct** | ✅ 通过 |
| `f2` | `CleanExclusive`（clean 与 run 不并发） | 29 | ❌ **违规（真实缺陷 F2）** |
| `leak` | `PermitBound`（信号量不超过容量+在飞） | 26 | ❌ **违规（F3 泄漏）** |
| `starve` | `NoStarvation`（队列有任务却无 permit） | 2129 / 692 | ✅ 通过（**不饿死**） |
| `live` | `IdleEventually`（非 Idle 最终回 Idle） | 2129 / 692 | ❌ **违规（F4）** |

**建模教训（已修正两处）**：① `WorkerTake` 在 `stopped` 后仍可取任务，导致假的
`RunnerMatchesState` 反例——真实代码 `Run()` 的 `while (!stop_)` 已排除，补 `~stopped` 前置后消失；
② 累计计数器（`enq/acq/missed/dropped`）使状态空间无界（跑到 3 千万状态未收敛），
改为有界量后 692 状态即穷举完成。

## 4. 发现的真实问题（代码级）

| # | 位置 | 问题 | 证据 |
|---|---|---|---|
| **F1** | `src/extension.cpp:93` `run_token_.reset();` | **数据竞争**：`run_token_` 在此处**未持 `state_mutex_`**，而 `Start`（:148 `run_token_ = make_shared`）与 `CancelCurrent`（:181-182 读+`RequestCancel`）都在锁内访问 ⇒ 非原子 `shared_ptr` 并发读写 = UB | 代码审查（模型未覆盖内存模型） |
| **F2** | `src/extension.cpp:114-133`（`Clean`，`Prune` 同型，:242-243） | 锁内只检查 `state_ == Idle`，**不置忙就提交作业**；作业在 worker 上跑时 `state_` 仍是 `Idle`，`Start` 可以并发开始 ⇒ `Clean`/`Prune` 与 run 并发 | TLC `f2` 反例（29 状态） |
| **F3** | `src/base/async.cpp:191-196` | `available_.try_acquire_for()` 成功后 `try_dequeue` 失败即 `continue`，**permit 不归还**；`WorkerDrop`（stop 后取到任务）同样占着 permit 丢弃任务 ⇒ 信号量计数与队列脱钩 | TLC `leak` 反例（26 状态） |
| **F4** | `src/base/async.cpp:194-195` + `src/extension.cpp:169`（`FinishRun` 只在任务体内调用） | stop 后任务被丢弃、任务体不执行 ⇒ `FinishRun` 不被调用 ⇒ `state_` 停在 `Running/Cancelling`；恢复只靠 `SDK_OnUnload`（:96-98）手工置 `Idle` | TLC `live` 反例（2129/692） |
| **F5** | `src/extension.cpp:157-162` | `TrySubmit` 失败时把 `state_` 置回 `Idle`，但 **`run_token_` 未重置**（残留旧 token，后续 `CancelCurrent` 会对已死 token 调用 `RequestCancel`） | 代码审查 |
| **F6** | `src/extension.cpp:130` | `Clean` 里 `(void)worker_pool_->TrySubmit(...)` 忽略返回值，队列满时仍返回 `1`（"queued"），调用方无法知道没排上 | 代码审查 |

**一个被模型否证的假设**：我原本预计 F3 的 permit 泄漏会导致"队列有任务但无人取"的饿死；
TLC `starve` **穷举通过**（692 状态无违规）——因为 `try_dequeue` 失败只可能在队列空时发生，
而每次 `TrySubmit` 都会 `release`。**结论：F3 只浪费 permit（把 `try_acquire_for` 退化成 100 ms 轮询），不饿死任务。**

## 5. Lean 定理（`BucketSync` 命名空间，远程编译 `rc=0`）

| 定理 | 内容 |
|---|---|
| `inv_init` | 初始状态满足 `runner ≤ 1 ∧ queueLen ≤ cap` |
| `inv_preserved` | **每一步都保持互斥与队列有界**（`Step` 的四个构造逐例） |
| `chain_inv` | 任意 `ReflTransGen Step` 可达状态都满足不变量（**互斥的归纳证明**） |
| `cancel_then_finish_idle` | `Cancel` 后一步 `FinishRun` 回到 `Idle`（活性，两跳） |
| `finish_requires_runner` | 起点非 `Idle` 且 `runner = 0` 时，不存在让状态变成 `Idle` 的一步 |
| `start_or_keep_running` | 终点为 `running` ⇒ 起点是 `Idle` 或本来就是 `running`（`Cancelling` 不产生新 runner） |

## 6. Sage 调度枚举（`concurrency_sim.sage`，CAP=2，≤7 步）

| 指标 | 值 |
|---|---|
| 可达状态数 | 28 |
| 转移数 | 56 |
| 无可用动作（终态） | 4 |
| P1/P2/P4 违规 | **0** |

只用标准库，故也可 `python3 concurrency_sim.sage` 直接复现（本机 Sage 未装，用 python3 跑的同一脚本）。

## 7. 未覆盖项

1. **内存模型**（F1 的数据竞争）需要 C++ 内存模型或 TSAN 才能证明，TLA/Lean 都不覆盖；
2. `ChunkPool` 的 acquire/release 配对（`unique_ptr` 已保证不泄漏，但 `TryAcquire` 返回
   `nullptr` 的忙等路径未建模）；
3. downloader 的 `.part` 保留 / 原子替换 / bitmap 并发写（需要文件系统 + 崩溃模型）；
4. `config_` 的锁粒度（`config_mutex_` 与 `state_mutex_` 的加锁顺序未见反序，但未形式化）；
5. **Apalache 未运行**：状态空间只有数百个离散状态，TLC 穷举已足够；参数化/符号化检查留待
   "多 worker + 多任务"参数化版本时再做。
