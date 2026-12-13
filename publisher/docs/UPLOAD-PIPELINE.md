# Publisher 上传管线与存储服务层设计

范围：`publisher/` 的上传路径——端口、能力探测、计划、状态机、续传、两层校验、重试、并发、
暂停/取消、错误文案、可观测性、下载端契约、测试。不做 WebDAV、非 S3 语义后端、跨进程
共享 upload_id、SDK 自带透明重试（§7）、把 multipart composite checksum 当整文件 SHA-256。
层边界（硬约束）：`application/`、`domain/` 不 import boto3/botocore，boto3 只在
`infrastructure/storage/s3_boto3.py`；`UploadEngine` 纯 Python，唯一出边是 `ObjectStorage`
端口 + `ProgressSink`，无 GUI/无 Qt 也能跑完整状态机。

## 1. 端口 `ObjectStorage`

```python
Sha256    = NewType("Sha256", str)      # 小写 64 位十六进制；base64 只在适配器内转换
ObjectKey = NewType("ObjectKey", str)   # 桶内 raw key，不做 URL 编码

class ByteSource(Protocol):
    size: int
    def open(self, offset: int, length: int) -> BinaryIO: ...

class ChecksumLevel(StrEnum):           # 全库唯一枚举；objects.checksum_level 同值
    NONE = "none"; FULL_OBJECT = "full_object"; COMPOSITE = "composite"; LOCAL_ONLY = "local_only"

class RemoteObjectMeta(NamedTuple):     # 端口 DTO（`objects` 行在端口侧投影，不含 profile_id/last_seen_at）
    key: ObjectKey
    size: int
    etag: str | None
    sha256: Sha256 | None        # 仅当服务端返回 full-object checksum 时非空
    checksum_level: ChecksumLevel
    content_type: str | None
    last_modified: datetime | None

class RemotePart(NamedTuple):           # 端口 DTO；与 upload_parts 行同义
    part_number: int             # 1-based，连续
    etag: str | None
    checksum_sha256: Sha256 | None
    size: int

class PartPage(NamedTuple):             # ListParts 一页
    parts: tuple[RemotePart, ...]
    is_truncated: bool
    next_marker: str | None

class ObjectStorage(Protocol):
    def probe(self) -> StorageCapabilities: ...
    def head_or_none(self, key: ObjectKey) -> RemoteObjectMeta | None: ...  # 只做远端 HeadObject（Class B），不查 catalog
    def list(self, prefix: str = "", after: str | None = None,
             limit: int = 1000) -> list[RemoteObjectMeta]: ...
    def put_object(self, key: ObjectKey, src: ByteSource, *, length: int,
                   sha256: Sha256 | None, content_type: str) -> RemoteObjectMeta: ...
    def create_multipart(self, key: ObjectKey, *, content_type: str,
                         checksum: bool) -> str: ...                    # 返回 upload_id
    def upload_part(self, key: ObjectKey, upload_id: str, part_number: int,
                    src: ByteSource, *, length: int,
                    sha256: Sha256 | None) -> RemotePart: ...
    def list_parts(self, key: ObjectKey, upload_id: str,
                   marker: str | None = None) -> PartPage: ...          # 单次最多 1000，循环取完
    def complete(self, key: ObjectKey, upload_id: str,
                 parts: Sequence[RemotePart]) -> RemoteObjectMeta: ...
    def abort(self, key: ObjectKey, upload_id: str) -> None: ...
```

> **签名唯一性**（R-02）：本块是 `ObjectStorage` 的**唯一签名**，[PLUGIN-CONTRACT.md](PLUGIN-CONTRACT.md) §2.2/§14 必须逐字一致；冻结前加签名快照测试（`inspect.signature` 比对），任何一侧改名/改参数即 CI 红。

语义与取舍：

- **`head_or_none` 只做远端 Head**（R2-13）：它永远发 `HeadObject`（Class B），**不查本地 catalog、不读 `objects`、不替调用方决定“要不要打网络”**。`catalog.feature` 要求“未变化对象不产生远端查询”，该判断是 **application 的职责**：`PublishService.plan` 读 `objects`（size/sha/drift 一致 → `skip_cached`），只有显式刷新与上传后的 `head` 复核才调这个端口方法。按 profile/key 的缓存命中与否留在 `objects` 表，端口这一层没有“目录优先”的捷径可走。
- **`ByteSource` 而不是 `IO[bytes]`**：PutObject/UploadPart 重试需要**新的**文件句柄，传一个
  已消费的流等于第二把重试必然发空 body；`open(offset, length)` 让适配器每次尝试自己开窗口，
  也让 `FaultyStorage` 能在不改引擎的前提下截断流。
- **`list(...)`** 只用于“刷新远端状态”和诊断，上传路径**不列桶**（不先 List 整个桶）。
- **`list_parts(..., marker)` 必须分页**（R-12）：S3 单次最多返回 1000 项并带 `IsTruncated`/`NextPartNumberMarker`，
  端口用 `PartPage(parts, is_truncated, next_marker)` 表达；`resume_one` 循环取完，绝不把“第一页没有”当成“远端没有”。
  10000 片对象若只读第一页，会把已上传的 9000 片判成缺失并重传——这是“只补失败分片”承诺最坏的反例。
- **`complete(parts)` 显式传 parts**：引擎是唯一知道编号/ETag/checksum 的地方，端口不替调用
  方猜顺序，`InvalidPartOrder` 必须能被引擎归因。

异常约定（端口层统一，适配器负责把 `ClientError` 的 `Code` 映射过来，不允许 botocore
类型泄漏到上层）：

| 异常 | 含义 | 可重试 |
|---|---|---|
| `StorageUnavailable` | 连接失败/超时/5xx/限流 | 是（§7） |
| `RateLimited` | `SlowDown`/`Throttling`，可能带 `retry_after` | 是，按提示等待 |
| `AuthError` | 401/403、签名错、token 过期、时钟偏移 | 否，致命 |
| `BucketNotFound` / `ObjectNotFound` | 404 | 否（`ObjectNotFound` 在 head 中返回 `None`） |
| `NoSuchUpload` | upload_id 不存在/已过期/已 complete | 否，触发重建 |
| `InvalidPart` / `InvalidPartOrder` | Complete 时 part 对不上 | 否，先对账再试一次 |
| `ChecksumMismatch` | `BadDigest`/`XAmzContentSHA256Mismatch` | 一次（可能是本地文件变了） |
| `TooManyParts` / `EntityTooLarge` | 计划越界 | 否，计划层错误 |
| `UnsupportedCapability` | 后端拒绝 `ChecksumAlgorithm`/`ChecksumSHA256` | 否，降级重试一次 |

