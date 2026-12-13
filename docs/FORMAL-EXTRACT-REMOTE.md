# Formal verification: extraction and the remote URL layer

Status: second revision, verified against the post-fix contracts on the remote
PlusCal account (`ssh dev-pluscal`), TLC 2.19, exhaustive breadth-first search
(stopping at the first counterexample for the defect configs), no state
truncation or symmetry reduction. Date: 2026-12-07.

The local `tla` MCP pod never saw the repository path, so it was not used for
the result; everything below comes from the remote `pcal`/`tlc` runs whose logs
are in `/work/bucket-sync-tla-final2/logs/` on `dev-pluscal`.

## Files

| File | Purpose |
|---|---|
| [`verify/tla/BucketSyncExtract.tla`](../verify/tla/BucketSyncExtract.tla) | PlusCal model: streaming vs after-download extraction, staging, publish, after-mode resume (label + size + etag/mtime identity), atomic directory exchange, corrupt-archive rejection, crash |
| [`verify/tla/BucketSyncRemote.tla`](../verify/tla/BucketSyncRemote.tla) | PlusCal model: ObjectKey + RemoteUrl entries, resolver retries, collection parts, per-part verify/commit, duplicate targets, forced runs, wrong-size/short-body parts |
| `verify/tla/BucketSyncExtract.{ok,crash,cancel,latecancel,noidentity,early,failpublish,ignoremeta,ignoreidentity,mergecrash,mergefile,garbage,rawfallback}.cfg` | 7 passing + 7 failing configurations |
| `verify/tla/BucketSyncRemote.{ok,cancel,duplicate,resolvefail,forced,sizefail,dupoverwrite,skipsha,skipsize}.cfg` | 6 passing + 3 failing configurations |

## Authoritative run

```sh
ssh dev-pluscal 'rm -rf /work/bucket-sync-tla-final2 && mkdir -p /work/bucket-sync-tla-final2/logs'
scp verify/tla/BucketSyncExtract.tla verify/tla/BucketSyncRemote.tla \
    verify/tla/BucketSyncExtract.*.cfg verify/tla/BucketSyncRemote.*.cfg \
    dev-pluscal:/work/bucket-sync-tla-final2/

ssh dev-pluscal
cd /work/bucket-sync-tla-final2
pcal -label BucketSyncExtract.tla
pcal -label BucketSyncRemote.tla
tlc -cleanup -deadlock -config BucketSyncExtract.ok.cfg        BucketSyncExtract.tla
# ... one tlc invocation per .cfg, same pattern for BucketSyncRemote
```

`pcal.trans` here is version 1.11 (2020) and needs `-label` because the
algorithms contain explicit labels. TLC 2.19 spells the switch as `-deadlock`
("DO NOT CHECK FOR DEADLOCK"); the `-deadlock false` form of older releases is
rejected by 2.19, so `-deadlock` is the equivalent used everywhere. The models
intentionally end in terminal stutter states (crash/cancel), hence deadlock
checking stays off. Passing runs finished with `0 states left on queue`;
failing configs stop at the first violation (no `-continue`).

## BucketSyncExtract (post-fix contracts)

Model (`Stream = TRUE` is the incremental feed; `TotalBytes = 3`;
`Entries = {e1,e2}`):

- compressed bytes arrive one at a time; stream mode feeds each byte straight
  into the extractor, after mode keeps `<staging>.part` and feeds it only after
  every byte arrived;
- extraction only adds staging entries; `Publish` renames them into the target
  only after `Finish`;
