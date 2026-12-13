---- MODULE BucketSyncRemote ----
EXTENDS Naturals, FiniteSets, TLC

\* Remote URL layer model (PlusCal), second revision.
\*
\* Code under test (post-fix contracts):
\*   src/base/remote/remote.cpp      RemoteResolverImpl / DeduplicateFilenames
\*   src/base/download/downloader.cpp  BuildWorkItems / ResolveWithRetry / DownloadWork
\*   include/bucket_sync/remote.h  HttpByteSource (size probe / range reads)
\*
\* Model:
\*   - FirstParts is one ObjectKey entry (no resolver); SecondParts is one
\*     RemoteUrl entry (a Steam collection that expands to N parts);
\*   - the remote entry is resolved with a bounded retry loop (normal run) or
\*     an unbounded one (forced run); an unrecoverable error aborts at once;
\*   - a resolve failure aborts the whole run during planning, before any part
\*     is downloaded (BuildWorkItems runs completely before DownloadWork);
\*   - each part downloads, is verified (size + optional sha256), then commits
\*     with its own atomic rename; a part that fails or is cancelled before
\*     its rename is never published, already committed parts stay. The fixed
\*     HttpByteSource turns a short range body, a 416 and a 206 without
\*     Content-Range into a failed read, so a wrong probed size now fails the
\*     part instead of publishing stale buffer bytes (BadSize covers that);
\*   - duplicate targets are rejected during planning. With Duplicate the
\*     resolver-owned filenames are aliased onto one target (TargetOf); the
\*     current BuildWorkItems hard-errors, the defect switch allows overwrite.
\*
\* Defect switches:
\*   0 NONE         model as implemented
\*   1 DUP_OVERWRITE skip the duplicate-target rejection (later part overwrites)
\*   2 SKIP_SHA      commit without checking the configured sha256
\*   3 SKIP_SIZE     commit even when the size probe / body length was wrong
\*
\* EnforceSha says the entry has sha256 + options.verify_sha256; BadParts is
\* the set of parts whose real content does NOT match that digest, BadSize is
\* the set whose byte count differs from the probed size.

CONSTANTS Parts, FirstParts, SecondParts, Duplicate, EnforceSha, BadParts,
          BadSize, Forced, Retries, ResolveOk, Unrecoverable, Defect

ASSUME FirstParts \subseteq Parts
ASSUME SecondParts \subseteq Parts
ASSUME FirstParts \cap SecondParts = {}
ASSUME FirstParts # {}
ASSUME SecondParts # {}
ASSUME BadParts \subseteq Parts
ASSUME BadSize \subseteq Parts
ASSUME Retries \in 0..2
ASSUME Defect \in 0..3

\* The duplicate defect aliases the second entry's part onto the first
\* entry's part. CHOOSE is deterministic for a fixed Parts assignment.
DupA == CHOOSE p \in FirstParts : TRUE
DupB == CHOOSE p \in SecondParts : TRUE

TargetOf(p) == IF Duplicate /\ p = DupB THEN DupA ELSE p

\* Does verification succeed for p under the configured policy?
VerifyOk(p) ==
    /\ (Defect = 3 \/ p \notin BadSize)
    /\ (Defect = 2 \/ ~EnforceSha \/ p \notin BadParts)

\* Deterministic pick of the next part in a given status. Guards make the
\* selected set non-empty. Defined before the algorithm because SANY needs
\* them before the translated actions that use them.
NextTodo(s) == CHOOSE p \in Parts : s[p] = "todo"
NextDownloaded(s) == CHOOSE p \in Parts : s[p] = "downloaded"
NextVerified(s) == CHOOSE p \in Parts : s[p] = "verified"

