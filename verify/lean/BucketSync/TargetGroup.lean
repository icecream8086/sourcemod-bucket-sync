import Mathlib

/-!
# BucketSync.TargetGroup —— Target 组事务：幂等性、原子可见性与所有权

抽象模型：一个 target 由若干 key 的归档组成，组 `g` 带一组条目
`(key, files, digest)`。组事务的语义：

* `Valid g`：key 不重复，且不同 key 拥有的相对文件两两不相交；
* `apply s g`：`Valid g` 时把 target 一次替换成 **规范状态** `canonical g`
  （`specFiles g` + `ownershipOf g` + records），否则确定性地拒绝（状态不变）；
* `canonical` 只由组规范决定，与旧状态 `s` 无关 → 重复 apply 幂等；
* `applySkip`：只有状态与 target 都等于规范状态才跳过，避免 stale skip；
* `crashState`：崩溃后要么是旧状态、要么是规范状态（原子发布），重试收敛；
* `partialApply` / `appendApply` / `staleSkip` 是缺陷模型，各有存在性反例。

**边界**：不建模真实文件系统 rename/fsync（见 `BucketSync.DirFsync`）、不建模字节流；
只证明幂等/原子/所有权/跳过判定的代数性质。
-/

namespace BucketSync.TargetGroup

noncomputable section

open Classical

abbrev Key := Nat
abbrev Path := Nat

/-- 组内一个条目：key、它拥有的相对文件、源 digest（身份/大小/内容摘要的抽象）。 -/
structure Entry where
  key : Key
  files : Finset Path
  digest : Nat
  deriving DecidableEq

/-- 一个 target 组。 -/
structure Group where
  target : Nat
  entries : List Entry
  deriving DecidableEq

/-- 组规范要求 target 的所有文件（各 key 拥有的并集）。 -/
def specFiles (g : Group) : Finset Path :=
  g.entries.foldr (fun e acc => e.files ∪ acc) ∅

/-- 组内所有权：(key, file) 对。 -/
def ownershipOf (g : Group) : Finset (Key × Path) :=
  (g.entries.flatMap (fun e => e.files.toList.map (fun p => (e.key, p)))).toFinset

/-- 组内记录的 key → digest。 -/
def recordsOf (g : Group) : List (Key × Nat) :=
  g.entries.map (fun e => (e.key, e.digest))

/-- 组校验：key 不重复 + 不同 key 的文件两两不相交。 -/
def Valid (g : Group) : Prop :=
  (g.entries.map Entry.key).Nodup ∧
    ∀ a ∈ g.entries, ∀ b ∈ g.entries, a.key ≠ b.key → Disjoint a.files b.files

/-- 抽象状态：target 文件、所有权、已提交记录、发布次数（用于幂等/append 对比）。 -/
structure State where
  targetFiles : Finset Path
  ownership : Finset (Key × Path)
  records : List (Key × Nat)
  publishCount : Nat
  deriving DecidableEq

/-- 组规范对应的唯一“规范状态”。 -/
def canonical (g : Group) : State where
  targetFiles := specFiles g
  ownership := ownershipOf g
  records := recordsOf g
  publishCount := 1

/-- 组事务 apply：合法组替换成规范状态，非法组确定性拒绝（状态不变）。 -/
def apply (s : State) (g : Group) : State :=
  if Valid g then canonical g else s

/-- 幂等快路径：状态已经是规范状态才跳过；否则重新 apply。 -/
def upToDate (s : State) (g : Group) : Prop :=
  s.targetFiles = specFiles g ∧ s.ownership = ownershipOf g ∧ s.records = recordsOf g

def applySkip (s : State) (g : Group) : State :=
  if upToDate s g then s else apply s g

/-- 原子发布：崩溃前发布完成则状态是规范状态，否则还是旧状态。 -/
def crashState (s : State) (g : Group) (afterPublish : Bool) : State :=
  if afterPublish then apply s g else s

/-! ## 缺陷模型（用于存在性反例） -/

/-- 非幂等 append：每次 apply 都增加发布次数并“追加”文件。 -/
def appendApply (s : State) (g : Group) : State :=
  { s with targetFiles := s.targetFiles ∪ specFiles g,
           ownership := s.ownership ∪ ownershipOf g,
           publishCount := s.publishCount + 1 }

/-- 只看 state 就跳过（不校验 target）。 -/
def staleSkip (s : State) (g : Group) : State :=
  if s.records = recordsOf g then s else apply s g

