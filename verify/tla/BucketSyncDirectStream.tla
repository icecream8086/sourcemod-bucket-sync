---- MODULE BucketSyncDirectStream ----
EXTENDS Naturals, FiniteSets, TLC

\* 真流式（transport=direct）与 ranged 传输的显式状态机模型（PlusCal）。
\*
\* 被测代码：
\*   src/base/download/archive_downloader.cpp  DownloadArchiveDirect / Run（direct 重试）
\*   src/base/download/sequential.cpp          SequentialCopy
\*   src/base/download/archive_sink.cpp        ArchiveSink（Feed / Finish / DigestHex）
\*   src/base/archive/archive.cpp             ArchiveExtractor（有界队列 + 解压 worker）
\*   src/base/download/downloader.cpp          BuildDownloadJobs / ReadRangeWithRetry
\*   include/bucket_sync/byte_source.h  ByteStream（OpenDAL BlockingReader）
\*
\* 模型：
\*   - transport 由配置一次性选定（Direct | Ranged），运行期内不变；
\*     Direct 只有一条顺序流（OpenStream），不产生 ReadRange 分片；
\*     Ranged 走分片读 + .part 落盘（partBytes 随每个 range 增长）；
\*   - SequentialCopy 只做：取字节 -> sink.Consume -> 直到 read() 返回 0；
\*     EOF 之后先做短流校验（修复后），再 sink.Finish（ArchiveSink::Finish ->
\*     ArchiveExtractor::Finish），再检查取消，再 FinishArchive（PublishExtracted）
\*     发布；
\*   - Direct 不写 .part、没有断点：失败/取消只删 staging，重试从 0 重来；
\*   - OpenStream 不可用（libopendal_c.so 无 reader 符号）时 Direct 必须明确失败，
\*     不允许静默回退到 ranged（且该错误视为永久失败，不重试）；
\*   - 配置了摘要且 verify_sha256 生效时，摘要不匹配不得发布；
\*   - 只有 Finish 成功 + 无失败/取消才发布；发布是整棵树一次原子迁移。
\*
\* Defect 开关（集合，便于“同一个模型里对比修复前后”）：
\*   1 SHORT_STREAM_ACCEPTED  修复前的 direct 函数体：EOF 后不校验 consumed = Size()
\*   2 SILENT_FALLBACK        OpenStream 不可用时静默切到 ranged（禁止）
\*   3 PUBLISH_ON_FAIL        失败/取消后仍然发布
\*   4 DIGEST_IGNORES_FLAG    修复前的 direct 函数体：不理会 verify_sha256
\*   5 SKIP_DIGEST            配置了摘要却跳过校验
\*   6 DIRECT_PART_RESUME     Direct 写 .part 并在下次运行续传（禁止）
\*   7 DIRECT_RANGE_PROBE     Direct 运行里插入 ReadRange（两套引擎交错，禁止）
\*
\* CancelAt：
\*   0 无
\*   1 流式过程中（SequentialCopy 每轮循环顶部检查）
\*   2 Finish 成功后、发布前（DownloadArchiveDirect 的显式检查）
\*   3 解压 Finish 期间（ArchiveExtractor::Finish 返回 cancelled）
\*
\* MaxAttempts：direct 失败后的重试预算（Run 的 for 循环）；OpenStream 不可用
\* 视为永久失败不重试。Defects = {} 即“修复后”语义；Defect 1/4 复现修复前的
\* 函数体，用于反例与灵敏度。

CONSTANTS Entries, ProbedBytes, EofAt, StreamAvailable, StreamError, SinkFails,
          HasDigest, VerifySha, DigestOk, HasPartial, MetaMatch, IdentityMatch,
          Transport, Target0, TargetExists, CancelAt, Defects, MaxAttempts

ASSUME ProbedBytes \in 0..3
ASSUME EofAt \in 0..ProbedBytes
ASSUME Target0 \subseteq Entries
ASSUME Transport \in {"direct", "ranged"}
ASSUME CancelAt \in 0..3
ASSUME Defects \subseteq 1..7
ASSUME MaxAttempts \in 0..2
ASSUME ~TargetExists => Target0 = {}

