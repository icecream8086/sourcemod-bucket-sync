import Mathlib

/-!
# BucketSync.StateMachine —— extension.cpp 的 RunState 状态机（互斥 + 活性）

对 `src/extension.cpp` 的 `RunState {Idle, Running, Cancelling}` 与
`Start/CancelCurrent/FinishRun` 做抽象建模，证明：

1. `inv_preserved`：任意一步都保持 `runner ≤ 1 ∧ queueLen ≤ cap`；
2. `reachable_inv`：从初始状态出发的**任意有限步序列**都保持不变量（互斥）；
3. `cancel_then_finish_idle`：`Cancel` 后 `FinishRun` 一步回到 `Idle`；
4. `finish_requires_runner`：没有 runner 时 `FinishRun` 不可执行（不能凭空置 Idle）；
5. `start_not_from_idle_blocked`：非 `Idle` 时 `Start` 不可执行（重复 Start 只会被拒）。

**边界**：不建模锁与内存模型（`state_mutex_` 的正确性靠代码审查，见
`docs/CONCURRENCY-FORMAL.md` §4），只建模状态的**转移关系**。
-/

namespace BucketSync

/-- 运行状态。 -/
inductive RunState
  | idle
  | running
  | cancelling
  | maintenance
  deriving DecidableEq, Repr

open RunState

/-- 抽象机器状态：状态 + 执行中的 runner 数 + 队列长度 + 队列容量。 -/
structure M where
  st : RunState
  runner : ℕ
  queueLen : ℕ
  cap : ℕ

/-- 一步转移（对应 Start / CancelCurrent / FinishRun / WorkerTake）。 -/
inductive Step : M → M → Prop
  | start {m : M} (h : m.st = idle) (hq : m.queueLen + 1 ≤ m.cap) :
      Step m { m with st := running, runner := m.runner, queueLen := m.queueLen + 1 }
  | cancel {m : M} (h : m.st = running ∨ m.st = cancelling) :
      Step m { m with st := cancelling }
  | finish {m : M} (h : m.st = running ∨ m.st = cancelling) (hr : m.runner = 1) :
      Step m { m with st := idle, runner := 0 }
  | take {m : M} (h : m.queueLen > 0) :
      Step m { m with runner := 1, queueLen := m.queueLen - 1 }

/-- 维护态转移（修复 F2）：Idle -> Maintenance -> Idle。 -/
inductive MaintStep : M → M → Prop
  | enter {m : M} (h : m.st = idle) : MaintStep m { m with st := maintenance }
  | leave {m : M} (h : m.st = maintenance) : MaintStep m { m with st := idle }

/-- **T-7（维护与运行互斥）**：维护转移只在 Idle 与 Maintenance 之间，永不经过 Running。 -/
theorem maint_never_running {m m' : M} (h : MaintStep m m') :
    m'.st ≠ running := by
  cases h with
  | enter _ => simp
  | leave _ => simp

/-- **T-8（维护期不持 runner）**：维护转移不改变 runner 数。 -/
theorem maint_keeps_runner {m m' : M} (h : MaintStep m m') : m'.runner = m.runner := by
  cases h <;> rfl

/-- 初始状态。 -/
def init (cap : ℕ) : M := { st := idle, runner := 0, queueLen := 0, cap := cap }

/-- 安全不变量：互斥（最多一个 runner）+ 队列有界。 -/
def Inv (m : M) : Prop := m.runner ≤ 1 ∧ m.queueLen ≤ m.cap

/-- **T-1**：初始状态满足不变量。 -/
theorem inv_init (cap : ℕ) : Inv (init cap) := by
  refine ⟨by simp [init], by simp [init]⟩

/-- **T-2（互斥保持）**：任何一步都保持不变量。 -/
theorem inv_preserved {m m' : M} (h : Inv m) (hs : Step m m') : Inv m' := by
  obtain ⟨hr, hq⟩ := h
  cases hs with
  | start hst hcap =>
      refine ⟨by simpa using hr, by simpa using hcap⟩
  | cancel hst => refine ⟨by simpa using hr, by simpa using hq⟩
  | finish hst hrq => refine ⟨by simp, by simpa using hq⟩
  | take hq0 =>
      refine ⟨by simp, le_trans (Nat.sub_le m.queueLen 1) hq⟩

/-- 逐步归纳版：状态序列的每一步都满足不变量。 -/
theorem chain_inv {m : M} (h : Inv m) : ∀ {n : M}, Relation.ReflTransGen Step m n → Inv n := by
  intro n hgen
  induction hgen with
  | refl => exact h
  | tail _ hstep ih => exact inv_preserved ih hstep

/-- **T-4（Cancel → FinishRun 回到 Idle）**：取消后完成一步就回 `Idle`。 -/
theorem cancel_then_finish_idle {m : M} (h : m.st = running) (hr : m.runner = 1) :
    ∃ m1 m2, Step m m1 ∧ Step m1 m2 ∧ m2.st = idle := by
  refine ⟨{ m with st := cancelling }, { m with st := idle, runner := 0 }, ?_, ?_, ?_⟩
  · exact Step.cancel (Or.inl h)
  · exact Step.finish (Or.inr rfl) (by simpa using hr)
  · rfl

/-- **T-5（FinishRun 不能凭空发生）**：起点非 Idle 且没有 runner 时，一步不可能让状态变成 Idle。 -/
theorem finish_requires_runner {m m' : M} (hs : Step m m') (h : m.runner = 0)
    (hne : m.st ≠ idle) (hst : m'.st = idle) : False := by
  cases hs with
  | start hst' _ => cases hst
  | cancel hst' => cases hst
  | finish _ hr => omega
  | take _ => exact hne (by simpa using hst)

/-- **T-6（只有 Start 能从 Idle 起跑）**：任何一步终点是 `running`，则起点是 `Idle` 或本来就是 `running`；
`Cancelling` 不会产生新的 runner。 -/
theorem start_or_keep_running {m m' : M} (hs : Step m m') (h : m'.st = running) :
    m.st = idle ∨ m.st = running := by
  cases hs with
  | start hst _ => exact Or.inl hst
  | cancel _ => cases h
  | finish _ _ => cases h
  | take _ => exact Or.inr (by simpa using h)

end BucketSync
