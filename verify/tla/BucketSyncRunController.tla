---- MODULE BucketSyncRunController ----
EXTENDS Naturals, FiniteSets, TLC

\* RunController 状态机模型（PlusCal）：Idle/Running/Cancelling/Maintenance、
\* 玩家门禁、forced 豁免、玩家加入取消、worker submit 失败回滚、maintenance 阻塞 Start。
\*
\* 被测代码：
\*   src/extension/run_controller.cpp  RunController::Start / BeginMaintenance /
\*                                     Cancel / OnPlayerJoined / Finish
\*   src/extension/extension.cpp                 StartFiltered（玩家门禁先于 busy 判定）
\*   src/extension/maintenance.cpp     MaintenanceService::Clean/Prune/ResetConf
\*
\* 模型：
\*   - Start 只能在 Idle 进入；玩家门禁（~force 且有人在服）在 busy 判定之前，
\*     被拒时不改状态、不提交任务；
\*   - submit 失败（WorkerPool::TrySubmit 返回 false）回滚到 Idle、runner=0、
\*     forced 清空、progress=Failed；
\*   - Clean/Prune/ResetConf 在锁内 Idle -> Maintenance 再提交；提交失败回 Idle；
\*     Maintenance 期间 Start 被拒（maintJob 仍为 TRUE 时不可能 Running）；
\*   - 玩家加入：normal 运行 -> Cancelling（token 取消）；forced 运行豁免；
\*   - 用户 cancel 只在 Running/Cancelling 生效；
\*   - run/维护任务结束都调 Finish：回 Idle、runner=0、forced=FALSE。
\*
\* Defect 开关（集合）：
\*   1 FORCED_JOIN_CANCELS        forced 运行也被玩家加入取消（违反 forced 豁免）
\*   2 START_DURING_MAINT         Maintenance 期间 Start 未被阻塞
\*   3 SUBMIT_FAIL_LEAVES_RUNNING submit 失败后没有回滚，仍是 Running/runner=1
\*   4 JOIN_IGNORED               normal 运行被玩家加入后没有取消
\*
\* 状态机形态：while TRUE + either 选动作（PlusCal 里标签是顺序执行点，不能当
\* 守卫用）。每个 step 只做一个动作，TLC 穷举所有交错。

CONSTANTS Defects, SubmitFail

ASSUME Defects \subseteq 1..4

(*--algorithm BucketSyncRunController
variables state = "Idle",
          players = 0,
          forced = FALSE,
          runner = 0,
          cancelReason = "none",
          maintJob = FALSE,
          joinNormal = FALSE,
          joinCancelled = FALSE,
          failedSubmit = FALSE,
          startedAfter = FALSE,
          forceReq = FALSE,
          progress = "idle";

begin

Loop:
  while TRUE do

  PickForce:
    \* 下一条 sync 命令带不带 force 由外部决定；Start 时把它固定进本次运行。
    either
      forceReq := TRUE;
    or
      forceReq := FALSE;
    end either;

  StartCmd:
    \* StartFiltered: 玩家门禁优先，被拒返回 0 且不动状态。
    \* Defect 2：Maintenance 期间也允许 Start。
    either
      when state = "Idle" \/ (2 \in Defects /\ state = "Maintenance" /\ maintJob);
      if ~forceReq /\ players > 0 then
        progress := "refused";
      else
        either
          when ~SubmitFail;
          state := "Running";
          runner := 1;
          forced := forceReq;
          cancelReason := "none";
          joinNormal := FALSE;
          joinCancelled := FALSE;
          startedAfter := TRUE;
          progress := "running";
        or
          when SubmitFail;
          if 3 \in Defects then
            \* DEFECT：submit 失败却进入 Running（没有回滚）。
            failedSubmit := TRUE;
            state := "Running";
            runner := 1;
            forced := forceReq;
            cancelReason := "none";
            joinNormal := FALSE;
            joinCancelled := FALSE;
            progress := "running";
          else
            \* 实现：state 回 Idle、forced 清空、token 释放、progress=Failed。
            failedSubmit := TRUE;
            state := "Idle";
            runner := 0;
            forced := FALSE;
            progress := "failed";
          end if;
        end either;
      end if;
    or
      \* ---- MaintenanceService: BeginMaintenance 在锁内 Idle -> Maintenance 再提交 ----
      when state = "Idle";
      either
        when ~SubmitFail;
        state := "Maintenance";
        maintJob := TRUE;
        progress := "maintenance";
      or
        when SubmitFail;
        \* 提交失败回到 Idle，BeginMaintenance 返回 -1。
        progress := "failed";
      end either;
    or
      \* ---- 玩家加入：normal 取消，forced 豁免 ----
      when players = 0;
      players := 1;
      if state = "Running" /\ ~forced then
        joinNormal := TRUE;
        if 4 \in Defects then
          \* DEFECT：normal 运行没有因为玩家加入而取消。
          progress := "ignored";
        else
          state := "Cancelling";
          cancelReason := "join";
          joinCancelled := TRUE;
          progress := "cancelling";
        end if;
      elsif state = "Running" /\ forced then
        if 1 \in Defects then
          \* DEFECT：forced 运行也被取消（丢失豁免）。
          state := "Cancelling";
          cancelReason := "join";
          joinCancelled := TRUE;
          progress := "cancelling";
        else
          progress := "forced-continue";
        end if;
      end if;
    or
      \* ---- 用户 cancel：只在 Running/Cancelling 生效 ----
      when state \in {"Running", "Cancelling"};
      state := "Cancelling";
      cancelReason := "user";
      progress := "cancelling";
    or
      \* ---- 维护任务体结束（MaintenanceService 的 lambda 调 Finish）----
      when maintJob;
      maintJob := FALSE;
      state := "Idle";
      progress := "idle";
    or
      \* ---- run 任务体结束：Finish 无条件回 Idle ----
      when state \in {"Running", "Cancelling"};
      state := "Idle";
      runner := 0;
      forced := FALSE;
      maintJob := FALSE;
      progress := "idle";
    or
      \* ---- stutter，保证有限状态图里有后继 ----
      skip;
    end either;

  end while;

end algorithm; *)