`StorageCapabilities` 是**领域值对象**，落库时拆成强 schema 列：`profile_capabilities` 一行（每 profile 一行，原地替换）
+ `profile_capability_degraded` 若干子行（降级码是重复组）。**没有 JSON 列**：不序列化成 `profiles.capabilities`，也不在
`profiles` 上留 `s3_standard`——`profiles` 只存身份/路由，探测结果全部归 `profile_capabilities`（`schema/pgdesign/schema.toml`
是唯一 DDL 源）。

| 字段 | 落库位置 | 说明 |
|---|---|---|
| `s3_standard` | `profile_capabilities.s3_standard` | 通过最小 multipart + 标准错误码探测；false 则**拒绝保存该 profile 为可用**（不写 `profiles`，`profiles` 无此列） |
| `sha256_single_put` | `profile_capabilities.sha256_single_put` | PutObject 接受 `ChecksumSHA256` 且服务端比对 |
| `sha256_multipart_part` | `profile_capabilities.sha256_multipart_part` | Create 接受 `ChecksumAlgorithm=SHA256` 且 UploadPart 接受逐片 checksum |
| `multipart` | `profile_capabilities.multipart` | CreateMultipartUpload 可用 |
| `path_style` | `profiles.path_style` | 这是**桶路由参数**（实体列），不是探测结果；探测只确认“按该参数能工作”，不把它当缓存写回 |
| `degraded_reasons` | `profile_capability_degraded(profile_id, code)` | 一行一个码：`checksum_multipart_unsupported` / `checksum_single_put_unsupported` / `probe_unavailable` / `probe_partial` / `probe_list_parts_missing` |
| `probed_at` / `probe_version` | `profile_capabilities.probed_at` / `.probe_version` | 缓存失效判断；探测算法变更时 `probe_version` 自增强制重测 |

读取时缺行或类型不符 → 视为 `probe_unavailable`，重新探测；**不把任意宽松数据当能力**（否则“保存时硬拒绝”没有依据）。
探测**失败**不产生行：失败原因只进日志与 `JobFinished`，表里没有 `last_error` 列（§10）。

## 2. 能力探测

探测分三层，成本递增，默认只跑 Tier 1：

| 层 | 动作 | Class A | 触发时机 |
|---|---|---|---|
| Tier 0 | `HeadBucket` + `GetBucketLocation`（可选） | 0（Class B） | **只在“测试连接 / 上传前”触发**；启动只读本地已有探测结果（`profile_capabilities` 的 `probed_at` 与各 flag + `profile_capability_degraded`，零网络），缓存有效期来自 `config.toml [probe]` |
| Tier 1 | `CreateMultipartUpload(ChecksumAlgorithm=SHA256)` → `ListParts`（应返回空页）→ `Abort`；`PutObject(0 B, ChecksumSHA256)` → `DeleteObject` | 2（`ListParts` 实际按 Class B 计费） | profile 首次保存、缓存过期、“重新测试” |
| Tier 2 | Tier 1 + 上传一个 **5 MiB** part（带 `ChecksumSHA256`）后 `Abort` | 3 | 用户显式“深度测试”；或真实 multipart 上传首次遇到 checksum 报错时自动升级一次 |

Tier 1 里那次 `Create → ListParts → Abort` 是**专门为发现“没有 ListParts”的兼容后端**而加的（R-15）：不调用 ListParts
就声称能探测出该能力，等于把最危险的兼容性判断留到第一次续传。代价是一个 Class B 请求，Class A 计数不变。

为什么不用 0 字节 part：S3 接受 0 字节 part（`EntityTooSmall` 只在 Complete 报），它既证明
不了 5 MiB 路径也验证不了 composite，只换来假阳性；5 MiB 是非末片硬下限，传这一片才真正走完
“分片 + 逐片 checksum”的服务端路径，代价是 5 MiB 上行 + 1 个 Class A。默认不跑 Tier 2 同理：
2 秒 + 5 MiB 放在“保存桶配置”里不划算，真实上传的 checksum 报错足以触发升级。

**探测失败不等于拒绝上传**：

- 网络失败 → `degraded_reasons += probe_unavailable`，按“假定具备 S3 标准能力”继续，失败
  缓存 1 小时，下次上传前再探。理由：连不上时禁用上传只会把可重试的网络问题变成永久拒绝。
- `s3_standard=false`（`NotImplemented`、Create/Complete 不可用）才是硬拒绝：不允许保存 profile，
  文案见 §10 `upload.err.not_s3_standard`。
- **`ListParts` 不可用** → 不硬拒，标 `degraded_reasons += ("probe_list_parts_missing",)`：上传与单 put 仍可用，
  但续传对账降级为“按本地 journal 续传 + Complete 前 head 判活”，UI 显示“该后端不支持断点对账”（R-15）。
- `sha256_multipart_part=false` → 降级：Create 不带 `ChecksumAlgorithm`、UploadPart 不带
  `ChecksumSHA256`、Complete 只提交 ETag；对象 `checksum_level=local_only`，UI 显示“未做
  服务端内容校验”，本地整文件 SHA-256 照常写入 `sync_map.toml`。
- 探测结果的落点是**实体**，不是 k-v：成功 → `profile_capabilities` 一行（`probe_version`/`probed_at`/各 flag，
  原地替换）+ `profile_capability_degraded` 子行（降级码，重复组）；`s3_standard=false` 的记录使它无法保存为可用
  profile。**失败不落库**：失败原因（`error_code` + S3 原文）只进 `JobFinished` 事件、日志与诊断包，库里没有
  `last_error` 列。
- 缓存键 `(profile_id, endpoint, bucket, region, path_style, probe_version)`，改 endpoint 或
  region 立即失效（不串旧 upload_id）；成功缓存 7 天、失败 1 小时，两个时长来自
  `config.toml [probe] cache_success`/`cache_failure`（缺键取附录 A 默认值），**不读任何设置表**。

## 3. 上传计划

所有阈值（`single_put_threshold`、`part_size`、`max_parts`、并发、重试与超时、`session_ttl`）来自
`data_dir/config.toml [upload]`，缺键取附录 A 默认值；**不读设置表、不读 sqlite**，也不允许第二处默认值。

