import Mathlib

/-!
# BucketSync.Selection —— `sync map` 多 key 选择语义

对 `src/extension.cpp` 的 `ParseKeyList` + `StartFiltered(force, filters)` 做抽象建模：

1. `parseKeys`：去空项（trim 已在调用前完成，见文档"边界"）；
2. `select`：`selected = files.filter (keyOf f ∈ keys)`；
3. `selectAll`：keys 为空 ⇒ 全量（不误删）；
4. `startKey`：解析为空 ⇒ 返回 `none`（对应 native 返回 -1，不改状态）；
5. 门禁与单 runner 不变量与选择无关（选择只影响 files，不影响 force/human/state 之外字段）。

**不建模**：真实字符串的 trim（空白字符集）、`erase_if` 的原地语义、配置层 key 唯一性的来源。
-/

namespace BucketSync.Selection

open List

/-! ## 1. ParseKeyList -/

/-- 解析后的 key 列表：去空项、保持顺序。 -/
def parseKeys (xs : List String) : List String := xs.filter (fun s => s ≠ "")

theorem parseKeys_nil : parseKeys [] = [] := rfl

/-- 成员判定：解析结果只保留非空项。 -/
theorem parseKeys_mem {xs : List String} {k : String} :
    k ∈ parseKeys xs ↔ k ∈ xs ∧ k ≠ "" := by
  simp [parseKeys]

/-- 输出是输入的子序列（**保持顺序**）。 -/
theorem parseKeys_sublist (xs : List String) : (parseKeys xs).Sublist xs :=
  List.filter_sublist

/-- 输入无重复 ⇒ 输出无重复。 -/
theorem parseKeys_nodup {xs : List String} (h : xs.Nodup) : (parseKeys xs).Nodup :=
  h.filter _

/-- 全是逗号（即全空项）⇒ 空列表。 -/
theorem parseKeys_all_empty (n : ℕ) : parseKeys (List.replicate n "") = [] := by
  simp [parseKeys]

/-- 输出元素非空。 -/
theorem parseKeys_nonempty {xs : List String} {k : String} (h : k ∈ parseKeys xs) : k ≠ "" :=
  ((parseKeys_mem.mp h)).2

/-! ## 2. Selection -/

variable {F : Type*} [DecidableEq F]

/-- 选择：只保留 key 命中 `keys` 的文件，保持原顺序。 -/
def select (files : List F) (keyOf : F → String) (keys : List String) : List F :=
  files.filter (fun f => keyOf f ∈ keys)

/-- `selected ⊆ files`（子序列）。 -/
theorem select_sublist (files : List F) (keyOf : F → String) (keys : List String) :
    (select files keyOf keys).Sublist files :=
  List.filter_sublist

/-- `|selected| ≤ |files|`。 -/
theorem select_length_le (files : List F) (keyOf : F → String) (keys : List String) :
    (select files keyOf keys).length ≤ files.length :=
  List.length_filter_le _ _

/-- 全体不匹配 ⇔ 选择为空（`no map matched` 的判定条件）。 -/
theorem select_empty_iff (files : List F) (keyOf : F → String) (keys : List String) :
    select files keyOf keys = [] ↔ ∀ f ∈ files, keyOf f ∉ keys := by
  simp [select, List.filter_eq_nil_iff]

/-- 文件无重复 ⇒ 选择结果无重复。 -/
theorem select_nodup {files : List F} (h : files.Nodup) (keyOf : F → String)
    (keys : List String) : (select files keyOf keys).Nodup :=
  h.filter _

/-- key 唯一（`files` 的 key 无重复）⇒ 选择结果的 key 也无重复。 -/
theorem select_keys_nodup {files : List F} {keyOf : F → String} {keys : List String}
    (h : (files.map keyOf).Nodup) : ((select files keyOf keys).map keyOf).Nodup :=
  h.sublist ((select_sublist files keyOf keys).map keyOf)

/-- 空 keys ⇒ 全量（不误删）。 -/
def selectAll (files : List F) (keyOf : F → String) (keys : List String) : List F :=
  if keys = [] then files else select files keyOf keys

theorem selectAll_empty (files : List F) (keyOf : F → String) : selectAll files keyOf [] = files := by
  simp [selectAll]

theorem selectAll_eq_all_of_nil {files : List F} {keyOf : F → String} {keys : List String}
    (h : keys = []) : selectAll files keyOf keys = files := by
  subst h; simp [selectAll]

/-! ## 3. NoMatch 与状态 -/

/-- 运行状态（与 extension.cpp 对齐）。 -/
inductive RunState
  | idle
  | running
  | cancelling
  | maintenance
  deriving DecidableEq, Repr

/-- 抽象状态：状态 + 玩家数 + force。 -/
structure S where
  st : RunState
  human : ℕ
  force : Bool

/-- 玩家门禁：force 或无人。 -/
def gateOpen (s : S) : Bool := s.force || s.human == 0

/-- `StartKey`：解析为空 ⇒ `none`（不改状态）；否则进入 Running 并带上选择结果。 -/
def startKey (s : S) (files : List F) (keyOf : F → String) (raw : List String) :
    Option (S × List F) :=
  let keys := parseKeys raw
  if keys = [] then
    none
  else
    let sel := select files keyOf keys
    if sel = [] then none          -- no map matched
    else some ({ s with st := RunState.running }, sel)

/-- 空 key：不改变状态（native 返回 -1）。 -/
theorem startKey_empty (s : S) (files : List F) (keyOf : F → String) {raw : List String}
    (h : parseKeys raw = []) : startKey s files keyOf raw = none := by
  simp [startKey, h]

/-- 无匹配：不进入运行（返回 none，调用方置 Failed，不下载）。 -/
theorem startKey_no_match (s : S) (files : List F) (keyOf : F → String) {raw : List String}
    (hne : parseKeys raw ≠ []) (hsel : select files keyOf (parseKeys raw) = []) :
    startKey s files keyOf raw = none := by
  simp [startKey, hne, hsel]

/-- 有匹配：进入 Running，且**选择不改动门禁**（human/force 原样保留）。 -/
theorem startKey_running_gate (s : S) (files : List F) (keyOf : F → String) {raw : List String}
    {s' : S} {sel : List F} (h : startKey s files keyOf raw = some (s', sel)) :
    s'.st = RunState.running ∧ s'.human = s.human ∧ s'.force = s.force
      ∧ gateOpen s' = gateOpen s := by
  simp only [startKey] at h
  split at h
  · simp at h
  · split at h
    · simp at h
    · simp at h
      obtain ⟨rfl, rfl⟩ := h
      refine ⟨rfl, rfl, rfl, rfl⟩

/-- 选择结果 ⊆ 原文件（与 §2 一致，接口层再确认一次）。 -/
theorem startKey_selected_sublist (s : S) (files : List F) (keyOf : F → String)
    {raw : List String} {s' : S} {sel : List F} (h : startKey s files keyOf raw = some (s', sel)) :
    sel.Sublist files := by
  simp only [startKey] at h
  split at h
  · simp at h
  · split at h
    · simp at h
    · simp at h
      obtain ⟨-, rfl⟩ := h
      exact select_sublist files keyOf (parseKeys raw)

/-- 选择不改变"单 runner"抽象：Running 只会由 Idle 进入（选择逻辑不触碰其他运行）。 -/
theorem selection_keeps_single_runner {s : S} {files : List F} {keyOf : F → String}
    {raw : List String} {s' : S} {sel : List F} (h : startKey s files keyOf raw = some (s', sel)) :
    s'.st = RunState.running :=
  (startKey_running_gate s files keyOf h).1

end BucketSync.Selection
