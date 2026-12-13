# remote 源 / 解压路径的 Lean 模型（形式化验证）

**对象**：`src/base/remote/remote.cpp`（`FetchPlan` / `RemoteResolver` / `DeduplicateFilenames`）、
`src/base/download/downloader.cpp`（`BuildWorkItems` / `DownloadWork` /
`DownloadArchive` / `PublishExtracted` / `CopyTargetTree` / `SwapDirectories`）、
`src/base/archive/archive.cpp`（`ArchiveExtractor`）。
**模型**：`verify/lean/BucketSync/Extract.lean`、`verify/lean/BucketSync/Remote.lean`
（导入自 `verify/lean/BucketSync.lean`）。**不改生产代码**；无关文件未触碰。

## 1. 被建模的路径

| C++ | 模型（Extract.lean） |
|---|---|
| `ArchiveExtractor::Feed` / `DownloadArchive` 的 range 循环 | `Step.feed`（`fed` 递增，`fed < total` 才可喂） |
| `ArchiveExtractor` 写 `<target>.extract.tmp` | `Step.extract`（条目只进 `extracted` / `staging`） |
| `Finish()`（EOF + 线程 join） | `Step.finish`（要求 `fed = total`、未失败、未取消） |
| `PublishExtracted`：新建 target 单次 `rename`；已有 target 建 merge 树（hardlink）+ `renameat2(RENAME_EXCHANGE)` | `Step.publish`（**整棵 staging 一次原子迁移**，且要求 `target = target0`） |
| merge/交换失败、`CopyTargetTree` 拒绝符号链接等 | `Step.publishFail`（`failed`，target 不变） |
| 解压失败 / 取消（含"最后一块之后、发布之前"的 token 检查） | `Step.fail` / `Step.cancel`（丢弃 staging，target 不变） |
| `.tar.gz`/`.tar.zst` 不再启用 libarchive raw fallback（`SingleArchiveFileName` 返回空） | `Step.garbage`（`rawFallback kind = false` 时垃圾字节直接失败） |
| `.part.meta` = label + size + `etag:...\|mtime:...`，全匹配才续传 | `resumeOffsetOf`（`mode = after ∧ labelOk ∧ sizeOk ∧ identityOk ∧ partBytes ≤ total`） |

| C++ | 模型（Remote.lean） |
|---|---|
| `BuildWorkItems` 的 `targets.insert` 重名检查 | `UniqueTargets`；`Init` 允许"重名 ⇒ `aborted`"或"唯一 + `running`" |
| 单个 part 的 `DownloadWork`：下载 → sha256/VPK 校验 → `rename(part,target)` | `start → verify → publish`（`verified` 是发布前置） |
| `ReadRangeWithRetry` / `-force` 的 `unlimited_retry_` | `retry`（消耗 `retriesLeft`；`forced` 时预算为 0 也可重试） |
| `Run()` 遇到第一个失败即返回；取消 | `fail`（`outcome := failed`）/ `abort`（`cancelled`） |
| `state_` manifest（best-effort） | 不建模（见边界 B6），"已提交"= 已 `rename` 进 target |

## 2. 定理清单（全部 `sorry`-free，编译于远程 Lean）

### Extract.lean

| 定理 | 陈述 |
|---|---|
| `target_only_after_finish` | `Reachable m → m.target ≠ m.target0 → m.finished = true` |
| `published_subset_extracted` | `Reachable m → m.target ⊆ m.target0 ∪ m.extracted` |
| `published_subset_extracted'` | `Reachable m → m.target \ m.target0 ⊆ m.extracted` |
| `failure_keeps_target` | `Reachable m → (failed ∨ cancelled) → m.target = m.target0` |
| `finish_requires_all_bytes` | `Reachable m → m.finished = true → m.fed = m.total` |
| `resume_requires_meta` | `Reachable m → 0 < m.resumeOffset → metaLabel = true ∧ metaSize = true` |
| `resume_requires_identity` | `Reachable m → 0 < m.resumeOffset → metaIdentity = true`（identity 为空即重启） |
| `no_identity_restarts` | `Reachable m → metaIdentity = false → m.resumeOffset = 0` |
| `stream_always_restarts` | `Reachable m → m.mode = stream → m.resumeOffset = 0` |
| `publish_is_whole_tree` | `Step m m' → m'.target ≠ m.target → finished = true ∧ m'.staging = ∅ ∧ m'.target = m.target ∪ m.staging` |
| `cancel_leaves_target` | `Step m m' → m'.cancelled = true → m'.target = m.target ∧ m'.target = m.target0`（含"发布前迟到取消"） |
| `tar_garbage_fails` | `kind ∈ {tarGz, tarZst} ∧ ¬finished ∧ ¬failed ∧ ¬cancelled → ∃ m', Step m m' ∧ m'.failed ∧ m'.target = m.target` |
| `run_example` | 模型非空：after 模式可解出条目 → Finish → 整树发布 |
| 支撑 | `inv_init`、`inv_step_*`（9 条）、`inv_preserved`、`rt_inv`、`reachable_inv`：**任意有限步**（`ReflTransGen`）保持不变量 |

