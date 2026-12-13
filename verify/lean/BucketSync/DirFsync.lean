import Mathlib

/-!
# BucketSync.DirFsync —— 目录 fsync 的崩溃一致性

对 `src/base/util/fsync.cpp`（`FsyncFile` / `FsyncDirectory`）、
`src/base/download/publisher.cpp`（`PublishExtracted`：rename / `RENAME_EXCHANGE`
之后 `FsyncDirectory(target)`）、`src/base/state/state_store.cpp`
（`StateStore::Save`：temp → `FsyncFile` → rename → `FsyncDirectory`）与
`src/base/download/file_downloader.cpp`（`rename(part,target)` 后 `FsyncDirectory`）
做抽象建模。

模型的粒度：**命名空间持久性**。`targetEntry` 是父目录里的逻辑目录项，
`entryDurable` 是崩溃后仍可见的那份；rename/exchange 只改前者，只有父目录 fsync
才把后者推进。`contentsDurable` 表示被发布的新树**自己的**目录项（staging/merge
内部的文件与子目录）是否持久：当前实现只 fsync target 的父目录，没有 fsync
staging 树本身，`no_tree_fsync_counterexample` 给出这条缺陷的反例。
state 清单用一次 `stateCommit` 抽象（temp → fsync → rename → dir fsync 的原子化；
细粒度顺序由 `verify/tla/BucketSyncDirFsync.tla` 覆盖），但它必须先有
`parentFsynced`。

崩溃后可见内容由 `visibleOf entryDurable contentsDurable targetExists` 计算。

**边界**：不建模文件数据 fsync（`BucketSyncDurable` 覆盖）、ext4 journal 的“顺带
提交”、`FsyncDirectory` 的错误码；只证明目录项/内容持久性与可见性的顺序关系。
-/

namespace BucketSync.DirFsync

/-- 父目录里的 target 目录项。 -/
inductive Entry where
  | none
  | new
  deriving DecidableEq, Repr

/-- 崩溃后可见的 target 内容。 -/
inductive View where
  | none
  | absent
  | old
  | new
  | incomplete
  deriving DecidableEq, Repr

/-- 崩溃后可见内容：目录项 durable 才可见；新树内部目录项 durable 才完整。 -/
def visibleOf (entryDur : Entry) (contentsDur : Bool) (targetExists : Bool) : View :=
  match entryDur with
  | Entry.none => if targetExists then View.old else View.absent
  | Entry.new => if contentsDur then View.new else View.incomplete

/-- 一次发布 + 状态落盘运行的抽象状态。 -/
structure M where
  targetExists : Bool
  targetEntry : Entry
  entryDurable : Entry
  contentsDurable : Bool
  parentFsynced : Bool
  stateDurable : Bool
  stateFileFsynced : Bool
  crashed : Bool

/-- 初始状态。 -/
def init (targetExists : Bool) : M where
  targetExists := targetExists
  targetEntry := Entry.none
  entryDurable := Entry.none
  contentsDurable := false
  parentFsynced := false
  stateDurable := false
  stateFileFsynced := false
  crashed := false

/-- 崩溃后可见的 target 内容；未崩溃时为 `none`。 -/
def visible (m : M) : View :=
  if m.crashed then visibleOf m.entryDurable m.contentsDurable m.targetExists
  else View.none

/-- state 记录在崩溃后是否可见。 -/
def stateVisible (m : M) : Prop := m.crashed = true ∧ m.stateDurable = true

/-- 正确实现的一步转移（state 的 temp/fsync/rename/dirsync 由 `stateCommit`
原子化；细粒度顺序见 TLA 模型）。 -/
inductive Step : M → M → Prop
  | fsyncContents {m : M} (hc : m.contentsDurable = false)
      (hn : m.targetEntry = Entry.none) (hcr : m.crashed = false) :
      Step m { m with contentsDurable := true }
  | renameNew {m : M} (he : m.targetEntry = Entry.none) (hx : m.targetExists = false)
      (hc : m.contentsDurable = true) (hcr : m.crashed = false) :
      Step m { m with targetEntry := Entry.new }
  | exchange {m : M} (he : m.targetEntry = Entry.none) (hx : m.targetExists = true)
      (hc : m.contentsDurable = true) (hcr : m.crashed = false) :
      Step m { m with targetEntry := Entry.new }
  | fsyncParent {m : M} (he : m.targetEntry = Entry.new)
      (hf : m.parentFsynced = false) (hcr : m.crashed = false) :
      Step m { m with entryDurable := Entry.new, parentFsynced := true }
  | stateCommit {m : M} (hp : m.parentFsynced = true) (hd : m.stateDurable = false)
      (hcr : m.crashed = false) :
      Step m { m with stateDurable := true, stateFileFsynced := true }
  | crash {m : M} (hcr : m.crashed = false) :
      Step m { m with crashed := true }