- a cancel observed during download or after the last range read aborts before
  feed/publish (`LateCancel`) and leaves the target untouched; `Defect = 4`
  models the old "keep feeding and publish anyway" behaviour
  ([`downloader.cpp:2171-2180`](../src/base/download/downloader.cpp#L2171-L2180),
  [`downloader.cpp:2243-2248`](../src/base/download/downloader.cpp#L2243-L2248));
- after mode resumes only when label + size (`MetaMatch`) **and** the source
  identity (`IdentityMatch`, the `etag:<...>|mtime:<...>` string built by
  `BackendByteSource`) match; a missing/changed identity restarts at 0;
  `Defect = 3` resumes anyway (old behaviour)
  ([`downloader.cpp:81-98`](../src/base/download/downloader.cpp#L81-L98),
  [`downloader.cpp:224-255`](../src/base/download/downloader.cpp#L224-L255),
  [`downloader.cpp:2053-2061`](../src/base/download/downloader.cpp#L2053-L2061));
- a corrupt tar payload must fail; `Defect = 6` models the old raw-format
  fallback that published arbitrary bytes as one "data" entry
  ([`archive.cpp:316-324`](../src/base/archive/archive.cpp#L316-L324));
- publish into a missing target is a single rename; publish into an existing
  target builds `<target>.merge.tmp` and atomically exchanges the directories
  (`renameat2(RENAME_EXCHANGE)`), so a crash leaves the old tree or the complete
  merged tree; `Defect = 5` models the old per-file merge
  ([`downloader.cpp:1745-1854`](../src/base/download/downloader.cpp#L1745-L1854),
  [`downloader.cpp:1877-1985`](../src/base/download/downloader.cpp#L1877-L1985));
- a crash is terminal for this run; `StartResume` models the next run.

Invariants: `TargetOnlyAfterFinish`, `PublishedWasExtracted`,
`FailureKeepsTarget`, `FinishRequiresAllBytes`, `FinishedHasAllEntries`,
`ResumeRequiresMatch`, `ResumeRequiresIdentity`, `CrashAllOrNothing`,
`GarbageNeverPublished`.

| cfg | key constants | result | states gen / distinct |
|---|---|---|---|
| ok | stream, no defects | PASS | 185 / 157 |
| crash | after, matching label+size+identity | PASS | 77 / 66 |
| cancel | cancel during download | PASS | 239 / 205 |
| latecancel | cancel after last range read (fixed code) | PASS | 67 / 60 |
| noidentity | partial with matching meta but no identity (fixed code) | PASS | 96 / 83 |
| mergecrash | existing target, atomic exchange (fixed code) | PASS | 185 / 157 |
| garbage | corrupt tar, no raw fallback (fixed code) | PASS | 29 / 26 |
| latecanceldef | `Defect = 4`, publish despite cancel | **FAIL** `FailureKeepsTarget` | 75 / 71 |
| early | `Defect = 1`, publish early | **FAIL** `TargetOnlyAfterFinish` | 97 / 91 |
| failpublish | `Defect = 2`, publish after failure | **FAIL** `FailureKeepsTarget` | 131 / 124 |
| ignoremeta | `Defect = 3`, resume with mismatched label/size | **FAIL** `ResumeRequiresMatch` | 2 / 2 |
| ignoreidentity | `Defect = 3`, resume with no identity | **FAIL** `ResumeRequiresIdentity` | 2 / 2 |
| mergefile | `Defect = 5`, old per-file merge | **FAIL** `CrashAllOrNothing` | 170 / 155 |
| rawfallback | `Defect = 6`, raw format accepts garbage | **FAIL** `GarbageNeverPublished` | 65 / 63 |

Counterexamples (compact):

- `latecanceldef`: `fed=3`; `LateCancel` sets `cancelled=TRUE`; the defect still
  feeds (`extracted={e1,e2}`), finishes and publishes `published={e1,e2}` →
  `FailureKeepsTarget` fails.
- `ignoreidentity`: two states. `StartResume` resumes `fed=1`, `resumed=TRUE`
  with `MetaMatch=TRUE` but `IdentityMatch=FALSE` → `ResumeRequiresIdentity`.
- `ignoremeta`: two states — `resumed=TRUE` with `MetaMatch=FALSE` →
  `ResumeRequiresMatch`.
- `early`: `fed=3`, `extracted={e1,e2}`, `finished=FALSE`; `Early` adds `e1`.
- `failpublish`: read failure sets `failed=TRUE`; defect adds `e1`.
- `mergefile`: `finished=TRUE`; per-file merge publishes `e1`, then crash
  leaves `published={e1}` → not old and not complete.
- `rawfallback`: corrupt archive accepted; `extracted={e1}`, finish, publish
  `{e1}` while `Garbage=TRUE` → `GarbageNeverPublished`.

The fixed-code configs confirm the new contracts: `latecancel` publishes
nothing (`published={}`), `mergecrash` is all-or-nothing, `noidentity` restarts
at byte 0, and `garbage` fails without touching the target.

## BucketSyncRemote (post-fix HTTP contract)

The remote model is unchanged in structure; the fixed `HttpByteSource` now
turns a short range body, a `416`, and a `206` without `Content-Range` into a
failed read. `BadSize` therefore models a part whose probed size disagrees with
the real body: with the fix the part fails verification and is never published.

Model (`Parts = {p1,p2,p3}`; `FirstParts = {p1}` is the ObjectKey entry,
`SecondParts = {p2,p3}` is a RemoteUrl collection):

- planning is all-or-nothing: duplicate targets abort before any download;
- the remote entry is resolved with bounded retries (normal) or an unbounded
  loop (forced, finite in TLC via `Retries + 2` plus stutter); an unrecoverable
  error aborts immediately; any resolve failure stops the run at planning;
- each part: `todo -> downloaded -> verified -> committed`, verification is
  size plus sha256 when `EnforceSha`; only then does the atomic rename commit;
- a failed/cancelled part is never committed; already committed parts keep
  their target; later parts never overwrite them;
- the `Duplicate` defect aliases a second-entry part onto the first entry's
  target (`TargetOf`), and `Defect = 1` skips the planning-time rejection.

Invariants: `PublishedImpliesVerified`, `PublishedSizeVerified`,
`FailedNeverPublished`, `CommittedStable`, `UniqueTargetsOrAbort`,
`ForcedRetriesDoNotPublish`.

| cfg | key constants | result | states gen / distinct |
|---|---|---|---|
| ok | no duplicate, sha configured, no defects | PASS | 172 / 96 |
| cancel | forced, cancel during run | PASS | 172 / 96 |
| duplicate | `Duplicate = TRUE`, check enabled | PASS | 5 / 4 |
| resolvefail | `ResolveOk = FALSE`, bounded | PASS | 7 / 6 |
| forced | `Forced = TRUE`, `ResolveOk = FALSE` | PASS | 6 / 5 |
| sizefail | `BadSize = {p2}`, short body fails | PASS | 98 / 55 |
| dupoverwrite | `Duplicate = TRUE`, `Defect = 1` | **FAIL** `UniqueTargetsOrAbort` | 99 / 61 |
| skipsha | `BadParts = {p2}`, `Defect = 2` | **FAIL** `PublishedImpliesVerified` | 106 / 61 |
| skipsize | `BadSize = {p2}`, `Defect = 3` | **FAIL** `PublishedSizeVerified` | 106 / 61 |

Counterexamples: `dupoverwrite` commits `p1`, then `p2` whose aliased target is
`p1` (`content[p1]=p2`); `skipsha`/`skipsize` commit the bad `p2` after
bypassing verification. `sizefail` is the fixed path: `p2` fails, nothing is
published, committed siblings (if any) stay.

## Fixed contracts verified

| Contract | Passing cfg | Sensitivity cfg |
|---|---|---|
| cancel after the last range read aborts before feed/publish | `latecancel` | `latecanceldef` (FAIL `FailureKeepsTarget`) |
| resume requires label + size + etag/mtime identity; no identity restarts | `crash`, `noidentity` | `ignoremeta`, `ignoreidentity` (FAIL) |
| existing-target publish is a merged tree + atomic `RENAME_EXCHANGE` | `mergecrash` | `mergefile` (FAIL `CrashAllOrNothing`) |
| raw fallback disabled for tar formats; garbage fails | `garbage` | `rawfallback` (FAIL `GarbageNeverPublished`) |
| short body / 416 / 206-without-Content-Range fail the part | `sizefail` | `skipsize` (FAIL `PublishedSizeVerified`; analogue of the old 416-as-EOF path) |
| Steam plan filenames deduped, cross-entry duplicates abort | `duplicate` | `dupoverwrite` (FAIL `UniqueTargetsOrAbort`) |

## Remaining model-vs-code mismatches

| # | Model / property | Actual code | Verdict |
|---|---|---|---|
| 1 | `remote resolvefail`: one resolve failure aborts the whole run during planning; other entries never download | `BuildWorkItems` returns `false` on the first resolve error and `Run()` fails before any download | **Documented design, not a safety bug.** Planning is all-or-nothing; [`REMOTE-SOURCES.md`](REMOTE-SOURCES.md) now says so explicitly. Per-entry best effort is not implemented. Refs: [`downloader.cpp:830-839`](../src/base/download/downloader.cpp#L830-L839), [`downloader.cpp:951-954`](../src/base/download/downloader.cpp#L951-L954). |
| 2 | `remote`: targets are unique after sanitization | `BuildWorkItems` sanitizes each part and suffixes collisions inside one plan (`same-2.bin`); a collision with a previous entry's target still aborts | **Fixed after the model run.** The old raw-name dedupe gap is closed; cross-entry duplicate targets remain a deliberate hard error. Refs: [`downloader.cpp:967-1030`](../src/base/download/downloader.cpp#L967-L1030), [`test_downloader.cpp`](../tests/test_downloader.cpp). |

## Observations (not violations)

- `RENAME_EXCHANGE` is Linux-only: `SwapDirectories` fails safely when the
  syscall is unavailable (`ENOSYS`/`EINVAL`), leaving the old target untouched,
  but an existing-directory extraction then never succeeds on that platform or
  filesystem. Refs: [`downloader.cpp:1832-1854`](../src/base/download/downloader.cpp#L1832-L1854),
  [`downloader.cpp:1973-1980`](../src/base/download/downloader.cpp#L1973-L1980).
- `ByteSource::Identity()` defaults to `Name()`; `HttpByteSource` does not
  override it. Archive extraction is currently rejected for URL entries
  ([`config.cpp:740`](../src/base/config/config.cpp#L740)), so this cannot yet cause a
  weak-identity resume; if that policy changes, a URL entry would resume with
  the URL itself as identity unless `HttpByteSource` gets an etag/version.
- Old `.part.meta` files without the identity line are accepted by the reader
  but `can_resume` requires a non-empty identity, so they restart safely
  ([`downloader.cpp:2057-2061`](../src/base/download/downloader.cpp#L2057-L2061)).
- A stale `<target>.merge.tmp` is removed at the start of the next publish and
  by `sync clean` ([`downloader.cpp:280-321`](../src/base/download/downloader.cpp#L280-L321));
  a crash after the exchange leaves a complete target plus removable garbage.

## Assumptions and limits

- The extract model uses 2 entries and 3 bytes (`rawfallback` uses 1 entry); a
  crash ends the run and `StartResume` is the next run. All crash points and
  both publish paths (single rename, merged-tree exchange) are still explored.
- The remote model uses 3 parts and nondeterministic step order; the real
  downloader is sequential, which only reduces interleavings. Forced retries are
  finite in TLC (`Retries + 2` then stutter), so "unbounded" is verified for
  every explored prefix; `ForcedRetriesDoNotPublish` is a safety invariant, not
  a liveness claim.
- The run-wide size-probe abort (`Run()` before the download loop) is folded
  into per-part verification; it cannot publish anything either way.
- Pre-resolution skip / automatic cached fallback are deliberately **not**
  implemented: a resolve failure aborts the planning phase. A previously
  downloaded target stays untouched, and the operator chooses whether to retry
  or change the config. This keeps the state machine transactional.
- Steam API proxy failover (`api_fallbacks`/`failover_after`) is resolution-only
  and bounded; it never changes download or publish semantics, so it is not part
  of the publish state relation.
- Archive directory idempotency (`ArchiveTreeCurrent`) is a read-only guard
  before planning: it skips only when the source identity/size and every
  recorded file hash match. It cannot publish anything and is not part of the
  state relation.
- Garbage in the extract model means a tar payload that is not a valid tar;
  raw fallback is legitimate for bare `.gz`/`.zst` and is not modelled here.