\* Deterministic next staging entry (SANY needs this before the translated
\* actions that call it). The caller's guard keeps the set non-empty.
NextEntry(s) == CHOOSE e \in Entries \ s : TRUE

(*--algorithm BucketSyncDirectStream
variables consumed = 0,
          extracted = {},
          staged = {},
          published = Target0,
          finished = FALSE,
          failed = FALSE,
          cancelled = FALSE,
          reason = "none",
          active = Transport,
          usedRanged = FALSE,
          rangeReads = 0,
          partBytes = 0,
          resumed = FALSE,
          attempt = 0,
          phase = "start";

begin

Start:
  \* transport 在本次运行内固定；Direct 没有可续传的 .part。
  if Transport = "direct" then
    if 6 \in Defects then
      \* DEFECT：Direct 竟然留下了 .part 并续传。
      partBytes := ProbedBytes;
      resumed := TRUE;
    end if;
  else
    \* ranged 保留分片与断点；只有 label+size 与源 identity 都匹配才续传。
    if HasPartial /\ MetaMatch /\ IdentityMatch then
      resumed := TRUE;
    end if;
  end if;
  phase := "stream";

Loop:
  while phase # "done" do

  Stream:
    if phase = "stream" then
      either
        \* read() 返回 0：SequentialCopy 结束。
        when consumed = EofAt /\ ~failed /\ ~cancelled;
        phase := "end";
      or
        \* Direct：OpenDAL BlockingReader 顺序读到一个字节。
        when active = "direct" /\ StreamAvailable /\ consumed < EofAt
             /\ ~failed /\ ~cancelled;
        consumed := consumed + 1;
      or
        \* Ranged：一次 ReadRange 得到一个字节，并落 .part。
        when active = "ranged" /\ consumed < EofAt /\ ~failed /\ ~cancelled;
        consumed := consumed + 1;
        rangeReads := rangeReads + 1;
        partBytes := consumed;
      or
        \* OpenDAL reader 不可用（缺符号）。
        when active = "direct" /\ StreamAvailable = FALSE
             /\ ~failed /\ ~cancelled;
        either
          failed := TRUE;
          reason := "no-stream";
          phase := "done";
        or
          when 2 \in Defects;
          \* DEFECT：静默回退到 ranged —— 一次运行里出现两套传输状态机。
          active := "ranged";
          usedRanged := TRUE;
        end either;
      or
        \* 读失败（网络/后端错误）。
        when StreamError /\ consumed < EofAt /\ ~failed /\ ~cancelled;
        failed := TRUE;
        reason := "read";
        phase := "done";
      or
        \* sink.Consume 返回错误（ArchiveSink::Feed 失败或写盘失败）。
        when SinkFails /\ consumed > 0 /\ ~failed /\ ~cancelled;
        failed := TRUE;
        reason := "sink";
        phase := "done";
      or
        \* SequentialCopy 循环顶部观察到取消。
        when CancelAt = 1 /\ ~failed /\ ~cancelled;
        cancelled := TRUE;
        reason := "cancel";
        phase := "done";
      or
        \* 解压 worker 从已喂入的字节里产出一个 staging 条目。
        when consumed > 0 /\ (Entries \ extracted) # {}
             /\ ~failed /\ ~cancelled;
        staged := staged \union {NextEntry(extracted)};
        extracted := extracted \union {NextEntry(extracted)};
      or
        \* DEFECT：Direct 运行里额外做一次 range 读。
        when 7 \in Defects /\ active = "direct" /\ ~failed /\ ~cancelled;
        rangeReads := rangeReads + 1;
      or
        skip;
      end either;
    end if;

  EndGuard:
    \* 修复后的 direct 函数体：EOF 后先确认取到的字节数等于 Size()。
    if phase = "end" then
      if consumed # ProbedBytes then
        either
          when 1 \in Defects;
          \* DEFECT（修复前）：接受短流，直接进入 Finish。
          phase := "finish";
        or
          failed := TRUE;
          reason := "short";
          phase := "done";
        end either;
      else
        phase := "finish";
      end if;
    end if;

  Finish:
    \* ArchiveSink::Finish -> ArchiveExtractor::Finish。
    if phase = "finish" then
      either
        when CancelAt = 3;
        \* 取消在解压 join 期间到达：Finish 返回 cancelled，不发布。
        cancelled := TRUE;
        reason := "cancel";
        phase := "done";
      or
        when CancelAt # 3;
        either
          finished := TRUE;
          phase := "digest";
        or
          failed := TRUE;
          reason := "extract";
          phase := "done";
        end either;
      end either;
    end if;

  Digest:
    \* 发布前的摘要校验（verify_sha256 生效时才校验）。
    if phase = "digest" then
      if HasDigest /\ (VerifySha \/ (4 \in Defects)) then
        if (5 \in Defects) \/ DigestOk then
          phase := "publish";
        else
          failed := TRUE;
          reason := "digest";
          phase := "done";
        end if;
      else
        phase := "publish";
      end if;
    end if;

  CancelAfterFinish:
    \* Finish 成功后、发布前观察到的取消（DownloadArchiveDirect 的显式检查）。
    either
      when phase \in {"digest", "publish"} /\ CancelAt = 2
           /\ finished /\ ~failed /\ ~cancelled;
      cancelled := TRUE;
      reason := "cancel";
      phase := "done";
    or
      skip;
    end either;

  Publish:
    \* FinishArchive -> PublishExtracted：整棵树一次原子迁移。
    if phase = "publish" /\ finished /\ ~failed /\ ~cancelled then
      either
        published := published \union extracted;
        staged := {};
        phase := "done";
      or
        \* PublishExtracted 失败：target 保持原样。
        failed := TRUE;
        reason := "publish";
        phase := "done";
      end either;
    end if;

  PublishOnFail:
    \* DEFECT：失败/取消后仍然把 staging 发布出去。
    if phase = "done" /\ 3 \in Defects /\ (failed \/ cancelled)
       /\ (extracted \ published) # {} then
      published := published \union extracted;
      staged := {};
    end if;

  Retry:
    \* 修复后的 Run：direct 失败后按 retries/budget 重试，每次从 0 重来；
    \* OpenStream 不可用的错误是永久失败，不重试。
    either
      when phase = "done" /\ failed /\ ~cancelled /\ attempt < MaxAttempts
           /\ reason # "no-stream";
      attempt := attempt + 1;
      consumed := 0;
      extracted := {};
      staged := {};
      finished := FALSE;
      failed := FALSE;
      reason := "none";
      phase := "stream";
    or
      skip;
    end either;

  end while;

end algorithm; *)