/-- 任意有限步可达。 -/
def Reachable (m : M) : Prop :=
  Relation.ReflTransGen Step (init m.targetExists) m

/-- 正确实现的不变量。 -/
structure Inv (m : M) : Prop where
  /-- durable 目录项只可能来自父目录 fsync。 -/
  durableNeedsFsync : m.entryDurable = Entry.new → m.parentFsynced = true
  /-- 父目录 fsync 过的目录项一定是 new。 -/
  parentFsyncDurable : m.parentFsynced = true → m.entryDurable = Entry.new
  /-- rename/exchange 只会产生 new。 -/
  noMixedEntry : m.targetEntry ≠ Entry.none → m.targetEntry = Entry.new
  noMixedDurable : m.entryDurable ≠ Entry.none → m.entryDurable = Entry.new
  /-- 逻辑目录项 new ⇒ 新树内部目录项已 fsync。 -/
  entryNeedsContents : m.targetEntry = Entry.new → m.contentsDurable = true
  /-- durable 目录项 new ⇒ 新树内部目录项已 fsync。 -/
  durableNeedsContents : m.entryDurable = Entry.new → m.contentsDurable = true
  /-- state 只有在 target 目录项 + 内容都 durable 之后才 durable。 -/
  stateNeedsTarget :
    m.stateDurable = true →
      (m.parentFsynced = true ∧ m.entryDurable = Entry.new ∧ m.contentsDurable = true)
  /-- state 的内容在提交前 fsync 过。 -/
  stateNeedsFile : m.stateDurable = true → m.stateFileFsynced = true

theorem inv_init (targetExists : Bool) : Inv (init targetExists) where
  durableNeedsFsync := by simp [init]
  parentFsyncDurable := by simp [init]
  noMixedEntry := by simp [init]
  noMixedDurable := by simp [init]
  entryNeedsContents := by simp [init]
  durableNeedsContents := by simp [init]
  stateNeedsTarget := by simp [init]
  stateNeedsFile := by simp [init]

