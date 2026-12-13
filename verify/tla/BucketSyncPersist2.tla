---- MODULE BucketSyncPersist2 ----
EXTENDS Naturals, Sequences, FiniteSets, TLC

\* 9a388fc：digest 记录 + 有界单 writer 队列（无 bitmap、无 bitmap_mutex）。
\* worker：写数据 → SHA → queue.Push({chunk,digest}) → ready[c].store(1, release)
\* persister：queue.Pop → DigestStore.Write（pwrite 固定偏移）→ 每 16 条/100ms fsync
\* 收尾：workers join → queue.Close → persister drain → fsync → SHA/VPK → rename → 删 sidecar
\*
\* 注入：ORDER="PUSH_FIRST"(实现)/"READY_FIRST"(错)；FAIL="NONE"/"CLOSE"/"NOCLOSE"；
\*       FULL="BLOCK"(实现)/"DROP"(错)

CONSTANTS CHUNKS, ORDER, FAIL, FULL, CAP, CRASH

VARIABLES wdone, q, pushed, ready, durable, closed, failed, crashed, recovered, redl

vars == <<wdone, q, pushed, ready, durable, closed, failed, crashed, recovered, redl>>

AllDone == wdone = CHUNKS

Init ==
    /\ wdone = {} /\ q = <<>> /\ pushed = {} /\ ready = {}
    /\ durable = {} /\ closed = FALSE /\ failed = FALSE
    /\ crashed = FALSE /\ recovered = {} /\ redl = {}

\* worker 完成一个 chunk：Push（满则阻塞）然后 release-store ready
WorkerPush(c) ==
    /\ c \in CHUNKS /\ c \notin wdone /\ ~crashed /\ ~closed
    /\ Len(q) < CAP
    /\ wdone' = wdone \union {c}
    /\ q' = Append(q, c)
    /\ pushed' = pushed \union {c}
    /\ ready' = ready \union {c}
    /\ UNCHANGED <<durable, closed, failed, crashed, recovered, redl>>

\* 缺陷：先置 ready（store 提前），之后才 Push —— 两个动作之间 ready 可见但 digest 未入队
ReadyStoreFirst(c) ==
    /\ ORDER = "READY_FIRST"
    /\ c \in CHUNKS /\ c \notin wdone /\ ~crashed /\ ~closed
    /\ ready' = ready \union {c}
    /\ wdone' = wdone \union {c}
    /\ UNCHANGED <<q, pushed, durable, closed, failed, crashed, recovered, redl>>

PushAfterReady(c) ==
    /\ ORDER = "READY_FIRST"
    /\ c \in ready /\ c \notin pushed /\ ~crashed /\ ~closed
    /\ Len(q) < CAP
    /\ q' = Append(q, c)
    /\ pushed' = pushed \union {c}
    /\ UNCHANGED <<wdone, ready, durable, closed, failed, crashed, recovered, redl>>

\* 缺陷：队列满时丢弃记录（worker 仍置 ready）
WorkerDrop(c) ==
    /\ FULL = "DROP"
    /\ c \in CHUNKS /\ c \notin wdone /\ ~crashed /\ ~closed
    /\ Len(q) = CAP
    /\ wdone' = wdone \union {c}
    /\ ready' = ready \union {c}
    /\ UNCHANGED <<q, pushed, durable, closed, failed, crashed, recovered, redl>>

\* worker 因队列关闭而退出（Push 返回 false）：不置 ready
WorkerExit(c) ==
    /\ c \in CHUNKS /\ c \notin wdone /\ ~crashed /\ closed
    /\ wdone' = wdone \union {c}
    /\ UNCHANGED <<q, pushed, ready, durable, closed, failed, crashed, recovered, redl>>

\* 单 writer 落盘（pwrite）
Persist ==
    /\ Len(q) > 0 /\ ~crashed /\ ~failed
    /\ durable' = durable \union {Head(q)}
    /\ q' = Tail(q)
    /\ UNCHANGED <<wdone, pushed, ready, closed, failed, crashed, recovered, redl>>

\* persister 写失败：置 failed；FAIL="CLOSE" 时同时关队列（实现），否则不关（缺陷）
PersisterFail ==
    /\ \E c \in CHUNKS : TRUE
    /\ (FAIL \in {"CLOSE", "NOCLOSE"}) /\ Len(q) > 0 /\ ~failed /\ ~crashed
    /\ failed' = TRUE
    /\ closed' = (FAIL = "CLOSE")
    /\ UNCHANGED <<wdone, q, pushed, ready, durable, crashed, recovered, redl>>

CloseQueue ==
    /\ AllDone /\ ~closed /\ ~crashed
    /\ closed' = TRUE
    /\ UNCHANGED <<wdone, q, pushed, ready, durable, failed, crashed, recovered, redl>>

Crash ==
    /\ CRASH = "ANY" /\ ~crashed
    /\ crashed' = TRUE
    /\ UNCHANGED <<wdone, q, pushed, ready, durable, closed, failed, recovered, redl>>

Recover ==
    /\ crashed /\ recovered = {} /\ redl = {}
    /\ recovered' = durable
    /\ redl' = CHUNKS \ durable
    /\ UNCHANGED <<wdone, q, pushed, ready, durable, closed, failed, crashed>>

\* 终态 stutter
Terminal ==
    /\ (crashed \/ (closed /\ (Len(q) = 0 \/ failed)))
    /\ UNCHANGED <<wdone, q, pushed, ready, durable, closed, failed, crashed, recovered, redl>>

Next == Terminal
        \/ (\E c \in CHUNKS : WorkerPush(c) \/ ReadyStoreFirst(c) \/ PushAfterReady(c) \/ WorkerDrop(c) \/ WorkerExit(c))
        \/ Persist \/ PersisterFail \/ CloseQueue \/ Crash \/ Recover

Spec == Init /\ [][Next]_vars

\* ---- 不变量 ----
\* 1) ready 可见 ⇒ 该 digest 已进入队列或被落盘（Push 先于 release-store）
ReadyImpliesPushed == ready \subseteq (pushed \union durable)

\* 2) 正常收尾后：所有 pushed 记录都已落盘（drain + fsync）
NoLostDigest == (AllDone /\ closed /\ Len(q) = 0 /\ ~failed) => (pushed \subseteq durable)

\* 3) 恢复保守：只信任已落盘 digest，其余重下
RecoveryConservative == (recovered = {} /\ redl = {}) \/ (recovered \subseteq durable /\ recovered \union redl = CHUNKS)

\* 4) 失败时不丢已入队记录：closed 后队列仍会被 drain（Pop 在 closed 且 size>0 时仍返回 true）
DrainAfterClose == closed /\ ~failed /\ AllDone => (Len(q) = 0 => pushed \subseteq durable)

=============================================================================
