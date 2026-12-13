---- MODULE BucketSyncPersist ----
EXTENDS Naturals, FiniteSets, TLC

\* 后台快照持久化（d3bb58f "move chunk state persistence off the worker lock"）。
\* worker: 锁内更新 digests/bitmap/persist_dirty → notify；persister: 锁内拷快照、清 dirty，
\* 锁外先写 digest 再写 bitmap；main: join workers → set stop → notify → join persister。
\*
\* 缺陷/边界注入：
\*   STOP_ORDER  = "AFTER_JOIN"（实现）/"BEFORE_JOIN"（错误顺序）
\*   WRITE_ORDER = "DIGEST_FIRST"（实现）/"BITMAP_FIRST"（错误顺序）
\*   FAIL        = "NONE"/"PERSIST"/"WORKER"

CONSTANTS CHUNKS, STOP_ORDER, WRITE_ORDER, FAIL

VARIABLES done, memB, memD, dirty, stop, pstate, snapB, snapD, diskB, diskD, failed

vars == <<done, memB, memD, dirty, stop, pstate, snapB, snapD, diskB, diskD, failed>>

AllDone == \A c \in CHUNKS : done[c]

Init ==
    /\ done = [c \in CHUNKS |-> FALSE]
    /\ memB = {} /\ memD = {} /\ dirty = FALSE /\ stop = FALSE
    /\ pstate = "wait" /\ snapB = {} /\ snapD = {}
    /\ diskB = {} /\ diskD = {} /\ failed = FALSE

\* worker 完成 chunk：锁内更新内存 + dirty
CompleteChunk(c) ==
    /\ c \in CHUNKS /\ ~done[c] /\ ~failed
    /\ done' = [done EXCEPT ![c] = TRUE]
    /\ memB' = memB \union {c}
    /\ memD' = memD \union {c}
    /\ dirty' = TRUE
    /\ UNCHANGED <<stop, pstate, snapB, snapD, diskB, diskD, failed>>

\* worker 失败（写入错误）
WorkerFail ==
    /\ FAIL = "WORKER" /\ ~failed
    /\ failed' = TRUE
    /\ UNCHANGED <<done, memB, memD, dirty, stop, pstate, snapB, snapD, diskB, diskD>>

\* persister：锁内拷快照并清 dirty
Snapshot ==
    /\ pstate = "wait"
    /\ (dirty \/ stop)
    /\ snapB' = memB /\ snapD' = memD
    /\ dirty' = FALSE
    /\ pstate' = "copy"
    /\ UNCHANGED <<done, memB, memD, stop, diskB, diskD, failed>>

WriteDigest ==
    /\ pstate = "copy"
    /\ WRITE_ORDER = "DIGEST_FIRST"
    /\ diskD' = snapD
    /\ pstate' = "wroteD"
    /\ UNCHANGED <<done, memB, memD, dirty, stop, snapB, snapD, diskB, failed>>

WriteBitmapAfterDigest ==
    /\ pstate = "wroteD"
    /\ diskB' = snapB
    /\ pstate' = "wait"
    /\ UNCHANGED <<done, memB, memD, dirty, stop, snapB, snapD, diskD, failed>>

\* 错误顺序：先写 bitmap
WriteBitmapFirst ==
    /\ pstate = "copy"
    /\ WRITE_ORDER = "BITMAP_FIRST"
    /\ diskB' = snapB
    /\ pstate' = "wroteB"
    /\ UNCHANGED <<done, memB, memD, dirty, stop, snapB, snapD, diskD, failed>>

WriteDigestAfterBitmap ==
    /\ pstate = "wroteB"
    /\ WRITE_ORDER = "BITMAP_FIRST"
    /\ diskD' = snapD
    /\ pstate' = "wait"
    /\ UNCHANGED <<done, memB, memD, dirty, stop, snapB, snapD, diskB, failed>>

\* persister 写失败：置 failed 后退出
PersistFail ==
    /\ FAIL = "PERSIST"
    /\ pstate \in {"copy", "wroteD", "wroteB"}
    /\ failed' = TRUE
    /\ pstate' = "dead"
    /\ UNCHANGED <<done, memB, memD, dirty, stop, snapB, snapD, diskB, diskD>>

\* main：join workers 之后才 set stop（实现）/ 之前（错误顺序）
Stop ==
    /\ ~stop
    /\ (STOP_ORDER = "BEFORE_JOIN" \/ AllDone \/ failed)
    /\ stop' = TRUE
    /\ UNCHANGED <<done, memB, memD, dirty, pstate, snapB, snapD, diskB, diskD, failed>>

\* persister 退出：stop 且无 dirty
PersisterExit ==
    /\ pstate = "wait" /\ stop /\ ~dirty
    /\ pstate' = "done"
    /\ UNCHANGED <<done, memB, memD, dirty, stop, snapB, snapD, diskB, diskD, failed>>

\* 终态 stutter（fsync/rename/清理不在本模型内），避免 TLC 误报 deadlock
Terminal ==
    /\ stop /\ pstate \in {"done", "dead"}
    /\ UNCHANGED <<done, memB, memD, dirty, stop, pstate, snapB, snapD, diskB, diskD, failed>>

Next == Terminal \/ (\E c \in CHUNKS : CompleteChunk(c)) \/ WorkerFail \/ Snapshot
        \/ WriteDigest \/ WriteBitmapAfterDigest \/ WriteBitmapFirst \/ WriteDigestAfterBitmap
        \/ PersistFail \/ Stop \/ PersisterExit

Spec == Init /\ [][Next]_vars

\* ---- 不变量 ----
\* 1) 不会出现"bitmap 标记了但 digest 没落盘"
DigestBeforeBitmap == diskB \subseteq diskD

\* 2) 磁盘永不超前于内存
DiskNotAhead == diskB \subseteq memB /\ diskD \subseteq memD

\* 3) 正常完成时，最后一次 flush 覆盖全部已完成 chunk
FinalFlush == (AllDone /\ stop /\ pstate = "done" /\ ~failed) => (diskB = memB /\ diskD = memD)

\* 4) persister 退出后不能再有 dirty（否则脏数据丢失）
NoDirtyAfterExit == pstate = "done" => ~dirty

\* 5) 失败时磁盘状态仍然保守（bitmap ⊆ digest）
ConservativeOnFail == failed => diskB \subseteq diskD

=============================================================================
