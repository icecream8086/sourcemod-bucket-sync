# Architecture

The latest boundary review is in [ARCHITECTURE-ROUND3.md](ARCHITECTURE-ROUND3.md);
the previous round is [ARCHITECTURE-ROUND2.md](ARCHITECTURE-ROUND2.md).

## Components

```mermaid
flowchart TB
    subgraph GameThread["Game thread"]
        CMD[sync command]
        STATUS[sync status / watch]
    end
    subgraph WorkerPool["Bounded worker pool"]
        CFG[reload TOML]
        RUN[download runner]
        RES[remote resolver<br/>Steam API / gamemaps page]
        CLEAN[clean / prune / resetconf]
    end
    subgraph Storage["Object storage"]
        OD[OpenDAL C]
        R2[(R2 / S3 / WebDAV)]
    end
    subgraph Remote["Remote sources"]
        HTTP[libcurl static]
        CDN[(Steam CDN / gamemaps)]
    end
    subgraph Local["srcds root"]
        PART[.part + .sha256 + .bitmap + .durable]
        TARGET[final target]
        MANIFEST[state manifest]
    end

    CMD -->|event| WorkerPool
    STATUS -->|lock-free snapshot| GameThread
    CFG --> RUN
    RUN --> OD --> R2
    RUN --> RES --> HTTP --> CDN
    RUN --> PART
    RUN -->|SHA-256 + VPK check| TARGET
    RUN <--> MANIFEST
    CLEAN --> PART
    CLEAN --> TARGET
```

## Sync flow

```mermaid
sequenceDiagram
    participant Console
    participant Extension
    participant Worker
    participant Storage as R2/S3/WebDAV
    participant Disk

    Console->>Extension: sync start / sync start --selector
    Extension->>Worker: queue event (non-blocking)
    Worker->>Worker: reload bucket_sync.toml + sync_map.toml
    Worker->>Storage: Stat selected objects
    loop each selected file
        Worker->>Disk: read .part.sha256, re-hash marked chunks
        Worker->>Storage: Range requests (retry/backoff)
        Worker->>Disk: write chunk + digest, set bitmap
        Worker->>Disk: fsync, full SHA-256, VPK check
        Worker->>Disk: atomic rename
        Worker->>Disk: update state manifest
    end
    Extension-->>Console: status reads atomics only
```

## Resume / integrity

```mermaid
flowchart LR
    A[bitmap bit set] --> B{digest file valid?}
    B -- no --> R[re-download chunk]
    B -- yes --> C[pread chunk]
    C --> D{SHA-256 matches?}
    D -- no --> R
    D -- yes --> E[skip chunk]
    E --> F[full-file SHA-256]
    F --> G{VPK structure OK?}
    G -- no --> K[keep .part, report error]
    G -- yes --> H[atomic rename]
```

## Concurrency model

- One `RunState` enum under `state_mutex_`: `Idle`, `Running`, `Cancelling`,
  `Maintenance`.
- Only one sync runner can exist; `Clean`/`Prune`/`ResetConf` take
  `Maintenance`.
- Worker queue is a single mutex + condition variable; no separate semaphore
  permits to drift.
- Progress counters are atomics; `Status` only reads a snapshot.
- Worker threads never call SourceMod/engine APIs; diagnostics go through
  `AsyncLog`.
