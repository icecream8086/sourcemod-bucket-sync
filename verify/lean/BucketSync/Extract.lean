import Mathlib

/-!
# BucketSync.Extract —— 流式 / after 模式解压发布的抽象模型

对 `src/base/downloader.cpp` 的 `DownloadArchive` + `PublishExtracted` +
`CopyTargetTree` + `SwapDirectories` 与 `src/base/archive.cpp` 的
`ArchiveExtractor` 做抽象建模：

* `Feed`：压缩字节到达后喂给 `ArchiveExtractor`（`Stream` 边下边喂，`After`
  先落 `<target>.extract.tmp.part` 再整体喂）；
* `Extract`：条目只写入 **staging**（`<target>.extract.tmp`），target 不受影响；
* `Finish`：只有 `fed = total` 且没有失败/取消时才可能成功；
* `Publish`：`Finish` 成功后**整棵树一次原子发布**（新建 target 时
  `rename(staging,target)`；已有 target 时先在私有 merge 树里合并，再
  `renameat2(RENAME_EXCHANGE)` 交换）；
* `PublishFail`：merge/交换失败 ⇒ `failed`，target 保持原样；
* `Cancel`：token 在发布前检查，取消时 target 保持原样（**发布后才到的取消
  不会撤回已发布内容**——模型里发布是原子一步，取消只在 target 未被发布过时生效）；
* `Garbage`：`.tar.gz`/`.tar.zst` 不再启用 libarchive raw fallback，非裸流遇到
  垃圾字节直接失败，target 不受影响；
* `init`：after 模式只在 `.part.meta` 的 **label + 总大小 + 源 identity
  (`etag:...|mtime:...`)** 全部匹配且 `partBytes ≤ total` 时续传，identity 为空
  即重启；stream 模式永远从 0 开始。

**边界**（C++ 不保证 / 模型不覆盖）：

1. 一次运行一个 target；多 target 由 `BucketSync.Remote` 建模。
2. 模型把发布抽象成"整棵树一次集合迁移"：这正好对应 `PublishExtracted` 的
   新建 rename 或 merge 树 + `RENAME_EXCHANGE`。真正不原子的部分（在私有 merge
   树里逐文件 hardlink/overlay）不可见，因此"崩溃后 target 是旧树或新树"成立。
3. 不建模 libarchive 的格式解析细节（路径穿越 / 符号链接 / 设备文件拒绝由 C++
   守卫，模型只关心"条目集合"）。
4. `Fail` 不发生在发布之后：发布是最后一步原子操作；发布失败走 `PublishFail`。
-/

namespace BucketSync.Extract

/-- 取包模式，对应 `ExtractMode`。 -/
inductive Mode
  | stream
  | after
  deriving DecidableEq, Repr

open Mode

/-- 归档种类（决定是否允许 libarchive raw fallback）。 -/
inductive ArchiveKind
  | tarGz
  | tarZst
  | bareZst
  | bareGz
  | other
  deriving DecidableEq, Repr

/-- raw fallback 只对**裸** `.zst` / `.gz` 单文件流启用；`.tar.gz` / `.tar.zst`
必须被识别成 tar，否则垃圾字节直接失败（`SingleArchiveFileName` 返回空）。 -/
def rawFallback : ArchiveKind → Bool
  | ArchiveKind.bareZst => true
  | ArchiveKind.bareGz => true
  | _ => false

theorem tar_archives_never_raw :
    rawFallback ArchiveKind.tarGz = false ∧ rawFallback ArchiveKind.tarZst = false :=
  ⟨rfl, rfl⟩

theorem raw_only_for_bare (k : ArchiveKind) (h : rawFallback k = true) :
    k = ArchiveKind.bareZst ∨ k = ArchiveKind.bareGz := by
  cases k <;> simp [rawFallback] at h ⊢

/-- after 模式的续传起点：label + 大小 + identity 全匹配且 `partBytes ≤ total`
才续传；identity 为空即重启（`Identity()` 为空串时 C++ 不续传）。 -/
def resumeOffsetOf (mode : Mode) (labelOk sizeOk identityOk : Bool)
    (partBytes total : ℕ) : ℕ :=
  if mode = Mode.after ∧ labelOk = true ∧ sizeOk = true ∧ identityOk = true ∧
      partBytes ≤ total then partBytes else 0

/-- 从 staging 里移除一个已发布的条目。 -/
def removeEntry (s : Set ℕ) (e : ℕ) : Set ℕ := s \ {e}

