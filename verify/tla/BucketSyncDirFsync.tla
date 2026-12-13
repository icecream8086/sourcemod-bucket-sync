---- MODULE BucketSyncDirFsync ----
EXTENDS Naturals, FiniteSets, TLC

\* 目录 fsync 的崩溃一致性模型（PlusCal）。
\*
\* 被测代码（root 未提交改动）：
\*   src/base/util/fsync.cpp            FsyncFile / FsyncDirectory（fsync path.parent_path()）
\*   src/base/download/publisher.cpp    PublishExtracted：rename(staging,target) 或
\*                                       renameat2(RENAME_EXCHANGE) 之后 FsyncDirectory(target)
\*   src/base/state/state_store.cpp     StateStore::Save：写 temp → FsyncFile(temp) →
\*                                       rename(temp,path) → FsyncDirectory(path)
\*   src/base/download/file_downloader.cpp  rename(part,target) 之后 FsyncDirectory(target)
\*
\* 模型（目录项/页缓存视角）：
\*   - rename/exchange 只改父目录的目录项（targetEntry），它只有在父目录 fsync 之后
\*     才在崩溃后可见（parentFsynced / targetEntryDurable）；
\*   - 被发布的新树内部还有自己的目录项（staging 里创建的文件/子目录）。代码只 fsync
\*     了 target 的父目录，没有 fsync staging 这棵树本身；模型用 contentsDurable 表示
\*     这组内部目录项是否持久（Defect 5 复现“没做这一步”）；
\*   - exchange 是命名空间里的一次原子交换：只有“旧树”或“新树”两种结果，不会混合；
\*     Defect 3 复现旧的逐文件 merge（会产生 mixed）；
\*   - Crash 可发生在任意动作前后；崩溃后可见内容 = 已 fsync 的目录项 + 已持久的内容；
\*   - 状态清单（state）先写 temp、fsync 文件、rename、再 fsync 目录；只有走完这些
\*     步骤，state 才可能在崩溃后可见；
\*   - state 只在 target 的目录项 fsync 之后才写（StateStore::Save 在 PublishExtracted
\*     之后调用）；Defect 2 交换顺序。
\*
\* 常量：
\*   TargetExists：发布前 target 是否已存在（决定 rename 还是 exchange 路径）
\*   CrashPoint：把崩溃点钉在某个阶段，便于写“预期 FAIL”的 cfg；"any" 表示任意点
\*   Defects ⊆ 1..5：
\*     1 NO_PARENT_FSYNC     rename 后不 fsync 父目录却把目录项当 durable（当前缺陷形态）
\*     2 STATE_BEFORE_FSYNC  state 在 target 目录项 fsync 之前就写
\*     3 NONATOMIC_MERGE     逐文件 merge 代替原子 exchange（会得到 mixed）
\*     4 STATE_SKIP_FILE_FSYNC  state rename 前不 fsync temp 文件
\*     5 NO_TREE_FSYNC       不 fsync 被发布新树自己的目录项（当前实现就是这样：
\*                           只 fsync target 的父目录，没有 fsync staging/merge 内部目录）

CONSTANTS TargetExists, CrashPoint, Defects

ASSUME TargetExists \in BOOLEAN
ASSUME CrashPoint \in {"any", "after-rename", "before-parent-fsync",
                       "after-parent-fsync", "after-state-file", "after-state-dir"}
ASSUME Defects \subseteq 1..5