```text
size == 0                      → single PUT（1 个 Class A，checksum 为 SHA256("")）
0 < size <= 48 MiB             → single PUT（1 个 Class A；失败整对象重传）
48 MiB < size <= 5 GiB         → multipart
5 GiB < size <= 5 TiB          → multipart（强制）
size > 5 TiB                   → 拒绝：ENTITY_TOO_LARGE
```

**单 PUT 不落 journal**（R-31）：`size <= single_put_threshold`（含 0 字节）走一次 `PutObject`，不建
`upload_sessions`/`upload_parts` 行，因此**崩溃后没有断点，整对象重传**。写序固定为：开始前把
`objects.state` 置 `pending`（无 session 行）→ 成功后单事务 `uploaded`；启动对账发现 `state='pending'`
且没有任何 session 的 key → 视为 `failed`，下次发布整对象重传。切桶检查不能只看 session：必须同时查
`JobRegistry` 的 running jobs（单 PUT 在跑时也在里面）。

part size：

```python
MiB = 1024 * 1024
part_size = round_up_to_mib(max(cfg.part_size, ceil_div(size, 9000), 5 * MiB))
part_size = min(part_size, 5120 * MiB)          # S3 单片上限 5 GiB
part_count = ceil_div(size, part_size)          # 必须 <= 10000，否则拒绝
```

- 除数用 9000 而非 10000：留 10% 余量，用户把 part_size 配小也不至于立刻撞上限；代价是极端
  大文件多几 MiB。
- 向上取整到 MiB：让日志/UI/property test 可读；代价是最多浪费 1 MiB 的分片（对 2 GiB 无感）。
- **part 编号从 1 连续**、不允许空洞：缺号会让 composite checksum 的 Complete 失败。
- `size % part_size == 0` 时**不**追加 0 字节末片（末片 == part_size 合法）；末片可 < 5 MiB，
  非末片必须 >= 5 MiB，由构造函数断言。

`PartPlan`：

```python
@dataclass(frozen=True)
class PlannedPart:
    part_number: int
    offset: int
    length: int
    sha256: Sha256        # 预处理阶段一次算好，见 §6

@dataclass(frozen=True)
class PartPlan:
    key: ObjectKey
    size: int
    whole_sha256: Sha256
    mode: Literal["single", "multipart"]
    part_size: int
    parts: tuple[PlannedPart, ...]
    estimated_class_a: int        # single:1；multipart:n+2；续传再 +1
    part_digests_ready: bool      # 预处理完成
```

预处理（§6）一次顺序读完整文件，同时产出 `whole_sha256` 与每个 part 的摘要，存入
`upload_parts`（`state='planned'`）。这样续传/重试**不需要为了算校验和再读一遍盘**，
代价是先花一次全文件读取才开始发第一个字节（SSD 上 2 GB ≈ 1–2 s；网络盘上更慢，但
那种情况下重算更贵）。

## 4. 状态机

job 级（`UploadJob.state`）：

```text
             plan()                enqueue()            worker 取到
   [ ] ───────────────▶ planned ──────────▶ queued ──────────▶ running
                          ▲                    │                 │  │  │
                          │                    │ 取消            │  │  └─ 全部 part 确认 ─▶ verifying
                          │                    ▼                 │  │                         │
                          │               canceled ◀────────────┘  │ 暂停（等在途归零）       │
                          │                    ▲                    ▼                         ▼
                          │                    └──────────────  paused ──继续──▶ running   completed
                          │                                         │
                     replan（文件变化 /     failed ◀──── 重试预算耗尽 / 不可重试错误
                      upload_id 过期）         │
                          └────────────────────┘ 用户重试（复用断点）
```

转移触发者：

| 转移 | 触发者 | 说明 |
|---|---|---|
| `→ planned` | `UploadEngine.plan()` | 预处理算完摘要；此时才有 Class A 估算 |
| `planned → queued` | 用户点“发布”/“重试”，或批次调度器 | 同批次内同一 `(profile,key)` 的多个条目**合并到一个 job**（`entry_ids` 列表）；只有“新批次 vs 正在跑的 job”才拒绝（`publish.feature` 重复点击） |
| `queued → running` | 执行器取任务 | 先做 `resume_one()`（§5），再开始发 part |
| `running → paused` | 用户“暂停”/退出安全点 | 只停止调度新 part；在途 part 跑完并落库 |
| `paused → running` | 用户“继续” | 不清断点，不重算摘要 |
| `running → verifying` | 全部 part 已确认 | 调 Complete + Head 复核 |
| `verifying → completed` | 校验通过 | 写 `objects.state=uploaded`，删 session 行 |
| `* → failed` | 不可重试错误或熔断 | 保留 upload_id 与已确认 part；条目 `failed`，不入清单 |
| `planned/queued/running/paused → canceled` | 用户“取消” | 保留断点（默认），见 §9 |
| `failed → queued` | 用户“重试” | 复用 session，只补缺失 part |
| `* → planned`（replan） | 本地 sha 变化 / `NoSuchUpload` | 本地 sha 变化 → 旧 session 标 **`aborted`** 并清 parts 行（断点永远续不上）；`NoSuchUpload` → 标 **`expired`** 并清 parts 行（R2-07） |

session 级（`upload_sessions.state`）：`pending`（remote 已创建、0 part 确认）→ `uploading` →
`completing` → `completed`；旁支 `aborted`（用户清理断点，或本地文件已变导致断点永远续不上）、
`expired`（TTL 到期或 `NoSuchUpload`）。`expired` 是**会话**状态不是 job 终态：job 会 replan 后重开一个新 session。

journal 表（与 DOMAIN-MODEL.md 逐字一致，不新增列；需要新字段走 migration）：

| 表 | 列 |
|---|---|
| `upload_sessions` | `id, profile_id, key, size, sha256, upload_id, part_size, state, attempts, created_at, updated_at` |
| `upload_parts` | `session_id, part_number, etag, checksum_sha256, size, state, updated_at`，PK `(session_id, part_number)` |

`upload_parts.state`：`planned`（摘要已算未传）/ `uploading`（请求在途）/ `uploaded`（有 ETag
且已提交事务）/ `failed`（最后一次失败）/ `unknown`（请求返回与提交之间崩溃，交给
`list_parts` 裁决）。`part_count`、`mode`、`estimated_class_a` 由 `size/part_size` 推导，不落库。

## 5. 跨重启续传

启动时（以及每个 job 开始前）扫描 `upload_sessions.state IN ('pending','uploading','completing')`，
逐条对账。核心原则：**远端 `list_parts` 是唯一真相，本地 journal 只是缓存**。

