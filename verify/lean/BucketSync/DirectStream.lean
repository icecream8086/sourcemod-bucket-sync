import Mathlib

/-!
# BucketSync.DirectStream —— transport=direct 的顺序流、sink 与发布

对 `src/base/archive_downloader.cpp`（`DownloadArchiveDirect` / `Run` 的 direct
重试）、`src/base/sequential.cpp`（`SequentialCopy`）、`src/base/archive_sink.cpp`
（`ArchiveSink`）与 `src/base/publisher.cpp`（`PublishExtracted`）做抽象建模：

* `transport`：`Direct`（单条 OpenDAL BlockingReader 顺序流，无分片）或
  `Ranged`（分片读 + `.part`）；运行期内不变；
* `probed`：`ByteSource::Size()` 探测到的长度；`eof`：流真正能给出的字节数；
  `consumed`：`SequentialCopy` 交给 sink 的字节数；
* `Step` 是**修复后**的语义：EOF 之后要求 `consumed = probed` 才允许 `Finish`，
  摘要校验受 `verify`（`verify_sha256` ∧ 配置了摘要）约束；
* `StepPrefix` 是**修复前**的 direct 函数体：没有短流校验、摘要只按
  “配置了摘要”触发；用它给出“短流也可能被发布”的具体反例；
* 失败/取消只发生在 target 尚未发布时，且只删 staging，target 保持原样；
* `publish` 是整棵树一次原子迁移（`PublishExtracted`），只有 `Finish` 成功、
  没有失败/取消、摘要通过才会发生。

**边界**：不建模 libarchive 的格式解析（截断 tar 是否报错由 C++/libarchive 决定，
这里显式允许“解析成功”的非确定性）；不建模重试次数（重试从 0 重来由 TLA 模型
`BucketSyncDirectStream` 覆盖）；不建模文件系统崩溃语义（见 `BucketSync.Extract`）。
-/

namespace BucketSync.DirectStream

/-- 传输方式。 -/
inductive Transport where
  | direct
  | ranged
  deriving DecidableEq, Repr

/-- 失败原因（`none` 表示未失败）。 -/
inductive Reason where
  | none
  | noStream
  | read
  | sink
  | short
  | extract
  | digest
  | publish
  | cancel
  deriving DecidableEq, Repr

/-- 一次 direct/ranged 归档运行的抽象状态。 -/
structure M where
  /-- 传输方式（运行期固定）。 -/
  transport : Transport
  /-- `Size()` 探测到的长度。 -/
  probed : ℕ
  /-- 流实际可读到的字节数。 -/
  eof : ℕ
  /-- 已经交给 sink 的字节数。 -/
  consumed : ℕ
  /-- ranged：ReadRange 次数。 -/
  rangeReads : ℕ
  /-- ranged：落到 `.part` 的字节数。 -/
  partBytes : ℕ
  /-- `ByteSource::OpenStream()` 是否可用。 -/
  streamAvailable : Bool
  /-- 是否配置了 sha256。 -/
  hasDigest : Bool
  /-- 生效的摘要校验（`verify_sha256` ∧ 配置了摘要）。 -/
  verify : Bool
  /-- 实际内容是否匹配配置的摘要。 -/
  digestOk : Bool
  /-- 运行前 target 的条目集合。 -/
  target0 : Set ℕ
  /-- staging（`<target>.extract.tmp`）里的条目。 -/
  staged : Set ℕ
  /-- 解压出的条目。 -/
  extracted : Set ℕ
  /-- target 当前条目。 -/
  target : Set ℕ
  /-- `Finish` 是否成功。 -/
  finished : Bool
  /-- 本次尝试是否失败。 -/
  failed : Bool
  /-- 本次尝试是否被取消。 -/
  cancelled : Bool
  /-- 失败原因。 -/
  reason : Reason