\* BEGIN TRANSLATION
VARIABLES consumed, extracted, staged, published, finished, failed, cancelled, 
          reason, active, usedRanged, rangeReads, partBytes, resumed, attempt, 
          phase, pc

vars == << consumed, extracted, staged, published, finished, failed, 
           cancelled, reason, active, usedRanged, rangeReads, partBytes, 
           resumed, attempt, phase, pc >>

Init == (* Global variables *)
        /\ consumed = 0
        /\ extracted = {}
        /\ staged = {}
        /\ published = Target0
        /\ finished = FALSE
        /\ failed = FALSE
        /\ cancelled = FALSE
        /\ reason = "none"
        /\ active = Transport
        /\ usedRanged = FALSE
        /\ rangeReads = 0
        /\ partBytes = 0
        /\ resumed = FALSE
        /\ attempt = 0
        /\ phase = "start"
        /\ pc = "Start"

Start == /\ pc = "Start"
         /\ IF Transport = "direct"
               THEN /\ IF 6 \in Defects
                          THEN /\ partBytes' = ProbedBytes
                               /\ resumed' = TRUE
                          ELSE /\ TRUE
                               /\ UNCHANGED << partBytes, resumed >>
               ELSE /\ IF HasPartial /\ MetaMatch /\ IdentityMatch
                          THEN /\ resumed' = TRUE
                          ELSE /\ TRUE
                               /\ UNCHANGED resumed
                    /\ UNCHANGED partBytes
         /\ phase' = "stream"
         /\ pc' = "Loop"
         /\ UNCHANGED << consumed, extracted, staged, published, finished, 
                         failed, cancelled, reason, active, usedRanged, 
                         rangeReads, attempt >>

