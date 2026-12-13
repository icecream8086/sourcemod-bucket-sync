import Mathlib

/-!
# BucketSync.Remote —— remote 源（Steam / gamemaps）下载计划的抽象模型

对 `src/base/remote.cpp`（`FetchPlan` / `RemoteResolver` / `DeduplicateFilenames`）与
`src/base/downloader.cpp`（`BuildWorkItems` / `DownloadWork`）做抽象建模：

* `parts`：解析出的计划条目（单项 = 1 个 part；collection = N 个 part）；
* `tgt`：每个 part 的目标路径（抽象为编号），`UniqueTargets` 表示两两不同；
* `status`：每个 part 的状态机 `idle → downloading → verified → published`，
  失败分支 `idle/downloading → failed`；`retry` 把 `downloading` 退回 `idle`
  （C++ 的 `ReadRangeWithRetry` 在单个 part 内部重试）；
* `verifiedEver`：曾经通过校验（sha256 / VPK 结构）的 part 集合（单调 ghost 集）；
* `forced`：`-force` / `unlimited_retry_`（只放宽重试预算，**不放宽校验**）；
* `outcome`：整次运行的结果（running / failed / cancelled / aborted / done）。

**边界**（C++ 不保证 / 模型不覆盖）：

1. `BuildWorkItems` 的"目标路径两两不同"由模型中的 `UniqueTargets` 承担。`Init`
   允许两种起点：目标重名 ⇒ 直接 `aborted`（不下载任何文件），或目标唯一且
   `running`。重名缺陷（未做 `DeduplicateFilenames`）建模为 abort。
2. 发布粒度：每个 part 是**一个文件的原子 `rename`**；若该 part 走解压路径，发布
   则是整棵目录树的原子交换（见 `BucketSync.Extract` 的 `publish_is_whole_tree`），
   两者都不可见"写了一半的文件"。collection 整体不原子：中途失败会留下部分已发布
   part，模型用单调的 `pubOf` 表达这一点。
3. 失败是**整次运行**终止（C++ `Run()` 遇到第一个失败即返回）；同一 part 内部的
   重试由 `retry` 转移表达，不建模 chunk 级 bitmap/digest 细节（见
   `docs/PERSIST-FORMAL.md`）。
4. `state_` manifest 的写入是 best-effort（失败只记日志），模型把"已提交"等同于
   已 rename 进 target，不建模 manifest 落盘。
-/

namespace BucketSync.Remote

/-- 单个 part 的状态。 -/
inductive PartStatus
  | idle
  | downloading
  | verified
  | published
  | failed
  deriving DecidableEq, Repr

/-- 整次运行的结果。 -/
inductive Outcome
  | running
  | failed
  | cancelled
  | aborted
  | done
  deriving DecidableEq, Repr

variable {ι : Type} [DecidableEq ι]

/-- 一次 remote 同步运行的抽象状态。 -/
structure M (ι : Type) where
  /-- 计划里的 part 集合。 -/
  parts : Finset ι
  /-- 每个 part 的目标（抽象为编号）。 -/
  tgt : ι → ℕ
  /-- 每个 part 的状态。 -/
  status : ι → PartStatus
  /-- 曾经通过校验的 part（单调 ghost 集）。 -/
  verifiedEver : Set ι
  /-- 是否 `-force`（无限重试）。 -/
  forced : Bool
  /-- 初始重试预算。 -/
  retries0 : ℕ
  /-- 剩余重试预算。 -/
  retriesLeft : ℕ
  /-- 整次运行的结果。 -/
  outcome : Outcome

/-- 目标路径两两不同（`BuildWorkItems` 的 `targets.insert` 去重检查）。 -/
def UniqueTargets (parts : Finset ι) (tgt : ι → ℕ) : Prop :=
  ∀ i ∈ parts, ∀ j ∈ parts, tgt i = tgt j → i = j

/-- 初始状态：所有 part 为 `idle`；计划里目标重名则直接 abort（不下载任何文件），
否则以 `running` 且目标唯一的计划进入下载。 -/
def Init (m : M ι) : Prop :=
  (∀ i, m.status i = PartStatus.idle) ∧ m.verifiedEver = ∅ ∧
    m.retriesLeft = m.retries0 ∧
    (m.outcome = Outcome.aborted ∨
      (m.outcome = Outcome.running ∧ UniqueTargets m.parts m.tgt))