/-- 一次解压运行的抽象状态。 -/
structure M where
  /-- 取包模式。 -/
  mode : Mode
  /-- 归档种类（决定 raw fallback）。 -/
  kind : ArchiveKind
  /-- 源总字节数（`ByteSource::Size()`）。 -/
  total : ℕ
  /-- 运行开始前 `<target>.extract.tmp.part` 的字节数。 -/
  partBytes : ℕ
  /-- `.part.meta` 里的 label（`item.label`）是否匹配。 -/
  metaLabel : Bool
  /-- `.part.meta` 里的总大小是否匹配。 -/
  metaSize : Bool
  /-- `.part.meta` 里的源 identity（`etag:...|mtime:...`）是否非空且匹配。 -/
  metaIdentity : Bool
  /-- 运行开始前 target 已有的条目集合。 -/
  target0 : Set ℕ
  /-- 已喂入的压缩字节数。 -/
  fed : ℕ
  /-- 已解出的条目集合。 -/
  extracted : Set ℕ
  /-- 仍在 staging（`<target>.extract.tmp`）里的条目集合。 -/
  staging : Set ℕ
  /-- target 里当前已有的条目集合。 -/
  target : Set ℕ
  /-- `ArchiveExtractor::Finish()` 是否成功。 -/
  finished : Bool
  /-- 本次运行是否失败。 -/
  failed : Bool
  /-- 本次运行是否被取消。 -/
  cancelled : Bool
  /-- 本次运行的续传起点（stream 恒为 0；after 仅 identity 全匹配时非 0）。 -/
  resumeOffset : ℕ

/-- 运行初始状态（对应 `DownloadArchive` 进入时的状态）。 -/
def init (mode : Mode) (kind : ArchiveKind) (total partBytes : ℕ)
    (metaLabel metaSize metaIdentity : Bool) (target0 : Set ℕ) : M where
  mode := mode
  kind := kind
  total := total
  partBytes := partBytes
  metaLabel := metaLabel
  metaSize := metaSize
  metaIdentity := metaIdentity
  target0 := target0
  fed := resumeOffsetOf mode metaLabel metaSize metaIdentity partBytes total
  extracted := ∅
  staging := ∅
  target := target0
  finished := false
  failed := false
  cancelled := false
  resumeOffset := resumeOffsetOf mode metaLabel metaSize metaIdentity partBytes total

/-- 一步转移。 -/
inductive Step : M → M → Prop
  | feed {m : M} (hfin : m.finished = false) (hfail : m.failed = false)
      (hcancel : m.cancelled = false) (hbytes : m.fed < m.total) :
      Step m { m with fed := m.fed + 1 }
  | extract {m : M} (hfin : m.finished = false) (hfail : m.failed = false)
      (hcancel : m.cancelled = false) (e : ℕ) :
      Step m { m with extracted := insert e m.extracted, staging := insert e m.staging }
  | finish {m : M} (hbytes : m.fed = m.total) (hfail : m.failed = false)
      (hcancel : m.cancelled = false) :
      Step m { m with finished := true }
  | publish {m : M} (hfin : m.finished = true) (hfail : m.failed = false)
      (hcancel : m.cancelled = false) (hpub : m.target = m.target0) :
      Step m { m with target := m.target0 ∪ m.staging, staging := ∅ }
  | publishFail {m : M} (hfin : m.finished = true) (hfail : m.failed = false)
      (hcancel : m.cancelled = false) (hpub : m.target = m.target0) :
      Step m { m with failed := true, staging := ∅ }
  | fail {m : M} (hfin : m.finished = false) (hfail : m.failed = false)
      (hcancel : m.cancelled = false) :
      Step m { m with failed := true, staging := ∅ }
  | garbage {m : M} (hraw : rawFallback m.kind = false) (hfin : m.finished = false)
      (hfail : m.failed = false) (hcancel : m.cancelled = false) :
      Step m { m with failed := true, staging := ∅ }
  | cancel {m : M} (hpub : m.target = m.target0) (hfail : m.failed = false)
      (hcancel : m.cancelled = false) :
      Step m { m with cancelled := true, staging := ∅ }

/-- 从初始状态出发的任意有限步。 -/
def Reachable (m : M) : Prop :=
  Relation.ReflTransGen Step
    (init m.mode m.kind m.total m.partBytes m.metaLabel m.metaSize m.metaIdentity
      m.target0) m