Loop == /\ pc = "Loop"
        /\ IF phase # "done"
              THEN /\ pc' = "Stream"
              ELSE /\ pc' = "Done"
        /\ UNCHANGED << consumed, extracted, staged, published, finished, 
                        failed, cancelled, reason, active, usedRanged, 
                        rangeReads, partBytes, resumed, attempt, phase >>

Stream == /\ pc = "Stream"
          /\ IF phase = "stream"
                THEN /\ \/ /\ consumed = EofAt /\ ~failed /\ ~cancelled
                           /\ phase' = "end"
                           /\ UNCHANGED <<consumed, extracted, staged, failed, cancelled, reason, active, usedRanged, rangeReads, partBytes>>
                        \/ /\ active = "direct" /\ StreamAvailable /\ consumed < EofAt
                              /\ ~failed /\ ~cancelled
                           /\ consumed' = consumed + 1
                           /\ UNCHANGED <<extracted, staged, failed, cancelled, reason, active, usedRanged, rangeReads, partBytes, phase>>
                        \/ /\ active = "ranged" /\ consumed < EofAt /\ ~failed /\ ~cancelled
                           /\ consumed' = consumed + 1
                           /\ rangeReads' = rangeReads + 1
                           /\ partBytes' = consumed'
                           /\ UNCHANGED <<extracted, staged, failed, cancelled, reason, active, usedRanged, phase>>
                        \/ /\ active = "direct" /\ StreamAvailable = FALSE
                              /\ ~failed /\ ~cancelled
                           /\ \/ /\ failed' = TRUE
                                 /\ reason' = "no-stream"
                                 /\ phase' = "done"
                                 /\ UNCHANGED <<active, usedRanged>>
                              \/ /\ 2 \in Defects
                                 /\ active' = "ranged"
                                 /\ usedRanged' = TRUE
                                 /\ UNCHANGED <<failed, reason, phase>>
                           /\ UNCHANGED <<consumed, extracted, staged, cancelled, rangeReads, partBytes>>
                        \/ /\ StreamError /\ consumed < EofAt /\ ~failed /\ ~cancelled
                           /\ failed' = TRUE
                           /\ reason' = "read"
                           /\ phase' = "done"
                           /\ UNCHANGED <<consumed, extracted, staged, cancelled, active, usedRanged, rangeReads, partBytes>>
                        \/ /\ SinkFails /\ consumed > 0 /\ ~failed /\ ~cancelled
                           /\ failed' = TRUE
                           /\ reason' = "sink"
                           /\ phase' = "done"
                           /\ UNCHANGED <<consumed, extracted, staged, cancelled, active, usedRanged, rangeReads, partBytes>>
                        \/ /\ CancelAt = 1 /\ ~failed /\ ~cancelled
                           /\ cancelled' = TRUE
                           /\ reason' = "cancel"
                           /\ phase' = "done"
                           /\ UNCHANGED <<consumed, extracted, staged, failed, active, usedRanged, rangeReads, partBytes>>
                        \/ /\ consumed > 0 /\ (Entries \ extracted) # {}
                              /\ ~failed /\ ~cancelled
                           /\ staged' = (staged \union {NextEntry(extracted)})
                           /\ extracted' = (extracted \union {NextEntry(extracted)})
                           /\ UNCHANGED <<consumed, failed, cancelled, reason, active, usedRanged, rangeReads, partBytes, phase>>
                        \/ /\ 7 \in Defects /\ active = "direct" /\ ~failed /\ ~cancelled
                           /\ rangeReads' = rangeReads + 1
                           /\ UNCHANGED <<consumed, extracted, staged, failed, cancelled, reason, active, usedRanged, partBytes, phase>>
                        \/ /\ TRUE
                           /\ UNCHANGED <<consumed, extracted, staged, failed, cancelled, reason, active, usedRanged, rangeReads, partBytes, phase>>
                ELSE /\ TRUE
                     /\ UNCHANGED << consumed, extracted, staged, failed, 
                                     cancelled, reason, active, usedRanged, 
                                     rangeReads, partBytes, phase >>
          /\ pc' = "EndGuard"
          /\ UNCHANGED << published, finished, resumed, attempt >>