```python
def resume_one(job, store, db) -> Job:
    s = db.session(job.session_id)
    o = db.object(s.profile_id, s.key)

    # 0) 分片大小以 session.part_size 为准（R-12/§3 缺口）：当前配置不同也不改已确认分片的边界；
    #    若本地文件 size/sha 已变导致必须 replan，则按当前配置重新计划（旧 session 标 aborted）
    # 1) 本地文件身份校验：size 必比，sha 只在 size/mtime 变化时重算
    if o.size != s.size or file_identity_changed(o):
        if recompute_sha256(o.path) != s.sha256:
            db.set_session_state(s.id, "aborted")       # 旧断点永远续不上 → 自动收尾，非 expired
            db.drop_parts(s.id)
            store.abort_safely(s.key, s.upload_id)      # 失败忽略
            return replan(job)                          # 新 upload_id

    # 2) 远端对账，+1 Class A（ListParts 实际按 Class B 计费）；必须循环取完所有页
    try:
        remote, marker = {}, None
        while True:
            page = store.list_parts(s.key, s.upload_id, marker)
            remote.update({p.part_number: p for p in page.parts})
            if not page.is_truncated or page.next_marker is None:
                break
            marker = page.next_marker
    except NoSuchUpload:
        db.set_session_state(s.id, "expired")
        db.drop_parts(s.id)
        return replan(job, keep_sha=True)               # 不重算整文件摘要

    # 3) 逐 part 匹配：编号命中 + 长度一致 + checksum 一致（无 checksum 时退回 ETag）
    expected = {p.part_number: p for p in db.parts(s.id)}
    confirmed = set()
    for n, rp in remote.items():
        ep = expected.get(n)
        if ep is None or rp.size != ep.size:
            continue                                    # 计划外/长度不符：忽略
        if rp.checksum_sha256 and ep.checksum_sha256:
            if rp.checksum_sha256 != ep.checksum_sha256:
                continue
        elif rp.etag and ep.etag and rp.etag != ep.etag:
            continue
        confirmed.add(n)
        db.upsert_part(s.id, n, etag=rp.etag,
                       checksum=rp.checksum_sha256 or ep.checksum_sha256,
                       size=rp.size, state="uploaded")

    # 4) 其余（含 uploading/unknown/failed/planned）一律回 planned 重传
    db.reset_parts_not_in(s.id, confirmed, state="planned")
    db.set_session_state(s.id, "uploading")
    return s
```

必须处理的四种“崩溃时最后一批 part 已上传但未记录”：

1. **响应已收、事务未提交**（最危险）：journal 里是 `uploading`。`list_parts` 会看到该
   part 且 checksum/长度匹配 → 直接判 `uploaded`，不重传。写库顺序固定为“收到响应 →
   立即单事务写 etag → 释放信号量”，把窗口压到微秒级，但即使崩溃也不丢数据。
2. **请求已发出、响应丢失**：远端可能成功也可能没有。同样由 `list_parts` 裁决；本地
   不做任何“猜测成功”。代价是每次崩溃后固定多 1 个 Class A（`list_parts`）。
3. **Complete 已成功、进程崩溃**：session 仍是 `completing`，远端 upload_id 已消失。
   恢复时**先 `head_object`**：对象存在且 size 匹配（single PUT 时还要 sha 匹配）→
   直接判 `completed`，不再调 Complete；否则再 Complete，并对 `NoSuchUpload` 再 head
   一次兜底（Complete 幂等性在 S3 上不成立，必须靠 head 判活）。
4. **同一 key 被重新 plan 而旧 session 未收尾**（R2-07）：replan 前必须按分支收尾再 drop parts——
   本地 sha 变化 → `UPDATE upload_sessions SET state='aborted' WHERE key=? AND state IN (...)`；
   `NoSuchUpload`/TTL 到期 → `state='expired'`。**`expired` 只用于 TTL 到期与 `NoSuchUpload`**，
   本地文件变化一律 `aborted`，否则 resume 会拿两个 upload_id 互相打架，且 `expired` 的含义被稀释。

`upload_id` 生命周期：

- 服务端可能因桶生命周期规则（`AbortIncompleteMultipartUpload`，常见 1/7/30 天）清理
  未完成 multipart；客户端不依赖 upload_id 永存，`NoSuchUpload` 是正常路径而非故障。
- 本地 TTL：`session_age > 7 天` 的 session 在启动时标 `expired` 并提示“有 N 个过期断点
  可清理”，但**不自动 abort**（abort 免费却不可逆，用户可能还想留证据/继续）。
- 切换 profile（endpoint/bucket/region 变化）时，该 profile 的 session **原样保留**，只停止“自动续传旧桶”：
  用户切回旧 profile 时断点仍可续（`publish.feature` 只要求“不把旧桶 upload_id 用于新桶”，profile_id 列已经保证）。
  **不标 `expired`、不 abort**——`expired` 只用于 TTL 到期与 `NoSuchUpload`（R-08）。
- 单 PUT 不建 session：崩溃后没有断点，整对象重传；切桶检查另查 `JobRegistry` 的 running job（§3、ARCH §5.5）。

## 6. 校验流程

两层，互不替代：

| 层 | 产物 | 谁来验 | 能证明什么 |
|---|---|---|---|
| 传输层 | `x-amz-checksum-sha256`（单 PUT 整对象 / 逐 part） | 服务端 | 网络与请求体没有损坏/错位 |
| 落盘层 | `sync_map.toml` 的 `sha256`（整文件） | 下载端 | 桶内对象就是作者的那份文件 |

本地整文件 SHA-256：

- 时机：`plan()` 预处理阶段顺序读 128 KiB 缓冲、`hashlib.sha256` 流式更新，同一趟用
  `memoryview` 切片（不复制）喂每个 part 的 hasher。
- 缓存键 `(path, size, mtime_ns)`，命中即复用（`catalog.feature`）；强制重算：size/mtime
  变、缓存值与条目 sha 不一致、上传后 `mtime_ns` 又变（判 stale → replan）、用户点“重新
  计算摘要”。
- 读失败（权限/被占用）→ `job.failed` + `upload.err.file_read`，不降级成“跳过校验”。
- 哈希与上传必须锁同一份文件快照：预处理记 `(size, mtime_ns)`，发送前再比一次，不一致
  立即放弃，绝不把 A 文件的 sha 配 B 文件的内容写进清单。

单 PUT：`PutObject(..., ChecksumSHA256=b64(whole))`，**显式**不依赖 botocore 的默认 CRC32；
服务端不匹配回 `BadDigest`/`XAmzContentSHA256Mismatch` → 传输失败。