theorem step_durableNeedsFsync {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.entryDurable = Entry.new → m'.parentFsynced = true := by
  cases hs with
  | fsyncContents hc hn hcr =>
      intro he; dsimp only at he ⊢; exact h.durableNeedsFsync he
  | renameNew he hx hc hcr =>
      intro hd; dsimp only at hd ⊢; exact h.durableNeedsFsync hd
  | exchange he hx hc hcr =>
      intro hd; dsimp only at hd ⊢; exact h.durableNeedsFsync hd
  | fsyncParent he hf hcr => intro _; rfl
  | stateCommit hp hd hcr =>
      intro he; dsimp only at he ⊢; exact h.durableNeedsFsync he
  | crash hcr =>
      intro he; dsimp only at he ⊢; exact h.durableNeedsFsync he

theorem step_parentFsyncDurable {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.parentFsynced = true → m'.entryDurable = Entry.new := by
  cases hs with
  | fsyncContents hc hn hcr =>
      intro hp; dsimp only at hp ⊢; exact h.parentFsyncDurable hp
  | renameNew he hx hc hcr =>
      intro hp; dsimp only at hp ⊢; exact h.parentFsyncDurable hp
  | exchange he hx hc hcr =>
      intro hp; dsimp only at hp ⊢; exact h.parentFsyncDurable hp
  | fsyncParent he hf hcr => intro _; rfl
  | stateCommit hp hd hcr =>
      intro hp'; dsimp only at hp' ⊢; exact h.parentFsyncDurable hp'
  | crash hcr =>
      intro hp; dsimp only at hp ⊢; exact h.parentFsyncDurable hp

theorem step_noMixedEntry {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.targetEntry ≠ Entry.none → m'.targetEntry = Entry.new := by
  cases hs with
  | fsyncContents hc hn hcr =>
      intro hne; dsimp only at hne ⊢; exact h.noMixedEntry hne
  | renameNew he hx hc hcr => intro _; rfl
  | exchange he hx hc hcr => intro _; rfl
  | fsyncParent he hf hcr =>
      intro hne; dsimp only at hne ⊢; exact h.noMixedEntry hne
  | stateCommit hp hd hcr =>
      intro hne; dsimp only at hne ⊢; exact h.noMixedEntry hne
  | crash hcr =>
      intro hne; dsimp only at hne ⊢; exact h.noMixedEntry hne

theorem step_noMixedDurable {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.entryDurable ≠ Entry.none → m'.entryDurable = Entry.new := by
  cases hs with
  | fsyncContents hc hn hcr =>
      intro hne; dsimp only at hne ⊢; exact h.noMixedDurable hne
  | renameNew he hx hc hcr =>
      intro hne; dsimp only at hne ⊢; exact h.noMixedDurable hne
  | exchange he hx hc hcr =>
      intro hne; dsimp only at hne ⊢; exact h.noMixedDurable hne
  | fsyncParent he hf hcr => intro _; rfl
  | stateCommit hp hd hcr =>
      intro hne; dsimp only at hne ⊢; exact h.noMixedDurable hne
  | crash hcr =>
      intro hne; dsimp only at hne ⊢; exact h.noMixedDurable hne

theorem step_entryNeedsContents {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.targetEntry = Entry.new → m'.contentsDurable = true := by
  cases hs with
  | fsyncContents hc hn hcr => intro _; rfl
  | renameNew he hx hc hcr => intro _; dsimp only; exact hc
  | exchange he hx hc hcr => intro _; dsimp only; exact hc
  | fsyncParent he hf hcr =>
      intro he; dsimp only at he ⊢; exact h.entryNeedsContents he
  | stateCommit hp hd hcr =>
      intro he; dsimp only at he ⊢; exact h.entryNeedsContents he
  | crash hcr =>
      intro he; dsimp only at he ⊢; exact h.entryNeedsContents he

theorem step_durableNeedsContents {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.entryDurable = Entry.new → m'.contentsDurable = true := by
  cases hs with
  | fsyncContents hc hn hcr => intro _; rfl
  | renameNew he hx hc hcr =>
      intro hd; dsimp only at hd ⊢; exact h.durableNeedsContents hd
  | exchange he hx hc hcr =>
      intro hd; dsimp only at hd ⊢; exact h.durableNeedsContents hd
  | fsyncParent he hf hcr =>
      intro _; dsimp only; exact h.entryNeedsContents he
  | stateCommit hp hd hcr =>
      intro he; dsimp only at he ⊢; exact h.durableNeedsContents he
  | crash hcr =>
      intro he; dsimp only at he ⊢; exact h.durableNeedsContents he

theorem step_stateNeedsTarget {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.stateDurable = true →
      (m'.parentFsynced = true ∧ m'.entryDurable = Entry.new ∧ m'.contentsDurable = true) := by
  cases hs with
  | fsyncContents hc hn hcr =>
      intro hd; dsimp only at hd ⊢
      exact ⟨(h.stateNeedsTarget hd).1, (h.stateNeedsTarget hd).2.1, rfl⟩
  | renameNew he hx hc hcr =>
      intro hd; dsimp only at hd ⊢; exact h.stateNeedsTarget hd
  | exchange he hx hc hcr =>
      intro hd; dsimp only at hd ⊢; exact h.stateNeedsTarget hd
  | fsyncParent he hf hcr =>
      intro hd; dsimp only at hd ⊢
      exact ⟨rfl, rfl, h.entryNeedsContents he⟩
  | stateCommit hp hd hcr =>
      intro _; dsimp only
      exact ⟨hp, h.parentFsyncDurable hp, h.durableNeedsContents (h.parentFsyncDurable hp)⟩
  | crash hcr =>
      intro hd; dsimp only at hd ⊢; exact h.stateNeedsTarget hd

theorem step_stateNeedsFile {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.stateDurable = true → m'.stateFileFsynced = true := by
  cases hs with
  | fsyncContents hc hn hcr =>
      intro hd; dsimp only at hd ⊢; exact h.stateNeedsFile hd
  | renameNew he hx hc hcr =>
      intro hd; dsimp only at hd ⊢; exact h.stateNeedsFile hd
  | exchange he hx hc hcr =>
      intro hd; dsimp only at hd ⊢; exact h.stateNeedsFile hd
  | fsyncParent he hf hcr =>
      intro hd; dsimp only at hd ⊢; exact h.stateNeedsFile hd
  | stateCommit hp hd hcr => intro _; rfl
  | crash hcr =>
      intro hd; dsimp only at hd ⊢; exact h.stateNeedsFile hd

theorem inv_preserved {m m' : M} (h : Inv m) (hs : Step m m') : Inv m' where
  durableNeedsFsync := step_durableNeedsFsync h hs
  parentFsyncDurable := step_parentFsyncDurable h hs
  noMixedEntry := step_noMixedEntry h hs
  noMixedDurable := step_noMixedDurable h hs
  entryNeedsContents := step_entryNeedsContents h hs
  durableNeedsContents := step_durableNeedsContents h hs
  stateNeedsTarget := step_stateNeedsTarget h hs
  stateNeedsFile := step_stateNeedsFile h hs

theorem rt_inv {a b : M} (h : Relation.ReflTransGen Step a b) (ha : Inv a) : Inv b := by
  induction h with
  | refl => exact ha
  | tail _ hs ih => exact inv_preserved ih hs

theorem reachable_inv {m : M} (h : Reachable m) : Inv m := by
  unfold Reachable at h
  exact rt_inv h (inv_init m.targetExists)

/-! ## 主定理（正确实现） -/

/-- `visibleOf` 只会给出完整/旧/缺席，不会 mixed 或 incomplete（前提成立时）。 -/
theorem visibleOf_consistent {e : Entry} {c t : Bool}
    (hc : e = Entry.new → c = true) :
    visibleOf e c t ≠ View.incomplete := by
  cases e with
  | none =>
      by_cases ht : t = true
      · simp [visibleOf, ht]
      · simp [visibleOf, ht]
  | new =>
      have hct : c = true := hc rfl
      simp [visibleOf, hct]

/-- **D-1（可见 target ⇒ 目录项已 fsync）**。 -/
theorem crash_visible_implies_fsync {m : M} (h : Reachable m)
    (hc : m.crashed = true) (hv : visible m = View.new) : m.parentFsynced = true := by
  have hinv := reachable_inv h
  unfold visible at hv
  simp [hc] at hv
  have hdur : m.entryDurable = Entry.new := by
    cases he : m.entryDurable with
    | none =>
        rw [he] at hv
        have hnone : visibleOf Entry.none m.contentsDurable m.targetExists ≠ View.new := by
          by_cases ht : m.targetExists = true
          · simp [visibleOf, ht]
          · simp [visibleOf, ht]
        exact absurd hv hnone
    | new => rfl
  exact hinv.durableNeedsFsync hdur

/-- **D-2（state 存在 ⇒ target 可见且完整）**。 -/
theorem state_implies_target_durable {m : M} (h : Reachable m)
    (hs : stateVisible m) : visible m = View.new := by
  have hinv := reachable_inv h
  obtain ⟨hc, hd⟩ := hs
  have hst := hinv.stateNeedsTarget hd
  unfold visible
  simp [hc, hst.2.1, hst.2.2, visibleOf]

/-- **D-3（未 fsync 的 rename 不得标记 durable）**。 -/
theorem no_false_durable {m : M} (h : Reachable m)
    (hd : m.entryDurable = Entry.new) : m.parentFsynced = true :=
  (reachable_inv h).durableNeedsFsync hd

/-- **D-4（崩溃后只能看到完整旧树或完整新树）**。 -/
theorem crash_keeps_consistent {m : M} (h : Reachable m)
    (hc : m.crashed = true) : visible m ≠ View.incomplete := by
  have hinv := reachable_inv h
  unfold visible
  simp [hc]
  exact visibleOf_consistent hinv.durableNeedsContents

/-- **D-5（state 文件内容在提交前 fsync）**。 -/
theorem state_file_durable {m : M} (h : Reachable m)
    (hd : m.stateDurable = true) : m.stateFileFsynced = true :=
  (reachable_inv h).stateNeedsFile hd

/-! ## 缺陷反例（说明缺少某一步就是不安全的） -/

/-- 缺父目录 fsync 的“缺陷实现”：rename 直接改 durable 目录项。 -/
inductive StepNoDirFsync : M → M → Prop
  | fsyncContents {m : M} (hc : m.contentsDurable = false)
      (hn : m.targetEntry = Entry.none) (hx : m.crashed = false) :
      StepNoDirFsync m { m with contentsDurable := true }
  | renameNew {m : M} (he : m.targetEntry = Entry.none) (hx : m.targetExists = false)
      (hc : m.contentsDurable = true) (hx2 : m.crashed = false) :
      StepNoDirFsync m { m with targetEntry := Entry.new, entryDurable := Entry.new }
  | crash {m : M} (hx : m.crashed = false) :
      StepNoDirFsync m { m with crashed := true }

/-- **反例 D-1'**：没有父目录 fsync，崩溃后仍可能看到 `new`。 -/
theorem no_dir_fsync_counterexample :
    ∃ m : M, Relation.ReflTransGen StepNoDirFsync (init false) m ∧
      m.crashed = true ∧ visible m = View.new ∧ m.parentFsynced = false := by
  let s0 : M := init false
  let s1 : M := { s0 with contentsDurable := true }
  let s2 : M := { s1 with targetEntry := Entry.new, entryDurable := Entry.new }
  let s3 : M := { s2 with crashed := true }
  have h1 : StepNoDirFsync s0 s1 :=
    StepNoDirFsync.fsyncContents (by simp [s0, init]) (by simp [s0, init])
      (by simp [s0, init])
  have h2 : StepNoDirFsync s1 s2 :=
    StepNoDirFsync.renameNew (by simp [s1, s0, init]) (by simp [s1, s0, init])
      (by simp [s1, s0, init]) (by simp [s1, s0, init])
  have h3 : StepNoDirFsync s2 s3 := StepNoDirFsync.crash (by simp [s2, s1, s0, init])
  refine ⟨s3, ?_, by simp [s3], ?_, by simp [s3, s2, s1, s0, init]⟩
  · exact Relation.ReflTransGen.tail
      (Relation.ReflTransGen.tail (Relation.ReflTransGen.single h1) h2) h3
  · simp [visible, s3, s2, s1, s0, init, visibleOf]

/-- 缺“新树内部目录项 fsync”的缺陷实现（当前 publisher/archive 的形态）。 -/
inductive StepNoTreeFsync : M → M → Prop
  | renameNew {m : M} (he : m.targetEntry = Entry.none) (hx : m.targetExists = false)
      (hcr : m.crashed = false) :
      StepNoTreeFsync m { m with targetEntry := Entry.new }
  | fsyncParent {m : M} (he : m.targetEntry = Entry.new) (hf : m.parentFsynced = false)
      (hcr : m.crashed = false) :
      StepNoTreeFsync m { m with entryDurable := Entry.new, parentFsynced := true }
  | crash {m : M} (hcr : m.crashed = false) :
      StepNoTreeFsync m { m with crashed := true }

/-- **反例 D-4'**：只 fsync 父目录 ⇒ 崩溃后可见半成品 target。 -/
theorem no_tree_fsync_counterexample :
    ∃ m : M, Relation.ReflTransGen StepNoTreeFsync (init false) m ∧
      m.crashed = true ∧ visible m = View.incomplete := by
  let s0 : M := init false
  let s1 : M := { s0 with targetEntry := Entry.new }
  let s2 : M := { s1 with entryDurable := Entry.new, parentFsynced := true }
  let s3 : M := { s2 with crashed := true }
  have h1 : StepNoTreeFsync s0 s1 :=
    StepNoTreeFsync.renameNew (by simp [s0, init]) (by simp [s0, init])
      (by simp [s0, init])
  have h2 : StepNoTreeFsync s1 s2 :=
    StepNoTreeFsync.fsyncParent (by simp [s1, s0, init]) (by simp [s1, s0, init])
      (by simp [s1, s0, init])
  have h3 : StepNoTreeFsync s2 s3 := StepNoTreeFsync.crash (by simp [s2, s1, s0, init])
  refine ⟨s3, ?_, by simp [s3], ?_⟩
  · exact Relation.ReflTransGen.tail
      (Relation.ReflTransGen.tail (Relation.ReflTransGen.single h1) h2) h3
  · simp [visible, s3, s2, s1, s0, init, visibleOf]

/-- state 抢在 target 目录项 fsync 之前提交的缺陷实现。 -/
inductive StepStateFirst : M → M → Prop
  | stateCommit {m : M} (hd : m.stateDurable = false) (hcr : m.crashed = false) :
      StepStateFirst m { m with stateDurable := true, stateFileFsynced := true }
  | crash {m : M} (hcr : m.crashed = false) :
      StepStateFirst m { m with crashed := true }

/-- **反例 D-2'**：state 先落盘 ⇒ 崩溃后 state 指向看不见的 target。 -/
theorem state_before_fsync_counterexample :
    ∃ m : M, Relation.ReflTransGen StepStateFirst (init false) m ∧
      stateVisible m ∧ visible m = View.absent := by
  let s0 : M := init false
  let s1 : M := { s0 with stateDurable := true, stateFileFsynced := true }
  let s2 : M := { s1 with crashed := true }
  have h1 : StepStateFirst s0 s1 :=
    StepStateFirst.stateCommit (by simp [s0, init]) (by simp [s0, init])
  have h2 : StepStateFirst s1 s2 := StepStateFirst.crash (by simp [s1, s0, init])
  refine ⟨s2, ?_, by simp [stateVisible, s2, s1], ?_⟩
  · exact Relation.ReflTransGen.tail (Relation.ReflTransGen.single h1) h2
  · simp [visible, s2, s1, s0, init, visibleOf]

end BucketSync.DirFsync