/-- 初始状态（对应 `DownloadArchiveDirect` 刚进入时；direct 无 `.part`）。 -/
def init (transport : Transport) (probed eof : ℕ)
    (streamAvailable hasDigest verify digestOk : Bool) (target0 : Set ℕ) : M where
  transport := transport
  probed := probed
  eof := eof
  consumed := 0
  rangeReads := 0
  partBytes := 0
  streamAvailable := streamAvailable
  hasDigest := hasDigest
  verify := verify
  digestOk := digestOk
  target0 := target0
  staged := ∅
  extracted := ∅
  target := target0
  finished := false
  failed := false
  cancelled := false
  reason := Reason.none

/-- **修复后**的一步转移（EOF 后校验 `consumed = probed`，摘要看 `verify`）。 -/
inductive Step : M → M → Prop
  | readDirect {m : M} (ht : m.transport = Transport.direct)
      (havail : m.streamAvailable = true) (hfin : m.finished = false)
      (hfail : m.failed = false) (hcancel : m.cancelled = false)
      (hbytes : m.consumed < m.eof) :
      Step m { m with consumed := m.consumed + 1 }
  | readRange {m : M} (ht : m.transport = Transport.ranged)
      (hfin : m.finished = false) (hfail : m.failed = false)
      (hcancel : m.cancelled = false) (hbytes : m.consumed < m.eof) :
      Step m { m with consumed := m.consumed + 1,
                      rangeReads := m.rangeReads + 1,
                      partBytes := m.partBytes + 1 }
  | noStream {m : M} (ht : m.transport = Transport.direct)
      (havail : m.streamAvailable = false) (hfail : m.failed = false)
      (htarget : m.target = m.target0) :
      Step m { m with failed := true, reason := Reason.noStream }
  | readFail {m : M} (hfin : m.finished = false) (hfail : m.failed = false)
      (hbytes : m.consumed < m.eof) (htarget : m.target = m.target0) :
      Step m { m with failed := true, reason := Reason.read }
  | sinkFail {m : M} (hfin : m.finished = false) (hfail : m.failed = false)
      (hcons : m.consumed > 0) (htarget : m.target = m.target0) :
      Step m { m with failed := true, reason := Reason.sink }
  | emit {m : M} (hfin : m.finished = false) (hfail : m.failed = false)
      (hcancel : m.cancelled = false) (hcons : m.consumed > 0) (e : ℕ) :
      Step m { m with staged := insert e m.staged,
                      extracted := insert e m.extracted }
  | short {m : M} (hfin : m.finished = false) (hfail : m.failed = false)
      (hcancel : m.cancelled = false) (heof : m.consumed = m.eof)
      (hshort : m.consumed < m.probed) (htarget : m.target = m.target0) :
      Step m { m with failed := true, reason := Reason.short }
  | finish {m : M} (hfail : m.failed = false) (hcancel : m.cancelled = false)
      (heof : m.consumed = m.eof) (hprobed : m.consumed = m.probed) :
      Step m { m with finished := true }
  | finishFail {m : M} (hfail : m.failed = false) (hcancel : m.cancelled = false)
      (heof : m.consumed = m.eof) (hprobed : m.consumed = m.probed)
      (htarget : m.target = m.target0) :
      Step m { m with failed := true, reason := Reason.extract, staged := ∅ }
  | digestFail {m : M} (hfin : m.finished = true) (hfail : m.failed = false)
      (hcancel : m.cancelled = false) (hdigest : m.hasDigest = true)
      (hverify : m.verify = true) (hbad : m.digestOk = false)
      (htarget : m.target = m.target0) :
      Step m { m with failed := true, reason := Reason.digest }
  | publish {m : M} (hfin : m.finished = true) (hfail : m.failed = false)
      (hcancel : m.cancelled = false) (htarget : m.target = m.target0)
      (hdigest : (m.hasDigest = true ∧ m.verify = true) → m.digestOk = true) :
      Step m { m with target := m.target0 ∪ m.extracted, staged := ∅ }
  | publishFail {m : M} (hfin : m.finished = true) (hfail : m.failed = false)
      (hcancel : m.cancelled = false) (htarget : m.target = m.target0) :
      Step m { m with failed := true, reason := Reason.publish, staged := ∅ }
  | cancel {m : M} (hfail : m.failed = false) (hcancel : m.cancelled = false)
      (htarget : m.target = m.target0) :
      Step m { m with cancelled := true, reason := Reason.cancel }