multipart：`CreateMultipartUpload(ChecksumAlgorithm="SHA256")`（能力缺失则不带）→ 每片
`UploadPart(..., ChecksumSHA256=b64(part_digest))` → `CompleteMultipartUpload(Parts=
[(PartNumber, ETag, ChecksumSHA256), ...])`，顺序必须 1..n 连续。最终对象 checksum 是
**composite**：`b64(sha256(concat(raw_part_digest_1..n))) + "-n"`，与整文件 SHA-256 不同，
**任何情况下不得写入 `sync_map.toml`，也不得显示为“文件 SHA”**（不把 multipart ETag 当 SHA-256）。

Complete 之后的确认（能查则查）：

```python
def verify(job, store, resp):
    head = store.head_or_none(job.key)                # Class B，1 次（只做远端 Head，不查 catalog）
    if head is None or head.size != job.size:
        raise ChecksumMismatch("size")
    if head.checksum_level is ChecksumLevel.FULL_OBJECT and head.sha256:
        if head.sha256 != job.plan.whole_sha256: raise ChecksumMismatch("sha256")
        job.checksum_level = ChecksumLevel.FULL_OBJECT
    elif head.checksum_level is ChecksumLevel.COMPOSITE:
        if head.sha256 != composite_of(job.parts): raise ChecksumMismatch("composite")
        job.checksum_level = ChecksumLevel.COMPOSITE
    else:
        job.checksum_level = ChecksumLevel.LOCAL_ONLY  # 后端不回 checksum，记录已知边界
```

- `head_object` 带 `ChecksumMode="ENABLED"` 才回 checksum；后端忽略该参数时不报错，
  只是没有字段 → 走 `local_only`，日志记 `checksum_level=local_only`，UI 对象详情显示
  校验级别，不对外声称“已做服务端整文件校验”。
- 校验失败 → `objects.state='corrupt'`、job `failed`、**不写清单、不自动删远端对象**
  （`upload.feature` 校验失败场景），提示“刷新远端 / 重新上传”。

## 7. 重试策略

botocore 自带重试**关闭**：`Config(retries={"total_max_attempts": 1, "mode": "standard"})`。
理由：SDK 重试会让 Class A 计数、在途信号量、日志 attempt 全部失真，而 UI 明明白白
显示请求数和“重试只补失败分片”；重试必须是引擎的单一职责。

| S3 错误码 / 异常 | 端口异常 | 自动重试 | 每 part 上限 | 备注 |
|---|---|---|---|---|
| `SlowDown` (503) | `RateLimited` | 是 | 4 | 优先用 `Retry-After` |
| `Throttling`/`RequestLimitExceeded`/`TooManyRequests` | `RateLimited` | 是 | 4 | 退避基数 ×2 |
| `InternalError`/`ServiceUnavailable`/`BadGateway`/`GatewayTimeout` (5xx) | `StorageUnavailable` | 是 | 4 | |
| `RequestTimeout` (400) | `StorageUnavailable` | 是 | 4 | 不是请求格式错 |
| `ConnectTimeoutError`/`ReadTimeoutError`/`EndpointConnectionError`/`ProtocolError` | `StorageUnavailable` | 是 | 4 | 断网、DNS、TLS |
| `NoSuchUpload` | `NoSuchUpload` | 否 | — | 会话重建（§5），不是失败终态 |
| `InvalidPart`/`InvalidPartOrder` | `InvalidPart` | 一次 | 1 | 先 `list_parts` 对账再 Complete 一次 |
| `BadDigest`/`XAmzContentSHA256Mismatch` | `ChecksumMismatch` | 一次 | 2 | 可能是本地文件变了；重算后仍错 → corrupt |
| `EntityTooSmall` | `InvalidPart` | 否 | — | 计划 bug（末片判断错），上报告警 |
| `EntityTooLarge`/`InvalidPartNumber` | `TooManyParts` | 否 | — | 计划层拒绝 |
| `AccessDenied`/`SignatureDoesNotMatch`/`InvalidAccessKeyId`/`ExpiredToken`/`TokenRefreshRequired` | `AuthError` | 否 | — | 致命，立即停 job 与批次 |
| `RequestTimeTooSkewed` | `AuthError` | 否 | — | 系统时钟偏差，提示校准 |
| `NoSuchBucket` | `BucketNotFound` | 否 | — | 配置错 |
| `PermanentRedirect`/`AuthorizationHeaderMalformed` | `AuthError` | 否 | — | region 不匹配 |
| `KMS.*`/`InvalidEncryptionAlgorithmError` | `StorageUnavailable` | 否 | — | 服务端加密配置问题 |
| `NotImplemented`/`InvalidRequest`（checksum 相关） | `UnsupportedCapability` | 一次（降级） | 1 | 关 checksum 重发，能力标 degraded |

退避：`base = min(20 s, 0.5 s × 2^(attempt-1))`，`delay = base/2 + U(0, base/2)`（equal jitter）。
不用 full jitter：4 次重试可能全落在 1 秒内，等于没退避；equal jitter 至少等 `base/2`，代价是
平均多等 25%。`Retry-After`（秒或 HTTP-date）解析后 `delay = max(delay, clamp(retry_after, 1 s, 60 s))`。

熔断（job 级，防止 10k part 在坏网络里各试 4 次）：每个 part 最多 4 次尝试（1+3）；连续 5 个
part 最终失败且期间无任何成功 → 整 job `failed`（`upload.err.retry_exhausted`），不再把剩下
上千个 part 挨个试；单 job 累计重试 > 50 次同样熔断。熔断保留断点，重试从失败 part 继续；
连续两次熔断且错误码相同 → 建议检查网络/凭据而不是继续重试。

## 8. 并发与线程模型

两个并发上限（`max_concurrent_jobs`、`max_parts_in_flight`）与全部超时/重试预算来自 `data_dir/config.toml [upload]`
（缺键取附录 A 默认值），**不读设置表、不读 sqlite**；参数改动只对**下一个 job / 下一次 replan** 生效，进行中的
job 不改参数（续传以 `session.part_size` 为准，§5）。

```text
GUI 主线程                    UploadEngine（纯 Python）               part executor
┌──────────────┐  enqueue   ┌───────────────────────┐   submit    ┌───────────────┐
│ upload_view  │───────────▶│ scheduler（状态机/计划）│───────────▶│ N 个 worker   │
└──────▲───────┘            └───────┬───────────────┘             └──────┬────────┘
       │ JobProgress/JobFinished    │ ProgressSink ≤10 Hz（聚合）         │ 每线程 client
       └──── EventBus.publish ◀──────┴─────────────────────────────────────┘
                              （T-main 的 EventPump 每 50 ms 泵出，唯一事件通道）
```