/-- 修改某个 part 的状态。 -/
def setStatus (s : ι → PartStatus) (i : ι) (v : PartStatus) : ι → PartStatus :=
  fun x => if x = i then v else s x

/-- 一步转移。 -/
inductive Step : M ι → M ι → Prop
  | start {m : M ι} (hrun : m.outcome = Outcome.running) (i : ι) (hi : i ∈ m.parts)
      (hs : m.status i = PartStatus.idle) :
      Step m { m with status := setStatus m.status i PartStatus.downloading }
  | verify {m : M ι} (hrun : m.outcome = Outcome.running) (i : ι) (hi : i ∈ m.parts)
      (hs : m.status i = PartStatus.downloading) :
      Step m { m with status := setStatus m.status i PartStatus.verified, verifiedEver := insert i m.verifiedEver }
  | publish {m : M ι} (hrun : m.outcome = Outcome.running) (i : ι) (hi : i ∈ m.parts)
      (hs : m.status i = PartStatus.verified) :
      Step m { m with status := setStatus m.status i PartStatus.published }
  | retry {m : M ι} (hrun : m.outcome = Outcome.running) (i : ι) (hi : i ∈ m.parts)
      (hs : m.status i = PartStatus.downloading)
      (hbudget : m.forced = true ∨ 0 < m.retriesLeft) :
      Step m { m with status := setStatus m.status i PartStatus.idle, retriesLeft := m.retriesLeft - 1 }
  | fail {m : M ι} (hrun : m.outcome = Outcome.running) (i : ι) (hi : i ∈ m.parts)
      (hs : m.status i = PartStatus.idle ∨ m.status i = PartStatus.downloading) :
      Step m { m with status := setStatus m.status i PartStatus.failed, outcome := Outcome.failed }
  | abort {m : M ι} (hrun : m.outcome = Outcome.running) :
      Step m { m with outcome := Outcome.cancelled }
  | complete {m : M ι} (hrun : m.outcome = Outcome.running)
      (hall : ∀ i ∈ m.parts, m.status i = PartStatus.published) :
      Step m { m with outcome := Outcome.done }

/-- 从某个初始状态出发的任意有限步。 -/
def Reachable (m : M ι) : Prop :=
  ∃ m0, Init m0 ∧ Relation.ReflTransGen Step m0 m

/-- 已发布（已 rename 进 target）的 part 集合。 -/
def pubOf (m : M ι) : Set ι := {i | m.status i = PartStatus.published}

/-- 运行不变量。 -/
structure Inv (m : M ι) : Prop where
  /-- ghost 集只包含计划内的 part。 -/
  verPart : m.verifiedEver ⊆ ↑m.parts
  /-- 到达过 verified（或已发布）的 part 一定在 ghost 集里。 -/
  verStatus :
    ∀ i, (m.status i = PartStatus.verified ∨ m.status i = PartStatus.published) →
      i ∈ m.verifiedEver
  /-- 计划外的 part 永远是 idle（转移只碰计划内 part）。 -/
  idleOutside : ∀ i, i ∉ m.parts → m.status i = PartStatus.idle

/-! ## 状态更新的两个基本引理 -/

@[simp] theorem setStatus_same {s : ι → PartStatus} {i : ι} {v : PartStatus} :
    setStatus s i v i = v := by
  simp [setStatus]

theorem setStatus_of_ne {s : ι → PartStatus} {x i : ι} (h : x ≠ i) {v : PartStatus} :
    setStatus s i v x = s x := by
  simp [setStatus, h]

/-! ## 计划层：唯一性或 abort -/

omit [DecidableEq ι] in
theorem init_unique_or_abort {m : M ι} (h : Init m) :
    m.outcome = Outcome.aborted ∨ UniqueTargets m.parts m.tgt := by
  rcases h.2.2.2 with h | ⟨-, hu⟩
  · exact Or.inl h
  · exact Or.inr hu

