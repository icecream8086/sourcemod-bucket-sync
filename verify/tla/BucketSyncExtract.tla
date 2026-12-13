---- MODULE BucketSyncExtract ----
EXTENDS Naturals, FiniteSets, TLC

\* Streaming / after-download extraction model (PlusCal), second revision.
\*
\* Code under test (post-fix contracts):
\*   src/base/download/downloader.cpp  DownloadArchive / PublishExtracted
\*   src/base/archive/archive.cpp     ArchiveExtractor (Feed / Finish)
\*   src/base/storage/backend.cpp     BackendByteSource::Identity (etag/mtime)
\*
\* Model:
\*   - compressed bytes are fed incrementally (Stream = TRUE) or downloaded
\*     to <staging>.part and fed afterwards (Stream = FALSE);
\*   - extraction only ever writes into the staging directory;
\*   - the target is published only after ArchiveExtractor::Finish succeeded;
\*   - a failure or an observed cancellation discards staging and leaves the
\*     target untouched; a cancel after the last range read is checked by the
\*     fixed code before the extractor is fed and again before publish;
\*   - after mode resumes a partial archive only when the .meta sidecar proves
\*     the same label, total size and source identity (etag:<...>|mtime:<...>).
\*     No identity (or a changed one) restarts at byte 0;
\*   - a corrupt archive must fail; enabling libarchive's raw format on a tar
\*     archive would publish arbitrary bytes as a "data" file (Defect = 6);
\*   - publishing into a missing target is one rename; publishing into an
\*     existing target builds <target>.merge.tmp and atomically exchanges the
\*     two directories (renameat2 RENAME_EXCHANGE), so a crash leaves either
\*     the old target or the complete merged tree;
\*   - a crash is terminal for this run; StartResume models the next run.
\*
\* Defect switches (integers to keep the .cfg free of TLA+ strings):
\*   0 NONE                 model as implemented
\*   1 PUBLISH_EARLY        target touched before Finish
\*   2 PUBLISH_ON_FAIL      target touched after failure/cancel
\*   3 IGNORE_META          .part.meta size/identity mismatch is resumed anyway
\*   4 LATE_CANCEL_IGNORED  the old "publish even though cancel was requested"
\*   5 PER_FILE_MERGE       the old non-atomic merge into an existing target
\*   6 RAW_FALLBACK         the old raw format accepts a corrupt tar payload
\*
\* CancelAt:
\*   0 none
\*   1 during download (honoured by ReadRangeWithRetry)
\*   2 after the last byte (honoured by the new post-download token checks)

CONSTANTS Entries, TotalBytes, PartialBytes, Stream, HasPartial, MetaMatch,
          IdentityMatch, Garbage, Defect, Target0, TargetExists, CancelAt

ASSUME TotalBytes \in 0..3
ASSUME PartialBytes \in 0..TotalBytes
ASSUME Target0 \subseteq Entries
ASSUME Defect \in 0..6
ASSUME CancelAt \in 0..2
\* A brand-new target directory cannot already contain published entries.
ASSUME ~TargetExists => Target0 = {}

\* The fixed code only resumes when the meta sidecar carries a non-empty
\* identity that equals the current source identity; IdentityMatch is FALSE
\* for "no identity" as well as for a changed one.
ResumeAllowed == MetaMatch /\ IdentityMatch