- **引擎零 Qt 依赖**：`ProgressSink.on_progress/on_finished` 只是引擎的回调签名，由 application 适配成
  `EventBus.publish`；`T-main` 上的 `EventPump(QObject)` 用 `QTimer(50ms)` 泵队列并转成 Qt 信号给控制器/插件。
  **没有 `qt_bridge`**。pytest 用
  list 当 sink 就能断言全部事件，不需要 `pytest-qt`。
- 线程：`max_concurrent_jobs`（默认 1）个 job 线程跑调度/对账/Complete（被 `wait()` 阻塞时
  不占 part 线程）；`max_parts`（默认 4）个 part 线程跑网络调用。
- **全局在途信号量** `BoundedSemaphore(max_parts)` 才是真正上限（不是 `max_workers`）；多 job
  时每个 job 最多 `max(1, max_parts // active_jobs)` 个在途 part，避免 7 片的 job 饿死 2 片的。
- boto3 边界：client 与 `Session` 都不是线程安全对象，**每线程一个**（`threading.local()`
  懒建，凭据一次性读入不可变 dataclass）。`Config(max_pool_connections=max_parts+4,
  connect_timeout=10, read_timeout=read_timeout_for(part_size), tcp_keepalive=True,
  retries={"total_max_attempts":1})`；`read_timeout` 必须随分片大小变，公式为
  `read_timeout_for(part_size, floor=900) = max(900 s, part_size * 8 / 1 Mbps + 30 s)`（R-26）：
  583 MiB 分片在 1 Mbps 上约 4900 s，若沿用旧上限 900 s 会被判超时并引发重传风暴；固定 60 s 更糟。
  抽成纯函数后进 property test（随机 part_size 断言单调、≥ floor、可重算）。
- 内存：不把对象读进内存。part 线程用 `src.open(offset,length)` 拿窗口，botocore 流式读
  8–64 KiB，摘要预处理用固定 128 KiB 缓冲；峰值增量预算 `≤ max_parts×4 MiB + 64 MiB`
  （2 GB 地图 < 100 MiB），`tests/test_memory_budget.py` 用 `tracemalloc` 守门。
- 进度：part 完成时原子累加 `uploaded_bytes`；聚合线程每 100 ms 或每完成一个 part 发一次
  `JobProgress`（`uploaded_bytes`/`total_bytes`/`part_states`/`bytes_per_sec`/`class_a_estimate`），完成·失败·暂停立即强制发一次。
  节流在引擎侧，worker 不摸 Qt 对象。

## 9. 暂停 / 继续 / 取消 / 退出

- **暂停**：置 `job.pause_event`，不再提交新 part；在途 part 跑完、落库、释放信号量后 job
  进 `paused`（session 保持 `uploading`——session 是持久事实，job 是运行期概念）。暂停时
  **不**调 `list_parts`、不 abort；继续时按本地 `planned` 续跑，不重算摘要。`verifying`
  阶段不可暂停（只剩 1–2 个请求，UI 显示“收尾中”并禁用按钮）。
- **取消**：默认**保留** upload_id 与已确认 part（`upload.feature` 要求；取消多因选错文件/
  想稍后再传，abort 会把进度清零）。`cancel()` 只停新请求、等在途归零、job → `canceled`、
  条目回 `draft/failed`；UI 的“清理断点”= `AbortMultipartUpload`（免费）+ 删行 + 二次确认。
  仅两种例外自动 abort：断点已 `expired`，或本地 sha 变了导致断点永远续不上（留着只占存储费）。
- **退出**：`shutdown_event` → 停调度 → 等待在途归零；等待预算**以 [ARCHITECTURE.md](ARCHITECTURE.md) §6 为唯一
  定义**（`job_done.wait(3 s)` → `io_pool.waitForDone(3000)` → `aux_pool.waitForDone(2000)`，最坏 8 s，与本文件
  旧写的 5 s 统一）。已提交事务是 durable 的，杀进程安全，超时未返回的 part 保持 `uploading`，下次由 `list_parts`
  裁决（§5 第 1/2 条）。退出流程不新开 sqlite 事务、不弹确认框。
- **断点清理**：设置页“清理全部断点”逐 session abort 并删行，单条失败只记日志不阻塞其他。

## 10. 错误分类与文案

主文案只用 i18n 键，`ClientError` 原文（含 XML）只进“详情”和日志。规则：`error_code`
（S3 Code）→ 端口异常 → i18n 键 → 建议动作；未知码兜底 `upload.err.unknown`，把 code
以纯文本拼进详情（不渲染 XML）。

| 场景 | i18n 键 | 建议动作 |
|---|---|---|
| 限流 | `upload.err.slow_down` | 自动重试中，稍等 |
| 5xx/超时/断网 | `upload.err.network` | 检查网络/VPN/endpoint，重试 |
| 凭据无效/过期 | `upload.err.auth` | 检查 `BUCKET_ACCESS_KEY`/`.env` 来源 |
| 签名不匹配 | `upload.err.signature` | 检查 secret、region、path_style |
| 无写权限 | `upload.err.access_denied` | 桶策略/令牌权限不足，联系管理员 |
| 桶不存在 | `upload.err.bucket_missing` | 检查 bucket 名与 region |
| region 错 | `upload.err.wrong_region` | 换成服务商要求的 region |
| 时钟偏差 | `upload.err.clock_skew` | 校准系统时间 |
| upload_id 失效 | `upload.err.session_expired` | 自动重建，无需操作（**只表示 upload_id 过期**） |
| 临时令牌过期 | `credential.session_expired` | 与上一行区分：`BUCKET_SESSION_TOKEN` 到期（code `CRED_SESSION_EXPIRED`，error，params `profile_id`），需重新获取令牌；不自动刷新 |
| part 对不上 | `upload.err.invalid_part` | 自动对账后重试一次 |
| checksum 不符 | `upload.err.checksum` | 刷新/重传；对象已标 corrupt |
| 0 字节文件 | `upload.err.empty_file` | 发布层拒绝（code `UPLOAD_EMPTY_FILE`，gate=publish，params `key`，ADR-007/U1）；换文件或删除条目，引擎层允许单 PUT（S3 合法） |
| 文件读失败/被占用 | `upload.err.file_read` | 关闭占用程序后重试 |
| 文件在上传中变化 | `upload.err.file_changed` | 重新计划（旧断点作废） |
| 分量过大/片数过多 | `upload.err.too_large` | 调大 part size 或换存储 |
| 非 S3 后端 | `upload.err.not_s3_standard` | 只支持完整 S3 语义 |
| 重试预算耗尽 | `upload.err.retry_exhausted` | 检查网络后再重试 |
| 其他 | `upload.err.unknown` | 查看详情/诊断包 |

