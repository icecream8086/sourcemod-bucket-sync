# 形式化证据 → 代码 → 测试 → 场景（traceability）

本文件回答一个问题：**“哪条证明/哪个反例保护哪段代码”**。

所有结论都来自实际执行（远程账户 TLC/Lean/Sage + 本机 Z3），入口是：

```bash
python3 verify/run_formal.py --all            # 本地 Z3 + 远程 TLA+ / Lean / Sage
python3 verify/run_formal.py --z3             # 只跑本机 Z3 契约
python3 verify/run_formal.py --tla            # DirectStream / RunController 的 27 个 cfg
python3 verify/run_formal.py --tla --tla-all  # 连同旧模型的全部 85 个 cfg
python3 verify/run_formal.py --lean           # 远程 lake build + 6 个定理 #print axioms
python3 verify/run_formal.py --sage           # mathlab mathctl sage 跑 direct_stream.sage

cmake --build build --target formal           # 同上（--all）
ctest -R formal                               # 仅当 -DBUCKET_FORMAL_REMOTE=ON
```

期望表在 `verify/run_formal.py` 的 `TLA_EXPECTED` 里冻结：**故意 Defect 的 cfg 必须违反
文档里写的那一条不变量**；如果它突然不失败了（模型漂移或行为变化），gate 会失败，而不是
被当成“通过”。远程不可用时 gate 输出 `BLOCKED` 并返回非 0，不会伪造 PASS。

---

## 1. transport=direct 真流式（`BucketSyncDirectStream.tla` / `DirectStream.lean` / `direct_stream.sage`）

