---- MODULE BucketSyncTargetGroup ----
EXTENDS Naturals, FiniteSets, TLC

\* Target 组事务：同一 target 的多个 key 作为一个组，全部 staging 成功后一次发布；
\* 同时建模 reader → stage → group publish 的有界流水线。
\*
\* 研究对照（详见 verify/TARGET-GROUP.md）：
\*   - group commit：先 durability（fsync），再 visibility（发布）；
\*   - two-phase commit：prepare（全部 staging 成功）→ commit（一次发布）；
\*   - atomic swap（rename / RENAME_EXCHANGE）：读者只看到完整旧树或完整新树；
\*   - idempotent install：先判断“已安装且完整”，否则用私有 staging 重装。
\* 组是事务单元：只有 GroupFiles（所有 key 拥有的文件并集）被一次发布。
\*
\* Defects ⊆ 1..6：
\*   1 PUBLISH_PARTIAL       逐 key 发布（可见部分组）
\*   2 STATE_BEFORE_PUBLISH  先写 state 再 publish
\*   3 OVERLAP_ACCEPT        接受重复 key / 重叠所有权
\*   4 APPEND_ON_REAPPLY     重复 apply 又发布一次（非幂等）
\*   5 STALE_SKIP            只看 state 就 skip（不校验 target）
\*   6 UNBOUNDED_BUFFER      预取不受 Cap 限制
\*
\* CrashAt：never / before-publish / after-publish / any。

CONSTANTS Keys, OldVisible, Overlap, DupKey, StageFails, TransientFail, Cap,
          StaleState, CrashAt, Defects

ASSUME Keys # {}
ASSUME Keys \subseteq 1..2
ASSUME OldVisible \subseteq 1..2
ASSUME Cap \in 1..2
ASSUME CrashAt \in {"never", "before-publish", "after-publish", "any"}
ASSUME Defects \subseteq 1..6

\* 文件编号 1..2；key k 拥有文件 k；Overlap 时 key 2 也拥有文件 1。
Owns(k) == IF Overlap /\ k = 2 THEN {1} ELSE {k}

\* 组规范：所有 key 拥有的文件并集。
GroupFiles == UNION {Owns(k) : k \in Keys}

\* 需要确定性拒绝的组（重复 key 或重叠所有权）。
MustReject == DupKey \/ Overlap

\* 参数化的确定性选择子（SANY 要求先定义后使用）。
NextUnread(readAheadNow, failedNow) ==
    IF Keys \ (readAheadNow \union failedNow) = {} THEN 0
    ELSE CHOOSE k \in Keys \ (readAheadNow \union failedNow) : TRUE
NextStageable(readAheadNow, stagedNow, failedNow) ==
    IF readAheadNow \ (stagedNow \union failedNow) = {} THEN 0
    ELSE CHOOSE k \in readAheadNow \ (stagedNow \union failedNow) : TRUE
NextUnpublished(visibleNow) ==
    IF \A k \in Keys : Owns(k) \subseteq visibleNow THEN 0
    ELSE CHOOSE k \in Keys : ~(Owns(k) \subseteq visibleNow)
NextPrune(stateOwnedNow) ==
    IF stateOwnedNow = {} THEN 0
    ELSE CHOOSE k \in stateOwnedNow : TRUE

\* 预取缓冲里“已读入、尚未 stage/未失败”的条目数（有界背压）。
Buffered(readAheadNow, stagedNow, failedNow) ==
    Cardinality(readAheadNow \ (stagedNow \union failedNow))

\* 崩溃点（参数化 done，供崩溃动作使用）。
CrashAllowed(doneNow) ==
    \/ CrashAt = "any"
    \/ (CrashAt = "before-publish" /\ ~doneNow)
    \/ (CrashAt = "after-publish" /\ doneNow)

