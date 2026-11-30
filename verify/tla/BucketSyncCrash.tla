---- MODULE BucketSyncCrash ----
EXTENDS Naturals, FiniteSets, TLC

\* 下载/断点/崩溃一致性模型（独立于并发模型）。
\* 存储：part 数据（每 chunk）、digest（每 chunk）、bitmap（每 chunk）、target（旧/新）。
\* 写序：data -> digest -> bitmap；完成需 fsync -> 全文件 SHA/VPK -> rename。
\* Crash 可在任意步发生；Resume 按实现规则：bitmap 置位的 chunk 必须 digest 重验，失败则重下。
\*
\* FAULT 注入（灵敏度自检）：
\*   "OK"           —— 实现行为
\*   "TRUST_BITMAP" —— Resume 信任 bitmap（不重验 digest）
\*   "EARLY_RENAME" —— 未校验就 rename
\*   "LOSE_WRITE"   —— 崩溃可能丢最后一次写（模拟未 fsync 的元数据）
\*   "CORRUPT_DIGEST" —— digest 截断/magic 错

CONSTANTS NCHUNK, FAULT

Chunks == 1..NCHUNK

VARIABLES data, dig, bit, target, shaOk, kept, badKeep, crashPoint, renamedValid, wasted

vars == <<data, dig, bit, target, shaOk, kept, badKeep, crashPoint, renamedValid, wasted>>

Init ==
    /\ data = [c \in Chunks |-> "none"]
    /\ dig = [c \in Chunks |-> "none"]
    /\ bit = [c \in Chunks |-> "clear"]
    /\ target = "old" /\ shaOk = FALSE
    /\ kept = {} /\ badKeep = FALSE /\ crashPoint = 0 /\ renamedValid = FALSE /\ wasted = {}

\* ---- 正常路径 ----
WriteChunk(c) ==
    /\ c \in Chunks
    /\ data' = [data EXCEPT ![c] = "full"]
    /\ UNCHANGED <<dig, bit, target, shaOk, kept, badKeep, crashPoint, renamedValid, wasted>>

WriteDigest(c) ==
    /\ c \in Chunks
    /\ data[c] = "full"
    /\ dig' = [dig EXCEPT ![c] = IF FAULT = "CORRUPT_DIGEST" THEN "corrupt" ELSE "ok"]
    /\ UNCHANGED <<data, bit, target, shaOk, kept, badKeep, crashPoint, renamedValid, wasted>>

SetBitmap(c) ==
    /\ c \in Chunks
    /\ data[c] = "full" /\ dig[c] = "ok"
    /\ bit' = [bit EXCEPT ![c] = "set"]
    /\ UNCHANGED <<data, dig, target, shaOk, kept, badKeep, crashPoint, renamedValid, wasted>>

\* 崩溃：记录崩溃点，允许丢最后一次写（LOSE_WRITE）
Crash ==
    /\ crashPoint = 0
    /\ crashPoint' = 1
    /\ UNCHANGED <<data, dig, bit, target, shaOk, kept, badKeep, renamedValid, wasted>>

\* 丢写变体（测试实现是否依赖"写已持久"）
CrashLoseWrite ==
    /\ FAULT = "LOSE_WRITE"
    /\ crashPoint = 0
    /\ crashPoint' = 1
    /\ \E c \in Chunks :
         (bit' = [bit EXCEPT ![c] = "clear"]
          /\ UNCHANGED <<data, dig, target, shaOk, kept, badKeep, renamedValid, wasted>>)

\* 恢复：bitmap 置位的 chunk 必须 digest 重验；不通过则重下
Resume ==
    /\ crashPoint = 1
    /\ LET setBits   == {c \in Chunks : bit[c] = "set"}
           verified  == {c \in Chunks : dig[c] = "ok" /\ data[c] = "full"}
           oldTrust  == {c \in setBits : dig[c] = "ok" /\ data[c] = "full"}
           trusted   == IF FAULT = "TRUST_BITMAP" THEN setBits
                        ELSE IF FAULT = "NO_REBUILD" THEN oldTrust
                        ELSE verified
           redownload == Chunks \ trusted
           wastedNow  == {c \in redownload : dig[c] = "ok" /\ data[c] = "full"}
       IN /\ kept' = trusted
          /\ badKeep' = (Cardinality(trusted) > 0 /\ \E c \in trusted : ~(dig[c] = "ok" /\ data[c] = "full"))
          /\ data' = [c \in Chunks |-> IF c \in redownload THEN "none" ELSE data[c]]
          /\ bit' = [c \in Chunks |-> IF c \in redownload THEN "clear" ELSE bit[c]]
          /\ dig' = [c \in Chunks |-> IF c \in redownload THEN "none" ELSE dig[c]]
          /\ wasted' = wasted \union wastedNow
          /\ crashPoint' = 2
          /\ UNCHANGED <<target, shaOk, renamedValid>>