(*--algorithm BucketSyncRemote
variables status = [p \in Parts |-> "todo"],
          content = [t \in Parts |-> "none"],
          phase = "plan",
          planAborted = FALSE,
          cancelled = FALSE,
          attempts = 0,
          resolved = FALSE;

begin

Plan:
  \* BuildWorkItems rejects duplicate targets while planning, before any
  \* download starts. Everything else (including filenames that the resolver
  \* already deduplicated) proceeds to the resolve phase.
  if Duplicate /\ Defect # 1 then
    planAborted := TRUE;
    phase := "done";
  else
    phase := "resolve";
  end if;

Resolve:
  \* The RemoteUrl entry is resolved with retries. ObjectKey entries do not
  \* need this step, but a resolve failure stops the run (planning is
  \* all-or-nothing and happens before the first download).
  while phase = "resolve" do
    either
      when ResolveOk;
      resolved := TRUE;
      phase := "run";
    or
      when ~ResolveOk /\ Unrecoverable;
      planAborted := TRUE;
      phase := "done";
    or
      when ~ResolveOk /\ ~Unrecoverable;
      \* Bounded retry for normal runs; forced runs keep retrying until the
      \* exploration cap (the real code retries forever until cancel).
      attempts := IF attempts < Retries + 2 THEN attempts + 1 ELSE attempts;
      if ~Forced /\ attempts >= Retries + 1 then
        planAborted := TRUE;
        phase := "done";
      end if;
    end either;
  end while;

Work:
  \* Each iteration performs one step of one part. A part moves
  \* todo -> downloaded -> verified -> committed; failure or cancellation
  \* stops the run and leaves later parts untouched. Already committed parts
  \* stay in `content` and `status`.
  while phase = "run" /\ ~(\A p \in Parts : status[p] = "committed") do
    either
      when \E p \in Parts : status[p] = "todo";
      status := [status EXCEPT ![NextTodo(status)] = "downloaded"];
    or
      \* Read failure: the part is never renamed over the target.
      when \E p \in Parts : status[p] = "todo";
      status := [status EXCEPT ![NextTodo(status)] = "failed"];
      phase := "done";
    or
      when \E p \in Parts : status[p] = "downloaded";
      either
        when VerifyOk(NextDownloaded(status));
        status := [status EXCEPT ![NextDownloaded(status)] = "verified"];
      or
        \* Size/sha mismatch: remove sidecars, keep .part, abort the run.
        when ~VerifyOk(NextDownloaded(status));
        status := [status EXCEPT ![NextDownloaded(status)] = "failed"];
        phase := "done";
      end either;
    or
      when \E p \in Parts : status[p] = "verified";
      either
        \* Both assignments read the old status: NextVerified is the same
        \* part, and content[target] := part is the atomic rename.
        content := [content EXCEPT ![TargetOf(NextVerified(status))] = NextVerified(status)];
        status := [status EXCEPT ![NextVerified(status)] = "committed"];
      or
        \* rename(.part, target) failed: nothing was published for this part.
        status := [status EXCEPT ![NextVerified(status)] = "failed"];
        phase := "done";
      end either;
    or
      cancelled := TRUE;
      phase := "done";
    end either;
  end while;

end algorithm; *)

\* BEGIN TRANSLATION
VARIABLES status, content, phase, planAborted, cancelled, attempts, resolved,
          pc

vars == << status, content, phase, planAborted, cancelled, attempts, resolved,
           pc >>

Init == (* Global variables *)
        /\ status = [p \in Parts |-> "todo"]
        /\ content = [t \in Parts |-> "none"]
        /\ phase = "plan"
        /\ planAborted = FALSE
        /\ cancelled = FALSE
        /\ attempts = 0
        /\ resolved = FALSE
        /\ pc = "Plan"

Plan == /\ pc = "Plan"
        /\ IF Duplicate /\ Defect # 1
              THEN /\ planAborted' = TRUE
                   /\ phase' = "done"
              ELSE /\ phase' = "resolve"
                   /\ UNCHANGED planAborted
        /\ pc' = "Resolve"
        /\ UNCHANGED << status, content, cancelled, attempts, resolved >>

Resolve == /\ pc = "Resolve"
           /\ IF phase = "resolve"
                 THEN /\ \/ /\ ResolveOk
                            /\ resolved' = TRUE
                            /\ phase' = "run"
                            /\ UNCHANGED <<planAborted, attempts>>
                         \/ /\ ~ResolveOk /\ Unrecoverable
                            /\ planAborted' = TRUE
                            /\ phase' = "done"
                            /\ UNCHANGED <<attempts, resolved>>
                         \/ /\ ~ResolveOk /\ ~Unrecoverable
                            /\ attempts' = (IF attempts < Retries + 2 THEN attempts + 1 ELSE attempts)
                            /\ IF ~Forced /\ attempts' >= Retries + 1
                                  THEN /\ planAborted' = TRUE
                                       /\ phase' = "done"
                                  ELSE /\ TRUE
                                       /\ UNCHANGED << phase, planAborted >>
                            /\ UNCHANGED resolved
                      /\ pc' = "Resolve"
                 ELSE /\ pc' = "Work"
                      /\ UNCHANGED << phase, planAborted, attempts, resolved >>
           /\ UNCHANGED << status, content, cancelled >>

