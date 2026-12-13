# Threading architecture

The goal is simple: **a slow or stuck Model operation must never freeze the
window**. A wait that looks like a freeze is indistinguishable from a crash to a
normal user, so every I/O boundary is explicit and every pool is isolated.

## Threads

| Thread | Owns | Never does |
|---|---|---|
| **T-main** (Qt) | widgets, controllers, signals, EventPump delivery | SQLite, file I/O, network, `wait()`, `sleep()` |
| **T-io per controller** (`entriesRunner` 2, `sourcesRunner` 1, `overviewRunner` 1, `settingsRunner` 1) | that controller's catalog reads/writes, startup loaders, config file reads | touch widgets/Qt signals directly |
| **T-upload** (`uploadRunner`, 1 worker) | plan/publish/probe, network uploads | block another controller's pool or T-main |
| **T-catalog-writer** (one) | the single serialized `BEGIN IMMEDIATE` SQLite writer | run arbitrary UI callbacks |
| **T-parts** (engine pool) | multipart part requests | UI or catalog writes |

`ui/tasks.py:TaskRunner` wraps a dedicated `QThreadPool`. Work runs on the pool;
`on_done` / `on_error` are delivered back to T-main through a queued signal.
`EventPump` (50 ms) is the only cross-thread event channel.

## Rules

1. **View + Controller = T-main only.** A controller method validates input,
   submits a job, and returns immediately. It never calls a service inline.
2. **Pools are isolated by failure domain.** A hung upload cannot starve a page
   refresh; a slow SQLite read cannot block upload start. Never use one global
   pool for both.
3. **No synchronous waits on T-main.** No `thread.join()`, `waitForDone()`,
   `Event.wait()`, `time.sleep()`, or blocking `CatalogStore.write()`.
4. **Shell state is a projection of snapshots.** The chrome chip, rail badges and
   pipeline are updated from `OverviewController.snapshotReady` / 
   `SourcesController.profilesChanged`; the app does not read SQLite to paint.
5. **Writes are commands, not side effects of painting.** “Clear workspace” and
   similar operations go through a controller method that submits to T-io;
   theme/language preference writes are injected into the IO pool through
   `MainWindow.set_preference_writer` (tests keep the synchronous QSettings path).
6. **Network calls are bounded.** The S3 client has a 5 s connect timeout and
   a 120 s read-timeout floor (scaled by part size), so a dead endpoint fails
   instead of holding a worker for 15 minutes.
7. **Shutdown is bounded.** `TaskRunner.shutdown(0)` clears queued work; running
   uploads get a cooperative cancel; the app never waits on a stuck socket
   during close.
8. **Errors are signals.** A failed worker reports `errorOccurred`/`failed`;
   no exception is allowed to escape a pool thread silently.

## Why the pools are separate

A QThreadPool with 2 shared slots was enough to freeze the client: one slow
probe/upload plus one page refresh filled both slots, so every subsequent
button looked dead. Every controller now owns a pool (and upload has a single
dedicated slot), so a stuck call only degrades its own page.

## Enforcement

`tests/test_threading.py`:

- worker runs off T-main, callback returns to T-main;
- a 300 ms blocking task does not stop a 10 ms `QTimer` from ticking;
- io and upload runners are distinct, with the expected thread counts;
- `shutdown(0)` returns without waiting for a stuck blocker.

`tests/test_view_architecture.py` keeps views free of service calls and
`tests/test_layering.py` keeps the dependency direction intact.