(*--algorithm BucketSyncExtract
variables fed = 0,
          extracted = {},
          published = Target0,
          finished = FALSE,
          failed = FALSE,
          cancelled = FALSE,
          crashed = FALSE,
          resumed = FALSE;

begin

StartResume:
  \* After a crash, the compressed <staging>.part + .meta survive. A resume
  \* requires label + size (MetaMatch) and the etag/mtime identity
  \* (IdentityMatch); anything else restarts at byte 0.
  if ~Stream /\ HasPartial /\ PartialBytes > 0 then
    if ResumeAllowed then
      fed := PartialBytes;
      resumed := TRUE;
    else
      if Defect = 3 then
        fed := PartialBytes;
        resumed := TRUE;
      end if;
    end if;
  end if;

Download:
  while fed < TotalBytes /\ ~failed /\ ~cancelled /\ ~crashed do
    either
      \* One compressed byte arrives.
      fed := fed + 1;
      if Garbage /\ Defect # 6 then
        \* A corrupt tar payload (no raw fallback) fails at feed time.
        failed := TRUE;
      else
        if Stream then
          \* Stream mode feeds this byte straight into the extractor: it may
          \* produce a staging entry, produce nothing yet, or fail.
          either
            when Entries \ extracted # {};
            extracted := extracted \union {CHOOSE e \in Entries \ extracted : TRUE};
          or
            skip;
          or
            failed := TRUE;
          end either;
        end if;
      end if;
    or
      \* Network/read failure before the archive was complete.
      failed := TRUE;
    or
      when CancelAt = 1;
      cancelled := TRUE;
    or
      \* Process crash while downloading/feeding.
      crashed := TRUE;
    end either;
  end while;

LateCancel:
  \* The fixed code checks the token immediately after the download loop. A
  \* cancel request here means: finish joining the extractor, remove staging,
  \* never feed or publish. Set cancelled so the later steps are disabled.
  if CancelAt = 2 /\ fed = TotalBytes /\ ~failed /\ ~cancelled /\ ~crashed then
    cancelled := TRUE;
  end if;

AfterFeed:
  \* After mode feeds the persisted archive only once every byte is present.
  \* A cancelled run returns before this step in the fixed code; Defect = 4
  \* models the old behaviour that kept feeding and publishing anyway.
  while ~Stream /\ fed = TotalBytes /\ extracted # Entries
        /\ ~failed /\ ~crashed /\ (~cancelled \/ Defect = 4) do
    either
      when Garbage /\ Defect # 6;
      failed := TRUE;
    or
      when ~(Garbage /\ Defect # 6) /\ Entries \ extracted # {};
      extracted := extracted \union {CHOOSE e \in Entries \ extracted : TRUE};
    or
      crashed := TRUE;
    end either;
  end while;

Early:
  \* Defect: publish before Finish (a successful run only).
  if Defect = 1 /\ ~finished /\ ~failed /\ ~crashed
     /\ Entries \ published # {} then
    published := published \union {CHOOSE e \in Entries \ published : TRUE};
  end if;

Finish:
  if fed = TotalBytes /\ extracted = Entries /\ ~failed /\ ~crashed
     /\ (~cancelled \/ Defect = 4) then
    either
      finished := TRUE;
    or
      failed := TRUE;
    end either;
  end if;

Publish:
  if finished /\ (~cancelled \/ Defect = 4) then
    if TargetExists /\ Defect = 5 then
      \* DEFECT (old code): rename file-by-file into the existing target. A
      \* crash or a later rename error leaves a partial mix behind.
      while (extracted \ published) # {} /\ ~crashed /\ ~failed do
        either
          published := published \union {CHOOSE e \in extracted \ published : TRUE};
        or
          crashed := TRUE;
        or
          failed := TRUE;
        end either;
      end while;
    else
      \* Fixed code: one rename for a missing target, or a merged tree plus an
      \* atomic directory exchange for an existing target. Either way the swap
      \* is all-or-nothing; a failure before the syscall leaves the old tree.
      either
        published := published \union extracted;
      or
        failed := TRUE;
      or
        crashed := TRUE;
      or
        published := published \union extracted;
        crashed := TRUE;
      end either;
    end if;
  end if;

FailPublish:
  \* Defect: publish after a failure/cancel.
  if Defect = 2 /\ ~crashed /\ (failed \/ cancelled)
     /\ Entries \ published # {} then
    published := published \union {CHOOSE e \in Entries \ published : TRUE};
  end if;

end algorithm; *)

\* BEGIN TRANSLATION
VARIABLES fed, extracted, published, finished, failed, cancelled, crashed,
          resumed, pc

vars == << fed, extracted, published, finished, failed, cancelled, crashed,
           resumed, pc >>

Init == (* Global variables *)
        /\ fed = 0
        /\ extracted = {}
        /\ published = Target0
        /\ finished = FALSE
        /\ failed = FALSE
        /\ cancelled = FALSE
        /\ crashed = FALSE
        /\ resumed = FALSE
        /\ pc = "StartResume"

StartResume == /\ pc = "StartResume"
               /\ IF ~Stream /\ HasPartial /\ PartialBytes > 0
                     THEN /\ IF ResumeAllowed
                                THEN /\ fed' = PartialBytes
                                     /\ resumed' = TRUE
                                ELSE /\ IF Defect = 3
                                           THEN /\ fed' = PartialBytes
                                                /\ resumed' = TRUE
                                           ELSE /\ TRUE
                                                /\ UNCHANGED << fed, resumed >>
                     ELSE /\ TRUE
                          /\ UNCHANGED << fed, resumed >>
               /\ pc' = "Download"
               /\ UNCHANGED << extracted, published, finished, failed,
                               cancelled, crashed >>

Download == /\ pc = "Download"
            /\ IF fed < TotalBytes /\ ~failed /\ ~cancelled /\ ~crashed
                  THEN /\ \/ /\ fed' = fed + 1
                             /\ IF Garbage /\ Defect # 6
                                   THEN /\ failed' = TRUE
                                        /\ UNCHANGED extracted
                                   ELSE /\ IF Stream
                                              THEN /\ \/ /\ Entries \ extracted # {}
                                                         /\ extracted' = (extracted \union {CHOOSE e \in Entries \ extracted : TRUE})
                                                         /\ UNCHANGED failed
                                                      \/ /\ TRUE
                                                         /\ UNCHANGED <<extracted, failed>>
                                                      \/ /\ failed' = TRUE
                                                         /\ UNCHANGED extracted
                                              ELSE /\ TRUE
                                                   /\ UNCHANGED << extracted,
                                                                   failed >>
                             /\ UNCHANGED <<cancelled, crashed>>
                          \/ /\ failed' = TRUE
                             /\ UNCHANGED <<fed, extracted, cancelled, crashed>>
                          \/ /\ CancelAt = 1
                             /\ cancelled' = TRUE
                             /\ UNCHANGED <<fed, extracted, failed, crashed>>
                          \/ /\ crashed' = TRUE
                             /\ UNCHANGED <<fed, extracted, failed, cancelled>>
                       /\ pc' = "Download"
                  ELSE /\ pc' = "LateCancel"
                       /\ UNCHANGED << fed, extracted, failed, cancelled,
                                       crashed >>
            /\ UNCHANGED << published, finished, resumed >>

LateCancel == /\ pc = "LateCancel"
              /\ IF CancelAt = 2 /\ fed = TotalBytes /\ ~failed /\ ~cancelled /\ ~crashed
                    THEN /\ cancelled' = TRUE
                    ELSE /\ TRUE
                         /\ UNCHANGED cancelled
              /\ pc' = "AfterFeed"
              /\ UNCHANGED << fed, extracted, published, finished, failed,
                              crashed, resumed >>

AfterFeed == /\ pc = "AfterFeed"
             /\ IF ~Stream /\ fed = TotalBytes /\ extracted # Entries
                   /\ ~failed /\ ~crashed /\ (~cancelled \/ Defect = 4)
                   THEN /\ \/ /\ Garbage /\ Defect # 6
                              /\ failed' = TRUE
                              /\ UNCHANGED <<extracted, crashed>>
                           \/ /\ ~(Garbage /\ Defect # 6) /\ Entries \ extracted # {}
                              /\ extracted' = (extracted \union {CHOOSE e \in Entries \ extracted : TRUE})
                              /\ UNCHANGED <<failed, crashed>>
                           \/ /\ crashed' = TRUE
                              /\ UNCHANGED <<extracted, failed>>
                        /\ pc' = "AfterFeed"
                   ELSE /\ pc' = "Early"
                        /\ UNCHANGED << extracted, failed, crashed >>
             /\ UNCHANGED << fed, published, finished, cancelled, resumed >>

Early == /\ pc = "Early"
         /\ IF Defect = 1 /\ ~finished /\ ~failed /\ ~crashed
               /\ Entries \ published # {}
               THEN /\ published' = (published \union {CHOOSE e \in Entries \ published : TRUE})
               ELSE /\ TRUE
                    /\ UNCHANGED published
         /\ pc' = "Finish"
         /\ UNCHANGED << fed, extracted, finished, failed, cancelled, crashed,
                         resumed >>

Finish == /\ pc = "Finish"
          /\ IF fed = TotalBytes /\ extracted = Entries /\ ~failed /\ ~crashed
                /\ (~cancelled \/ Defect = 4)
                THEN /\ \/ /\ finished' = TRUE
                           /\ UNCHANGED failed
                        \/ /\ failed' = TRUE
                           /\ UNCHANGED finished
                ELSE /\ TRUE
                     /\ UNCHANGED << finished, failed >>
          /\ pc' = "Publish"
          /\ UNCHANGED << fed, extracted, published, cancelled, crashed,
                          resumed >>

Publish == /\ pc = "Publish"
           /\ IF finished /\ (~cancelled \/ Defect = 4)
                 THEN /\ IF TargetExists /\ Defect = 5
                            THEN /\ pc' = "Lbl_1"
                                 /\ UNCHANGED << published, failed, crashed >>
                            ELSE /\ \/ /\ published' = (published \union extracted)
                                       /\ UNCHANGED <<failed, crashed>>
                                    \/ /\ failed' = TRUE
                                       /\ UNCHANGED <<published, crashed>>
                                    \/ /\ crashed' = TRUE
                                       /\ UNCHANGED <<published, failed>>
                                    \/ /\ published' = (published \union extracted)
                                       /\ crashed' = TRUE
                                       /\ UNCHANGED failed
                                 /\ pc' = "FailPublish"
                 ELSE /\ pc' = "FailPublish"
                      /\ UNCHANGED << published, failed, crashed >>
           /\ UNCHANGED << fed, extracted, finished, cancelled, resumed >>

Lbl_1 == /\ pc = "Lbl_1"
         /\ IF (extracted \ published) # {} /\ ~crashed /\ ~failed
               THEN /\ \/ /\ published' = (published \union {CHOOSE e \in extracted \ published : TRUE})
                          /\ UNCHANGED <<failed, crashed>>
                       \/ /\ crashed' = TRUE
                          /\ UNCHANGED <<published, failed>>
                       \/ /\ failed' = TRUE
                          /\ UNCHANGED <<published, crashed>>
                    /\ pc' = "Lbl_1"
               ELSE /\ pc' = "FailPublish"
                    /\ UNCHANGED << published, failed, crashed >>
         /\ UNCHANGED << fed, extracted, finished, cancelled, resumed >>

FailPublish == /\ pc = "FailPublish"
               /\ IF Defect = 2 /\ ~crashed /\ (failed \/ cancelled)
                     /\ Entries \ published # {}
                     THEN /\ published' = (published \union {CHOOSE e \in Entries \ published : TRUE})
                     ELSE /\ TRUE
                          /\ UNCHANGED published
               /\ pc' = "Done"
               /\ UNCHANGED << fed, extracted, finished, failed, cancelled,
                               crashed, resumed >>

(* Allow infinite stuttering to prevent deadlock on termination. *)
Terminating == pc = "Done" /\ UNCHANGED vars

Next == StartResume \/ Download \/ LateCancel \/ AfterFeed \/ Early
           \/ Finish \/ Publish \/ Lbl_1 \/ FailPublish
           \/ Terminating

Spec == Init /\ [][Next]_vars

Termination == <>(pc = "Done")

\* END TRANSLATION

\* ---- invariants ----------------------------------------------------------

\* The target may only gain entries after Finish succeeded.
TargetOnlyAfterFinish ==
    (published \ Target0) = {} \/ finished

\* Every published entry was actually extracted into staging first.
PublishedWasExtracted ==
    (published \ Target0) \subseteq extracted

\* A failed/cancelled run leaves the target exactly as it was.
FailureKeepsTarget ==
    (failed \/ cancelled) => published = Target0

\* Finish is only possible when every compressed byte was fed.
FinishRequiresAllBytes ==
    finished => fed = TotalBytes

\* Finish also implies the extractor produced every entry.
FinishedHasAllEntries ==
    finished => extracted = Entries

\* A resumed partial is only used when the .meta sidecar matched.
ResumeRequiresMatch ==
    resumed => MetaMatch

\* A resumed partial is only used when the source identity (etag/mtime) matched.
ResumeRequiresIdentity ==
    resumed => IdentityMatch

\* A crash is all-or-nothing: either the old target is untouched or the whole
\* new/merged tree was swapped in.
CrashAllOrNothing ==
    crashed => (published = Target0 \/ published = Target0 \union Entries)

\* A corrupt archive is never published: the run must fail.
GarbageNeverPublished ==
    Garbage => (failed \/ published = Target0)

====