/-- 任何一步都不会让 outcome 变成 `aborted`（只有初始状态可能 abort）。 -/
theorem step_outcome_ne_aborted {m m' : M ι} (hs : Step m m') :
    m'.outcome ≠ Outcome.aborted := by
  cases hs <;> simp_all

/-- 计划构建后 `parts` 不再变化。 -/
theorem Step_parts {m m' : M ι} (hs : Step m m') : m'.parts = m.parts := by
  cases hs <;> rfl

/-- 计划构建后 `tgt` 不再变化。 -/
theorem Step_tgt {m m' : M ι} (hs : Step m m') : m'.tgt = m.tgt := by
  cases hs <;> rfl

theorem rt_parts {m m' : M ι} (h : Relation.ReflTransGen Step m m') :
    m'.parts = m.parts := by
  induction h with
  | refl => rfl
  | tail _ hs ih => rw [Step_parts hs, ih]

theorem rt_tgt {m m' : M ι} (h : Relation.ReflTransGen Step m m') :
    m'.tgt = m.tgt := by
  induction h with
  | refl => rfl
  | tail _ hs ih => rw [Step_tgt hs, ih]

/-- 任何一步的起点都是 running。 -/
theorem step_running {m m' : M ι} (hs : Step m m') : m.outcome = Outcome.running := by
  cases hs <;> assumption

/-- **T-4（唯一目标，否则 abort）**：可达状态的计划要么已 abort，要么目标两两不同。 -/
theorem unique_targets_or_abort {m : M ι} (h : Reachable m) :
    m.outcome = Outcome.aborted ∨ UniqueTargets m.parts m.tgt := by
  obtain ⟨m0, hinit, hrt⟩ := h
  induction hrt with
  | refl => exact init_unique_or_abort hinit
  | tail _ hs ih =>
      rcases ih with hab | hu
      · exact absurd (step_running hs) (by rw [hab]; decide)
      · exact Or.inr (by rw [Step_parts hs, Step_tgt hs]; exact hu)

/-! ## 运行不变量 -/

omit [DecidableEq ι] in
theorem inv_init {m : M ι} (h : Init m) : Inv m where
  verPart := by
    rw [h.2.1]
    exact Set.empty_subset _
  verStatus := by
    intro i hst
    have hidle := h.1 i
    rw [hidle] at hst
    rcases hst with h1 | h1 <;> exact absurd h1 (by decide)
  idleOutside := fun i _ => h.1 i

theorem inv_step_verPart {m m' : M ι} (h : Inv m) (hs : Step m m') :
    m'.verifiedEver ⊆ ↑m'.parts := by
  cases hs with
  | start _ j hj _ => simpa using h.verPart
  | verify _ j hj _ =>
      intro x hx
      rcases Set.mem_insert_iff.mp hx with rfl | hx
      · exact Finset.mem_coe.mpr hj
      · exact h.verPart hx
  | publish _ j hj _ => simpa using h.verPart
  | retry _ j hj _ _ => simpa using h.verPart
  | fail _ j hj _ => simpa using h.verPart
  | abort _ => simpa using h.verPart
  | complete _ _ => simpa using h.verPart