EndGuard == /\ pc = "EndGuard"
            /\ IF phase = "end"
                  THEN /\ IF consumed # ProbedBytes
                             THEN /\ \/ /\ 1 \in Defects
                                        /\ phase' = "finish"
                                        /\ UNCHANGED <<failed, reason>>
                                     \/ /\ failed' = TRUE
                                        /\ reason' = "short"
                                        /\ phase' = "done"
                             ELSE /\ phase' = "finish"
                                  /\ UNCHANGED << failed, reason >>
                  ELSE /\ TRUE
                       /\ UNCHANGED << failed, reason, phase >>
            /\ pc' = "Finish"
            /\ UNCHANGED << consumed, extracted, staged, published, finished, 
                            cancelled, active, usedRanged, rangeReads, 
                            partBytes, resumed, attempt >>

Finish == /\ pc = "Finish"
          /\ IF phase = "finish"
                THEN /\ \/ /\ CancelAt = 3
                           /\ cancelled' = TRUE
                           /\ reason' = "cancel"
                           /\ phase' = "done"
                           /\ UNCHANGED <<finished, failed>>
                        \/ /\ CancelAt # 3
                           /\ \/ /\ finished' = TRUE
                                 /\ phase' = "digest"
                                 /\ UNCHANGED <<failed, reason>>
                              \/ /\ failed' = TRUE
                                 /\ reason' = "extract"
                                 /\ phase' = "done"
                                 /\ UNCHANGED finished
                           /\ UNCHANGED cancelled
                ELSE /\ TRUE
                     /\ UNCHANGED << finished, failed, cancelled, reason, 
                                     phase >>
          /\ pc' = "Digest"
          /\ UNCHANGED << consumed, extracted, staged, published, active, 
                          usedRanged, rangeReads, partBytes, resumed, attempt >>

Digest == /\ pc = "Digest"
          /\ IF phase = "digest"
                THEN /\ IF HasDigest /\ (VerifySha \/ (4 \in Defects))
                           THEN /\ IF (5 \in Defects) \/ DigestOk
                                      THEN /\ phase' = "publish"
                                           /\ UNCHANGED << failed, reason >>
                                      ELSE /\ failed' = TRUE
                                           /\ reason' = "digest"
                                           /\ phase' = "done"
                           ELSE /\ phase' = "publish"
                                /\ UNCHANGED << failed, reason >>
                ELSE /\ TRUE
                     /\ UNCHANGED << failed, reason, phase >>
          /\ pc' = "CancelAfterFinish"
          /\ UNCHANGED << consumed, extracted, staged, published, finished, 
                          cancelled, active, usedRanged, rangeReads, partBytes, 
                          resumed, attempt >>

CancelAfterFinish == /\ pc = "CancelAfterFinish"
                     /\ \/ /\ phase \in {"digest", "publish"} /\ CancelAt = 2
                              /\ finished /\ ~failed /\ ~cancelled
                           /\ cancelled' = TRUE
                           /\ reason' = "cancel"
                           /\ phase' = "done"
                        \/ /\ TRUE
                           /\ UNCHANGED <<cancelled, reason, phase>>
                     /\ pc' = "Publish"
                     /\ UNCHANGED << consumed, extracted, staged, published, 
                                     finished, failed, active, usedRanged, 
                                     rangeReads, partBytes, resumed, attempt >>

Publish == /\ pc = "Publish"
           /\ IF phase = "publish" /\ finished /\ ~failed /\ ~cancelled
                 THEN /\ \/ /\ published' = (published \union extracted)
                            /\ staged' = {}
                            /\ phase' = "done"
                            /\ UNCHANGED <<failed, reason>>
                         \/ /\ failed' = TRUE
                            /\ reason' = "publish"
                            /\ phase' = "done"
                            /\ UNCHANGED <<staged, published>>
                 ELSE /\ TRUE
                      /\ UNCHANGED << staged, published, failed, reason, phase >>
           /\ pc' = "PublishOnFail"
           /\ UNCHANGED << consumed, extracted, finished, cancelled, active, 
                           usedRanged, rangeReads, partBytes, resumed, attempt >>