\* BEGIN TRANSLATION
VARIABLES state, players, forced, runner, cancelReason, maintJob, joinNormal, 
          joinCancelled, failedSubmit, startedAfter, forceReq, progress, pc

vars == << state, players, forced, runner, cancelReason, maintJob, joinNormal, 
           joinCancelled, failedSubmit, startedAfter, forceReq, progress, pc
        >>

Init == (* Global variables *)
        /\ state = "Idle"
        /\ players = 0
        /\ forced = FALSE
        /\ runner = 0
        /\ cancelReason = "none"
        /\ maintJob = FALSE
        /\ joinNormal = FALSE
        /\ joinCancelled = FALSE
        /\ failedSubmit = FALSE
        /\ startedAfter = FALSE
        /\ forceReq = FALSE
        /\ progress = "idle"
        /\ pc = "Loop"

Loop == /\ pc = "Loop"
        /\ pc' = "PickForce"
        /\ UNCHANGED << state, players, forced, runner, cancelReason, maintJob, 
                        joinNormal, joinCancelled, failedSubmit, startedAfter, 
                        forceReq, progress >>

PickForce == /\ pc = "PickForce"
             /\ \/ /\ forceReq' = TRUE
                \/ /\ forceReq' = FALSE
             /\ pc' = "StartCmd"
             /\ UNCHANGED << state, players, forced, runner, cancelReason, 
                             maintJob, joinNormal, joinCancelled, failedSubmit, 
                             startedAfter, progress >>