**失败详情只经两条通道**：`JobFinished(error_code, error_detail)` 事件（本次运行内 UI 直接用它渲染卡片与详情面板）与
文本日志 `data_dir/logs/publisher.log`（重启后回看）。**目录里没有 `entries.last_error` 这类列**，任何“把错误存起来以后
再查”的做法都不采纳——需要历史排障就打开日志或生成诊断包。

## 11. 可观测性

每个 job 的采集项（`JobProgress` 载荷，字段以 [DOMAIN-MODEL.md](DOMAIN-MODEL.md) §9 为准，同时进日志）：

| 指标 | 来源 |
|---|---|
| `uploaded_bytes` / `total_bytes` | 已确认 part 长度之和（只算 `uploaded`）；DOMAIN 载荷字段名 |
| `bytes_per_sec` / `eta_s`（日志/UI 派生） | 5 s EWMA，ETA 用剩余字节 / 速度，< 1 B/s 时显示“—” |
| `class_a_estimate` | **请求数估算（Class A 口径；`ListParts` 实际按 Class B 计费）**：create + upload_part + complete + (list_parts)，按兼容后端口径估算，不是账单明细 |
| `retries` / `consecutive_failures` | 熔断输入（仅日志，不广播） |
| `part_states` | 长度 n 的枚举数组（planned/uploading/uploaded/failed/paused），UI 条带直接用 |
| `in_flight` | 信号量当前占用数（仅诊断），用于确认“并发配置是否真的生效” |

日志（纯文本，stdlib `logging` + `RotatingFileHandler` → `data_dir/logs/publisher.log`，5 MiB × 3；**绝不写数据库，系统里
没有日志表**）每行 `key=value`，便于 grep：`ts level job_id session_id profile_id key part_number attempt bytes
duration_ms class_a error_code retry_after_s state`。上表的指标要么是**日志字段 / UI 派生值**，要么是 journal 的实体列
（`upload_parts.state`、`upload_sessions.attempts`/`state`），**没有任何一个是“日志表”**——日志绝不进 DB。脱敏：绝不记录
`Authorization`、签名、`X-Amz-Security-Token`、presigned URL query；endpoint 只记 host（去 userinfo）；key 可记，
`--redact` 时只留 basename；`.env` 只记来源不记内容。

诊断包 `diagnostics-<ts>.zip`：app/OS 版本、能力探测结果（诊断包内 JSON 文件，含时间与 `probe_version`）、最近 500 行日志、
活跃 session 摘要（`upload_id` 只留前 8 位）、脱敏后的 profile 配置、**脱敏后的 `config.toml`（上传阈值以此为准）
与 `plugins/state.toml`**、sqlite `user_version` 与行数统计（表集合恰好 8 张实体表）；不含对象内容与凭据。

## 12. 与下载端契约对齐

- `sync_map.toml` 的 `sha256` **永远是整文件 SHA-256**（`configs/sync_map.toml` 与
  `DOWNLOAD-INTEGRITY.md` 同语义，下载完成强校验，不匹配保留旧文件）；multipart 的
  composite checksum 只作传输层记录存进 `objects` 备注，不进清单。
- 顺序：上传 part → Complete → `head` 复核 → 单事务把 `objects.state` 与 `entries.status`
  一起置 `uploaded`（同 key 的 N 个条目一并置） → 批次结束**统一导出一次** `sync_map.toml`。任何一步失败，条目停在
  `failed`，绝不进清单，也不写 `sync = true`。
- 导出失败（磁盘满/文件占用）不回滚上传：对象仍有效、条目仍 `uploaded`，UI 提示“清单导出
  失败，可重新导出”，导出是幂等重算，重试不碰网络；反过来**绝不**在对象未确认前预写占位。
- 未完成/取消/失败的对象不出现在清单里；`objects` 保留断点信息。**`sync=true` 条目的导出条件是 `objects.state='uploaded'` 且 `sha256` 非空；`sync=false` 条目按 [DOMAIN-MODEL.md](DOMAIN-MODEL.md) §4.6 导出（允许从未上传，给 `EXPORT_NEVER_UPLOADED` warning）**——`publish.feature` 的“启用条目须已确认上传”要求只约束 `sync=true`，范围裁决写在 DOMAIN §4.6，不再引用任何被改写过的原句（R2-08）。
- 上传完成后本地文件又变：下次发布重算摘要并重传，旧清单条目不得复用旧 sha
  （`publish.feature`: 导出的 sha256 必须与实际上传文件一致）。

## 13. 测试策略

| 层 | 工具 | 覆盖 |
|---|---|---|
| 状态机/计划/退避 | 纯 pytest + `FaultyStorage` | 全部转移、熔断、退避序列（注入假 sleep）、`read_timeout_for` property |
| S3 协议流 | `moto` server mode（`ThreadedMotoServer`） | create/list_parts（含截断）/complete/abort 流程、`NoSuchUpload`、单 PUT 崩溃重传 |
| 真实 S3 兼容语义 | MinIO 容器（固定 tag） | part checksum、composite、path-style、5 MiB 下限 |
| 端到端 | MinIO + 真文件（1 MiB / 91 MiB / 300 MiB / 0 B） | 两遍读、断点续传、内存预算 |
| 属性测试 | `hypothesis` | part size 公式、边界 |

`FaultyStorage`：包一层 `ObjectStorage`，按 `(method, occurrence, action)` 规则注入——
`raise(SlowDown, Retry-After=2)` / `raise(EndpointConnectionError)` / `drop_after_body`（请求
已发、响应丢失）/ `wrong_checksum` / `truncate_part` / `403_once` / `delay(ms)`（制造暂停/取消
窗口）/ `no_checksum_field`（降级路径）。它是唯一需要 mock 的地方：引擎只认端口。

必测用例：