### Remote.lean

| 定理 | 陈述 |
|---|---|
| `published_implies_verified` | `Reachable m → pubOf m ⊆ m.verifiedEver` |
| `publish_requires_verified` | 逐步版：`Step m m' → m'.status i = published → m.status i ≠ published → m.status i = verified` |
| `failed_never_published` | `Reachable m → m.status i = failed → i ∉ pubOf m` |
| `committed_stable` | `Reachable m → ReflTransGen Step m m' → pubOf m ⊆ pubOf m'`（含 `pub_step` 逐步版） |
| `unique_targets_or_abort` | `Reachable m → m.outcome = aborted ∨ UniqueTargets m.parts m.tgt` |
| `forced_does_not_publish_unverified` | `Reachable m → m.forced = true → pubOf m ⊆ m.verifiedEver` |
| `forced_retry_available` | `forced = true ∧ status i = downloading → ∃ m', Step m m'`（预算为 0 也可重试） |
| 计划形状 | `singlePlan_unique`、`collectionPlan_unique`（`Fin 3`）、`single_item_publishes`（单项可从 idle 走到 published）、`dupPlan_not_unique`（重名 ⇒ 非唯一） |
| 支撑 | `inv_init`、`inv_step_verPart/verStatus/idleOutside`、`rt_inv`、`reachable_inv`、`rt_parts/rt_tgt` |

## 3. 建模假设与边界

- **B1 发布原子性**：模型把 `PublishExtracted` 抽象为"整棵树一次原子迁移"。C++ 侧
  新建 target 是单次 `rename`；已有 target 先在私有 merge 树（`<target>.merge.tmp`）
  里 hardlink + overlay，再 `renameat2(RENAME_EXCHANGE)` 交换。**逐文件合并只发生在
  私有树里**，因此对 target 可见的语义是"旧树 ∨ 新树"，模型与之一致。
- **B2 平台依赖**：`RENAME_EXCHANGE` 在非 Linux / 无 `SYS_renameat2` 平台直接失败
  （`SwapDirectories` 返回 false）⇒ 已有 target 的发布会一直失败（可用性问题，不是
  安全问题）；模型用 `publishFail` 表达，target 仍不变。
- **B3 条目集合抽象**：模型把 target / staging 当作不透明条目集合；C++ 对 target 内
  符号链接、非普通文件会拒绝（`CopyTargetTree`），这表现为 `publishFail`，不影响
  "target 要么旧要么新"的结论。
- **B4 取消时序**：C++ 在 range 循环中、以及 `Finish` 之后、发布之前都检查 token；
  发布成功后 `Run()` 只会在下一个 item 之前停止，不会回滚已发布的树。模型因此把
  `cancel` 限制在 `target = target0`（尚未发布）：发布是最后一步，之后的取消对
  target 无影响，故不单独建模。
- **B5 校验语义**：`verified` 抽象"按配置完成的校验"（`verify_sha256` 且配置了摘要时
  比 sha256；`.vpk` 总是做结构校验）。若未配置摘要，C++ 不做内容哈希，"verified"
  仅表示"下载完整 + 结构校验通过"。
- **B6 manifest**：`state_.Update/Save` 是 best-effort（失败只记日志），模型把"已
  提交"定义为"已 `rename` 进 target"，不建模 manifest 落盘，因此
  `committed_stable` 是目标文件层面的稳定性，不覆盖 manifest。
- **B7 续传**：`.part.meta` 匹配 label + size + `identity`（`etag:...|mtime:...`），
  identity 为空即重启；模型以 `metaIdentity` 布尔量表示"非空且匹配"，C++ 的
  `!identity.empty()` 与之一致。`metaSize`/`metaLabel` 同理。
- **B8 计划层**：`Init` 是过近似——它允许"重名 ⇒ aborted"或"唯一 ⇒ running"，但
  不强制"唯一就一定 running"（C++ `BuildWorkItems` 的精确 iff 属代码审查事实）。
  这不削弱任何安全性定理（所有定理都是"abort ∨ 唯一"方向）。
- **B9 collection 非原子**：整次运行遇到第一个失败即返回，已发布的 part 保留；
  模型用单调 `pubOf` 表达，不承诺"全有或全无"。
- **B10 重试预算**：模型只区分 `forced` 与有限预算，不建模 `retry_budget_seconds`
  的时间窗与 backoff。

## 4. 远程构建（权威）

环境：`ssh dev-lean`（192.168.2.2:2225，user agent），Lean `4.37.0-rc1`，
预编译 Mathlib 在 `/workspace/mathlib4`（未下载任何 Mathlib）。**CSLib 未使用**
（模型只需 Mathlib；`/workspace/cslib` 未加入 require）。

仓库 lakefile 保持原样（可移植，无 `path` 依赖）；只在远程副本上加了 `[[lean_lib]]`
（原 lakefile 的 `defaultTargets` 没有对应 target 声明）与 mathlib 的 `path` require：