StartCmd == /\ pc = "StartCmd"
            /\ \/ /\ state = "Idle" \/ (2 \in Defects /\ state = "Maintenance" /\ maintJob)
                  /\ IF ~forceReq /\ players > 0
                        THEN /\ progress' = "refused"
                             /\ UNCHANGED << state, forced, runner, 
                                             cancelReason, joinNormal, 
                                             joinCancelled, failedSubmit, 
                                             startedAfter >>
                        ELSE /\ \/ /\ ~SubmitFail
                                   /\ state' = "Running"
                                   /\ runner' = 1
                                   /\ forced' = forceReq
                                   /\ cancelReason' = "none"
                                   /\ joinNormal' = FALSE
                                   /\ joinCancelled' = FALSE
                                   /\ startedAfter' = TRUE
                                   /\ progress' = "running"
                                   /\ UNCHANGED failedSubmit
                                \/ /\ SubmitFail
                                   /\ IF 3 \in Defects
                                         THEN /\ failedSubmit' = TRUE
                                              /\ state' = "Running"
                                              /\ runner' = 1
                                              /\ forced' = forceReq
                                              /\ cancelReason' = "none"
                                              /\ joinNormal' = FALSE
                                              /\ joinCancelled' = FALSE
                                              /\ progress' = "running"
                                         ELSE /\ failedSubmit' = TRUE
                                              /\ state' = "Idle"
                                              /\ runner' = 0
                                              /\ forced' = FALSE
                                              /\ progress' = "failed"
                                              /\ UNCHANGED << cancelReason, 
                                                              joinNormal, 
                                                              joinCancelled >>
                                   /\ UNCHANGED startedAfter
                  /\ UNCHANGED <<players, maintJob>>
               \/ /\ state = "Idle"
                  /\ \/ /\ ~SubmitFail
                        /\ state' = "Maintenance"
                        /\ maintJob' = TRUE
                        /\ progress' = "maintenance"
                     \/ /\ SubmitFail
                        /\ progress' = "failed"
                        /\ UNCHANGED <<state, maintJob>>
                  /\ UNCHANGED <<players, forced, runner, cancelReason, joinNormal, joinCancelled, failedSubmit, startedAfter>>
               \/ /\ players = 0
                  /\ players' = 1
                  /\ IF state = "Running" /\ ~forced
                        THEN /\ joinNormal' = TRUE
                             /\ IF 4 \in Defects
                                   THEN /\ progress' = "ignored"
                                        /\ UNCHANGED << state, cancelReason, 
                                                        joinCancelled >>
                                   ELSE /\ state' = "Cancelling"
                                        /\ cancelReason' = "join"
                                        /\ joinCancelled' = TRUE
                                        /\ progress' = "cancelling"
                        ELSE /\ IF state = "Running" /\ forced
                                   THEN /\ IF 1 \in Defects
                                              THEN /\ state' = "Cancelling"
                                                   /\ cancelReason' = "join"
                                                   /\ joinCancelled' = TRUE
                                                   /\ progress' = "cancelling"
                                              ELSE /\ progress' = "forced-continue"
                                                   /\ UNCHANGED << state, 
                                                                   cancelReason, 
                                                                   joinCancelled >>
                                   ELSE /\ TRUE
                                        /\ UNCHANGED << state, cancelReason, 
                                                        joinCancelled, 
                                                        progress >>
                             /\ UNCHANGED joinNormal
                  /\ UNCHANGED <<forced, runner, maintJob, failedSubmit, startedAfter>>
               \/ /\ state \in {"Running", "Cancelling"}
                  /\ state' = "Cancelling"
                  /\ cancelReason' = "user"
                  /\ progress' = "cancelling"
                  /\ UNCHANGED <<players, forced, runner, maintJob, joinNormal, joinCancelled, failedSubmit, startedAfter>>
               \/ /\ maintJob
                  /\ maintJob' = FALSE
                  /\ state' = "Idle"
                  /\ progress' = "idle"
                  /\ UNCHANGED <<players, forced, runner, cancelReason, joinNormal, joinCancelled, failedSubmit, startedAfter>>
               \/ /\ state \in {"Running", "Cancelling"}
                  /\ state' = "Idle"
                  /\ runner' = 0
                  /\ forced' = FALSE
                  /\ maintJob' = FALSE
                  /\ progress' = "idle"
                  /\ UNCHANGED <<players, cancelReason, joinNormal, joinCancelled, failedSubmit, startedAfter>>
               \/ /\ TRUE
                  /\ UNCHANGED <<state, players, forced, runner, cancelReason, maintJob, joinNormal, joinCancelled, failedSubmit, startedAfter, progress>>
            /\ pc' = "Loop"
            /\ UNCHANGED forceReq

Next == Loop \/ PickForce \/ StartCmd

Spec == Init /\ [][Next]_vars

\* END TRANSLATION

\* ---- invariants ----------------------------------------------------------

\* 最多一个 runner。
SingleRunner ==
    runner <= 1

\* runner 只在 Running/Cancelling 存在。
RunnerMatchesState ==
    runner = 1 => state \in {"Running", "Cancelling"}

\* Maintenance 期间不能进入 Running（Start 被阻塞）。
MaintenanceBlocksStart ==
    maintJob => state # "Running"

\* Maintenance 状态必须伴随维护任务。
MaintenanceExclusive ==
    state = "Maintenance" => maintJob

\* forced 运行不会被玩家加入取消。
ForcedNotCancelledByJoin ==
    forced => ~joinCancelled

\* normal 运行在玩家加入后必须进入取消。
JoinCancelsNormalRun ==
    joinNormal => joinCancelled

\* submit 失败后必须回滚（除非之后又成功 start 过）。
SubmitFailureRollsBack ==
    failedSubmit /\ ~startedAfter => runner = 0

====
