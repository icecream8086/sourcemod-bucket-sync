# Archive streaming pipeline

Status: queue lookahead, owned-buffer handoff and batched publish fsync are
implemented; metrics and optional multi-archive concurrency remain.

## Original model (before 6a7a22a)

```text
SequentialCopy (caller/reader)          ArchiveExtractor worker
  OpenDAL ByteStream.Read 8 MiB
  -> ArchiveSink.Consume
  -> ArchiveExtractor.Feed               libarchive
       copy bytes into queue vector        pop one chunk
       wait if queued >= 4 MiB             write files
                                            fsync every file
```

With production defaults:

```toml
chunk_size = 8388608
archive_queue_bytes = 4194304
```

`Feed` can enqueue only one 8 MiB chunk because the queue floor is 4 MiB. The
reader then blocks until libarchive asks for the next chunk. Net effect:

- network read and decompression alternate instead of overlapping deeply;
- the queue copy adds a second 8 MiB memory copy per chunk;
- every extracted regular file does `fsync`, so CPU/disk alternate;
- `buffer_chunks` does not apply to archive streaming.

The reader is not the bottleneck by itself; the single-chunk backpressure and
per-file fsync are.

## Implemented model

The first migration steps are in place:

- queue floor is `max(archive_queue_bytes, 2*chunk_size)`;
- `ArchiveExtractor` owns a free-buffer pool (`AcquireBuffer`/`FeedOwned`);
- archive direct/ranged copy uses `SequentialCopyArchive`: read directly into
  an owned pool buffer, hand ownership to libarchive, return the previous
  buffer after the next `ReadCallback`;
- per-file fsync moved out of extraction into `FsyncTree` at publish.

Still missing: metrics and optional multi-archive concurrency.

## Target model

```text
Reader task                         Extractor task
  OpenDAL/HTTP stream
  acquire free buffer  ------------>  SPSC ring of owned buffers
  read directly into it              libarchive ReadCallback
  publish index/buffer               write staged files (no per-file fsync)
                                     return buffer to pool
                                             |
                                             v
                                      Publish: FsyncTree(files+dirs)
                                               rename/exchange
```

Properties:

1. **Owned buffer pool** (`N = 4..8` chunks, 1..4 MiB each): reader gets a free
   buffer, `Read` writes directly into it, queue transfers ownership. No
   `Feed` copy.
2. **Buffer return after consumption**: libarchive may keep a pointer until
   its next `ReadCallback`; return the previous buffer then. Queue accounting
   includes the active buffer, so the memory bound is real.
3. **Deep read-ahead**: while libarchive decompresses/writes chunk N, the
   reader can fill N+1..N+K; backpressure occurs only when the pool is empty.
4. **Fsync out of the hot path**: extraction writes page cache; publish does
   one `FsyncTree` over regular files and directories before rename/exchange.
   Crash consistency is unchanged, but stalls are batched at the end instead
   of interleaving with decompression.
5. **One libarchive thread per archive** (libarchive is not thread-safe for a
   single stream). Do not parallelize chunks within one archive; optional
   multi-archive concurrency is a higher-level scheduler decision.
6. **Metrics**: read wait, queue wait, extract time, write time, fsync time,
   bytes in flight. Without these, utilization remains guesswork.

## Migration

1. [done] queue floor = 2 * `chunk_size` in `ArchiveQueueBytes`; deferred
   per-file fsync into `FsyncTree` (files + dirs).
2. [done] Add `BufferPool` / `AcquireBuffer` + `FeedOwned`; keep the span
   overload for after-mode extraction.
3. [done] Move archive copy to acquire buffers from the pool and read directly
   into them.
4. Add metrics and compare current vs target on a multi-GB `.tar.zst`.
5. Only then consider multi-archive concurrency; do not add a second chunk
   engine inside one archive.

## Invariants

- bounded memory: `pool_bytes` counted, including active chunk;
- no silent fallback: direct/ranged selection remains explicit;
- publish only after complete extraction and digest;
- `FsyncTree` covers file data and directory entries before namespace change;
- cancellation returns buffers and joins the extractor.