/-- 单次运行的安全不变量。 -/
structure Inv (m : M) : Prop where
  /-- 不会喂入超过总字节数的数据。 -/
  allBytes : m.fed ≤ m.total
  /-- Finish 成功 ⇒ 每个压缩字节都喂过了。 -/
  finishAll : m.finished = true → m.fed = m.total
  /-- target 只会拿到"运行前就有的"或"已解出"的条目。 -/
  subset : m.target ⊆ m.target0 ∪ m.extracted
  /-- target 的变动只可能发生在 Finish 之后（或本来就没变动）。 -/
  afterFinish : m.target = m.target0 ∨ m.finished = true
  /-- 失败 / 取消时 target 与运行前完全一致。 -/
  failure : (m.failed = true ∨ m.cancelled = true) → m.target = m.target0
  /-- 续传只发生 label + 大小都匹配时。 -/
  resumeMeta : 0 < m.resumeOffset → (m.metaLabel = true ∧ m.metaSize = true)
  /-- 续传只发生在源 identity 匹配时。 -/
  resumeIdentity : 0 < m.resumeOffset → m.metaIdentity = true
  /-- stream 模式永远从 0 开始。 -/
  streamRestart : m.mode = Mode.stream → m.resumeOffset = 0
  /-- staging 里的条目一定解出过。 -/
  staging : m.staging ⊆ m.extracted

/-! ## 初始状态满足不变量 -/

theorem resumeOffsetOf_le_total (mode : Mode) (labelOk sizeOk identityOk : Bool)
    (partBytes total : ℕ) :
    resumeOffsetOf mode labelOk sizeOk identityOk partBytes total ≤ total := by
  unfold resumeOffsetOf
  split_ifs with h
  · exact h.2.2.2.2
  · exact Nat.zero_le _

theorem resumeOffsetOf_pos_meta (mode : Mode) (labelOk sizeOk identityOk : Bool)
    (partBytes total : ℕ) :
    0 < resumeOffsetOf mode labelOk sizeOk identityOk partBytes total →
      (labelOk = true ∧ sizeOk = true) := by
  unfold resumeOffsetOf
  split_ifs with h
  · intro _
    exact ⟨h.2.1, h.2.2.1⟩
  · intro h0
    exact absurd h0 (Nat.lt_irrefl 0)

theorem resumeOffsetOf_pos_identity (mode : Mode) (labelOk sizeOk identityOk : Bool)
    (partBytes total : ℕ) :
    0 < resumeOffsetOf mode labelOk sizeOk identityOk partBytes total →
      identityOk = true := by
  unfold resumeOffsetOf
  split_ifs with h
  · intro _
    exact h.2.2.2.1
  · intro h0
    exact absurd h0 (Nat.lt_irrefl 0)

theorem resumeOffsetOf_stream (labelOk sizeOk identityOk : Bool) (partBytes total : ℕ) :
    resumeOffsetOf Mode.stream labelOk sizeOk identityOk partBytes total = 0 := by
  simp [resumeOffsetOf]

theorem inv_init (mode : Mode) (kind : ArchiveKind) (total partBytes : ℕ)
    (metaLabel metaSize metaIdentity : Bool) (target0 : Set ℕ) :
    Inv (init mode kind total partBytes metaLabel metaSize metaIdentity target0) where
  allBytes :=
    resumeOffsetOf_le_total mode metaLabel metaSize metaIdentity partBytes total
  finishAll := by simp [init]
  subset := by simp [init]
  afterFinish := by simp [init]
  failure := by
    intro h
    simp [init] at h
  resumeMeta := resumeOffsetOf_pos_meta mode metaLabel metaSize metaIdentity partBytes total
  resumeIdentity :=
    resumeOffsetOf_pos_identity mode metaLabel metaSize metaIdentity partBytes total
  streamRestart := by
    intro h
    have hmode : mode = Mode.stream := h
    subst hmode
    exact resumeOffsetOf_stream metaLabel metaSize metaIdentity partBytes total
  staging := by simp [init]

/-! ## 一步保持 -/