PublishOnFail == /\ pc = "PublishOnFail"
                 /\ IF phase = "done" /\ 3 \in Defects /\ (failed \/ cancelled)
                       /\ (extracted \ published) # {}
                       THEN /\ published' = (published \union extracted)
                            /\ staged' = {}
                       ELSE /\ TRUE
                            /\ UNCHANGED << staged, published >>
                 /\ pc' = "Retry"
                 /\ UNCHANGED << consumed, extracted, finished, failed, 
                                 cancelled, reason, active, usedRanged, 
                                 rangeReads, partBytes, resumed, attempt, 
                                 phase >>

Retry == /\ pc = "Retry"
         /\ \/ /\ phase = "done" /\ failed /\ ~cancelled /\ attempt < MaxAttempts
                  /\ reason # "no-stream"
               /\ attempt' = attempt + 1
               /\ consumed' = 0
               /\ extracted' = {}
               /\ staged' = {}
               /\ finished' = FALSE
               /\ failed' = FALSE
               /\ reason' = "none"
               /\ phase' = "stream"
            \/ /\ TRUE
               /\ UNCHANGED <<consumed, extracted, staged, finished, failed, reason, attempt, phase>>
         /\ pc' = "Loop"
         /\ UNCHANGED << published, cancelled, active, usedRanged, rangeReads, 
                         partBytes, resumed >>

(* Allow infinite stuttering to prevent deadlock on termination. *)
Terminating == pc = "Done" /\ UNCHANGED vars

Next == Start \/ Loop \/ Stream \/ EndGuard \/ Finish \/ Digest
           \/ CancelAfterFinish \/ Publish \/ PublishOnFail \/ Retry
           \/ Terminating

Spec == Init /\ [][Next]_vars

Termination == <>(pc = "Done")

\* END TRANSLATION

\* ---- invariants ----------------------------------------------------------

\* 只有 Finish 成功之后 target 才可能变。
TargetOnlyAfterFinish ==
    (published \ Target0) = {} \/ finished

\* 发布进去的条目一定先解出来了。
PublishedWasExtracted ==
    (published \ Target0) \subseteq extracted

\* 失败/取消不动 target。
FailureKeepsTarget ==
    (failed \/ cancelled) => published = Target0

\* 发布出去的一定是 Stat 探测到的整段字节。
PublishImpliesAllBytes ==
    (published \ Target0) # {} => consumed = ProbedBytes

\* Finish 只可能发生在流结束之后。
FinishNeedsStreamEnd ==
    finished => consumed = EofAt

\* 生效的摘要校验不通过时不得发布。
DigestVerified ==
    (published \ Target0) # {}
        => (~HasDigest \/ ~(VerifySha \/ (4 \in Defects)) \/ DigestOk)

\* verify_sha256=FALSE 时不得因为摘要而失败。
FlagOffNeverFailsOnDigest ==
    ~VerifySha => reason # "digest"

\* Direct 不允许静默回退到 ranged。
NoSilentFallback ==
    Transport = "direct" => ~usedRanged

\* Direct 运行里不允许出现 ReadRange（两套引擎交错）。
NoRangeReadInDirect ==
    Transport = "direct" => rangeReads = 0

\* Direct 不写 .part。
DirectNoPart ==
    Transport = "direct" => partBytes = 0

\* Direct 没有断点续传可言。
DirectNeverResumes ==
    Transport = "direct" => ~resumed

\* ranged 的续传仍然要求 sidecar 匹配（label/size + 源 identity）。
RangedResumeRequiresSidecar ==
    resumed => (MetaMatch /\ IdentityMatch)

\* ranged 把每个读到的字节落到 .part。
RangedPersistsBytes ==
    active = "ranged" => partBytes = consumed

\* staging 里的条目一定解出过。
StagedWasExtracted ==
    staged \subseteq extracted

\* 重试次数不超过预算（forced 的“无限重试”在 TLC 里用很小的 MaxAttempts
\* 表达：安全性对所有有限前缀成立）。
AttemptBound ==
    attempt <= MaxAttempts

====