theorem inv_step_verStatus {m m' : M ι} (h : Inv m) (hs : Step m m') :
    ∀ i, (m'.status i = PartStatus.verified ∨
        m'.status i = PartStatus.published) → i ∈ m'.verifiedEver := by
  intro i hst
  cases hs with
  | start _ j hj hsj =>
      change setStatus m.status j PartStatus.downloading i = PartStatus.verified ∨
        setStatus m.status j PartStatus.downloading i = PartStatus.published at hst
      by_cases hji : i = j
      · subst hji
        rw [setStatus_same] at hst
        rcases hst with h1 | h1 <;> exact absurd h1 (by decide)
      · rw [setStatus_of_ne hji] at hst
        exact h.verStatus i hst
  | verify _ j hj hsj =>
      change setStatus m.status j PartStatus.verified i = PartStatus.verified ∨
        setStatus m.status j PartStatus.verified i = PartStatus.published at hst
      by_cases hji : i = j
      · subst hji
        exact Set.mem_insert_iff.mpr (Or.inl rfl)
      · rw [setStatus_of_ne hji] at hst
        exact Set.mem_insert_iff.mpr (Or.inr (h.verStatus i hst))
  | publish _ j hj hsj =>
      change setStatus m.status j PartStatus.published i = PartStatus.verified ∨
        setStatus m.status j PartStatus.published i = PartStatus.published at hst
      by_cases hji : i = j
      · subst hji
        exact h.verStatus i (Or.inl hsj)
      · rw [setStatus_of_ne hji] at hst
        exact h.verStatus i hst
  | retry _ j hj hsj _ =>
      change setStatus m.status j PartStatus.idle i = PartStatus.verified ∨
        setStatus m.status j PartStatus.idle i = PartStatus.published at hst
      by_cases hji : i = j
      · subst hji
        rw [setStatus_same] at hst
        rcases hst with h1 | h1 <;> exact absurd h1 (by decide)
      · rw [setStatus_of_ne hji] at hst
        exact h.verStatus i hst
  | fail _ j hj hsj =>
      change setStatus m.status j PartStatus.failed i = PartStatus.verified ∨
        setStatus m.status j PartStatus.failed i = PartStatus.published at hst
      by_cases hji : i = j
      · subst hji
        rw [setStatus_same] at hst
        rcases hst with h1 | h1 <;> exact absurd h1 (by decide)
      · rw [setStatus_of_ne hji] at hst
        exact h.verStatus i hst
  | abort _ =>
      exact h.verStatus i hst
  | complete _ _ =>
      exact h.verStatus i hst

theorem inv_step_idleOutside {m m' : M ι} (h : Inv m) (hs : Step m m') :
    ∀ i, i ∉ m'.parts → m'.status i = PartStatus.idle := by
  intro i hi
  cases hs with
  | start _ j hj _ =>
      change setStatus m.status j PartStatus.downloading i = PartStatus.idle
      by_cases hji : i = j
      · subst hji
        exact absurd hj hi
      · rw [setStatus_of_ne hji]
        exact h.idleOutside i hi
  | verify _ j hj _ =>
      change setStatus m.status j PartStatus.verified i = PartStatus.idle
      by_cases hji : i = j
      · subst hji
        exact absurd hj hi
      · rw [setStatus_of_ne hji]
        exact h.idleOutside i hi
  | publish _ j hj _ =>
      change setStatus m.status j PartStatus.published i = PartStatus.idle
      by_cases hji : i = j
      · subst hji
        exact absurd hj hi
      · rw [setStatus_of_ne hji]
        exact h.idleOutside i hi
  | retry _ j hj _ _ =>
      change setStatus m.status j PartStatus.idle i = PartStatus.idle
      by_cases hji : i = j
      · subst hji
        exact absurd hj hi
      · rw [setStatus_of_ne hji]
        exact h.idleOutside i hi
  | fail _ j hj _ =>
      change setStatus m.status j PartStatus.failed i = PartStatus.idle
      by_cases hji : i = j
      · subst hji
        exact absurd hj hi
      · rw [setStatus_of_ne hji]
        exact h.idleOutside i hi
  | abort _ => exact h.idleOutside i hi
  | complete _ _ => exact h.idleOutside i hi

theorem inv_preserved {m m' : M ι} (h : Inv m) (hs : Step m m') : Inv m' where
  verPart := inv_step_verPart h hs
  verStatus := inv_step_verStatus h hs
  idleOutside := inv_step_idleOutside h hs

theorem rt_inv {m m' : M ι} (h : Relation.ReflTransGen Step m m') (hm : Inv m) :
    Inv m' := by
  induction h with
  | refl => exact hm
  | tail _ hs ih => exact inv_preserved ih hs

theorem reachable_inv {m : M ι} (h : Reachable m) : Inv m := by
  obtain ⟨m0, hinit, hrt⟩ := h
  exact rt_inv hrt (inv_init hinit)

/-! ## 主定理 -/

/-- **T-1（发布前必校验）**：已发布的 part 一定在"曾校验"集合里。 -/
theorem published_implies_verified {m : M ι} (h : Reachable m) :
    pubOf m ⊆ m.verifiedEver := by
  intro i hi
  exact (reachable_inv h).verStatus i (Or.inr hi)

/-- **T-1'（逐步版）**：任何一步把某个 part 置为 published 时，它此前必须是 verified。 -/
theorem publish_requires_verified {m m' : M ι} (hs : Step m m') (i : ι)
    (hnew : m'.status i = PartStatus.published)
    (hold : m.status i ≠ PartStatus.published) :
    m.status i = PartStatus.verified := by
  cases hs with
  | publish _ j hj hsj =>
      change setStatus m.status j PartStatus.published i = PartStatus.published at hnew
      by_cases hji : i = j
      · subst hji
        exact hsj
      · rw [setStatus_of_ne hji] at hnew
        exact absurd hnew hold
  | start _ j hj hsj =>
      change setStatus m.status j PartStatus.downloading i = PartStatus.published at hnew
      by_cases hji : i = j
      · subst hji
        rw [setStatus_same] at hnew
        exact absurd hnew (by decide)
      · rw [setStatus_of_ne hji] at hnew
        exact absurd hnew hold
  | verify _ j hj hsj =>
      change setStatus m.status j PartStatus.verified i = PartStatus.published at hnew
      by_cases hji : i = j
      · subst hji
        rw [setStatus_same] at hnew
        exact absurd hnew (by decide)
      · rw [setStatus_of_ne hji] at hnew
        exact absurd hnew hold
  | retry _ j hj hsj _ =>
      change setStatus m.status j PartStatus.idle i = PartStatus.published at hnew
      by_cases hji : i = j
      · subst hji
        rw [setStatus_same] at hnew
        exact absurd hnew (by decide)
      · rw [setStatus_of_ne hji] at hnew
        exact absurd hnew hold
  | fail _ j hj hsj =>
      change setStatus m.status j PartStatus.failed i = PartStatus.published at hnew
      by_cases hji : i = j
      · subst hji
        rw [setStatus_same] at hnew
        exact absurd hnew (by decide)
      · rw [setStatus_of_ne hji] at hnew
        exact absurd hnew hold
  | abort _ => exact absurd hnew hold
  | complete _ _ => exact absurd hnew hold

/-- **T-2（失败不发布）**：处于 failed 的 part 不会同时在已发布集合里。 -/
theorem failed_never_published {m : M ι} (_h : Reachable m) :
    ∀ i, m.status i = PartStatus.failed → i ∉ pubOf m := by
  intro i hf hp
  change m.status i = PartStatus.published at hp
  rw [hf] at hp
  exact absurd hp (by decide)

/-- 若 `s j` 与 `v` 都不是 published，则把下标 `j` 置成 `v` 不会改动已发布的 `i`。 -/
theorem setStatus_keeps_pub {s : ι → PartStatus} {j : ι} {v : PartStatus}
    (_hv : v ≠ PartStatus.published) (hj : s j ≠ PartStatus.published) {i : ι}
    (hi : s i = PartStatus.published) :
    setStatus s j v i = PartStatus.published := by
  by_cases h : i = j
  · subst h
    exact absurd hi hj
  · rw [setStatus_of_ne h]
    exact hi

/-- **T-3（逐步提交单调）**：已发布的 part 在任何一步之后仍然已发布。 -/
theorem pub_step {m m' : M ι} (hs : Step m m') : pubOf m ⊆ pubOf m' := by
  intro i hi
  have hi' : m.status i = PartStatus.published := hi
  cases hs with
  | start _ j hj hsj =>
      change setStatus m.status j PartStatus.downloading i = PartStatus.published
      exact setStatus_keeps_pub (by decide) (by rw [hsj]; decide) hi'
  | verify _ j hj hsj =>
      change setStatus m.status j PartStatus.verified i = PartStatus.published
      exact setStatus_keeps_pub (by decide) (by rw [hsj]; decide) hi'
  | retry _ j hj hsj _ =>
      change setStatus m.status j PartStatus.idle i = PartStatus.published
      exact setStatus_keeps_pub (by decide) (by rw [hsj]; decide) hi'
  | fail _ j hj hsj =>
      change setStatus m.status j PartStatus.failed i = PartStatus.published
      refine setStatus_keeps_pub (by decide) ?_ hi'
      rcases hsj with h1 | h1 <;> rw [h1] <;> decide
  | publish _ j hj hsj =>
      change setStatus m.status j PartStatus.published i = PartStatus.published
      by_cases hji : i = j
      · subst hji
        rw [setStatus_same]
      · rw [setStatus_of_ne hji]
        exact hi'
  | abort _ => exact hi'
  | complete _ _ => exact hi'

/-- **T-3（提交稳定）**：任意有限步之后已发布集合只增不减。 -/
theorem committed_stable {m : M ι} (_h : Reachable m) :
    ∀ {m' : M ι}, Relation.ReflTransGen Step m m' → pubOf m ⊆ pubOf m' := by
  intro m' hrt
  induction hrt with
  | refl => exact fun _ hx => hx
  | tail _ hs ih => exact fun x hx => pub_step hs (ih hx)

/-- **T-5（forced 不放宽校验）**：`-force` 只放宽重试预算，发布仍要求先校验。 -/
theorem forced_does_not_publish_unverified {m : M ι} (h : Reachable m)
    (_hf : m.forced = true) : pubOf m ⊆ m.verifiedEver :=
  published_implies_verified h

/-- **T-5'（forced 的可见差异只在重试预算）**：预算为 0 时 forced 仍可重试。 -/
theorem forced_retry_available {m : M ι} (hrun : m.outcome = Outcome.running)
    (hf : m.forced = true) {i : ι} (hi : i ∈ m.parts)
    (hs : m.status i = PartStatus.downloading) : ∃ m', Step m m' :=
  ⟨_, Step.retry hrun i hi hs (Or.inl hf)⟩

/-! ## 单项 / collection / 重名缺陷 -/

/-- 单项计划（一个 part）。 -/
def singlePlan : Finset Unit := {()}

/-- collection 计划（三个 part）。 -/
def collectionPlan : Finset (Fin 3) := Finset.univ

theorem singlePlan_unique : UniqueTargets singlePlan (fun _ => (0 : ℕ)) := by
  intro i _ j _ _
  exact Subsingleton.elim i j

theorem collectionPlan_unique :
    UniqueTargets collectionPlan (fun i : Fin 3 => (i : ℕ)) := by
  intro i _ j _ h
  exact Fin.ext h

/-- 非空性：单项计划在 forced 下可以从头走到 published。 -/
theorem single_item_publishes :
    ∃ m : M Unit, Reachable m ∧ m.forced = true ∧
      m.status () = PartStatus.published := by
  let s0 : M Unit :=
    { parts := singlePlan, tgt := fun _ => 0, status := fun _ => PartStatus.idle, verifiedEver := ∅, forced := true, retries0 := 0, retriesLeft := 0, outcome := Outcome.running }
  have hInit : Init s0 := by
    refine ⟨fun _ => rfl, rfl, rfl, ?_⟩
    exact Or.inr ⟨rfl, singlePlan_unique⟩
  let s1 : M Unit :=
    { s0 with status := setStatus s0.status () PartStatus.downloading }
  let s2 : M Unit :=
    { s1 with status := setStatus s1.status () PartStatus.verified, verifiedEver := insert () s1.verifiedEver }
  let s3 : M Unit :=
    { s2 with status := setStatus s2.status () PartStatus.published }
  have h1 : Step s0 s1 :=
    Step.start rfl () (by simp [s0, singlePlan]) (by simp [s0])
  have h2 : Step s1 s2 :=
    Step.verify rfl () (by simp [s1, s0, singlePlan]) (by simp [s1])
  have h3 : Step s2 s3 :=
    Step.publish rfl () (by simp [s2, s1, s0, singlePlan]) (by simp [s2])
  have hchain : Relation.ReflTransGen Step s0 s3 :=
    Relation.ReflTransGen.tail
      (Relation.ReflTransGen.tail (Relation.ReflTransGen.single h1) h2) h3
  exact ⟨s3, ⟨s0, hInit, hchain⟩, by simp [s3, s2, s1, s0], by simp [s3, s2]⟩

/-- 重名缺陷：两个 child 解析到同一个目标时计划不再唯一。 -/
theorem dupPlan_not_unique :
    ¬ UniqueTargets ({false, true} : Finset Bool) (fun _ => (0 : ℕ)) := by
  intro h
  have hb : false = true := h false (by simp) true (by simp) rfl
  exact absurd hb (by decide)

end BucketSync.Remote