/-- **修复前**的 direct 函数体：EOF 后就 `Finish`（不校验 `consumed = probed`），
摘要只要配置了就校验（不理 `verify_sha256`）。 -/
inductive StepPrefix : M → M → Prop
  | readDirect {m : M} (ht : m.transport = Transport.direct)
      (havail : m.streamAvailable = true) (hfin : m.finished = false)
      (hfail : m.failed = false) (hcancel : m.cancelled = false)
      (hbytes : m.consumed < m.eof) :
      StepPrefix m { m with consumed := m.consumed + 1 }
  | readRange {m : M} (ht : m.transport = Transport.ranged)
      (hfin : m.finished = false) (hfail : m.failed = false)
      (hcancel : m.cancelled = false) (hbytes : m.consumed < m.eof) :
      StepPrefix m { m with consumed := m.consumed + 1,
                              rangeReads := m.rangeReads + 1,
                              partBytes := m.partBytes + 1 }
  | noStream {m : M} (ht : m.transport = Transport.direct)
      (havail : m.streamAvailable = false) (hfail : m.failed = false)
      (htarget : m.target = m.target0) :
      StepPrefix m { m with failed := true, reason := Reason.noStream }
  | readFail {m : M} (hfin : m.finished = false) (hfail : m.failed = false)
      (hbytes : m.consumed < m.eof) (htarget : m.target = m.target0) :
      StepPrefix m { m with failed := true, reason := Reason.read }
  | sinkFail {m : M} (hfin : m.finished = false) (hfail : m.failed = false)
      (hcons : m.consumed > 0) (htarget : m.target = m.target0) :
      StepPrefix m { m with failed := true, reason := Reason.sink }
  | emit {m : M} (hfin : m.finished = false) (hfail : m.failed = false)
      (hcancel : m.cancelled = false) (hcons : m.consumed > 0) (e : ℕ) :
      StepPrefix m { m with staged := insert e m.staged,
                              extracted := insert e m.extracted }
  | finish {m : M} (hfail : m.failed = false) (hcancel : m.cancelled = false)
      (heof : m.consumed = m.eof) :
      StepPrefix m { m with finished := true }
  | finishFail {m : M} (hfail : m.failed = false) (hcancel : m.cancelled = false)
      (heof : m.consumed = m.eof) (htarget : m.target = m.target0) :
      StepPrefix m { m with failed := true, reason := Reason.extract, staged := ∅ }
  | digestFail {m : M} (hfin : m.finished = true) (hfail : m.failed = false)
      (hcancel : m.cancelled = false) (hdigest : m.hasDigest = true)
      (hbad : m.digestOk = false) (htarget : m.target = m.target0) :
      StepPrefix m { m with failed := true, reason := Reason.digest }
  | publish {m : M} (hfin : m.finished = true) (hfail : m.failed = false)
      (hcancel : m.cancelled = false) (htarget : m.target = m.target0)
      (hdigest : (m.hasDigest = true ∧ m.verify = true) → m.digestOk = true) :
      StepPrefix m { m with target := m.target0 ∪ m.extracted, staged := ∅ }
  | publishFail {m : M} (hfin : m.finished = true) (hfail : m.failed = false)
      (hcancel : m.cancelled = false) (htarget : m.target = m.target0) :
      StepPrefix m { m with failed := true, reason := Reason.publish, staged := ∅ }
  | cancel {m : M} (hfail : m.failed = false) (hcancel : m.cancelled = false)
      (htarget : m.target = m.target0) :
      StepPrefix m { m with cancelled := true, reason := Reason.cancel }

/-- 修复后语义下的可达性。 -/
def Reachable (m : M) : Prop :=
  Relation.ReflTransGen Step
    (init m.transport m.probed m.eof m.streamAvailable m.hasDigest m.verify
      m.digestOk m.target0) m

/-- 修复前语义下的可达性。 -/
def ReachablePrefix (m : M) : Prop :=
  Relation.ReflTransGen StepPrefix
    (init m.transport m.probed m.eof m.streamAvailable m.hasDigest m.verify
      m.digestOk m.target0) m