/-- 逐 key 发布（组事务未完成时的中间可见状态）。 -/
def partialApply (s : State) (e : Entry) : State :=
  { s with targetFiles := s.targetFiles ∪ e.files }

/-! ## 基本引理 -/

theorem apply_valid {s : State} {g : Group} (h : Valid g) :
    apply s g = canonical g := by
  simp [apply, h]

theorem apply_invalid {s : State} {g : Group} (h : ¬ Valid g) :
    apply s g = s := by
  simp [apply, h]

theorem canonical_target (g : Group) : (canonical g).targetFiles = specFiles g := rfl

theorem canonical_ownership (g : Group) : (canonical g).ownership = ownershipOf g := rfl

theorem canonical_records (g : Group) : (canonical g).records = recordsOf g := rfl

/-- **TG-1（幂等）**：`apply (apply s g) g = apply s g`。 -/
theorem apply_idem (s : State) (g : Group) : apply (apply s g) g = apply s g := by
  by_cases h : Valid g
  · rw [apply_valid h, apply_valid h]
  · rw [apply_invalid h, apply_invalid h]

/-- **TG-2（崩溃后重试收敛）**：无论崩溃发生在发布前还是发布后，
重试都收敛到同一个规范状态。 -/
theorem apply_crash_retry (s : State) (g : Group) (afterPublish : Bool) :
    apply (crashState s g afterPublish) g = apply s g := by
  cases afterPublish with
  | false => rfl
  | true => exact apply_idem s g

/-- **TG-3（原子可见）**：合法组 apply 之后 target 就是完整规范文件集。 -/
theorem apply_publish_atomic {s : State} {g : Group} (h : Valid g) :
    (apply s g).targetFiles = specFiles g := by
  rw [apply_valid h]
  rfl

/-- **TG-4（非法组确定性拒绝）**：不合法组不改变任何状态。 -/
theorem invalid_group_unchanged {s : State} {g : Group} (h : ¬ Valid g) :
    apply s g = s :=
  apply_invalid h

/-! ## 所有权（NoDuplicateOwnership） -/

theorem mem_ownership {g : Group} {k : Key} {p : Path} :
    (k, p) ∈ ownershipOf g ↔ ∃ e ∈ g.entries, e.key = k ∧ p ∈ e.files := by
  unfold ownershipOf
  rw [List.mem_toFinset, List.mem_flatMap]
  constructor
  · rintro ⟨e, he, hmem⟩
    obtain ⟨p', hp', hpair⟩ := List.mem_map.mp hmem
    have hk : e.key = k := congrArg Prod.fst hpair
    have hp : p' = p := congrArg Prod.snd hpair
    refine ⟨e, he, hk, ?_⟩
    rw [hp] at hp'
    exact Finset.mem_toList.mp hp'
  · rintro ⟨e, he, hk, hp⟩
    refine ⟨e, he, ?_⟩
    exact List.mem_map.mpr ⟨p, Finset.mem_toList.mpr hp, by rw [hk]⟩

/-- **TG-5（所有权不重叠）**：合法组里同一个文件不会属于两个不同 key。 -/
theorem apply_ownership_disjoint {g : Group} (h : Valid g) :
    ¬ ∃ p : Path, ∃ k1 k2 : Key,
        (k1, p) ∈ ownershipOf g ∧ (k2, p) ∈ ownershipOf g ∧ k1 ≠ k2 := by
  intro ⟨p, k1, k2, h1, h2, hne⟩
  obtain ⟨e1, he1, hk1, hp1⟩ := mem_ownership.mp h1
  obtain ⟨e2, he2, hk2, hp2⟩ := mem_ownership.mp h2
  have hdisj : Disjoint e1.files e2.files := by
    apply h.2 e1 he1 e2 he2
    intro hk
    exact hne (by rw [← hk1, ← hk2, hk])
  exact (Finset.disjoint_left.mp hdisj hp1) hp2

/-- 缺陷：接受重叠所有权 → 同一文件被两个 key 拥有。 -/
def overlapGroup : Group where
  target := 1
  entries := [{ key := 1, files := {1}, digest := 0 },
              { key := 2, files := {1}, digest := 0 }]

theorem overlapGroup_invalid : ¬ Valid overlapGroup := by
  intro h
  have h1 : ((1 : Key), (1 : Path)) ∈ ownershipOf overlapGroup := by
    simp [overlapGroup, ownershipOf]
  have h2 : ((2 : Key), (1 : Path)) ∈ ownershipOf overlapGroup := by
    simp [overlapGroup, ownershipOf]
  exact apply_ownership_disjoint h ⟨1, 1, 2, h1, h2, by decide⟩

