# Source tree

`src/` is grouped by responsibility. Translation units stay out of the root
except the SourceMod entry glue. New code goes into the matching domain folder;
do not add another flat `src/base/*.cpp`.

```text
src/
├─ dispatch.cpp                 ISA dispatch / extension glue
├─ smsdk_config.h
├─ base/
│  ├─ archive/archive.cpp       libarchive push extractor + locale/queue
│  ├─ async/async.cpp           worker pool / cancellation
│  ├─ async/async_log.cpp       async file log
│  ├─ codec/url_codec.cpp       URL/key/filename codecs
│  ├─ config/config.cpp         TOML loader + templates
│  ├─ crypto/sha256.cpp         SHA-256
│  ├─ download/                 download orchestration
│  │  ├─ downloader.cpp         SyncRunner facade
│  │  ├─ job_builder.cpp        entries -> DownloadJob
│  │  ├─ archive_downloader.cpp direct/ranged/after archive transfer
│  │  ├─ file_downloader.cpp    parallel file chunks
│  │  ├─ archive_sink.cpp       compressed bytes -> libarchive
│  │  ├─ file_sink.cpp          .part file sink / resume prefix
│  │  ├─ sequential.cpp         one pull -> ByteSink loop
│  │  ├─ publisher.cpp          staging merge / atomic publish
│  │  ├─ target_policy.cpp      dest/staging/state-key policy
│  │  ├─ resume_store.cpp       digest/durable/queue stores
│  │  └─ retry.cpp              error classification / cancel sleep
│  ├─ http/http.cpp             HTTP types/defaults
│  ├─ http/http_curl.cpp        libcurl transport
│  ├─ isa/distance_scalar.cpp   scalar ISA reference
│  ├─ remote/remote.cpp         resolver facade
│  ├─ state/state_store.cpp     state manifest JSON
│  ├─ storage/backend.cpp       OpenDAL backend + reader
│  ├─ util/memory.cpp           allocator/memory stats
│  └─ vpk/vpk.cpp               VPK validation
├─ remote/
│  ├─ http_gateway.cpp          HTTP conversation/failover
│  ├─ steam_details.cpp         Legacy/PFS/SWD detail providers
│  ├─ steam_graph.cpp           required/collection graph
│  └─ …                         (gamemaps future)
└─ extension/
   ├─ extension.cpp             SDK callback/native bridge
   ├─ config_store.cpp          config snapshot
   ├─ diagnostics.cpp           async log + last error
   ├─ maintenance.cpp           clean/prune/resetconf
   ├─ run_controller.cpp        run/maintenance state machine
   └─ status_view.cpp           native status formatting
```

Rules:

- public contracts stay in `include/bucket_sync/...`; this tree is implementation.
- one domain folder owns its defaults/tuning; no second copy in a sibling.
- `base/` must not include `src/extension/` or SourceMod headers.
- `base/download/` must not include `src/remote/` or `src/extension/`.