/-- 修复后语义的安全不变量。 -/
structure Inv (m : M) : Prop where
  /-- 不会读到超过流真实长度。 -/
  consumedLe : m.consumed ≤ m.eof
  /-- `Finish` 成功 ⇒ 已读完整段探测长度。 -/
  finishedProbed : m.finished = true → m.consumed = m.probed
  /-- 失败/取消时 target 与运行前一致。 -/
  failureTarget : (m.failed = true ∨ m.cancelled = true) → m.target = m.target0
  /-- target 只会拿到“运行前就有”或“解出来”的条目。 -/
  targetSubset : m.target ⊆ m.target0 ∪ m.extracted
  /-- Direct 没有分片/`.part`。 -/
  directNoPart : m.transport = Transport.direct → m.partBytes = 0 ∧ m.rangeReads = 0
  /-- target 变动只可能发生在 Finish 之后。 -/
  changedImpliesFinished : m.target ≠ m.target0 → m.finished = true
  /-- 生效的摘要校验不通过时 target 不会变动。 -/
  changedDigestOk :
    m.target ≠ m.target0 → (m.hasDigest = true ∧ m.verify = true → m.digestOk = true)

/-! ## 基本引理 -/

theorem step_transport {m m' : M} (hs : Step m m') : m'.transport = m.transport := by
  cases hs <;> rfl

theorem prefix_step_transport {m m' : M} (hs : StepPrefix m m') :
    m'.transport = m.transport := by
  cases hs <;> rfl

/-! ## 初始状态满足不变量 -/

theorem inv_init (transport : Transport) (probed eof : ℕ)
    (streamAvailable hasDigest verify digestOk : Bool) (target0 : Set ℕ) :
    Inv (init transport probed eof streamAvailable hasDigest verify digestOk target0) where
  consumedLe := Nat.zero_le _
  finishedProbed := by simp [init]
  failureTarget := by simp [init]
  targetSubset := by
    intro x hx
    exact Or.inl hx
  directNoPart := by
    intro _; exact ⟨rfl, rfl⟩
  changedImpliesFinished := by
    intro h; exact absurd rfl h
  changedDigestOk := by
    intro h; exact absurd rfl h

/-! ## 一步保持（逐条不变量） -/