Work == /\ pc = "Work"
        /\ IF phase = "run" /\ ~(\A p \in Parts : status[p] = "committed")
              THEN /\ \/ /\ \E p \in Parts : status[p] = "todo"
                         /\ status' = [status EXCEPT ![NextTodo(status)] = "downloaded"]
                         /\ UNCHANGED <<content, phase, cancelled>>
                      \/ /\ \E p \in Parts : status[p] = "todo"
                         /\ status' = [status EXCEPT ![NextTodo(status)] = "failed"]
                         /\ phase' = "done"
                         /\ UNCHANGED <<content, cancelled>>
                      \/ /\ \E p \in Parts : status[p] = "downloaded"
                         /\ \/ /\ VerifyOk(NextDownloaded(status))
                               /\ status' = [status EXCEPT ![NextDownloaded(status)] = "verified"]
                               /\ phase' = phase
                            \/ /\ ~VerifyOk(NextDownloaded(status))
                               /\ status' = [status EXCEPT ![NextDownloaded(status)] = "failed"]
                               /\ phase' = "done"
                         /\ UNCHANGED <<content, cancelled>>
                      \/ /\ \E p \in Parts : status[p] = "verified"
                         /\ \/ /\ content' = [content EXCEPT ![TargetOf(NextVerified(status))] = NextVerified(status)]
                               /\ status' = [status EXCEPT ![NextVerified(status)] = "committed"]
                               /\ phase' = phase
                            \/ /\ status' = [status EXCEPT ![NextVerified(status)] = "failed"]
                               /\ phase' = "done"
                               /\ UNCHANGED content
                         /\ UNCHANGED cancelled
                      \/ /\ cancelled' = TRUE
                         /\ phase' = "done"
                         /\ UNCHANGED <<status, content>>
                   /\ pc' = "Work"
              ELSE /\ pc' = "Done"
                   /\ UNCHANGED << status, content, phase, cancelled >>
        /\ UNCHANGED << planAborted, attempts, resolved >>

(* Allow infinite stuttering to prevent deadlock on termination. *)
Terminating == pc = "Done" /\ UNCHANGED vars

Next == Plan \/ Resolve \/ Work
           \/ Terminating

Spec == Init /\ [][Next]_vars

Termination == <>(pc = "Done")

\* END TRANSLATION

\* ---- derived sets --------------------------------------------------------

Committed == {p \in Parts : status[p] = "committed"}
Failed == {p \in Parts : status[p] = "failed"}

\* ---- invariants ----------------------------------------------------------

\* Every committed part passed the verification policy (size + sha256 when the
\* entry configures one). The SKIP_SHA defect violates this.
PublishedImpliesVerified ==
    EnforceSha => Committed \cap BadParts = {}

\* The byte count was verified before the rename. The SKIP_SIZE defect
\* violates this.
PublishedSizeVerified ==
    Committed \cap BadSize = {}

\* A part that failed (download, verify or rename) is never committed.
FailedNeverPublished ==
    Failed \cap Committed = {}

\* A committed part owns its target: a later part never overwrites it.
CommittedStable ==
    \A p \in Committed : content[TargetOf(p)] = p

\* Duplicate targets are rejected while planning, otherwise no two committed
\* parts may share a target.
UniqueTargetsOrAbort ==
    planAborted
    \/ (\A p, q \in Committed : p # q => TargetOf(p) # TargetOf(q))

\* Forced (unbounded) resolve retries publish nothing when resolution never
\* succeeds: planning completes before the first download.
ForcedRetriesDoNotPublish ==
    (Forced /\ ResolveOk = FALSE) => Committed = {}

====