```bash
# 1) 从仓库根目录上传（/work 是 rclone FUSE，作为暂存副本）
scp -r verify/lean dev-lean:/work/bucket-sync-lean/

# 2) 远程副本（build 目录在 /tmp；/work 无 symlink 支持，见 §6）
scp -r verify/lean dev-lean:/tmp/bslean/          # → /tmp/bslean/lean
cd /tmp/bslean/lean
cat > lakefile.toml <<'EOF'
name = "bucket_sync_verify"
defaultTargets = ["BucketSync"]
srcDir = "."

[[lean_lib]]
name = "BucketSync"

[[require]]
name = "mathlib"
path = "/workspace/mathlib4"
EOF
printf 'leanprover/lean4:v4.37.0-rc1\n' > lean-toolchain   # 仓库 lean-toolchain 是 v4.37.0，远程只装了 rc1
cp /workspace/mathlib4/lake-manifest.json .
mkdir -p .lake/packages
for d in /workspace/mathlib4/.lake/packages/*; do ln -sfn "$d" ".lake/packages/$(basename "$d")"; done
~/.elan/bin/lake update mathlib      # 离线：manifest 已列全部依赖，仅补 mathlib path 条目

# 3) 干净全量构建
rm -rf .lake/build
time ~/.elan/bin/lake build
```

**实际输出**（`/tmp/build-final.log`，退出码 0，`error` 行数 0）：

```
⚠ [18303/18313] Built BucketSync.Selection (7.6s)
⚠ [18305/18313] Built BucketSync.StateMachine (7.6s)
⚠ [18307/18313] Built BucketSync.Remote (7.7s)
⚠ [18309/18313] Built BucketSync.Extract (7.8s)
⚠ [18311/18313] Built BucketSync (3.2s)
Build completed successfully (18313 jobs).

real    0m48.652s
user    1m13.118s
sys     0m29.577s
```

并行度：`pgrep -c -f "bin/lean"` 采样到 **4 个并发 lean 进程**（= 4 个待编模块，
即该工程的最大并行度），`user 1m13s` vs `real 48.7s`。

**关于 `-j 10`**：本机 Lake 是 `5.0.0-src+0b77e12`（Lean 4.37.0-rc1 自带），
**不接受**任何线程数选项：

```
$ ~/.elan/bin/lake build -j 10
error: unknown short option '-j'
$ ~/.elan/bin/lake build --jobs 10
error: unknown long option '--jobs'
$ ~/.elan/bin/lake --help | grep -i jobs
  --fail-fast           stop scheduling new build jobs after the first required failure
```

因此无法显式指定 10 核；Lake 按待编模块自动并发（本例 4 个模块 → 4 路），
上面已给出实测并发数与耗时。

**`sorry` 检查**：`grep -rn "sorry\|admit\|axiom" verify/lean/BucketSync/{Extract,Remote}.lean`
无匹配；构建 0 error。

## 5. 模型 vs 代码——差异与说明

| # | 位置 | 说明 |
|---|---|---|
| D1 | `SwapDirectories` | 非 Linux 平台无 `RENAME_EXCHANGE` ⇒ 已有 target 永不发布（返回错误）。模型归入 `publishFail`；这是可用性而非安全性差异。 |
| D2 | `CopyTargetTree` | 拒绝 target 内的符号链接/非普通文件；模型不建模该检查，但把它视为"发布失败、target 不变"。 |
| D3 | `ArchiveExtractor::Feed` 返回 false | 失败可能在任意时刻出现，模型用 `fail`/`garbage` 覆盖；`Feed` 内部缓冲/阻塞语义未建模。 |
| D4 | `DownloadWork` 的 skip 路径 | target 已存在且 sha/state 匹配时直接跳过（不重新发布）。模型里这等价于"不发布、target 不变"，已由 `target_only_after_finish` 覆盖。 |
| D5 | `Run()` 的 `error` 字符串 | 模型只关心状态；错误分类（retryable / unrecoverable）不影响所证契约。 |
| D6 | remote 计划去重 | `DeduplicateFilenames` 把重名改成 `name-2.ext`；模型只要求"计划目标唯一"，改名策略不入模型。 |

## 6. 为什么 `/work` 不作为构建目录

`/work` 是 `s3:dev-lean`（`fuse.rclone`）挂载：`ln -s` 报 `Input/output error`、
`git` 在包目录上报 `detected dubious ownership`、Lake 无法 materialize 依赖；一次
`lake build` 在 30 分钟后被杀（写 olean 走 FUSE 极慢）。因此源码副本放在
`/work/bucket-sync-lean/`（按任务要求上传），**构建在 `/tmp/bslean/lean`**（同一台
远程机、同一个 `/workspace/mathlib4`）完成。仓库本身未被远程修改。

## 7. 复现要点

- 模型自带非空性见证（`run_example`、`single_item_publishes`），不是空模型。
- 逐条保持性（`inv_step_*`）+ `ReflTransGen` 归纳（`rt_inv`/`reachable_inv`）保证
  结论对**任意有限运行**成立，而不只是单步。
