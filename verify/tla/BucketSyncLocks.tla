---- MODULE BucketSyncLocks ----
EXTENDS Naturals, TLC

\* 读写动作级模型 + **缺陷隔离注入**：BUGGY \in {"NONE","TORN","STALE","UNLOCKED"}，
\* 每个配置只开一类缺陷、只查一个不变量，保证"通过"有证明力（不会先撞别的违规）。
\* 不建模：C++ 内存序、编译器重排、shared_ptr 引用计数原子性。

CONSTANTS BUGGY

VARIABLES state, tokenId, cancelPending, cancelApplied, staleCancel,
          cfg, cfgStage, torn, maintExec, lastErr, errStage

vars == <<state, tokenId, cancelPending, cancelApplied, staleCancel,
          cfg, cfgStage, torn, maintExec, lastErr, errStage>>

Init ==
    /\ state = "Idle" /\ tokenId = 0
    /\ cancelPending = FALSE /\ cancelApplied = FALSE /\ staleCancel = FALSE
    /\ cfg = 0 /\ cfgStage = 0 /\ torn = FALSE /\ maintExec = 0
    /\ lastErr = 0 /\ errStage = 0

\* ---- 持锁原子动作（不变量在这些动作下必须成立）----
Start ==
    /\ state = "Idle"
    /\ state' = "Running" /\ tokenId' = tokenId + 1
    /\ cancelPending' = FALSE /\ cancelApplied' = FALSE
    /\ UNCHANGED <<staleCancel, cfg, cfgStage, torn, maintExec, lastErr, errStage>>

CancelLocked ==
    /\ state \in {"Running", "Cancelling"}
    /\ state' = "Cancelling"
    /\ cancelPending' = TRUE /\ cancelApplied' = TRUE
    /\ UNCHANGED <<tokenId, staleCancel, cfg, cfgStage, torn, maintExec, lastErr, errStage>>

FinishRun ==
    /\ state \in {"Running", "Cancelling"}
    /\ state' = "Idle" /\ tokenId' = 0
    /\ UNCHANGED <<cancelPending, cancelApplied, staleCancel, cfg, cfgStage, torn, maintExec, lastErr, errStage>>

Clean ==
    /\ state = "Idle"
    /\ state' = "Maintenance" /\ maintExec' = 1
    /\ UNCHANGED <<tokenId, cancelPending, cancelApplied, staleCancel, cfg, cfgStage, torn, lastErr, errStage>>

MaintDone ==
    /\ state = "Maintenance" /\ maintExec = 1
    /\ state' = "Idle" /\ maintExec' = 0
    /\ UNCHANGED <<tokenId, cancelPending, cancelApplied, staleCancel, cfg, cfgStage, torn, lastErr, errStage>>

Unload ==
    /\ state = "Idle"
    /\ tokenId' = 0
    /\ UNCHANGED <<state, cancelPending, cancelApplied, staleCancel, cfg, cfgStage, torn, maintExec, lastErr, errStage>>

PublishAtomic ==
    /\ cfgStage = 0
    /\ cfg' = 1 /\ cfgStage' = 2
    /\ UNCHANGED <<state, tokenId, cancelPending, cancelApplied, staleCancel, torn, maintExec, lastErr, errStage>>

\* last_error_：:327 写 / :268 读，均在 log_mutex_ 内，整体发布
ErrWriteLocked ==
    /\ errStage = 0
    /\ lastErr' = 1 /\ errStage' = 1
    /\ UNCHANGED <<state, tokenId, cancelPending, cancelApplied, staleCancel, cfg, cfgStage, torn, maintExec>>

ErrReadLocked ==
    /\ lastErr = 1
    /\ UNCHANGED <<state, tokenId, cancelPending, cancelApplied, staleCancel, cfg, cfgStage, torn, maintExec, lastErr, errStage>>

\* ---- 缺陷 TORN：config 分裂发布 ----
PublishSize ==
    /\ BUGGY = "TORN"
    /\ cfgStage = 0
    /\ cfgStage' = 1
    /\ UNCHANGED <<state, tokenId, cancelPending, cancelApplied, staleCancel, cfg, torn, maintExec, lastErr, errStage>>

PublishData ==
    /\ BUGGY = "TORN"
    /\ cfgStage = 1
    /\ cfg' = 1 /\ cfgStage' = 2
    /\ UNCHANGED <<state, tokenId, cancelPending, cancelApplied, staleCancel, torn, maintExec, lastErr, errStage>>

ReadConfig ==
    /\ BUGGY = "TORN" /\ cfgStage = 1
    /\ torn' = TRUE
    /\ UNCHANGED <<state, tokenId, cancelPending, cancelApplied, staleCancel, cfg, cfgStage, maintExec, lastErr, errStage>>

\* ---- 缺陷 STALE：Cancel 拆成 read → apply，中间 Unload 清 token ----
CancelRead ==
    /\ BUGGY = "STALE"
    /\ state \in {"Running", "Cancelling"}
    /\ cancelPending' = TRUE
    /\ UNCHANGED <<state, tokenId, cancelApplied, staleCancel, cfg, cfgStage, torn, maintExec, lastErr, errStage>>

UnloadUnlocked ==
    /\ BUGGY \in {"STALE", "UNLOCKED"}
    /\ state \in {"Running", "Cancelling"}
    /\ tokenId' = 0
    /\ UNCHANGED <<state, cancelPending, cancelApplied, staleCancel, cfg, cfgStage, torn, maintExec, lastErr, errStage>>

CancelApplyStale ==
    /\ BUGGY = "STALE"
    /\ cancelPending /\ tokenId = 0
    /\ staleCancel' = TRUE /\ cancelApplied' = TRUE
    /\ UNCHANGED <<state, tokenId, cancelPending, cfg, cfgStage, torn, maintExec, lastErr, errStage>>

\* ---- 缺陷 UNLOCKED：错误码半写（中途被读）----
ErrWriteUnlocked ==
    /\ BUGGY = "UNLOCKED"
    /\ errStage = 0
    /\ errStage' = 1
    /\ UNCHANGED <<state, tokenId, cancelPending, cancelApplied, staleCancel, cfg, cfgStage, torn, maintExec, lastErr>>

Next == Start \/ CancelLocked \/ FinishRun \/ Clean \/ MaintDone \/ Unload \/ PublishAtomic
        \/ ErrWriteLocked \/ ErrReadLocked
        \/ PublishSize \/ PublishData \/ ReadConfig
        \/ CancelRead \/ UnloadUnlocked \/ CancelApplyStale
        \/ ErrWriteUnlocked

Spec == Init /\ [][Next]_vars

\* ---- 不变量 ----
NoStaleCancel == staleCancel = FALSE
NoTornConfig == torn = FALSE
NoTokenResetDuringRun == tokenId = 0 => state \in {"Idle", "Maintenance"}
NoTornError == errStage = 1 => lastErr = 1
MaintExclusive == maintExec = 1 => state = "Maintenance"

=============================================================================