/-- **TG-6（duplicate-owner 反例）**：重叠所有权必须被拒绝，否则同一文件有两个 owner。 -/
theorem duplicate_owner_counterexample :
    ∃ g : Group, ¬ Valid g ∧
      ∃ p : Path, ∃ k1 k2 : Key,
        (k1, p) ∈ ownershipOf g ∧ (k2, p) ∈ ownershipOf g ∧ k1 ≠ k2 := by
  refine ⟨overlapGroup, overlapGroup_invalid, 1, 1, 2, ?_, ?_, by decide⟩
  · simp [overlapGroup, ownershipOf]
  · simp [overlapGroup, ownershipOf]

/-! ## skip / stale state -/

/-- **TG-7（NoFalseSkip）**：只有 target 已经是规范状态时才会 skip。 -/
theorem no_false_skip {s : State} {g : Group} (hv : Valid g) :
    applySkip s g = s → s.targetFiles = specFiles g := by
  intro h
  unfold applySkip at h
  by_cases hu : upToDate s g
  · exact hu.1
  · rw [if_neg hu] at h
    have hc : s = canonical g := by
      rw [apply_valid hv] at h
      exact h.symm
    rw [hc]
    exact canonical_target g

def staleGroup : Group where
  target := 1
  entries := [{ key := 1, files := {1}, digest := 7 }]

theorem staleGroup_valid : Valid staleGroup := by
  refine ⟨by simp [staleGroup], ?_⟩
  intro a ha b hb hne
  simp [staleGroup] at ha hb
  subst ha
  subst hb
  exact absurd rfl hne

/-- state 落后/超前：records 与组一致，但 target 文件缺失（stale）。 -/
def staleState : State where
  targetFiles := ∅
  ownership := ∅
  records := recordsOf staleGroup
  publishCount := 1

/-- **TG-8（stale-state-skip 反例）**：只看 state 的 skip 会漏装文件。 -/
theorem stale_skip_counterexample :
    ∃ s : State, ∃ g : Group, Valid g ∧ s.records = recordsOf g ∧
      s.targetFiles ≠ specFiles g ∧ staleSkip s g = s := by
  refine ⟨staleState, staleGroup, staleGroup_valid, rfl, ?_, ?_⟩
  · simp [staleState, staleGroup, specFiles]
  · simp [staleSkip, staleState, staleGroup, recordsOf]

/-! ## 非幂等 append 反例 -/

def oneGroup : Group where
  target := 1
  entries := [{ key := 1, files := {1}, digest := 0 }]

def emptyState : State where
  targetFiles := ∅
  ownership := ∅
  records := []
  publishCount := 0

/-- **TG-9（non-idempotent-append 反例）**：append 语义下重复 apply 不相等。 -/
theorem append_not_idempotent :
    ∃ s : State, ∃ g : Group, appendApply (appendApply s g) g ≠ appendApply s g := by
  refine ⟨emptyState, oneGroup, ?_⟩
  simp [appendApply, emptyState, oneGroup]

/-! ## 部分发布反例 -/

def twoKeyGroup : Group where
  target := 1
  entries := [{ key := 1, files := {1}, digest := 0 },
              { key := 2, files := {2}, digest := 1 }]

/-- **TG-10（publish-partial 反例）**：逐 key 发布会产生既非旧状态、也非完整新组的中间态。 -/
theorem twoKeyGroup_valid : Valid twoKeyGroup := by
  refine ⟨by simp [twoKeyGroup], ?_⟩
  intro a ha b hb hne
  simp [twoKeyGroup] at ha hb
  rcases ha with rfl | rfl <;> rcases hb with rfl | rfl
  · exact absurd rfl hne
  · simp
  · simp
  · exact absurd rfl hne

theorem partial_not_atomic :
    ∃ s : State, ∃ g : Group, Valid g ∧
      ∃ e ∈ g.entries,
        (partialApply s e).targetFiles ≠ s.targetFiles ∧
        (partialApply s e).targetFiles ≠ specFiles g := by
  refine ⟨emptyState, twoKeyGroup, twoKeyGroup_valid,
          { key := 1, files := {1}, digest := 0 }, by simp [twoKeyGroup], ?_, ?_⟩
  · simp [partialApply, emptyState]
  · decide

end

end BucketSync.TargetGroup