(*--algorithm BucketSyncTargetGroup
variables staged = {},
          readAhead = {},
          failed = {},
          failUsed = FALSE,
          validated = FALSE,
          rejected = FALSE,
          done = FALSE,
          skipped = FALSE,
          finished = FALSE,
          applyAgainDone = FALSE,
          publishes = 0,
          pruned = {},
          pruneKey = 0,
          stageKey = 0,
          visible = OldVisible,
          visibleD = OldVisible,
          stateOwned = IF StaleState THEN Keys ELSE {},
          stateD = IF StaleState THEN Keys ELSE {},
          crashed = FALSE;

begin

Loop:
  while ~finished do
    either
      \* ---- 组校验：重复 key / 重叠所有权必须确定性拒绝 ----
      when ~validated;
      validated := TRUE;
      if MustReject /\ 3 \notin Defects then
        rejected := TRUE;
      end if;
    or
      \* ---- reader 预取：有界 buffer ----
      when (Keys \ (readAhead \union failed)) # {}
           /\ (Buffered(readAhead, staged, failed) < Cap \/ 6 \in Defects);
      readAhead := readAhead \union {NextUnread(readAhead, failed)};
    or
      \* ---- 选中一个可 stage 的 key（预取缓冲里、尚未成功/失败）----
      when readAhead \ (staged \union failed) # {} /\ stageKey = 0;
      stageKey := NextStageable(readAhead, staged, failed);
    or
      \* ---- stage：解压/写盘一个 key；失败时把该 key 退出预取缓冲，
      \*      重试需要重新读入（复用 staging 是另一个抽象选择）----
      when stageKey # 0;
      if StageFails /\ (~TransientFail \/ ~failUsed) then
        failed := failed \union {stageKey};
        readAhead := readAhead \ {stageKey};
        failUsed := TRUE;
      else
        staged := staged \union {stageKey};
        failed := failed \ {stageKey};
      end if;
      stageKey := 0;
    or
      \* ---- 重试失败的 stage（其他 key 的 staging 保留）----
      when failed # {};
      failed := {};
    or
      \* ---- group publish：全部 key staged 后一次发布 ----
      when validated /\ ~rejected /\ staged = Keys /\ failed = {}
           /\ ~done /\ ~crashed;
      if 1 \in Defects then
        \* DEFECT 1：逐 key 发布，读者可能看到部分组。
        visible := visible \union Owns(NextUnpublished(visible));
        if GroupFiles \subseteq visible then
          done := TRUE;
          publishes := publishes + 1;
        end if;
      else
        visible := GroupFiles;
        done := TRUE;
        publishes := publishes + 1;
      end if;
    or
      \* ---- state 提交：正常在 publish 之后 ----
      when stateOwned # Keys /\ ~crashed /\ pruned = {}
           /\ (done \/ 2 \in Defects);
      stateOwned := Keys;
    or
      \* ---- 幂等快路径：state 与 target 都已是本组才 skip ----
      when ~done /\ ~crashed /\ stateOwned = Keys
           /\ (visible = GroupFiles \/ 5 \in Defects);
      skipped := TRUE;
      done := TRUE;
    or
      \* ---- 重复 apply 同一组：正确实现只记一次，不重复发布 ----
      when done /\ ~applyAgainDone /\ ~crashed;
      if 4 \in Defects then
        \* DEFECT 4：append 语义，再次发布 → 非幂等。
        publishes := publishes + 1;
        visible := visible \union GroupFiles;
      end if;
      applyAgainDone := TRUE;
    or
      \* ---- 选中要 prune 的 key ----
      when done /\ stateOwned # {} /\ pruneKey = 0;
      pruneKey := NextPrune(stateOwned);
    or
      \* ---- prune 一个 key：只删它拥有的文件 ----
      when pruneKey # 0;
      stateOwned := stateOwned \ {pruneKey};
      visible := visible \ Owns(pruneKey);
      pruned := pruned \union {pruneKey};
      pruneKey := 0;
    or
      \* ---- 崩溃：durable 视图冻结 ----
      when ~crashed /\ CrashAllowed(done);
      crashed := TRUE;
      visibleD := visible;
      stateD := stateOwned;
    or
      \* ---- 完成 ----
      when (done /\ stateOwned = Keys) \/ rejected;
      finished := TRUE;
    end either;
  end while;

end algorithm; *)

\* BEGIN TRANSLATION
VARIABLES staged, readAhead, failed, failUsed, validated, rejected, done, 
          skipped, finished, applyAgainDone, publishes, pruned, pruneKey, 
          stageKey, visible, visibleD, stateOwned, stateD, crashed, pc

vars == << staged, readAhead, failed, failUsed, validated, rejected, done, 
           skipped, finished, applyAgainDone, publishes, pruned, pruneKey, 
           stageKey, visible, visibleD, stateOwned, stateD, crashed, pc >>