theorem inv_step_allBytes {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.fed ≤ m'.total := by
  cases hs with
  | feed _ _ _ hlt =>
      simp
      omega
  | extract _ _ _ e => simpa using h.allBytes
  | finish _ _ _ => simpa using h.allBytes
  | publish _ _ _ _ => simpa using h.allBytes
  | publishFail _ _ _ _ => simpa using h.allBytes
  | fail _ _ _ => simpa using h.allBytes
  | garbage _ _ _ _ => simpa using h.allBytes
  | cancel _ _ _ => simpa using h.allBytes

theorem inv_step_finishAll {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.finished = true → m'.fed = m'.total := by
  intro hfin
  cases hs with
  | finish hbytes _ _ => simpa using hbytes
  | feed hf _ _ _ => simp [hf] at hfin
  | extract hf _ _ e => exact h.finishAll hfin
  | publish hf _ _ _ => exact h.finishAll hfin
  | publishFail hf _ _ _ => exact h.finishAll hfin
  | fail hf _ _ => simp [hf] at hfin
  | garbage _ hf _ _ => simp [hf] at hfin
  | cancel _ hf _ => exact h.finishAll hfin

theorem inv_step_subset {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.target ⊆ m'.target0 ∪ m'.extracted := by
  cases hs with
  | feed _ _ _ _ => exact h.subset
  | extract _ _ _ e =>
      intro x hx
      rcases h.subset hx with h0 | he
      · exact Or.inl h0
      · exact Or.inr (by simp only [Set.mem_insert_iff]; exact Or.inr he)
  | finish _ _ _ => exact h.subset
  | publish hfin hf hc hpub =>
      intro x hx
      have hx' : x ∈ m.target0 ∨ x ∈ m.staging := by
        simpa [Set.mem_union] using hx
      rcases hx' with h0 | hst
      · exact Or.inl h0
      · exact Or.inr (h.staging hst)
  | publishFail _ _ _ _ => exact h.subset
  | fail _ _ _ => exact h.subset
  | garbage _ _ _ _ => exact h.subset
  | cancel _ _ _ => exact h.subset

theorem inv_step_afterFinish {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.target = m'.target0 ∨ m'.finished = true := by
  cases hs with
  | feed _ _ _ _ => exact h.afterFinish
  | extract _ _ _ e => exact h.afterFinish
  | finish _ _ _ => exact Or.inr rfl
  | publish hfin hf hc hpub => exact Or.inr hfin
  | publishFail hfin hf hc hpub => exact Or.inr hfin
  | fail hfin _ _ =>
      rcases h.afterFinish with hh | hh
      · exact Or.inl hh
      · simp [hfin] at hh
  | garbage _ hfin _ _ =>
      rcases h.afterFinish with hh | hh
      · exact Or.inl hh
      · simp [hfin] at hh
  | cancel hpub _ _ => exact Or.inl hpub

theorem inv_step_failure {m m' : M} (h : Inv m) (hs : Step m m') :
    (m'.failed = true ∨ m'.cancelled = true) → m'.target = m'.target0 := by
  intro hflag
  cases hs with
  | feed _ _ _ _ => exact h.failure (by simpa using hflag)
  | extract _ _ _ e => exact h.failure (by simpa using hflag)
  | finish _ hf hc =>
      rcases hflag with h1 | h1
      · simp [hf] at h1
      · simp [hc] at h1
  | publish hfin hf hc hpub =>
      rcases hflag with h1 | h1
      · simp [hf] at h1
      · simp [hc] at h1
  | publishFail hfin hf hc hpub => exact hpub
  | fail hfin _ _ =>
      have h0 : m.target = m.target0 := by
        rcases h.afterFinish with hh | hh
        · exact hh
        · simp [hfin] at hh
      exact h0
  | garbage _ hfin _ _ =>
      have h0 : m.target = m.target0 := by
        rcases h.afterFinish with hh | hh
        · exact hh
        · simp [hfin] at hh
      exact h0
  | cancel hpub _ _ => exact hpub

theorem inv_step_resumeMeta {m m' : M} (h : Inv m) (hs : Step m m') :
    0 < m'.resumeOffset → (m'.metaLabel = true ∧ m'.metaSize = true) := by
  cases hs <;> exact fun hx => h.resumeMeta (by simpa using hx)

theorem inv_step_resumeIdentity {m m' : M} (h : Inv m) (hs : Step m m') :
    0 < m'.resumeOffset → m'.metaIdentity = true := by
  cases hs <;> exact fun hx => h.resumeIdentity (by simpa using hx)

theorem inv_step_streamRestart {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.mode = Mode.stream → m'.resumeOffset = 0 := by
  cases hs <;> exact fun hx => h.streamRestart (by simpa using hx)

theorem inv_step_staging {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.staging ⊆ m'.extracted := by
  cases hs with
  | feed _ _ _ _ => exact h.staging
  | extract _ _ _ e =>
      intro x hx
      rcases Set.mem_insert_iff.mp hx with rfl | hx
      · simp
      · simp only [Set.mem_insert_iff]
        exact Or.inr (h.staging hx)
  | finish _ _ _ => exact h.staging
  | publish _ _ _ _ => simp
  | publishFail _ _ _ _ => simp
  | fail _ _ _ => simp
  | garbage _ _ _ _ => simp
  | cancel _ _ _ => simp

/-- 任意一步都保持不变量。 -/
theorem inv_preserved {m m' : M} (h : Inv m) (hs : Step m m') : Inv m' where
  allBytes := inv_step_allBytes h hs
  finishAll := inv_step_finishAll h hs
  subset := inv_step_subset h hs
  afterFinish := inv_step_afterFinish h hs
  failure := inv_step_failure h hs
  resumeMeta := inv_step_resumeMeta h hs
  resumeIdentity := inv_step_resumeIdentity h hs
  streamRestart := inv_step_streamRestart h hs
  staging := inv_step_staging h hs

theorem rt_inv {a b : M} (h : Relation.ReflTransGen Step a b) (ha : Inv a) : Inv b := by
  induction h with
  | refl => exact ha
  | tail _ hs ih => exact inv_preserved ih hs

/-- **任意有限步序列**（`ReflTransGen`）都保持不变量。 -/
theorem reachable_inv {m : M} (h : Reachable m) : Inv m := by
  unfold Reachable at h
  exact rt_inv h (inv_init m.mode m.kind m.total m.partBytes m.metaLabel
    m.metaSize m.metaIdentity m.target0)

/-! ## 主定理 -/

/-- **T-1（target 只在 Finish 之后变动）**。 -/
theorem target_only_after_finish {m : M} (h : Reachable m)
    (hne : m.target ≠ m.target0) : m.finished = true := by
  rcases (reachable_inv h).afterFinish with hh | hh
  · exact absurd hh hne
  · exact hh

/-- **T-2（发布的条目一定先解出过）**：target 是运行前内容 ∪ 已解出条目。 -/
theorem published_subset_extracted {m : M} (h : Reachable m) :
    m.target ⊆ m.target0 ∪ m.extracted :=
  (reachable_inv h).subset

/-- **T-2'（新增发布的条目一定在 extracted 里）**。 -/
theorem published_subset_extracted' {m : M} (h : Reachable m) :
    m.target \ m.target0 ⊆ m.extracted := by
  intro x hx
  have hx' : x ∈ m.target ∧ x ∉ m.target0 := by
    simpa [Set.mem_sdiff] using hx
  rcases hx' with ⟨hx1, hx2⟩
  rcases (reachable_inv h).subset hx1 with h0 | he
  · exact absurd h0 hx2
  · exact he

/-- **T-3（失败 / 取消不动 target）**。 -/
theorem failure_keeps_target {m : M} (h : Reachable m)
    (hf : m.failed = true ∨ m.cancelled = true) : m.target = m.target0 :=
  (reachable_inv h).failure hf

/-- **T-4（Finish 需要喂完全部字节）**。 -/
theorem finish_requires_all_bytes {m : M} (h : Reachable m)
    (hf : m.finished = true) : m.fed = m.total :=
  (reachable_inv h).finishAll hf

/-- **T-5（续传需要 label + 大小匹配）**。 -/
theorem resume_requires_meta {m : M} (h : Reachable m)
    (hoff : 0 < m.resumeOffset) : m.metaLabel = true ∧ m.metaSize = true :=
  (reachable_inv h).resumeMeta hoff

/-- **T-5'（续传需要源 identity）**：`.part.meta` 的 `etag:...|mtime:...` 必须
非空且匹配；identity 为空即重启（C++ `!identity.empty()` 条件）。 -/
theorem resume_requires_identity {m : M} (h : Reachable m)
    (hoff : 0 < m.resumeOffset) : m.metaIdentity = true :=
  (reachable_inv h).resumeIdentity hoff

/-- **T-5''（identity 缺失 ⇒ 从 0 重来）**。 -/
theorem no_identity_restarts {m : M} (h : Reachable m)
    (hno : m.metaIdentity = false) : m.resumeOffset = 0 := by
  have hpos := (reachable_inv h).resumeIdentity
  by_contra hne
  have hpos' : 0 < m.resumeOffset := Nat.pos_of_ne_zero hne
  rw [hpos hpos'] at hno
  exact Bool.noConfusion hno

/-- **T-6（stream 永远从 0 开始）**。 -/
theorem stream_always_restarts {m : M} (h : Reachable m)
    (hm : m.mode = Mode.stream) : m.resumeOffset = 0 :=
  (reachable_inv h).streamRestart hm

/-- **T-7（发布是整棵树一次原子迁移）**：任何改变 target 的一步都是 publish，
它把**全部** staging 一次变成可见，并且发生在 Finish 之后。 -/
theorem publish_is_whole_tree {m m' : M} (hs : Step m m')
    (hne : m'.target ≠ m.target) :
    m.finished = true ∧ m'.staging = ∅ ∧ m'.target = m.target ∪ m.staging := by
  cases hs with
  | publish hfin hf hc hpub =>
      refine ⟨hfin, rfl, ?_⟩
      rw [hpub]
  | feed _ _ _ _ => exact absurd rfl hne
  | extract _ _ _ e => exact absurd rfl hne
  | finish _ _ _ => exact absurd rfl hne
  | publishFail _ _ _ _ => exact absurd rfl hne
  | fail _ _ _ => exact absurd rfl hne
  | garbage _ _ _ _ => exact absurd rfl hne
  | cancel _ _ _ => exact absurd rfl hne

/-- **T-8（发布前取消不动 target；发布后不再有 publish 之外的变化）**。 -/
theorem cancel_leaves_target {m m' : M} (hs : Step m m')
    (hc : m'.cancelled = true) : m'.target = m.target ∧ m'.target = m.target0 := by
  cases hs with
  | cancel hpub hf hc' => exact ⟨rfl, hpub⟩
  | feed hfin hf hc' _ => simp [hc'] at hc
  | extract hfin hf hc' e => simp [hc'] at hc
  | finish _ hf hc' => simp [hc'] at hc
  | publish _ _ hc' _ => simp [hc'] at hc
  | publishFail _ _ hc' _ => simp [hc'] at hc
  | fail _ _ hc' => simp [hc'] at hc
  | garbage _ _ _ hc' => simp [hc'] at hc

/-- **T-9（`.tar.gz` / `.tar.zst` 没有 raw fallback）**：垃圾字节走失败路径，
target 不受影响。 -/
theorem tar_garbage_fails {m m' : M} (hk : m.kind = ArchiveKind.tarGz ∨
    m.kind = ArchiveKind.tarZst) (hfin : m.finished = false)
    (hfail : m.failed = false) (hcancel : m.cancelled = false) :
    ∃ m', Step m m' ∧ m'.failed = true ∧ m'.target = m.target := by
  have hraw : rawFallback m.kind = false := by
    rcases hk with h | h <;> simp [h, rawFallback]
  refine ⟨_, Step.garbage hraw hfin hfail hcancel, rfl, rfl⟩

/-- **T-10（模型非空）**：after 模式下一次运行可以解出条目、`Finish` 成功并
**整棵树一次**发布。 -/
theorem run_example :
    ∃ (e : ℕ) (m : M), Reachable m ∧ m.finished = true ∧ e ∈ m.target ∧
      e ∉ m.target0 := by
  let s0 : M := init Mode.after ArchiveKind.bareGz 0 0 true true true ∅
  let s1 : M := { s0 with extracted := insert 0 s0.extracted,
                          staging := insert 0 s0.staging }
  let s2 : M := { s1 with finished := true }
  let s3 : M := { s2 with target := s2.target0 ∪ s2.staging, staging := ∅ }
  have h1 : Step s0 s1 := by
    refine Step.extract ?_ ?_ ?_ 0
    · simp [s0, init]
    · simp [s0, init]
    · simp [s0, init]
  have h2 : Step s1 s2 := by
    refine Step.finish ?_ ?_ ?_
    · simp [s1, s0, init, resumeOffsetOf]
    · simp [s1, s0, init]
    · simp [s1, s0, init]
  have h3 : Step s2 s3 := by
    refine Step.publish ?_ ?_ ?_ ?_
    · simp [s2]
    · simp [s2, s1, s0, init]
    · simp [s2, s1, s0, init]
    · rfl
  have hchain : Reachable s3 :=
    Relation.ReflTransGen.tail
      (Relation.ReflTransGen.tail (Relation.ReflTransGen.single h1) h2) h3
  exact ⟨0, s3, hchain, by simp [s3, s2], by simp [s3, s2, s1],
    by simp [s3, s2, s1, s0, init]⟩

end BucketSync.Extract