1. 第 2/7 片后“崩溃”（重建引擎实例），重启只补 5 片，`upload_id` 不变，`class_a` 只多 1；
2. 最后一片已上传但 journal 是 `uploading` → `list_parts` 后不重传；
3. Complete 成功后崩溃 → 重启用 `head` 判定完成，不重复 Complete；
4. `NoSuchUpload` → 重建 session，摘要不重算（断言 hashlib 调用次数）；
5. 单 part 连续 4 次 `SlowDown` → 该片失败、其余继续；再点重试只补该片；
6. 连续 5 片失败 → 熔断，剩余 part 不发请求；
7. checksum 不一致 → 对象 `corrupt`，清单不含该条，远端对象未被删；
8. 取消 → 断点保留、`list_parts` 仍可见；“清理断点”后 `NoSuchUpload`；
9. 暂停/取消时在途 part 不超过并发上限，恢复后不重传已完成片；
10. part size property：随机 `size ∈ [0, 5 TiB]` 断言 `sum(len)==size`、编号 1..n 连续、
    非末片 ≥ 5 MiB、`n ≤ 10000`、`part_size % MiB == 0`，且 0 字节与“恰好整数倍”不产生空末片。
11. **`list_parts` 分页**：`FaultyStorage` 对 3000 片对象按 1000 片截断返回 + 正确 `next_marker` →
    对账不漏片、不重传；再注入一次 `next_marker=None` 但 `is_truncated=True` 的畸形响应 → 报错不静默。
12. **分片大小变化后续传**：session 建时 48 MiB、当前配置改成 64 MiB → 仍按 `session.part_size` 对账；
    本地 sha 变了才 replan；
13. **单 PUT 崩溃**：写到一半杀进程 → 启动后无 session、`objects.state` 由 `pending` 回 `failed`，
    下次整对象重传且不产生 multipart 残留；切桶检查能看到 running job。
14. `read_timeout_for`：`part_size=583 MiB` 时返回值 > 900 s（不被 900 s 截断），且随 part_size 单调不减。

capability 矩阵（CI 里按真机结果更新，不猜）：

| 后端 | `s3_standard` | `sha256_single_put` | `sha256_multipart_part` | 备注 |
|---|---|---|---|---|
| AWS S3 | ✅ | ✅ | ✅（COMPOSITE） | 基线，唯一“全绿”参考 |
| MinIO | ✅ | 依版本 | 依版本（≥2023 支持 SHA256） | 探测必须能识别版本差异 |
| Cloudflare R2 | ✅ | 实测记录 | 实测记录（部分版本不支持自定义 checksum） | 不支持时走 `local_only` 降级 |
| moto | ✅（流程） | ⚠️ 不校验内容 | ⚠️ 不回 composite | 只用于流程，不作为能力证据 |

## 14. 已裁决记录（原“待定问题”，只记录理由）

1. **0 字节文件**：发布层拒绝（`UPLOAD_EMPTY_FILE`，i18n `upload.err.empty_file`），引擎层允许单 PUT（U1/ADR-007）。0 字节 VPK 必是选错文件；
   S3 语义合法，所以把特例留在发布层。
2. **对象级并发默认值**：`max_concurrent_jobs=1`、`max_parts_in_flight=4`（U2/ADR-008）。上行带宽是唯一瓶颈，
   单对象打满比多对象争抢更可预测。
3. **断点 TTL**：本地 7 天（`config.toml [upload] session_ttl`，1–30 d 可调），**不自动 abort**，启动横幅 + 一键清理；桶生命周期更短时警告（U3）。abort 不可逆。
4. **深度探测默认开关**：Tier 2 默认关，仅用户显式触发（U4）。
5. **checksum 失败的处理**：标 `corrupt`、不自动整对象重传，提供显式“重新上传整个对象”（U5）。自动重传会把
   一次确定性损坏变成两次流量，且掩盖真实原因。
6. **`ListParts` 分页**：端口必须支持 `marker`/`PartPage`，`resume_one` 循环取完（R-12）。10000 片对象只读第一页
   会把已上传片判成缺失并重传，直接违背“只补失败分片”承诺。
7. **阈值与并发的唯一来源**：全部参数（`part_size`、`single_put_threshold`、`max_parts_in_flight`、
   `max_concurrent_jobs`、重试/超时、`session_ttl`、探测缓存 TTL）来自 `data_dir/config.toml`（`[upload]`/`[probe]`），
   缺键取附录 A 默认值；**没有 settings 表、没有第二个默认值来源**（ADR-019）。理由：上传参数是应用配置，写进
   工作区库会让“同一个 exe 在两台机器上跑出不同并发”，也让库迁移承担本不属于它的配置语义。
8. **失败原因不落库**：只用 `JobFinished` 事件 + 文本日志（ADR-019）。库里没有 `entries.last_error`，所以“上次为什么
   失败”在重启后要查日志/诊断包——这是有意取舍：错误原文是高基数、无结构、按事件特有的数据，进表必然长成 JSON 或
   文本列，等于在实体表上开逃生口。

## 附录 A：参数默认值

全部参数**来自 `data_dir/config.toml`**（`[upload]` 与 `[probe]`），本表只是**缺键时的代码默认值**（`constants.py` 单一处），
不是第二份配置；设置页改的是 `config.toml`，不写 sqlite（ADR-019）。

| 参数 | 默认 | 约束 | 说明 |
|---|---|---|---|
| `single_put_threshold` | 48 MiB | 5 MiB–5 GiB | 阈值内单 PUT（不落 journal，崩溃整对象重传） |
| `part_size` | 48 MiB | 16 MiB–5 GiB（配置），实际取公式结果 | 非末片硬下限 5 MiB；续传以 `session.part_size` 为准 |
| `max_parts` | 10 000 | 固定 | 计划超出即拒绝 |
| `max_parts_in_flight`（并发） | 4 | 2/4/6/8 | 全局信号量上限 |
| `max_concurrent_jobs` | 1 | 1–4 | 已裁决 |
| `retry_base` / `retry_cap` | 0.5 s / 20 s | — | equal jitter |
| `max_attempts_per_part` | 4 | 2–6 | 含首次 |
| `circuit_failures` | 5 | 3–10 | 连续失败熔断 |
| `job_retry_budget` | 50 | — | 单 job 累计重试上限 |
| `connect_timeout` | 10 s | 5–30 s | botocore |
| `read_timeout` | `read_timeout_for(part_size, floor=900) = max(900 s, part_size*8/1Mbps + 30s)` | — | 纯函数，随分片大小变；见 §8 |
| `probe_cache_success` / `probe_cache_failure`（`[probe]`） | 7 d / 1 h | — | |
| `session_ttl` | 7 d | 1–30 d | 已裁决 |
| `progress_hz` | 10 | 5–10 | 引擎侧节流 |
