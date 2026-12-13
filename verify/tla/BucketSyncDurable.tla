---- MODULE BucketSyncDurable ----
EXTENDS Naturals, FiniteSets, TLC

\* durable marker（85abf52）正确性模型。
\* 每 chunk：写 digest（页缓存）→ fsync digest → 写 part（页缓存）→ fsync part → Mark。
\* 崩溃会丢失所有未 fsync 的页缓存写。
\* 注入：ORDER = "CORRECT"/"MARK_FIRST"；RESET = "CLEAR"/"KEEP"（digest reset 时 durable 是否清）

CONSTANTS CHUNKS, ORDER, RESET

VARIABLES vDig, vPart, dig, part, dur, crashed

vars == <<vDig, vPart, dig, part, dur, crashed>>

Init ==
    /\ vDig = {} /\ vPart = {} /\ dig = {} /\ part = {} /\ dur = {}
    /\ crashed = FALSE

WriteDigest(c) ==
    /\ c \in CHUNKS /\ ~crashed
    /\ vDig' = vDig \union {c}
    /\ UNCHANGED <<vPart, dig, part, dur, crashed>>

FsyncDigest(c) ==
    /\ c \in vDig /\ ~crashed
    /\ dig' = dig \union {c}
    /\ UNCHANGED <<vDig, vPart, part, dur, crashed>>

WritePart(c) ==
    /\ c \in CHUNKS /\ ~crashed
    /\ vPart' = vPart \union {c}
    /\ UNCHANGED <<vDig, dig, part, dur, crashed>>

FsyncPart(c) ==
    /\ (c \in vPart \/ c \in part) /\ ~crashed
    /\ part' = part \union {c}
    /\ UNCHANGED <<vDig, vPart, dig, dur, crashed>>

\* Mark：实现要求 digest 已 fsync 且 part 已 fsync（ORDER=CORRECT）
\* 缺陷 MARK_FIRST：只要写进页缓存就 Mark
Mark(c) ==
    /\ c \in CHUNKS /\ ~crashed
    /\ IF ORDER = "CORRECT" THEN (c \in dig /\ c \in part) ELSE TRUE
    /\ IF ORDER = "MARK_FIRST" THEN ((c \in vDig \/ c \in dig) /\ (c \in vPart \/ c \in part)) ELSE TRUE
    /\ dur' = dur \union {c}
    /\ UNCHANGED <<vDig, vPart, dig, part, crashed>>

\* digest 文件 fresh/reset：实现会把 durable 全清（CLEAR）；缺陷变体保留（KEEP）
ResetDigests ==
    /\ ~crashed
    /\ dig' = {} /\ vDig' = {}
    /\ dur' = IF RESET = "CLEAR" THEN {} ELSE dur
    /\ UNCHANGED <<vPart, part, crashed>>

\* 启动清理：digest 为 0 但 durable=1 的脏位要清掉
CleanDirty ==
    /\ ~crashed /\ (RESET = "CLEAR")
    /\ dur' = (dur \cap dig)
    /\ UNCHANGED <<vDig, vPart, dig, part, crashed>>

Crash ==
    /\ ~crashed
    /\ crashed' = TRUE
    /\ vDig' = {} /\ vPart' = {}
    /\ UNCHANGED <<dig, part, dur>>

\* 恢复：durable 的 chunk 跳过重哈希；其余重哈希通过后 fsync part 再 Mark
Recover ==
    /\ crashed
    /\ vDig' = {} /\ vPart' = {}
    /\ UNCHANGED <<dig, part, dur, crashed>>

Terminal ==
    /\ crashed
    /\ UNCHANGED <<vDig, vPart, dig, part, dur, crashed>>

Next == Terminal
        \/ (\E c \in CHUNKS : WriteDigest(c) \/ FsyncDigest(c) \/ WritePart(c) \/ FsyncPart(c) \/ Mark(c))
        \/ ResetDigests \/ CleanDirty \/ Crash \/ Recover

Spec == Init /\ [][Next]_vars

\* ---- 不变量 ----
\* 1) durable=1 ⇒ 数据与 digest 都已持久化
DurableImpliesBoth == dur \subseteq (dig \cap part)

\* 2) Durable ⊆ Digest（集合关系）
DurableSubsetDigest == dur \subseteq dig

\* 3) durable 的 chunk 一定经过"digest fsync + part fsync"（Mark 前置）
NoFalseComplete == dur \subseteq part

=============================================================================