| 证明/断言 | 模型与 cfg | 保护的代码 | 手工测试 | 规格场景（`docs/BUCKET-SYNC.feature`） |
|---|---|---|---|---|
| `PublishImpliesAllBytes`（发布 ⇒ 读过 `Size()` 全部字节） | `BucketSyncDirectStream.tla`；`short.cfg`（PASS，短流被拦）、`prefixshort.cfg`（**预期 FAIL**，修复前反例） | `ArchiveDownloader::DownloadArchiveDirect` 的 `consumed` 计数与短流校验（[`archive_downloader.cpp:149-261`](../src/base/download/archive_downloader.cpp#L149-L261)，校验在 L221-227） | `ctest -R bucket_sync_archive`：短 direct 流不得发布（[`test_archive.cpp:517-553`](../tests/test_archive.cpp#L517-L553)） | `场景: 真流式归档不分片（transport=direct）`（L205）、`场景: 真流式失败、取消与重试边界`（L219） |
| 同一契约的 Lean 版本 | `direct_publish_full_stream`（`verify/lean/BucketSync/DirectStream.lean`） | 同上 | 同上 | 同上 |
| 同一契约的数值版本 | `direct_stream.sage` 断言“fixed 发布但 consumed != Size()” | `SequentialCopy` 返回值/EOF 处理（[`sequential.cpp:6-31`](../src/base/download/sequential.cpp#L6-L31)） | `ctest -R bucket_sync_archive` | 同上 |
| `DigestVerified` + `FlagOffNeverFailsOnDigest`（verify_sha256 开关语义） | `digest.cfg`/`digestbad.cfg`（PASS）、`prefixflag.cfg`（**预期 FAIL**，修复前忽略开关）、`skipdigest.cfg`（**预期 FAIL**，跳过校验） | direct 的摘要闸门 `options.download.verify_sha256 && item.sha256`（[`archive_downloader.cpp:243-252`](../src/base/download/archive_downloader.cpp#L243-L252)），与 ranged（L352）/after（L567）/文件（[`file_downloader.cpp:521-528`](../src/base/download/file_downloader.cpp#L521-L528)）一致 | `ctest -R bucket_sync_archive`（direct 成功/短流）、`ctest -R bucket_sync_downloader`（hash mismatch） | `真流式归档不分片` 中 “verify_sha256=true 时…关闭时不因摘要拒绝” |
| `NoSilentFallback`（direct 不得静默退回 ranged） | `nostream.cfg`（PASS）、`fallback.cfg`（**预期 FAIL**，禁止的回退） | `ArchiveDownloader::Run` 的 transport 路由与 `OpenStream` 失败分支（[`archive_downloader.cpp:187-195`](../src/base/download/archive_downloader.cpp#L187-L195)、L372-420），reader 符号探测（[`backend.cpp:312-352`](../src/base/storage/backend.cpp#L312-L352)） | `ctest -R bucket_sync_archive`（direct 成功路径 `range_calls == 0`，[`test_archive.cpp:487-515`](../tests/test_archive.cpp#L487-L515)） | `场景: direct 不可用时必须显式失败`（L229）、`场景: 流式传输策略与解压方式正交`（L237） |
| `NoRangeReadInDirect`（应用层不分片） | `rangeprobe.cfg`（**预期 FAIL**，禁止的 range 调用） | direct 只把 `ByteStream::Read` 接到 `SequentialCopy`，不调用 `ReadRange` | 同上（`range_calls == 0`） | `真流式归档不分片` 中 “应用层不把对象切成 ReadRange 分片” |
| `DirectNoPart` / `DirectNeverResumes`（无 `.part`、无断点） | `ok.cfg`（PASS）、`part.cfg`（**预期 FAIL**，禁止的 `.part`+resume） | direct 分支不写 `.part/.bitmap/.sha256/.durable`，失败只 `remove_all(staging)`；重试从 0（[`archive_downloader.cpp:149-261`](../src/base/download/archive_downloader.cpp#L149-L261)、Run 重试 L372-420） | `ctest -R bucket_sync_archive`（direct 成功目录内容） | `真流式归档不分片` 中 “不创建 .part…”；`真流式失败、取消与重试边界` 中 “重试也从 0 开始” |
| `TargetOnlyAfterFinish` / `PublishedWasExtracted`（FinishArchive 后才发布整树） | `ok.cfg`、`short.cfg`、`cancel*.cfg`、`readerr/sinkfail.cfg` | `ArchiveDownloader::FinishArchive` → `PublishExtracted`（[`archive_downloader.cpp:108-146`](../src/base/download/archive_downloader.cpp#L108-L146)、[`publisher.cpp:230-359`](../src/base/download/publisher.cpp#L230-L359)）；staging 由 `ArchiveSink` 拥有（[`archive_sink.cpp:17-50`](../src/base/download/archive_sink.cpp#L17-L50)） | `ctest -R bucket_sync_archive`（stream/after 发布、symlink/path 拒绝） | `场景: zstd 归档默认流式递归解压`（L195）中的发布步骤；`真流式归档不分片` |
| `FailureKeepsTarget`（失败/取消不动 target） | `cancel.cfg`/`cancelafter.cfg`/`cancelfinish.cfg`/`readerr.cfg`/`sinkfail.cfg`（PASS）、`publishfail.cfg`（**预期 FAIL**） | 每条失败路径的 `remove_staging()`；`SequentialCopy` 取消检查；`ArchiveExtractor::Feed/Finish` 失败（[`archive.cpp:102-150`](../src/base/archive/archive.cpp#L102-L150)） | `ctest -R bucket_sync_archive`；`ctest -R bucket_sync_downloader`（cancel 不动 target） | `真流式失败、取消与重试边界`（L219） |
| Lean 版本 | `failure_keeps_target` | 同上 | 同上 | 同上 |
| 数值版本 | `direct_stream.sage` 断言“取消后仍然发布”（必须不发布） | `SequentialCopy` 循环顶部的 token 检查 | 同上 | 同上 |
| `FinishNeedsStreamEnd`（Finish 只在 EOF 后） | `short.cfg`/`ok.cfg` | `SequentialCopy` 返回后才 `sink.Finish()`（[`archive_downloader.cpp:229-241`](../src/base/download/archive_downloader.cpp#L229-L241)） | `ctest -R bucket_sync_archive` | `真流式归档不分片` |
| `AttemptBound` + 重试链 | `retry.cfg`（PASS，失败从 0 重试；coverage 显示 Retry 分支被走过） | `Run` 的 direct 重试循环（[`archive_downloader.cpp:386-415`](../src/base/download/archive_downloader.cpp#L386-L415)）；`direct streaming unavailable` 视为永久失败（L392） | `ctest -R bucket_sync_archive`（short + retries=0 路径） | `真流式失败、取消与重试边界` 中 retries/budget 与 no-retry 条目 |
| `RangedResumeRequiresSidecar` / `RangedPersistsBytes`（ranged 仍保留分片+resume） | `ranged.cfg`/`rangednosidecar.cfg`（PASS） | `DownloadArchiveRangeStream`（[`archive_downloader.cpp:263-356`](../src/base/download/archive_downloader.cpp#L263-L356)）与 after 模式 resume（L455-500，identity/size 校验） | `ctest -R bucket_sync_downloader`（resume/cancel/hash mismatch，[`test_downloader.cpp:794+`](../tests/test_downloader.cpp#L794)） | `场景: 断点续传`（L175） |
| 背压/吞吐（Sage） | `direct_stream.sage` 断言“队列高水位 ≤ limit+chunk”“摘要覆盖 == consumed” | `ArchiveExtractor::Feed` 的 `queued_bytes_ < queue_limit_` 等待（[`archive.cpp:102-119`](../src/base/archive/archive.cpp#L102-L119)）；`ArchiveSink::Consume` 边喂边算摘要（[`archive_sink.cpp:17-30`](../src/base/download/archive_sink.cpp#L17-L30)） | 无专门 ctest（数值模型覆盖） | `真流式归档不分片` |
| 短写保护（after 模式） | `BucketSyncExtract.tla` 的 `ok/crash` cfg + `FileSink::Finish` 短写检查 | [`file_sink.cpp:93-105`](../src/base/download/file_sink.cpp#L93-L105) | `ctest -R bucket_sync_archive`（after 路径） | `场景: zstd 归档默认流式递归解压` |

---

## 2. RunController（`BucketSyncRunController.tla` / `verify_run_controller.py`）

| 证明/断言 | 模型与 cfg | 保护的代码 | 手工测试 | 规格场景 |
|---|---|---|---|---|
| `SingleRunner` / `RunnerMatchesState` | `ok.cfg`、`forced.cfg`（PASS） | `RunController::Start/Finish`（[`extension_run_controller.cpp:10-38`](../src/extension/run_controller.cpp#L10-L38)、L84-90） | `ctest -R bucket_sync_downloader`（并发下载不重叠）；插件侧 `verify_sync_cli_matrix.py` | `场景: forced 不与运行中的同步重叠`（L609） |
| 玩家门禁先于 busy 判定（返回 0 而不是 2） | `verify_sync_cli_matrix.py` + `verify_run_controller.py` 的 `unreachable` 检查；TLA `ok.cfg` 覆盖 Start/拒绝 | `BucketSyncExtension::StartFiltered`（[`extension.cpp:204-210`](../src/extension/extension.cpp#L204-L210)） | `ctest -R bucket_sync_downloader`；插件 smoke | `场景: 有玩家时 sync 拒绝`（L92）、`场景: sync map 与 sync 同样受玩家门禁`（L98） |
| `ForcedNotCancelledByJoin`（forced 豁免） | `forced.cfg`（PASS）、`joinforced.cfg`（**预期 FAIL**） | `RunController::OnPlayerJoined` 的 `forced_` 分支（[`extension_run_controller.cpp:69-82`](../src/extension/run_controller.cpp#L69-L82)） | `verify_run_controller.py`（Z3 证明 forced 永不 CANCEL） | `场景: forced 运行不被玩家连接打断`（L566）、`场景: 强制同步忽略延迟线与玩家门禁`（L110） |
| `JoinCancelsNormalRun`（普通运行玩家加入即取消） | `ok.cfg`（PASS）、`joinignored.cfg`（**预期 FAIL**） | 同上；token 取消与 progress=Cancelling | 同上 | `场景: 普通同步在玩家连接时紧急拉闸`（L548） |
| `MaintenanceBlocksStart`（维护阻塞 Start） | `submitfail.cfg`（PASS 的维护提交）、`maintstart.cfg`（**预期 FAIL**） | `RunController::BeginMaintenance`（[`extension_run_controller.cpp:40-55`](../src/extension/run_controller.cpp#L40-L55)）+ `MaintenanceService::Clean/Prune/ResetConf`（[`extension_maintenance.cpp:45-131`](../src/extension/maintenance.cpp#L45-L131)） | `verify_run_controller.py`（Maintenance 时 Start 返回 busy） | `场景: sync clean 与 sync prune 的删除边界`（L313） |
| `SubmitFailureRollsBack`（submit 失败回滚 Idle/runner=0） | `submitfail.cfg`（PASS）、`submitbad.cfg`（**预期 FAIL**） | `RunController::Start` 的 `TrySubmit` 失败分支（[`extension_run_controller.cpp:25-37`](../src/extension/run_controller.cpp#L25-L37)） | `verify_run_controller.py` | 无独立 feature 场景（由 Z3 契约 + 代码审查覆盖） |
| `MaintenanceExclusive`（状态与维护任务一致） | `ok.cfg` | `Finish` 统一回 Idle（[`extension_run_controller.cpp:84-90`](../src/extension/run_controller.cpp#L84-L90)） | `verify_run_controller.py` | 同上 |

---

## 3. 目录 fsync（`BucketSyncDirFsync.tla` / `DirFsync.lean`）

| 证明/断言 | 模型与 cfg | 保护的代码 | 手工测试 | 规格场景 |
|---|---|---|---|---|
| `VisibleTargetImpliesDurable`（崩溃后可见 target ⇒ rename 的目录项已 dir-fsync） | `ok`/`crash-after-dirfsync`/`exchange-*`（PASS）；`crash-before-dirfsync`、`defect-no-dirfsync`（**预期 FAIL**） | 新建 target：`rename(staging,target)` 后 `FsyncDirectory(target)`（[`publisher.cpp:256-275`](../src/base/download/publisher.cpp#L256-L275)）；已有 target：`SwapDirectories` 后同一调用（[`publisher.cpp:352-360`](../src/base/download/publisher.cpp#L352-L360)）；`FsyncDirectory` 打开 `path.parent_path()`（[`fsync.cpp:41-58`](../src/base/util/fsync.cpp#L41-L58)） | 无 syscall 级 ctest；`ctest -R bucket_sync_archive` 覆盖发布路径本身 | `场景: zstd 归档默认流式递归解压`（L195）中的发布步骤 |
| `StateImpliesTargetDurable`（state 存在 ⇒ target 可见且完整） | `state-after`（PASS）；`state-crash-before-dirfsync`（**预期 FAIL**） | `StateStore::Save`：写 temp → `FsyncFile(temp)` → `rename` → `FsyncDirectory(path)`（[`state_store.cpp:114-140`](../src/base/state/state_store.cpp#L114-L140)）；调用顺序在 `FinishArchive` 里位于 `PublishExtracted` 之后（[`archive_downloader.cpp`](../src/base/download/archive_downloader.cpp) 的 `FinishArchive`） | `verify_run_controller.py` 不覆盖；TLA 反例给出 | 同上（发布后才写 state 清单） |
| `NoFalseDurable`（未 fsync 的 rename 不得标记 durable） | 同 `crash-before-dirfsync`/`defect-no-dirfsync` 的 FAIL | 发布路径只有在 `FsyncDirectory` 成功后才继续返回成功（错误向上传播） | 无 | 同上 |
| `CrashKeepsOldOrNewConsistent`（exchange 崩溃后只有完整旧树或完整新树） | `exchange-before`/`exchange-after`（PASS）；`defect-nonatomic-merge`（**预期 FAIL**） | `SwapDirectories`（`renameat2(RENAME_EXCHANGE)`，[`publisher.cpp:107-129`](../src/base/download/publisher.cpp#L107-L129)）+ 交换后的目录 fsync | `ctest -R bucket_sync_archive`（已有 target 的合并/交换路径） | `场景: zstd 归档默认流式递归解压`（L195） |
| `FsyncTree` 覆盖新树内部目录项（已实现） | `ok`/`crash-after-dirfsync`（PASS）；`defect-no-tree-fsync`（**预期 FAIL**，修复前语义） | `PublishExtracted` 在 `rename`/`SwapDirectories` 前调用 `FsyncTree(staging/merge)`；递归对每个目录 `open(O_DIRECTORY)+fsync`（[`publisher.cpp:256-360`](../src/base/download/publisher.cpp#L256-L360)、[`fsync.cpp:41-110`](../src/base/util/fsync.cpp#L41-L110)）。文件本体仍由 `ArchiveExtractor` fsync | `ctest -R bucket_sync_archive` 覆盖发布路径；系统级掉电需 fault injection/dm-flakey | `场景: zstd 归档默认流式递归解压`（L195）的“整树发布”语义 |
| `StateFileDurableImpliesFsync`（state 文件内容在 rename 前 fsync） | `state-after`（PASS）；`defect-state-no-filefsync`（**预期 FAIL**） | `StateStore::Save` 的 `FsyncFile(temp)`（[`state_store.cpp:130-131`](../src/base/state/state_store.cpp#L130-L131)） | 无 | 同上 |
| 普通文件 rename 的目录 fsync | （由 `D-1` 的同一调用保证） | `FileDownloader`：`rename(part,target)` 后 `FsyncDirectory(target)`（[`file_downloader.cpp:546-555`](../src/base/download/file_downloader.cpp#L546-L555)）——已存在，不是缺口 | `ctest -R bucket_sync_downloader` | `场景: 完整性校验`（L181） |
| Lean 版本 | `crash_visible_implies_fsync` / `state_implies_target_durable` / `no_false_durable` / `crash_keeps_consistent` / `state_file_durable` | 同上 | 无 | 同上 |
| Lean 反例（证明缺口真实存在） | `no_dir_fsync_counterexample` / `no_tree_fsync_counterexample` / `state_before_fsync_counterexample` | 同上 | 无 | 同上 |

> **已修复的实现缺口**：`PublishExtracted` 原先在 `rename`/`exchange` 后只 fsync
> target 的父目录；`staging`/`merge` 这棵新树内部的目录项没有 fsync。现已增加
> `FsyncTree(staging/merge)` 并在命名空间改动前调用；`ok` 模型的
> `FsyncContents` 因此与实现一致，`defect-no-tree-fsync` 保留为修复前反例。
> `FileDownloader` 的单文件 rename 已有父目录 fsync。

## 4. 目标组事务（`BucketSyncTargetGroup.tla` / `TargetGroup.lean`）

设计/研究对照见 [`TARGET-GROUP.md`](TARGET-GROUP.md)。核心规则：组规范决定唯一
`canonical` 状态；只有全部 key stage 成功才一次发布；skip 必须 state 与 target
同时匹配；组内重复 key / 重叠所有权确定性拒绝。

| 证明/断言 | 模型与 cfg | 保护的代码/设计点 | 手工测试 | 规格场景 |
|---|---|---|---|---|
| `TargetAtomic`（可见 target 只能是完整旧组或完整新组） | `ok`/`crash-before-publish`/`crash-after-publish`（PASS）；`publish-partial`（**预期 FAIL**） | 组提交点：`DownloadArchiveGroup` 先 `RunStaged` 全部 key，再 `PublishMergedTree` 一次 rename/exchange（[`downloader.cpp`](../src/base/download/downloader.cpp)、[`publisher.cpp`](../src/base/download/publisher.cpp)） | `ctest -R bucket_sync_archive`（shared target / ownership conflict） | `场景: zstd 归档默认流式递归解压`（L195）的“整树发布” |
| `IdempotentApply`（重复 apply 不再发布） | `ok`/`prune-ok`（PASS）；`non-idempotent-append`（**预期 FAIL**） | `apply` 返回 canonical 状态（与旧状态无关）；对应 Lean `apply_idem`；重复组 run 由 per-key `ArchiveTreeCurrent` 跳过 | `ctest -R bucket_sync_archive`（group rerun `range_calls==0`） | `场景: 断点续传`（L175）的“已完成不重复下载” |
| `NoDuplicateOwnership`（重复 key / 重叠所有权确定性拒绝） | `duplicate-key-rejected`（PASS）；`duplicate-owner`（**预期 FAIL**） | 配置/JobBuilder 拒绝重复 key；`PublishMergedTree` 拒绝同一相对文件由两个 overlay 拥有；manifest `target -> {key -> files}` | `ctest -R bucket_sync_archive`（shared target / ownership conflict） | `场景: 完整性校验`（L181） |
| `NoFalseSkip`（state 落后时不得 skip） | `ok`（PASS）；`stale-state-skip`（**预期 FAIL**） | skip 判定需同时校验 state 与 target（manifest 逐文件）；对应 Lean `no_false_skip` | 无 | 无独立场景（设计约束） |
| `PruneOnlyOwned`（prune 只删该 key 的文件） | `prune-ok`（PASS） | 组级 prune 按 ownership；对应 `CleanupPartialFiles`/`PruneDownloadedFiles` 的 key 归属逻辑 | 无 | `场景: 归档 prune 不清理共享目录`（L304） |
| `BufferBounded`（预取有界，背压） | `bounded-pipeline`（PASS）；`defect-buffer-unbounded`（**预期 FAIL**） | reader 预取与 stage 解耦，`Buffered ≤ Cap`；对应 `ArchiveExtractor` 的有界队列（`archive.cpp:102-119`） | 无 | `场景: zstd 归档默认流式递归解压`（L195） |
| `StateImpliesTarget`（state 不能领先 target） | `ok`（PASS）；`state-before-publish`（**预期 FAIL**） | 发布成功（rename/exchange + 目录 fsync）之后才写 state | 无 | 无独立场景（设计约束） |
| `GroupPublished`（弱公平 + 无持久失败时组最终发布） | `bounded-pipeline`/`retry-converges`（PROPERTY PASS） | 组提交是唯一汇合点；重试从组规范重算 | 无 | 无独立场景（活性） |
| Lean 幂等/崩溃重试 | `apply_idem`、`apply_crash_retry`、`apply_publish_atomic` | 同上；`crashState` 只可能是旧状态或 canonical | 无 | 同上 |
| Lean 缺陷反例 | `append_not_idempotent`、`stale_skip_counterexample`、`duplicate_owner_counterexample`、`partial_not_atomic` | 同上 | 无 | 同上 |

## 5. 旧模型（保持现状，继续由 `--tla-all` 回归）

| 模型 | cfg 示例 | 保护的代码 | 测试/场景 |
|---|---|---|---|
| `BucketSyncExtract.tla` | `ok/crash/cancel/latecancel/noidentity/mergecrash/garbage`（PASS）+ 7 个预期 FAIL | `DownloadArchive`/after 模式、`ArchiveExtractor`、`PublishExtracted`（[`archive_downloader.cpp`](../src/base/download/archive_downloader.cpp)、[`archive.cpp`](../src/base/archive/archive.cpp)、[`publisher.cpp`](../src/base/download/publisher.cpp)） | `ctest -R bucket_sync_archive`；`zstd 归档默认流式递归解压`（L195） |
| `BucketSyncRemote.tla` | `ok/cancel/duplicate/resolvefail/forced/sizefail`（PASS）+ 3 个预期 FAIL | `remote.cpp`/`job_builder.cpp`/HTTP 传输 | `ctest -R bucket_sync_remote`；URL 收集场景 |
| `BucketSyncPersist.tla`、`BucketSyncPersist2.tla` | `ok/pfail/wfail/noclose`（PASS）+ 预期 FAIL | `FileDownloader` 的 digest 队列/单 writer（[`file_downloader.cpp:200-447`](../src/base/download/file_downloader.cpp#L200-L447)） | `ctest -R bucket_sync_downloader` |
| `BucketSyncCrash.tla`、`BucketSyncDurable.tla` | `all/ok/lose`（PASS）+ 预期 FAIL | `DigestStore`/`DurableStore`（[`resume_store.cpp:64-266`](../src/base/download/resume_store.cpp#L64-L266)）+ 恢复预读（[`file_downloader.cpp:107-198`](../src/base/download/file_downloader.cpp#L107-L198)） | `ctest -R bucket_sync_downloader`（崩溃恢复、短写） |
| `BucketSyncLocks.tla` | `none`（PASS）+ 4 个预期 FAIL | `RunController`/token/config 发布（[`extension_run_controller.cpp`](../src/extension/run_controller.cpp)） | `verify_sync_cli*.py` |
| `BucketSyncSelection.tla` | `ok/empty/nomatch`（PASS）+ 预期 FAIL | `ParseKeyList`/`StartFiltered`（[`extension.cpp:50-95`](../src/extension/extension.cpp#L50-L95)、L204-244） | 插件 `plugins/bucket_sync.sp`；`verify_sync_cli.py` |
| `BucketSyncState.tla` | `safety/f2/leak/live/starve`（PASS） | worker 队列/permit/maintenance（[`async.cpp`](../src/base/async/async.cpp)） | `ctest -R bucket_sync_async` |

---

## 6. 期望表怎么维护

1. 修改模型/代码后先手动跑对应 cfg：`python3 verify/run_formal.py --tla`（或 `--tla-all`）。
2. 若**预期 PASS 的 cfg 失败**：先判断是模型写错还是实现回归；修好后重跑。
3. 若**预期 FAIL 的 cfg 不再失败**：说明“被保护的反例”消失了（通常是 bug 被修好，或模型
   漂移）。此时**不要**直接把期望改成 PASS 混过去：
   - 修复类变化：确认新语义正确，把该 cfg 的期望改成 `("PASS", None)`，并在 diff/报告中写明
     “反例已被修复”；
   - 模型漂移：修正模型，让 cfg 继续给出反例。
4. `TLA_EXPECTED` 是全量 85 个 cfg 的冻结表；新增 cfg 必须同时加期望，否则 gate 会忽略它
   （`--tla-all` 只跑表里的项）。

---

## 7. 未覆盖 / 已知边界（诚实清单）

- **抽象层级**：TLA 的 DirectStream 以 1 字节/步、`ProbedBytes ≤ 3`、`MaxAttempts ≤ 2` 建模；
  不建模 OpenDAL 真实分块、libarchive 格式解析、HTTP 行为。Sage 补数值/背压，Lean 补
  单步语义，三者互补但不能替代真实 srcds 冒烟。
- **无 liveness 证明**：TLC 按仓库既有约定 `-deadlock` 关闭死锁检查；“最终回 Idle”“取消在
  有限时间内生效”没有被形式化证明（RunController 的 `IdleEventually` 是旧模型的可选
  配置，不在 gate 默认范围）。
- **锁/内存序**：`state_mutex_`、原子 ready 标志的内存序不在 TLA/Lean 模型内（见
  `docs/CONCURRENCY-FORMAL.md` §4、`docs/PERSIST-LOCKFREE.md`）。
- **直接流式对普通文件条目是 no-op**：`FileDownloader` 永远走 chunked 路径；`transport`
  只在 [`archive_downloader.cpp:378`](../src/base/download/archive_downloader.cpp#L378) 被读取。
  这属于“配置语义缺口”，不是安全性缺陷，未建模；建议文档化或配置层拒绝。
- **`archive_queue_bytes` 是软上限**：`Feed` 在 `queued_bytes_ < limit` 时整块 push，峰值
  ≈ `limit + chunk_size`（Sage 已量化），文档措辞需要同步。
- **after 模式取消延迟**：第二遍从磁盘喂解压器时不检查 token，取消在 `Finish` 后才生效。
- **未覆盖代码**：`Zip` 流式（不支持）、`config.cpp` 的完整解析矩阵、`publisher` 的
  `RENAME_EXCHANGE` 平台差异（ENOSYS 时失败但不发布，属已知设计）。
- **目标组事务已实现**：多 key 共享 target 时按 target 分组，全部 stage 后一次
  `PublishMergedTree`；manifest v2 为 `target -> {key -> files}`，prune 按 key 所有权删除。
- **组事务的收益**：模型只证明结构性重叠（reader 预取与 stage 可并行、背压有界），
  不量化 MB/s；也不假设“磁盘慢于网络”，性能收益来自流水线重叠与单点提交。
