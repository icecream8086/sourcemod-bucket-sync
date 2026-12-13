# Client crash consistency and “never upload a bad file”

The server owns the strict n-phase commit. The client deliberately uses a
simpler, **at-least-once + idempotent overwrite** model: the same key is safe to
send again, and an object is only *recorded as good* after both the remote
checksum evidence and the local source agree.

## The client commit order

```text
plan (offline)
  sha256, size, part plan                    ← computed from the file
  objects.state = pending                    ← committed before any byte leaves
  │
  ├─ single PUT: checksum header + HEAD verify
  └─ multipart: session + parts journal
                 per-part etag/checksum
                 list_parts is the truth on resume
                 complete + HEAD verify
  │
  └─ ONE SQLite transaction:
       objects.state = uploaded
       entries.status = uploaded (all entry_ids of the key)
       upload_sessions deleted
  │
  └─ job event / UI success
```

`_finalize_success` is a single `CatalogWriter` transaction; there is no window
where an object is `uploaded` but its entry is still `draft`, or vice versa.
WAL + `synchronous=NORMAL` means a machine crash can lose the **last** commit,
not corrupt the database.

## Crash windows

| Crash point | What survives | Restart behaviour |
|---|---|---|
| Before `pending` commit | nothing | plan again |
| After `pending`, during transfer | `pending` object, no session/partial session | re-upload whole object (single PUT) or resume from `list_parts` |
| After remote complete, before finalize | `pending` / `completing` session; entry still `draft` | next publish re-uploads or `head` detects the completed object; **entry is never `uploaded`** |
| Inside finalize transaction | SQLite all-or-nothing | either fully uploaded or still `pending` |
| After finalize, before UI repaint | DB says uploaded | UI refresh; no data loss |
| Power loss with WAL `NORMAL` | last transaction may be lost | re-upload; database remains consistent |

A crashed process can leave a remote object under the key while the local entry
is still `draft`. That object is unverified/unreferenced; the next publish
overwrites it. `UploadEngine.recover_interrupted()` normalizes stale
`objects.state=pending` (no active session, no running job) to `failed` before a
new batch, so the UI does not claim a half-finished upload is usable.

Multipart deliberately does **not** trust the local journal as truth: after a
crash, `list_parts` decides what is on the server. A journal row that says
“uploaded” but lacks an ETag is retried; a completed-upload session whose
`upload_id` disappeared is resolved by `head`.

## Why a bad file cannot be marked good

1. **Plan hash.** `sha256` is computed from the source before planning and is
   stored on the job/entry.
2. **Source identity at start.** `_check_file_identity` compares size; if mtime
   changed it re-hashes and refuses `UPLOAD_FILE_CHANGED`.
3. **Remote checksum evidence.** Single PUT sends `x-amz-checksum-sha256` when
   the backend supports it and verifies HEAD. Multipart sends per-part
   SHA-256, then verifies the composite/full-object checksum on HEAD.
4. **Local final guard.** Before finalize, `_verify_local_unchanged` re-stats and,
   when the backend only gave size/ETag (`ChecksumLevel.LOCAL_ONLY`) or the
   mtime moved, re-hashes the file. A mismatch marks the object `corrupt`, the
   entries `failed`, and raises `UPLOAD_FILE_CHANGED`; it is never `uploaded`.
5. **No checksum-less trust.** R2 rejects per-part checksum headers; the engine
   degrades to checksum-less multipart, but step 4 then re-hashes locally. So
   “backend cannot verify” does not become “client assumes good”.

The guard re-reads only in the cases that need it; a normal upload whose remote
checksum already proves the bytes does not pay for a second full read.

## Residual limits (honest)

- **No remote delete on failure.** If the source changed mid-upload, the bad
  bytes may briefly exist at the destination key; the entry is `failed` and the
  next publish overwrites it. Bucket lifecycle rules should age out orphans.
- **Not adversarial.** A writer that preserves size and mtime *and* races the
  read can defeat the local guard; that is outside the client threat model.
- **Server commit outcome is not replayed.** The client does not attempt to
  finish the server's n-phase commit; it relies on its own verified object plus
  the server's idempotent PUT/complete semantics.
- **UI display of pending objects** is normalized at the next publish, not at
  window startup.

## Tests

- `test_source_change_during_single_put_is_not_finalized` — source edited during
  PUT → `UPLOAD_FILE_CHANGED`, entry failed, object corrupt.
- `test_single_put_failure_marks_entry_failed`
- `test_cancel_keeps_breakpoint`, `test_pause_then_resume_continues`
- `test_resume_last_part_already_uploaded_sends_nothing`
- `test_recover_interrupted_pending_without_session`
- `test_single_put_zero_bytes_publishes_once`