Init == (* Global variables *)
        /\ staged = {}
        /\ readAhead = {}
        /\ failed = {}
        /\ failUsed = FALSE
        /\ validated = FALSE
        /\ rejected = FALSE
        /\ done = FALSE
        /\ skipped = FALSE
        /\ finished = FALSE
        /\ applyAgainDone = FALSE
        /\ publishes = 0
        /\ pruned = {}
        /\ pruneKey = 0
        /\ stageKey = 0
        /\ visible = OldVisible
        /\ visibleD = OldVisible
        /\ stateOwned = IF StaleState THEN Keys ELSE {}
        /\ stateD = IF StaleState THEN Keys ELSE {}
        /\ crashed = FALSE
        /\ pc = "Loop"

Loop == /\ pc = "Loop"
        /\ IF ~finished
              THEN /\ \/ /\ ~validated
                         /\ validated' = TRUE
                         /\ IF MustReject /\ 3 \notin Defects
                               THEN /\ rejected' = TRUE
                               ELSE /\ TRUE
                                    /\ UNCHANGED rejected
                         /\ UNCHANGED <<staged, readAhead, failed, failUsed, done, skipped, finished, applyAgainDone, publishes, pruned, pruneKey, stageKey, visible, visibleD, stateOwned, stateD, crashed>>
                      \/ /\ (Keys \ (readAhead \union failed)) # {}
                            /\ (Buffered(readAhead, staged, failed) < Cap \/ 6 \in Defects)
                         /\ readAhead' = (readAhead \union {NextUnread(readAhead, failed)})
                         /\ UNCHANGED <<staged, failed, failUsed, validated, rejected, done, skipped, finished, applyAgainDone, publishes, pruned, pruneKey, stageKey, visible, visibleD, stateOwned, stateD, crashed>>
                      \/ /\ readAhead \ (staged \union failed) # {} /\ stageKey = 0
                         /\ stageKey' = NextStageable(readAhead, staged, failed)
                         /\ UNCHANGED <<staged, readAhead, failed, failUsed, validated, rejected, done, skipped, finished, applyAgainDone, publishes, pruned, pruneKey, visible, visibleD, stateOwned, stateD, crashed>>
                      \/ /\ stageKey # 0
                         /\ IF StageFails /\ (~TransientFail \/ ~failUsed)
                               THEN /\ failed' = (failed \union {stageKey})
                                    /\ readAhead' = readAhead \ {stageKey}
                                    /\ failUsed' = TRUE
                                    /\ UNCHANGED staged
                               ELSE /\ staged' = (staged \union {stageKey})
                                    /\ failed' = failed \ {stageKey}
                                    /\ UNCHANGED << readAhead, failUsed >>
                         /\ stageKey' = 0
                         /\ UNCHANGED <<validated, rejected, done, skipped, finished, applyAgainDone, publishes, pruned, pruneKey, visible, visibleD, stateOwned, stateD, crashed>>
                      \/ /\ failed # {}
                         /\ failed' = {}
                         /\ UNCHANGED <<staged, readAhead, failUsed, validated, rejected, done, skipped, finished, applyAgainDone, publishes, pruned, pruneKey, stageKey, visible, visibleD, stateOwned, stateD, crashed>>
                      \/ /\ validated /\ ~rejected /\ staged = Keys /\ failed = {}
                            /\ ~done /\ ~crashed
                         /\ IF 1 \in Defects
                               THEN /\ visible' = (visible \union Owns(NextUnpublished(visible)))
                                    /\ IF GroupFiles \subseteq visible'
                                          THEN /\ done' = TRUE
                                               /\ publishes' = publishes + 1
                                          ELSE /\ TRUE
                                               /\ UNCHANGED << done, publishes >>
                               ELSE /\ visible' = GroupFiles
                                    /\ done' = TRUE
                                    /\ publishes' = publishes + 1
                         /\ UNCHANGED <<staged, readAhead, failed, failUsed, validated, rejected, skipped, finished, applyAgainDone, pruned, pruneKey, stageKey, visibleD, stateOwned, stateD, crashed>>
                      \/ /\ stateOwned # Keys /\ ~crashed /\ pruned = {}
                            /\ (done \/ 2 \in Defects)
                         /\ stateOwned' = Keys
                         /\ UNCHANGED <<staged, readAhead, failed, failUsed, validated, rejected, done, skipped, finished, applyAgainDone, publishes, pruned, pruneKey, stageKey, visible, visibleD, stateD, crashed>>
                      \/ /\ ~done /\ ~crashed /\ stateOwned = Keys
                            /\ (visible = GroupFiles \/ 5 \in Defects)
                         /\ skipped' = TRUE
                         /\ done' = TRUE
                         /\ UNCHANGED <<staged, readAhead, failed, failUsed, validated, rejected, finished, applyAgainDone, publishes, pruned, pruneKey, stageKey, visible, visibleD, stateOwned, stateD, crashed>>
                      \/ /\ done /\ ~applyAgainDone /\ ~crashed
                         /\ IF 4 \in Defects
                               THEN /\ publishes' = publishes + 1
                                    /\ visible' = (visible \union GroupFiles)
                               ELSE /\ TRUE
                                    /\ UNCHANGED << publishes, visible >>
                         /\ applyAgainDone' = TRUE
                         /\ UNCHANGED <<staged, readAhead, failed, failUsed, validated, rejected, done, skipped, finished, pruned, pruneKey, stageKey, visibleD, stateOwned, stateD, crashed>>
                      \/ /\ done /\ stateOwned # {} /\ pruneKey = 0
                         /\ pruneKey' = NextPrune(stateOwned)
                         /\ UNCHANGED <<staged, readAhead, failed, failUsed, validated, rejected, done, skipped, finished, applyAgainDone, publishes, pruned, stageKey, visible, visibleD, stateOwned, stateD, crashed>>
                      \/ /\ pruneKey # 0
                         /\ stateOwned' = stateOwned \ {pruneKey}
                         /\ visible' = visible \ Owns(pruneKey)
                         /\ pruned' = (pruned \union {pruneKey})
                         /\ pruneKey' = 0
                         /\ UNCHANGED <<staged, readAhead, failed, failUsed, validated, rejected, done, skipped, finished, applyAgainDone, publishes, stageKey, visibleD, stateD, crashed>>
                      \/ /\ ~crashed /\ CrashAllowed(done)
                         /\ crashed' = TRUE
                         /\ visibleD' = visible
                         /\ stateD' = stateOwned
                         /\ UNCHANGED <<staged, readAhead, failed, failUsed, validated, rejected, done, skipped, finished, applyAgainDone, publishes, pruned, pruneKey, stageKey, visible, stateOwned>>
                      \/ /\ (done /\ stateOwned = Keys) \/ rejected
                         /\ finished' = TRUE
                         /\ UNCHANGED <<staged, readAhead, failed, failUsed, validated, rejected, done, skipped, applyAgainDone, publishes, pruned, pruneKey, stageKey, visible, visibleD, stateOwned, stateD, crashed>>
                   /\ pc' = "Loop"
              ELSE /\ pc' = "Done"
                   /\ UNCHANGED << staged, readAhead, failed, failUsed, 
                                   validated, rejected, done, skipped, 
                                   finished, applyAgainDone, publishes, pruned, 
                                   pruneKey, stageKey, visible, visibleD, 
                                   stateOwned, stateD, crashed >>