\* 修复后的新恢复步骤：digest 有效但 bitmap 未置位 ⇒ 重验通过后**重建 bitmap**（不重下）
RebuildBitmapFromDigest(c) ==
    /\ FAULT /= "NO_REBUILD"
    /\ crashPoint = 2
    /\ c \in Chunks
    /\ dig[c] = "ok" /\ data[c] = "full" /\ bit[c] = "clear"
    /\ bit' = [bit EXCEPT ![c] = "set"]
    /\ UNCHANGED <<data, dig, target, shaOk, kept, badKeep, crashPoint, renamedValid, wasted>>

\* 完成：需要全部 chunk 已写+digest ok+bitmap set；再 SHA/VPK 校验；再 rename
Finish ==
    /\ \A c \in Chunks : data[c] = "full" /\ dig[c] = "ok" /\ bit[c] = "set"
    /\ shaOk' = TRUE
    /\ UNCHANGED <<data, dig, bit, target, kept, badKeep, crashPoint, renamedValid, wasted>>

Rename ==
    /\ shaOk = TRUE
    /\ (FAULT /= "EARLY_RENAME" =>
          (\A c \in Chunks : data[c] = "full" /\ dig[c] = "ok"))
    /\ target' = "new" /\ renamedValid' = TRUE
    /\ UNCHANGED <<data, dig, bit, shaOk, kept, badKeep, crashPoint, wasted>>

RenameEarly ==
    /\ FAULT = "EARLY_RENAME"
    /\ (\A c \in Chunks : data[c] = "full")
    /\ target' = "new"
    /\ UNCHANGED <<data, dig, bit, shaOk, kept, badKeep, crashPoint, renamedValid, wasted>>

CorruptDigest(c) ==
    /\ FAULT \in {"CORRUPT_DIGEST", "TRUST_BITMAP"}
    /\ c \in Chunks
    /\ bit[c] = "set" /\ dig[c] = "ok"
    /\ dig' = [dig EXCEPT ![c] = "corrupt"]
    /\ UNCHANGED <<data, bit, target, shaOk, kept, badKeep, crashPoint, renamedValid, wasted>>

Next == (\E c \in Chunks : WriteChunk(c) \/ WriteDigest(c) \/ SetBitmap(c) \/ CorruptDigest(c))
        \/ Crash \/ CrashLoseWrite \/ Resume \/ (\E c \in Chunks : RebuildBitmapFromDigest(c)) \/ Finish \/ Rename \/ RenameEarly

Spec == Init /\ [][Next]_vars

\* ---- 不变量 ----
\* 1) target 被替换时，所有 chunk 必须完整且 digest 通过
RenameRequiresValid == target = "new" => renamedValid

\* 2) 恢复时"被保留"的 chunk 必须通过 digest 重验（不信任 bitmap）
ResumeOnlyVerified == Cardinality(kept) = 0 \/ badKeep = FALSE

\* 3) 恢复不会把未验证数据当成完整：kept 里的 chunk 都是 verified
NoUnverifiedKeep == \A c \in Chunks : c \in kept => (dig[c] = "ok" /\ data[c] = "full")

\* 4) target 只会是旧值或新值（不会半新半旧）
NoHalfTarget == target \in {"old", "new"}

\* 5) bitmap 置位但 digest 缺失/损坏的组合不会在恢复后保留下来
NoDanglingBitmap == \A c \in Chunks : bit[c] = "set" => dig[c] = "ok"

\* 进度不丢：digest 有效 + data 完整的 chunk 不应被重下
NoWastedRedownload == Cardinality(wasted) = 0

=============================================================================