\* 崩溃点是否允许此刻崩溃（参数化，SANY 要求先定义后使用）。
CrashAllowed(entry, parentSync, stateFileSync, stateDur) ==
    \/ CrashPoint = "any"
    \/ (CrashPoint = "after-rename" /\ entry # "none" /\ ~parentSync)
    \/ (CrashPoint = "before-parent-fsync" /\ entry # "none" /\ ~parentSync)
    \/ (CrashPoint = "after-parent-fsync" /\ parentSync)
    \/ (CrashPoint = "after-state-file" /\ stateFileSync)
    \/ (CrashPoint = "after-state-dir" /\ stateDur)

\* 崩溃恢复后可见的 target 内容：目录项 durable 才可见；新树内部目录项 durable
\* 才完整；exchange 的旧树在新树不可见时仍然完整。
VisibleContent(entryDur, contentsDur) ==
    IF entryDur # "none" THEN
      IF entryDur = "mixed" THEN "mixed"
      ELSE IF contentsDur THEN "new"
      ELSE "new-incomplete"
    ELSE IF TargetExists THEN "old" ELSE "absent"

(*--algorithm BucketSyncDirFsync
variables targetEntry = "none",
          targetEntryDurable = "none",
          contentsDurable = FALSE,
          parentFsynced = FALSE,
          parentMarker = FALSE,
          markerFromFsync = FALSE,
          temp = FALSE,
          stateFileFsynced = FALSE,
          stateEntry = FALSE,
          stateDurable = FALSE,
          visible = "none",
          stateVisible = FALSE,
          crashed = FALSE;

begin

Loop:
  while ~crashed do
    \* 全部动作在同一个 either 里（PlusCal 的标签是顺序执行点，不能当
    \* artifact 用）；Crash 因此可以在任意动作之后发生。
    either
      \* ---- 被发布新树自己的目录项（staging/merge 内部）持久化 ----
      when targetEntry = "none" /\ ~contentsDurable /\ 5 \notin Defects;
      contentsDurable := TRUE;
    or
      \* ---- 新建 target：rename(staging,target) ----
      when targetEntry = "none" /\ ~TargetExists
           /\ (contentsDurable \/ 5 \in Defects);
      targetEntry := "new";
      if 1 \in Defects then
        \* DEFECT 1：rename 之后没有 fsync 父目录，却把目录项当 durable。
        targetEntryDurable := "new";
        parentMarker := TRUE;
      end if;
    or
      \* ---- 已有 target：原子 exchange（Defect 3 退化为逐文件 merge）----
      when targetEntry = "none" /\ TargetExists
           /\ (contentsDurable \/ 5 \in Defects);
      if 3 \in Defects then
        targetEntry := "mixed";
      else
        targetEntry := "new";
      end if;
      if 1 \in Defects then
        targetEntryDurable := targetEntry;
        parentMarker := TRUE;
      end if;
    or
      \* ---- rename/exchange 之后 FsyncDirectory(target)：父目录 fsync ----
      when targetEntry \in {"new", "mixed"} /\ ~parentFsynced /\ 1 \notin Defects;
      targetEntryDurable := targetEntry;
      parentFsynced := TRUE;
      parentMarker := TRUE;
      markerFromFsync := TRUE;
    or
      \* ---- StateStore::Save：写 temp ----
      when ~temp /\ (parentFsynced \/ 2 \in Defects);
      temp := TRUE;
    or
      \* ---- FsyncFile(temp) ----
      when temp /\ ~stateFileFsynced /\ 4 \notin Defects;
      stateFileFsynced := TRUE;
    or
      \* ---- rename(temp,path) ----
      when temp /\ ~stateEntry /\ (stateFileFsynced \/ 4 \in Defects);
      stateEntry := TRUE;
    or
      \* ---- FsyncDirectory(path) ----
      when stateEntry /\ ~stateDurable;
      stateDurable := TRUE;
    or
      \* ---- Crash：可在任何时刻发生 ----
      when CrashAllowed(targetEntry, parentFsynced, stateFileFsynced, stateDurable);
      crashed := TRUE;
      visible := VisibleContent(targetEntryDurable, contentsDurable);
      stateVisible := stateDurable;
    or
      skip;
    end either;
  end while;

end algorithm; *)

\* BEGIN TRANSLATION
VARIABLES targetEntry, targetEntryDurable, contentsDurable, parentFsynced, 
          parentMarker, markerFromFsync, temp, stateFileFsynced, stateEntry, 
          stateDurable, visible, stateVisible, crashed, pc

vars == << targetEntry, targetEntryDurable, contentsDurable, parentFsynced, 
           parentMarker, markerFromFsync, temp, stateFileFsynced, stateEntry, 
           stateDurable, visible, stateVisible, crashed, pc >>

Init == (* Global variables *)
        /\ targetEntry = "none"
        /\ targetEntryDurable = "none"
        /\ contentsDurable = FALSE
        /\ parentFsynced = FALSE
        /\ parentMarker = FALSE
        /\ markerFromFsync = FALSE
        /\ temp = FALSE
        /\ stateFileFsynced = FALSE
        /\ stateEntry = FALSE
        /\ stateDurable = FALSE
        /\ visible = "none"
        /\ stateVisible = FALSE
        /\ crashed = FALSE
        /\ pc = "Loop"

Loop == /\ pc = "Loop"
        /\ IF ~crashed
              THEN /\ \/ /\ targetEntry = "none" /\ ~contentsDurable /\ 5 \notin Defects
                         /\ contentsDurable' = TRUE
                         /\ UNCHANGED <<targetEntry, targetEntryDurable, parentFsynced, parentMarker, markerFromFsync, temp, stateFileFsynced, stateEntry, stateDurable, visible, stateVisible, crashed>>
                      \/ /\ targetEntry = "none" /\ ~TargetExists
                            /\ (contentsDurable \/ 5 \in Defects)
                         /\ targetEntry' = "new"
                         /\ IF 1 \in Defects
                               THEN /\ targetEntryDurable' = "new"
                                    /\ parentMarker' = TRUE
                               ELSE /\ TRUE
                                    /\ UNCHANGED << targetEntryDurable, 
                                                    parentMarker >>
                         /\ UNCHANGED <<contentsDurable, parentFsynced, markerFromFsync, temp, stateFileFsynced, stateEntry, stateDurable, visible, stateVisible, crashed>>
                      \/ /\ targetEntry = "none" /\ TargetExists
                            /\ (contentsDurable \/ 5 \in Defects)
                         /\ IF 3 \in Defects
                               THEN /\ targetEntry' = "mixed"
                               ELSE /\ targetEntry' = "new"
                         /\ IF 1 \in Defects
                               THEN /\ targetEntryDurable' = targetEntry'
                                    /\ parentMarker' = TRUE
                               ELSE /\ TRUE
                                    /\ UNCHANGED << targetEntryDurable, 
                                                    parentMarker >>
                         /\ UNCHANGED <<contentsDurable, parentFsynced, markerFromFsync, temp, stateFileFsynced, stateEntry, stateDurable, visible, stateVisible, crashed>>
                      \/ /\ targetEntry \in {"new", "mixed"} /\ ~parentFsynced /\ 1 \notin Defects
                         /\ targetEntryDurable' = targetEntry
                         /\ parentFsynced' = TRUE
                         /\ parentMarker' = TRUE
                         /\ markerFromFsync' = TRUE
                         /\ UNCHANGED <<targetEntry, contentsDurable, temp, stateFileFsynced, stateEntry, stateDurable, visible, stateVisible, crashed>>
                      \/ /\ ~temp /\ (parentFsynced \/ 2 \in Defects)
                         /\ temp' = TRUE
                         /\ UNCHANGED <<targetEntry, targetEntryDurable, contentsDurable, parentFsynced, parentMarker, markerFromFsync, stateFileFsynced, stateEntry, stateDurable, visible, stateVisible, crashed>>
                      \/ /\ temp /\ ~stateFileFsynced /\ 4 \notin Defects
                         /\ stateFileFsynced' = TRUE
                         /\ UNCHANGED <<targetEntry, targetEntryDurable, contentsDurable, parentFsynced, parentMarker, markerFromFsync, temp, stateEntry, stateDurable, visible, stateVisible, crashed>>
                      \/ /\ temp /\ ~stateEntry /\ (stateFileFsynced \/ 4 \in Defects)
                         /\ stateEntry' = TRUE
                         /\ UNCHANGED <<targetEntry, targetEntryDurable, contentsDurable, parentFsynced, parentMarker, markerFromFsync, temp, stateFileFsynced, stateDurable, visible, stateVisible, crashed>>
                      \/ /\ stateEntry /\ ~stateDurable
                         /\ stateDurable' = TRUE
                         /\ UNCHANGED <<targetEntry, targetEntryDurable, contentsDurable, parentFsynced, parentMarker, markerFromFsync, temp, stateFileFsynced, stateEntry, visible, stateVisible, crashed>>
                      \/ /\ CrashAllowed(targetEntry, parentFsynced, stateFileFsynced, stateDurable)
                         /\ crashed' = TRUE
                         /\ visible' = VisibleContent(targetEntryDurable, contentsDurable)
                         /\ stateVisible' = stateDurable
                         /\ UNCHANGED <<targetEntry, targetEntryDurable, contentsDurable, parentFsynced, parentMarker, markerFromFsync, temp, stateFileFsynced, stateEntry, stateDurable>>
                      \/ /\ TRUE
                         /\ UNCHANGED <<targetEntry, targetEntryDurable, contentsDurable, parentFsynced, parentMarker, markerFromFsync, temp, stateFileFsynced, stateEntry, stateDurable, visible, stateVisible, crashed>>
                   /\ pc' = "Loop"
              ELSE /\ pc' = "Done"
                   /\ UNCHANGED << targetEntry, targetEntryDurable, 
                                   contentsDurable, parentFsynced, 
                                   parentMarker, markerFromFsync, temp, 
                                   stateFileFsynced, stateEntry, stateDurable, 
                                   visible, stateVisible, crashed >>

(* Allow infinite stuttering to prevent deadlock on termination. *)
Terminating == pc = "Done" /\ UNCHANGED vars

Next == Loop
           \/ Terminating

Spec == Init /\ [][Next]_vars

Termination == <>(pc = "Done")

\* END TRANSLATION

\* ---- invariants ----------------------------------------------------------

\* 崩溃后可见 target（完整或半成品）⇒ rename 的目录项确实 dir-fsync 过。
VisibleTargetImpliesDurable ==
    crashed => (visible \in {"new", "new-incomplete"} => parentFsynced)

\* 未 fsync 的 rename 不得被标记为 durable（发布路径自己的 durable 标记）。
NoFalseDurable ==
    parentMarker => markerFromFsync

\* 崩溃后 state 记录存在 ⇒ 对应 target 既可见又完整（目录项 + 内部目录项都持久）。
StateImpliesTargetDurable ==
    crashed => (stateVisible => visible = "new")

\* exchange 崩溃后只能看到完整旧树或完整新树，不混合、不半成品。
CrashKeepsOldOrNewConsistent ==
    crashed => visible \in {"absent", "old", "new"}

\* state 文件在崩溃后可见 ⇒ 它的内容在 rename 之前 fsync 过。
StateFileDurableImpliesFsync ==
    stateVisible => stateFileFsynced

====