(* Allow infinite stuttering to prevent deadlock on termination. *)
Terminating == pc = "Done" /\ UNCHANGED vars

Next == Loop
           \/ Terminating

Spec == Init /\ [][Next]_vars

Termination == <>(pc = "Done")

\* END TRANSLATION

\* 弱公平活性规格（组事务最终完成）。
LiveSpec == Spec /\ WF_vars(Next)

\* ---- invariants ----------------------------------------------------------

\* 组事务原子性：未 prune 时可见 target 只能是完整旧组或完整新组。
TargetAtomic ==
    pruned = {} => visible \in {OldVisible, GroupFiles}

\* state 不能领先于 target：state 宣称整组已装好 ⇒ target 必须完整。
StateImpliesTarget ==
    stateOwned = Keys => visible = GroupFiles

\* 崩溃后同样成立（durable 视图）。
CrashStateImpliesTarget ==
    crashed => (stateD = Keys => visibleD = GroupFiles)

\* 重复 key / 重叠所有权必须确定性拒绝（不能随机接受）。
NoDuplicateOwnership ==
    validated /\ MustReject => rejected

\* 同一组重复 apply 不产生第二次发布。
IdempotentApply ==
    publishes <= 1

\* skip 只在 target 确实已完整时发生。
NoFalseSkip ==
    skipped => visible = GroupFiles

\* prune 只删该 key 拥有的文件。
PruneOnlyOwned ==
    pruned # {} => (visible = GroupFiles \ UNION {Owns(k) : k \in pruned}
                    /\ stateOwned = Keys \ pruned)

\* 有界流水线：预取缓冲不超过 Cap。
BufferBounded ==
    Buffered(readAhead, staged, failed) <= Cap

\* 组事务最终完成（弱公平 + 无持久失败时）。
GroupPublished ==
    <>(done \/ rejected)

====
