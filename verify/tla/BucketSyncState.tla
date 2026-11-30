---- MODULE BucketSyncState ----
EXTENDS Naturals, Sequences, TLC

\* 模型（修复后）：extension.cpp 的 RunState{Idle,Running,Cancelling,Maintenance} + async.cpp 队列/信号量。
\* 修复点：Clean/Prune 在锁内 Idle->Maintenance；permit 在 dequeue 失败/丢弃任务时 release；
\* unload 原子地 stop+回 Idle（因此不单独建模 Stop 与 UnloadReset）。

CONSTANTS CAP

VARIABLES state, token, queue, permits, runExec, cleanExec, stopped

vars == <<state, token, queue, permits, runExec, cleanExec, stopped>>

Init ==
    /\ state = "Idle" /\ token = FALSE /\ queue = <<>>
    /\ permits = CAP /\ runExec = 0 /\ cleanExec = 0 /\ stopped = FALSE

\* extension.cpp Start：Idle -> Running（提交失败回 Idle，模型里由前置条件覆盖）
Start ==
    /\ state = "Idle" /\ ~stopped /\ Len(queue) < CAP
    /\ state' = "Running" /\ token' = FALSE
    /\ queue' = Append(queue, "run")
    /\ permits' = permits + 1
    /\ UNCHANGED <<runExec, cleanExec, stopped>>

\* 修复 F2：Clean/Prune 锁内 Idle -> Maintenance 再提交
Clean ==
    /\ state = "Idle" /\ ~stopped /\ Len(queue) < CAP
    /\ state' = "Maintenance"
    /\ queue' = Append(queue, "clean")
    /\ permits' = permits + 1
    /\ UNCHANGED <<token, runExec, cleanExec, stopped>>

\* cancel 只在 run 相关状态下发生
Cancel ==
    /\ state \in {"Running", "Cancelling"}
    /\ state' = "Cancelling" /\ token' = TRUE
    /\ UNCHANGED <<queue, permits, runExec, cleanExec, stopped>>

\* run 任务体结束：FinishRun 回 Idle
FinishRun ==
    /\ runExec = 1 /\ state \in {"Running", "Cancelling"}
    /\ state' = "Idle" /\ runExec' = 0
    /\ UNCHANGED <<token, queue, permits, cleanExec, stopped>>

\* 维护任务结束：FinishRun 回 Idle（修复 F2 的后半）
MaintDone ==
    /\ cleanExec = 1 /\ state = "Maintenance"
    /\ state' = "Idle" /\ cleanExec' = 0
    /\ UNCHANGED <<token, queue, permits, runExec, stopped>>

\* worker 取任务（未 stop、有 permit、队列非空）
WorkerTake ==
    /\ ~stopped /\ Len(queue) > 0 /\ permits > 0
    /\ queue' = Tail(queue)
    /\ permits' = permits - 1
    /\ runExec' = IF Head(queue) = "run" THEN 1 ELSE runExec
    /\ cleanExec' = IF Head(queue) = "clean" THEN 1 ELSE cleanExec
    /\ UNCHANGED <<state, token, stopped>>

\* 修复 F3：抢到 permit 但 try_dequeue 失败 —— acquire 后立即 release，计数不变
WorkerMiss ==
    /\ ~stopped /\ Len(queue) = 0 /\ permits > 0
    /\ UNCHANGED <<state, token, queue, permits, runExec, cleanExec, stopped>>

\* 修复 F3：stop 后取到任务被丢弃 —— 释放 permit（这里停止后不再执行，故只有 unload 原子动作）
WorkerDrop ==
    /\ stopped /\ Len(queue) > 0
    /\ queue' = Tail(queue)
    /\ UNCHANGED <<state, token, permits, runExec, cleanExec, stopped>>

\* 修复 F4：unload 在锁内 stop + 清 token + 回 Idle（原子）
Unload ==
    /\ ~stopped
    /\ stopped' = TRUE /\ state' = "Idle" /\ token' = FALSE
    /\ runExec' = 0 /\ cleanExec' = 0 /\ queue' = <<>>
    /\ UNCHANGED <<permits>>

Next == Start \/ Clean \/ Cancel \/ FinishRun \/ MaintDone \/ WorkerTake \/ WorkerMiss \/ WorkerDrop \/ Unload

Spec == Init /\ [][Next]_vars
LiveSpec == Init /\ [][Next]_vars /\ WF_vars(FinishRun) /\ WF_vars(MaintDone) /\ WF_vars(WorkerTake) /\ WF_vars(Unload)

\* ---- 安全不变量（期望通过）----
AtMostOneRunner == runExec <= 1
RunnerMatchesState == runExec = 1 => state \in {"Running", "Cancelling"}
QueueBounded == Len(queue) <= CAP
PermitBound == permits <= CAP + Len(queue) + runExec + cleanExec

\* ---- 修复前违规、修复后期望通过 ----
CleanExclusive == cleanExec = 1 => state = "Maintenance"
NoStarvation == Len(queue) > 0 => (permits > 0 \/ stopped)
IdleEventually == (state /= "Idle") ~> (state = "Idle")

=============================================================================