theorem inv_step_consumedLe {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.consumed ≤ m'.eof := by
  cases hs with
  | readDirect ht havail hfin hfail hcancel hbytes =>
      simp
      omega
  | readRange ht hfin hfail hcancel hbytes =>
      simp
      omega
  | noStream ht havail hfail htarget => simpa using h.consumedLe
  | readFail hfin hfail hbytes htarget => simpa using h.consumedLe
  | sinkFail hfin hfail hcons htarget => simpa using h.consumedLe
  | emit hfin hfail hcancel hcons e => simpa using h.consumedLe
  | short hfin hfail hcancel heof hshort htarget => simpa using h.consumedLe
  | finish hfail hcancel heof hprobed => simpa using h.consumedLe
  | finishFail hfail hcancel heof hprobed htarget => simpa using h.consumedLe
  | digestFail hfin hfail hcancel hdigest hverify hbad htarget =>
      simpa using h.consumedLe
  | publish hfin hfail hcancel htarget hdigest => simpa using h.consumedLe
  | publishFail hfin hfail hcancel htarget => simpa using h.consumedLe
  | cancel hfail hcancel htarget => simpa using h.consumedLe

theorem inv_step_finishedProbed {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.finished = true → m'.consumed = m'.probed := by
  cases hs with
  | readDirect ht havail hfin hfail hcancel hbytes =>
      intro hf; simp [hfin] at hf
  | readRange ht hfin hfail hcancel hbytes =>
      intro hf; simp [hfin] at hf
  | noStream ht havail hfail htarget =>
      intro hf; simpa using h.finishedProbed hf
  | readFail hfin hfail hbytes htarget =>
      intro hf; simpa using h.finishedProbed hf
  | sinkFail hfin hfail hcons htarget =>
      intro hf; simpa using h.finishedProbed hf
  | emit hfin hfail hcancel hcons e =>
      intro hf; simp [hfin] at hf
  | short hfin hfail hcancel heof hshort htarget =>
      intro hf; simp [hfin] at hf
  | finish hfail hcancel heof hprobed => intro _; exact hprobed
  | finishFail hfail hcancel heof hprobed htarget =>
      intro hf; simpa using h.finishedProbed hf
  | digestFail hfin hfail hcancel hdigest hverify hbad htarget =>
      intro _; simpa using h.finishedProbed hfin
  | publish hfin hfail hcancel htarget hdigest =>
      intro _; simpa using h.finishedProbed hfin
  | publishFail hfin hfail hcancel htarget =>
      intro _; simpa using h.finishedProbed hfin
  | cancel hfail hcancel htarget =>
      intro hf; simpa using h.finishedProbed hf

theorem inv_step_failureTarget {m m' : M} (h : Inv m) (hs : Step m m') :
    (m'.failed = true ∨ m'.cancelled = true) → m'.target = m'.target0 := by
  cases hs with
  | readDirect ht havail hfin hfail hcancel hbytes =>
      intro hf; exact h.failureTarget (by simpa using hf)
  | readRange ht hfin hfail hcancel hbytes =>
      intro hf; exact h.failureTarget (by simpa using hf)
  | noStream ht havail hfail htarget => intro _; exact htarget
  | readFail hfin hfail hbytes htarget => intro _; exact htarget
  | sinkFail hfin hfail hcons htarget => intro _; exact htarget
  | emit hfin hfail hcancel hcons e =>
      intro hf; exact h.failureTarget (by simpa using hf)
  | short hfin hfail hcancel heof hshort htarget => intro _; exact htarget
  | finish hfail hcancel heof hprobed =>
      intro hf; exact h.failureTarget (by simpa using hf)
  | finishFail hfail hcancel heof hprobed htarget => intro _; exact htarget
  | digestFail hfin hfail hcancel hdigest hverify hbad htarget => intro _; exact htarget
  | publish hfin hfail hcancel htarget hdigest =>
      intro hf; simp [hfail, hcancel] at hf
  | publishFail hfin hfail hcancel htarget => intro _; exact htarget
  | cancel hfail hcancel htarget => intro _; exact htarget

theorem inv_step_targetSubset {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.target ⊆ m'.target0 ∪ m'.extracted := by
  cases hs with
  | readDirect ht havail hfin hfail hcancel hbytes => simpa using h.targetSubset
  | readRange ht hfin hfail hcancel hbytes => simpa using h.targetSubset
  | noStream ht havail hfail htarget => simpa using h.targetSubset
  | readFail hfin hfail hbytes htarget => simpa using h.targetSubset
  | sinkFail hfin hfail hcons htarget => simpa using h.targetSubset
  | emit hfin hfail hcancel hcons e =>
      intro x hx
      rcases h.targetSubset hx with h0 | he
      · exact Or.inl h0
      · exact Or.inr (Set.mem_insert_of_mem _ he)
  | short hfin hfail hcancel heof hshort htarget => simpa using h.targetSubset
  | finish hfail hcancel heof hprobed => simpa using h.targetSubset
  | finishFail hfail hcancel heof hprobed htarget => simpa using h.targetSubset
  | digestFail hfin hfail hcancel hdigest hverify hbad htarget =>
      simpa using h.targetSubset
  | publish hfin hfail hcancel htarget hdigest =>
      intro x hx
      exact hx
  | publishFail hfin hfail hcancel htarget => simpa using h.targetSubset
  | cancel hfail hcancel htarget => simpa using h.targetSubset

theorem inv_step_directNoPart {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.transport = Transport.direct → m'.partBytes = 0 ∧ m'.rangeReads = 0 := by
  cases hs with
  | readDirect ht havail hfin hfail hcancel hbytes =>
      intro _; exact h.directNoPart ht
  | readRange ht hfin hfail hcancel hbytes =>
      intro hd; exact absurd (ht.symm.trans hd) (by decide)
  | noStream ht havail hfail htarget => intro _; exact h.directNoPart ht
  | readFail hfin hfail hbytes htarget => intro hd; exact h.directNoPart hd
  | sinkFail hfin hfail hcons htarget => intro hd; exact h.directNoPart hd
  | emit hfin hfail hcancel hcons e => intro hd; exact h.directNoPart hd
  | short hfin hfail hcancel heof hshort htarget => intro hd; exact h.directNoPart hd
  | finish hfail hcancel heof hprobed => intro hd; exact h.directNoPart hd
  | finishFail hfail hcancel heof hprobed htarget => intro hd; exact h.directNoPart hd
  | digestFail hfin hfail hcancel hdigest hverify hbad htarget =>
      intro hd; exact h.directNoPart hd
  | publish hfin hfail hcancel htarget hdigest => intro hd; exact h.directNoPart hd
  | publishFail hfin hfail hcancel htarget => intro hd; exact h.directNoPart hd
  | cancel hfail hcancel htarget => intro hd; exact h.directNoPart hd

theorem inv_step_changedImpliesFinished {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.target ≠ m'.target0 → m'.finished = true := by
  cases hs with
  | readDirect ht havail hfin hfail hcancel hbytes =>
      intro hne; exact h.changedImpliesFinished (by simpa using hne)
  | readRange ht hfin hfail hcancel hbytes =>
      intro hne; exact h.changedImpliesFinished (by simpa using hne)
  | noStream ht havail hfail htarget =>
      intro hne; exact absurd (by simpa using htarget) hne
  | readFail hfin hfail hbytes htarget =>
      intro hne; exact absurd (by simpa using htarget) hne
  | sinkFail hfin hfail hcons htarget =>
      intro hne; exact absurd (by simpa using htarget) hne
  | emit hfin hfail hcancel hcons e =>
      intro hne; exact h.changedImpliesFinished (by simpa using hne)
  | short hfin hfail hcancel heof hshort htarget =>
      intro hne; exact absurd (by simpa using htarget) hne
  | finish hfail hcancel heof hprobed => intro _; rfl
  | finishFail hfail hcancel heof hprobed htarget =>
      intro hne; exact absurd (by simpa using htarget) hne
  | digestFail hfin hfail hcancel hdigest hverify hbad htarget =>
      intro hne; exact h.changedImpliesFinished (by simpa using hne)
  | publish hfin hfail hcancel htarget hdigest => intro _; exact hfin
  | publishFail hfin hfail hcancel htarget =>
      intro hne; exact absurd (by simpa using htarget) hne
  | cancel hfail hcancel htarget =>
      intro hne; exact absurd (by simpa using htarget) hne

theorem inv_step_changedDigestOk {m m' : M} (h : Inv m) (hs : Step m m') :
    m'.target ≠ m'.target0 → (m'.hasDigest = true ∧ m'.verify = true → m'.digestOk = true) := by
  cases hs with
  | readDirect ht havail hfin hfail hcancel hbytes =>
      intro hne; exact h.changedDigestOk (by simpa using hne)
  | readRange ht hfin hfail hcancel hbytes =>
      intro hne; exact h.changedDigestOk (by simpa using hne)
  | noStream ht havail hfail htarget =>
      intro hne; exact absurd (by simpa using htarget) hne
  | readFail hfin hfail hbytes htarget =>
      intro hne; exact absurd (by simpa using htarget) hne
  | sinkFail hfin hfail hcons htarget =>
      intro hne; exact absurd (by simpa using htarget) hne
  | emit hfin hfail hcancel hcons e =>
      intro hne; exact h.changedDigestOk (by simpa using hne)
  | short hfin hfail hcancel heof hshort htarget =>
      intro hne; exact absurd (by simpa using htarget) hne
  | finish hfail hcancel heof hprobed =>
      intro hne; exact h.changedDigestOk (by simpa using hne)
  | finishFail hfail hcancel heof hprobed htarget =>
      intro hne; exact absurd (by simpa using htarget) hne
  | digestFail hfin hfail hcancel hdigest hverify hbad htarget =>
      intro hne; exact h.changedDigestOk (by simpa using hne)
  | publish hfin hfail hcancel htarget hdigest => intro _; exact hdigest
  | publishFail hfin hfail hcancel htarget =>
      intro hne; exact absurd (by simpa using htarget) hne
  | cancel hfail hcancel htarget =>
      intro hne; exact absurd (by simpa using htarget) hne

/-- 任意一步都保持不变量。 -/
theorem inv_preserved {m m' : M} (h : Inv m) (hs : Step m m') : Inv m' where
  consumedLe := inv_step_consumedLe h hs
  finishedProbed := inv_step_finishedProbed h hs
  failureTarget := inv_step_failureTarget h hs
  targetSubset := inv_step_targetSubset h hs
  directNoPart := inv_step_directNoPart h hs
  changedImpliesFinished := inv_step_changedImpliesFinished h hs
  changedDigestOk := inv_step_changedDigestOk h hs

theorem rt_inv {a b : M} (h : Relation.ReflTransGen Step a b) (ha : Inv a) : Inv b := by
  induction h with
  | refl => exact ha
  | tail _ hs ih => exact inv_preserved ih hs

/-- 任意有限步序列都保持不变量。 -/
theorem reachable_inv {m : M} (h : Reachable m) : Inv m := by
  unfold Reachable at h
  exact rt_inv h (inv_init m.transport m.probed m.eof m.streamAvailable
    m.hasDigest m.verify m.digestOk m.target0)

/-! ## 主定理（修复后语义） -/

/-- **T-1（target 只在 Finish 之后变动）**。 -/
theorem target_only_after_finish {m : M} (h : Reachable m)
    (hne : m.target ≠ m.target0) : m.finished = true :=
  (reachable_inv h).changedImpliesFinished hne

/-- **T-2（Direct 不会发布短流）**：修复后的 `consumed = Size()` 校验保证
target 变动 ⇒ 整段探测长度都被消费。 -/
theorem direct_publish_full_stream {m : M} (h : Reachable m)
    (hne : m.target ≠ m.target0) : m.consumed = m.probed :=
  (reachable_inv h).finishedProbed ((reachable_inv h).changedImpliesFinished hne)

/-- **T-3（失败/取消不动 target）**。 -/
theorem failure_keeps_target {m : M} (h : Reachable m)
    (hf : m.failed = true ∨ m.cancelled = true) : m.target = m.target0 :=
  (reachable_inv h).failureTarget hf

/-- **T-4（摘要不通过不发布）**：只要配置了摘要且 `verify_sha256` 生效，
摘要不匹配时 target 一定没变。 -/
theorem digest_blocks_publish {m : M} (h : Reachable m)
    (hd : m.hasDigest = true) (hv : m.verify = true) (hb : m.digestOk = false) :
    m.target = m.target0 := by
  by_contra hne
  have hg := (reachable_inv h).changedDigestOk hne
  rw [hd, hv] at hg
  exact absurd (hg ⟨rfl, rfl⟩) (by rw [hb]; exact Bool.false_ne_true)

/-- **T-5（Direct 没有分片与 `.part`）**。 -/
theorem direct_has_no_part {m : M} (h : Reachable m)
    (ht : m.transport = Transport.direct) :
    m.partBytes = 0 ∧ m.rangeReads = 0 :=
  (reachable_inv h).directNoPart ht

/-- **T-6（模型非空）**：完整流、摘要通过时，一次运行可以发布整棵树。 -/
theorem run_example :
    ∃ m : M, Reachable m ∧ m.consumed = m.probed ∧ m.target ≠ m.target0 := by
  let s0 : M := init Transport.direct 1 1 true false true false ∅
  let s1 : M := { s0 with consumed := 1 }
  let s2 : M := { s1 with extracted := insert 0 s1.extracted,
                          staged := insert 0 s1.staged }
  let s3 : M := { s2 with finished := true }
  let s4 : M := { s3 with target := s3.target0 ∪ s3.extracted, staged := ∅ }
  have h1 : Step s0 s1 := by
    refine Step.readDirect rfl rfl rfl rfl rfl ?_
    have : (0 : ℕ) < 1 := by omega
    simpa [s0, init] using this
  have h2 : Step s1 s2 := by
    refine Step.emit ?_ ?_ ?_ ?_ 0
    · simp [s1, s0, init]
    · simp [s1, s0, init]
    · simp [s1, s0, init]
    · have : (0 : ℕ) < 1 := by omega
      simpa [s1] using this
  have h3 : Step s2 s3 := by
    refine Step.finish ?_ ?_ ?_ ?_
    · simp [s2, s1, s0, init]
    · simp [s2, s1, s0, init]
    · simp [s2, s1, s0, init]
    · simp [s2, s1, s0, init]
  have h4 : Step s3 s4 := by
    refine Step.publish ?_ ?_ ?_ ?_ ?_
    · simp [s3]
    · simp [s3, s2, s1, s0, init]
    · simp [s3, s2, s1, s0, init]
    · rfl
    · intro h; simp [s3, s2, s1, s0, init] at h
  have hchain : Reachable s4 :=
    Relation.ReflTransGen.tail
      (Relation.ReflTransGen.tail
        (Relation.ReflTransGen.tail (Relation.ReflTransGen.single h1) h2) h3) h4
  refine ⟨s4, hchain, ?_, ?_⟩
  · simp [s4, s3, s2, s1, s0, init]
  · intro h
    have hmem : (0 : ℕ) ∈ s4.target := by simp [s4, s3, s2, s1, s0, init]
    rw [h] at hmem
    simpa [s4, s3, s2, s1, s0, init] using hmem

/-! ## 修复前的反例（短流 / 摘要忽略开关） -/

/-- 修复前的 direct 函数体可以把一条短流写成 `finished` 并发布。 -/
theorem prefix_publishes_short :
    ∃ m : M, ReachablePrefix m ∧ m.consumed < m.probed ∧ m.target ≠ m.target0 := by
  let s0 : M := init Transport.direct 3 1 true false true false ∅
  let s1 : M := { s0 with consumed := 1 }
  let s2 : M := { s1 with extracted := insert 0 s1.extracted,
                          staged := insert 0 s1.staged }
  let s3 : M := { s2 with finished := true }
  let s4 : M := { s3 with target := s3.target0 ∪ s3.extracted, staged := ∅ }
  have h1 : StepPrefix s0 s1 := by
    refine StepPrefix.readDirect rfl rfl rfl rfl rfl ?_
    have : (0 : ℕ) < 1 := by omega
    simpa [s0, init] using this
  have h2 : StepPrefix s1 s2 := by
    refine StepPrefix.emit ?_ ?_ ?_ ?_ 0
    · simp [s1, s0, init]
    · simp [s1, s0, init]
    · simp [s1, s0, init]
    · have : (0 : ℕ) < 1 := by omega
      simpa [s1] using this
  have h3 : StepPrefix s2 s3 := by
    refine StepPrefix.finish ?_ ?_ ?_
    · simp [s2, s1, s0, init]
    · simp [s2, s1, s0, init]
    · simp [s2, s1, s0, init]
  have h4 : StepPrefix s3 s4 := by
    refine StepPrefix.publish ?_ ?_ ?_ ?_ ?_
    · simp [s3]
    · simp [s3, s2, s1, s0, init]
    · simp [s3, s2, s1, s0, init]
    · rfl
    · intro h; simp [s3, s2, s1, s0, init] at h
  have hchain : ReachablePrefix s4 :=
    Relation.ReflTransGen.tail
      (Relation.ReflTransGen.tail
        (Relation.ReflTransGen.tail (Relation.ReflTransGen.single h1) h2) h3) h4
  refine ⟨s4, hchain, ?_, ?_⟩
  · simp [s4, s3, s2, s1, s0, init]
  · intro h
    have hmem : (0 : ℕ) ∈ s4.target := by simp [s4, s3, s2, s1, s0, init]
    rw [h] at hmem
    simpa [s4, s3, s2, s1, s0, init] using hmem

end BucketSync.DirectStream
