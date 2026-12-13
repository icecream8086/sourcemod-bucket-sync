# Publisher 领域模型与持久化契约

面向 `publisher/` 的 Model 层：实体/值对象、校验规则、状态机、`sync_map.toml` 契约、SQLite schema 与
迁移、凭据来源、缓存键。只定义契约，不含实现。`dest` 语义以 [configs/sync_map.toml](../../configs/sync_map.toml)
与 [docs/CONFIGURATION.md](../../docs/CONFIGURATION.md)（C++ 下载端）为权威；分片调度细节见
`UPLOAD-PIPELINE.md`，其上传统一表名与第 6 节完全一致。

固定词汇：包 `bucket_publisher`；`BucketProfile, ProfileCapability, ProfileCapabilityDegraded, MapEntry,
EntryStatus, UploadJob, UploadState, PartPlan, ObjectKey, DestPath, Sha256, ObjectRecord, RemoteObjectMeta,
RemotePart, PartPage, ChecksumLevel, PublishPlan, ValidationIssue`；端口
`CatalogStore, ConfigStore, UiSettings, CredentialSource`；事件 `EntryChanged, JobProgress, JobFinished`（另有 `EventKind` 的
`LocaleChanged`/`ProfileChanged`）。**`ObjectRecord` 是领域实体（=`objects` 行，含 `profile_id`/`last_seen_at`），`RemoteObjectMeta` 是端口 DTO（不含这两列）**——两者不再同名（R2-17）。

**持久化边界（全篇反复引用）**：数据库只有 8 张表（§6.2）——业务实体 + 探测快照 + 上传日志 + 迁移账本。
**配置走 TOML**（`data_dir/config.toml`、`data_dir/ui.toml`）、**日志走 logging 文本**（`data_dir/logs/`）、
**插件元数据走 `data_dir/plugins/`**：这三类东西一律**不进数据库**，因为没有 `settings` 表、没有任何
JSON 列、没有 `log`/`event`/`error` 表、也没有 `plugin_state` 表（§6.3 有"不要加回来"清单）。

## 1. 分层与职责边界

| 层 | 目录 | 内容 | 允许 import |
|---|---|---|---|
| domain | `domain/` | dataclass、状态机、dest 推导、校验、`ValidationIssue` | `dataclasses/enum/re/unicodedata/posixpath`；**禁止** PySide6、boto3、sqlite3、tomllib、tomlkit、dotenv、`os`、`pathlib` |
| application | `application/` | 用例：条目 CRUD、发布计划、上传编排、导入导出、凭据顺序 | domain、端口 Protocol、`threading`；禁止 UI/SDK/DB 驱动 |
| infrastructure | `infrastructure/` | `sqlite_catalog`、`sync_map_io`、`s3_boto3`、`dotenv_source`、`toml_config`（config.toml）、`toml_ui_settings`（ui.toml） | 任意第三方；只翻译 I/O，不实现业务规则 |
| ui | `ui/` | PySide6 窗口/表模型/对话框/i18n | application、domain 类型；**禁止** sqlite3、boto3、tomlkit |

```text
 ui/ ──调用用例──▶ application/ ──▶ domain/   （domain 出度 0：纯规则，无 I/O）
                       │
                       ▼ 只依赖端口
        ports: CatalogStore  ConfigStore  UiSettings  CredentialSource
               ObjectStorage  SyncMapGateway  EventBus  Clock
                       ▲ 由 infrastructure 实现（application 不 import infrastructure）
        infrastructure/: sqlite3+WAL │ tomlkit/tomllib │ boto3 │ dotenv │ logging
```

domain 的 import 集合由 `tests/test_layering.py` 用 `ast` 断言；校验用 `tuple[ValidationIssue,...]`
表达"用户输入不合法"，异常只表达程序错误；`CatalogStore/ConfigStore/UiSettings/CredentialSource` 端口名固定，
其余端口允许改名。**四个端口的写入面互不重叠**：库只由 `CatalogStore` 写，
`config.toml` 只由 `ConfigStore`（配置端口）写，`ui.toml` 只由 `UiSettings` 写，插件 TOML 只由 plugin host 写（§10）。

## 2. 实体与值对象

表示约定：domain 用 `datetime`（UTC）与 `str`，adapter 在边界换算 epoch 毫秒 `INTEGER`；**所有落库时间列（`created_at`/`updated_at`/`last_seen_at`/`last_modified`/`probed_at`/`applied_at`）一律 `INTEGER` epoch 毫秒**，不存 ISO-8601 文本；
`MapEntry.key/dest` 存用户原文（仅去首尾空白），不静默规范化——编辑态必须能承载"暂非法"值；
`ObjectKey/DestPath/Sha256` 只用于**已校验**上下文（`PublishPlan`、`UploadJob`、`UploadPart`），
由 `X.parse(raw)` 构造，失败返回 issues。`created_at/updated_at` 在所有实体上同义（UTC、单调不减），
下表不再逐行重复。**实体与表一一对应**（8 张表，DDL 见 §6.2）；不存在"万能属性包"：新属性一律
加列或加子表，**禁止 EAV/键值表、禁止 JSON 列、禁止把多值塞进一个单元格**。

| 实体 | 字段 | 类型 | 可空 | 默认 | 不变量 |
|---|---|---|---|---|---|
| BucketProfile (=`profiles`) | `id` | int | 否 | 自增 | `AUTOINCREMENT`：删除后不复用，避免旧 session 认错桶 |
| BucketProfile | `name` | str | 否 | — | 1–64 字符（`length(trim(name))<=64`），仅显示；重名合法 |
| BucketProfile | `endpoint` | str | 否 | — | `http(s)://`、无尾 `/`、无 userinfo |
| BucketProfile | `region` | str | 否 | — | **非空**（v1 收紧，不再允许 `''`）；无区域语义的网关须填其要求的占位值 |
| BucketProfile | `bucket` | str | 否 | — | 非空、不含 `/`、不是 URL（`CHECK(bucket NOT LIKE '%/%')`） |
| BucketProfile | `path_style` | bool | 否 | `True` | S3 标准语义，R2/MinIO 友好 |
| BucketProfile | `revision` | int | 否 | `1` | 每次写 +1；乐观锁期望值（ADR-022） |
| ProfileCapability (=`profile_capabilities`，1:1) | `profile_id` | int | 否 | — | 主键 + `FK→profiles.id ON DELETE CASCADE`；**一行一 profile**，重复探测整行覆盖 |
| ProfileCapability | `probe_version` | int | 否 | `0` | ≥0；探测协议版本，覆盖写时由 application 递增 |
| ProfileCapability | `probed_at` | datetime | 否 | — | 最近一次探测时刻（epoch 毫秒） |
| ProfileCapability | `s3_standard` | bool | 否 | — | 探测得出的"完整 S3 语义"；`false` 拒绝保存 profile。**单独成列**才能被 DDL/CHECK 约束，不埋在自由 JSON 里 |
| ProfileCapability | `sha256_single_put` | bool | 否 | — | 单 PUT 支持 `x-amz-checksum-sha256` |
| ProfileCapability | `sha256_multipart_part` | bool | 否 | — | 分片上传支持 per-part checksum |
| ProfileCapability | `multipart` | bool | 否 | — | 支持 multipart upload |
| ProfileCapability | `revision` | int | 否 | `1` | 整行覆盖时 +1；覆盖写必须带上次读取的 revision |
| ProfileCapabilityDegraded (=`profile_capability_degraded`) | `profile_id` | int | 否 | — | 主键之一 + `FK→profiles.id ON DELETE CASCADE` |
| ProfileCapabilityDegraded | `code` | str | 否 | — | 主键之一；稳定 UPPER_SNAKE 常量（如 `CHECKSUM_CRC32C_UNSUPPORTED`），**同 profile 内唯一**；空表 = 无降级 |
| MapEntry (=`entries`) | `id` | int | 否 | 自增 | `AUTOINCREMENT` |
| MapEntry | `profile_id` | int | 否 | — | 条目按桶隔离（理由见第 11 节"profile 迁移"） |
| MapEntry | `key` | str | 否 | — | 过 4.1 全部 error 规则；UTF-8 ≤ 1024 bytes；不含 `://`（`CHECK(key NOT LIKE '%://%')`） |
| MapEntry | `dest` | str \| None | 是 | `None` | `None`/空串都是"省略"，按 4.2 推导；非空须过 4.2 |
| MapEntry | `sync` | bool | 否 | `True` | `False` 仍保留、仍导出（写 `sync = false`） |
| MapEntry | `sha256` | `Sha256` \| None | 是 | `None` | 小写 64 hex；`uploaded` 时必须非空；导入条目可空（首次上传时补算） |
| MapEntry | `local_path` | str \| None | 是 | — | 绝对路径；日志只记 basename。**导入条目为 `NULL`**（清单里没有路径），`origin=import` |
| MapEntry | `size` | int \| None | 是 | stat 结果 | ≥ 0，字节；导入条目为 `NULL`，首次发布时由本地文件回填 |
| MapEntry | `origin` | enum | 否 | `manual` | `manual/import`；导入条目来自 `sync_map.toml`，只建立本地条目、不写 `objects` |
| MapEntry | `status` | `EntryStatus` | 否 | `draft` | 见第 3 节，只能由 application 转移 |
| MapEntry | `revision` | int | 否 | 1 | 每次写 +1，供 `EntryChanged` 与乐观并发 |
| MapEntry | `needs_reexport` | bool | 否 | `True` | 新条目默认需要重新导出 |
| ObjectRecord (=`objects`) | `profile_id`+`key` | int / `ObjectKey` | 否 | — | 联合主键；换桶必须换 profile |
| ObjectRecord | `size` | int \| None | 是 | `None` | 远端字节数；multipart 完成前不可信 |
| ObjectRecord | `etag` | str \| None | 是 | `None` | 不透明版本串，**永不当作 SHA-256** |
| ObjectRecord | `checksum_sha256` | `Sha256` \| None | 是 | `None` | 单 PUT 为整对象，multipart 为 composite |
| ObjectRecord | `checksum_level` | `ChecksumLevel` | 否 | `none` | 唯一枚举 `none/full_object/composite/local_only`（= `objects.checksum_level` 列），区分“服务端整文件校验 / 分片组合 / 仅本地 / 无” |
| ObjectRecord | `last_modified` | datetime \| None | 是 | `None` | 远端修改时间 |
| ObjectRecord | `last_seen_at` | datetime | 否 | now | 写入该行的时刻 |
| ObjectRecord | `state` | enum | 否 | `unknown` | `unknown/pending/uploaded/failed/corrupt`（对象目录的上传状态，`catalog.feature` 要求记录；校验不通过标 `corrupt`） |
| ObjectRecord | `drift` | enum | 否 | `unknown` | `unknown/clean/remote-missing/remote-drift`；后两者只能由显式刷新写 |
| ObjectRecord | `revision` | int | 否 | `1` | 缓存行每次写 +1；刷新/登记必须带读取时的 revision |
| UploadSession (=`upload_sessions`) | `id` | int | 否 | 自增 | — |
| UploadSession | `profile_id` | int | 否 | — | 与 `upload_id` 必须同桶；换桶不得复用 |
| UploadSession | `key` | `ObjectKey` | 否 | — | 与条目 key 一致 |
| UploadSession | `size` | int | 否 | — | > 0，创建时的本地文件大小 |
| UploadSession | `sha256` | `Sha256` | 否 | — | 整文件；变了必须新建 session |
| UploadSession | `upload_id` | str | 否 | — | S3 返回，非空；`UNIQUE` 索引强制（唯一候选键） |
| UploadSession | `part_size` | int | 否 | 50331648 | ≥ 16 MiB；`size ≤ part_size × 10000` |
| UploadSession | `state` | enum | 否 | `pending` | `pending/uploading/completing/completed/aborted/expired`（与 UPLOAD-PIPELINE §4 一致） |
| UploadSession | `attempts` | int | 否 | 0 | ≥ 0，按 session 累计 |
| UploadSession | `revision` | int | 否 | 1 | 状态/attempts 每次写 +1；续传状态迁移必须带 revision |
| UploadPart (=`upload_parts`) | `session_id` | int | 否 | — | FK，`ON DELETE CASCADE` |
| UploadPart | `part_number` | int | 否 | — | 1..10000，从 1 连续（Complete 硬要求） |
| UploadPart | `etag` | str | 否 | `""` | `state='uploaded'` 时必须非空 |
| UploadPart | `checksum_sha256` | `Sha256` \| None | 是 | `None` | **分片自身**的 SHA-256，不是整文件 |
| UploadPart | `size` | int | 否 | — | > 0；除末片外等于 `part_size` |
| UploadPart | `state` | enum | 否 | `planned` | `planned/uploading/uploaded/failed/unknown` |
| UploadPart | `revision` | int | 否 | 1 | 每次状态写 +1；分片结果回写必须带 revision |
| SchemaMigration (=`schema_migrations`) | `version` | int | 否 | — | 主键；与 `PRAGMA user_version` 同义（权威是 `user_version`） |
| SchemaMigration | `applied_at` | datetime | 否 | — | 迁移时刻 |
| SchemaMigration | `app_version` | str | 否 | — | 执行迁移的客户端版本 |
| SchemaMigration | `checksum` | str | 否 | — | 该版本 DDL 文本的 sha256，检测手改 |
| PublishPlan | `profile_id` | int | 否 | — | 计划只对一个桶成立 |
| PublishPlan | `items` | tuple[PlanItem,...] | 否 | `()` | 按 `(effective_dest, key)` 升序，两次生成逐字节一致 |
| PublishPlan | `totals` | dict | 否 | 全 0 | `entry_count/upload_count/skip_count/excluded_count/total_bytes/unknown_size_count/class_a_estimate`；**`size=NULL` 的条目（导入未绑定）计入 `unknown_size_count`，不计入 `total_bytes`**（R2-15） |
| PublishPlan | `issues` | tuple[ValidationIssue,...] | 否 | `()` | 含任一 error 时 `blocking=True` |
| PublishPlan | `blocking` | bool | 否 | `True` | `False` 才能开始上传或导出 |
| ValidationIssue | `code` | `IssueCode` | 否 | — | 4.7 节枚举中的稳定常量 |
| ValidationIssue | `severity` | enum | 否 | — | `error/warning/info`；决定是否禁用按钮 |
| ValidationIssue | `field` | str \| None | 是 | `None` | `key/dest/sync/sha256/local_path/dest.conflict` |
| ValidationIssue | `message_key` | str | 否 | — | 稳定字面量，不拼接用户输入 |
| ValidationIssue | `params` | Mapping[str,str\|int] | 否 | `{}` | 只放长度/行号/段号/码点，永不放文件内容/绝对路径/凭据 |

**禁止出现的字段（永不加列）**：`access_key`、`secret_key`、`session_token`、`credential_value`、
`password`、`presigned_*`。也**不再有**：`credential_source`（凭据来源每次运行期解析，§8）、
`probe_state`/`capabilities`/`s3_standard`（探测结果独立成 `profile_capabilities` 表）、
`last_error`（失败原因只走事件与日志，§3/§9）。
`UploadPart` 存 `planned`（预处理时写入分片摘要）/`uploading`/`uploaded`/`failed`/`unknown`；`unknown`
表示"请求已返回但事务未提交就崩溃"，由 `list_parts` 裁决（UPLOAD-PIPELINE §5）。`MapEntry` 的
`effective_dest`、basename、覆盖/目录/重命名标签、冲突标记是**派生值，不落库**——入库会在规则改进后
留下旧值，且冲突是"当前工作区"的性质而非条目属性。导入条目（`origin=import`）的 `local_path`/`size` 为 `NULL`：
发布/导出遇到它们必须以 `ENTRY_LOCAL_FILE_MISSING`（error，发布前置）兜底，而不是塞一个假路径。

**探测快照为什么是两张表**：`profile_capabilities` 与 `profiles` 是 1:1（`profile_id` 主键即外键），
但两者属性来源完全不同——`profiles` 是**身份**（改 endpoint/bucket/region/path_style 任一项就是新桶），
探测结果是**易变的最近一次观测**（每次"测试连接"整行覆盖）。分表后身份表不会被"最后探测时间"这类
属性污染，删 profile 时快照随 `CASCADE` 一起走；无 `profile_capabilities` 行 = 从未探测（不写 `unknown`
占位，`probe_state` 枚举随列一起删除）。
`profile_capability_degraded` 是它的**子表**：降级原因是 0..N 的重复组，按 1NF 必须一行一个 code
（`PK(profile_id, code)`），不能塞成 JSON 数组或逗号串；`code` 是探测协议固定的稳定 UPPER_SNAKE 常量
（如 `CHECKSUM_CRC32C_UNSUPPORTED`、`S3_SEMANTICS_PARTIAL`），不是自由文本，所以不需要字典表。
覆盖写的正确顺序（同一事务）：先 `DELETE` 该 profile 的 degraded 行，再 `INSERT` 新快照行与新 degraded 行，
最后 `UPDATE profiles.updated_at`——**旧快照与旧降级码不能残留**。

其余运行期对象（不落库）：`PartPlan`（`part_number/offset/size/sha256`；`sum(size)==entry.size`，
编号 1..N 连续，除末片外 `size==part_size`）；`UploadJob`（`id`(uuid4)、`entry_ids`（tuple，同 key 的 N 个条目共享一次上传）、
`profile_id`、`key`、`size`、`sha256`、`plan`、`state`、`uploaded_bytes`、`parts_done`、`attempt`、`started_at`、
`updated_at`、`error`、`class_a_estimate`；同一 `(profile_id,key)` 同时最多一个 `running`）；`PlanItem`
（`entry_id/entry_ids?/key/dest/action/size/sha256/parts/class_a_estimate/reasons`，`action ∈ {upload,skip_cached,skip_disabled,excluded}`；
多个条目同 key 时 `PlanItem.entry_ids` 是全组，`UploadJob` 只建一个）。

## 3. `EntryStatus` 状态机

`EntryStatus ∈ {draft, uploaded, failed, disabled}` 描述"条目能否进 `sync_map.toml`、以什么身份进"，
不描述传输进度。

```text
                    新增 / 导入
                        │
                        ▼
                  ┌───────────┐   sync := false    ┌────────────┐
        ┌────────▶│   draft   │───────────────────▶│  disabled  │
        │         └──┬─────┬──┘◀───────────────────└────────────┘
        │            │     │      sync := true
        │  上传成功   │     │ 上传失败（重试耗尽 / 校验失败）
        │            ▼     ▼
        │      ┌──────────┐ ┌────────┐
        │      │ uploaded │ │ failed │
        │      └────┬─────┘ └───┬────┘
        │           │ 重试成功   │
        │           └───────────┘
        └── 内容/key/dest/sha256 变化、远端 drift ──────▶ draft
```

| 起始 | 事件 | 触发者 | 结果 | 副作用 |
|---|---|---|---|---|
| — | 新增条目 | 用户 | `draft` | 算 size+sha256，`needs_reexport=1`，`origin='manual'` |
| — | 导入条目（`sync_map.toml`） | 用户 | `draft` | `origin='import'`、`local_path/size=NULL`、`sha256` 原样保留（可空），**不写 `objects`**、不触发上传；首次发布前必须补算本地摘要 |
| `draft`（`origin=import`） | 绑定本地文件（`EntryService.attach_local_file(entry_id, path)`，R2-04） | 用户 | 保持 `draft` | 补 `local_path`、重算 `size`/`sha256`、刷新该 `(profile,key)` 的 `objects` 记录、清 `ENTRY_LOCAL_FILE_MISSING`；不改变 `status`、不触发上传 |
| `draft` | 上传并 Complete 成功、服务端校验通过 | 上传结果 | `uploaded` | `objects` 写 `state=uploaded`、`drift=clean`，`needs_reexport=1` |
| `draft` | 上传失败（重试耗尽 / `BadDigest` / checksum 不一致） | 上传结果 | `failed` | **不写库**：失败原因只进 `JobFinished.error_code/error_detail` 与日志（§9）；session 保持原状态（断点保留），不进清单 |
| `failed` | 重试成功 | 上传结果 | `uploaded` | 复用同一 session |
| `uploaded` | 本地 size/mtime 变且重算 sha256 不同 | 用户/发布前置 | `draft` | 保留 `objects` 但不匹配 |
| `uploaded` | 改 `key`/`dest`/`sha256` | 用户 | `draft` | 旧远端对象与旧本地文件**都不自动删除** |
| `uploaded` | 显式刷新得到 `remote-drift`/`remote-missing` | 用户 | `draft` | `objects.drift` 置位，下次发布重传 |
| 任意 | `sync := false` | 用户 | `disabled` | 移出候选，但仍导出 `sync = false` |
| `disabled` | `sync := true` | 用户 | 有证据→`uploaded`，否则 `draft` | 证据 = `objects` 该 key 为 `clean` 且 size/checksum 与条目一致 |
| 任意 | 删除条目 | 用户 | 行删除 | 默认不删桶对象；勾选删远端须二次确认 |
| 任意 | 清空工作区 | 用户 | 全删 | 删条目/断点；不删桶对象；不删已导出文件（除非单独确认） |

**"上传中/暂停/取消"不是 entry 状态**，entry 在上传期间保持 `draft`（或 `failed`）。理由：并发 4 个
对象时 `uploading` 无法表达"同一条目在两个批次里"；`publish.feature` 的批次选择规则是"只处理 `draft`
和 `failed`"，多一个中间态会污染失败回滚分支；暂停/取消保留的断点属于 `upload_sessions`，与条目
生命周期无关。

**`failed` 只是结果，不是失败原因的容器**：库内没有 `last_error` 列，`entries` 也没有任何错误文本；
失败原因的唯一权威是 `JobFinished` 事件（`error_code` 稳定码 + `error_detail` 英文原文）与
`data_dir/logs/publisher.log`。重试不依赖"读出上次原因为何"——它按当前文件与远端 session 状态重算；
要向用户解释时用该条目最近一次事件里的码（`UPLOAD_*`/`CRED_*` 等），缺失时回落到
`ENTRY_NOT_UPLOADED`（info）。这也是"日志走日志框架、绝不进数据库"原则的直接后果（§13-7）。`UploadState`（job 态，内存）为 `planned/queued/running/paused/verifying/canceling/canceled/completed/failed`（与 UPLOAD-PIPELINE §4 一致）：

| job | `upload_sessions.state` | 说明 |
|---|---|---|
| `running` | `uploading` | 有分片请求在途 |
| `verifying` | `completing` | 已发 Complete，等远端复核 |
| `paused` / `canceled` | 保持 `pending`/`uploading` | 断点保留可续传；"清理断点"才 `aborted` |
| `succeeded` | `completed` | 之后 entry→`uploaded`；按 UPLOAD-PIPELINE §5 删除 session 行（级联删 parts），续传扫描只查 `pending/uploading/completing` |
| `failed` | 保持原状态 | 重试复用同一 session，只补缺失 part |
| `NoSuchUpload` | `expired` + 新 session | 旧 upload_id 失效，本地摘要保留免重算 |

## 4. 校验规则

入口 `validate_entry(entry, ctx) -> tuple[ValidationIssue,...]`，`ctx` 含 `filename_encoding`（默认 `url`）、
同 profile 其他条目、文件系统快照。**error 阻断保存与导出；warning 只展示；info 进"为什么没导出"。**

### 4.0 新增条目时的默认 `key` 生成

`EntryService.probe_file` 在用户选中文件后按下述规则生成**建议值**（用户仍可在对话框里改）：

| 步骤 | 规则 |
|---|---|
| 前缀（按扩展名，小写比较，R2-16） | `.vpk`/`.bsp` → `maps/`；`.vmt`/`.vtf` → `materials/`；其它扩展名 → `addons/`（常量 `DEFAULT_KEY_PREFIXES`，`constants.py` 单点，v1 不暴露设置项） |
| 文件名 | 取 `Path(path).stem`，只去掉**最后一个**扩展名（`c1m1_hotel.vpk` → `c1m1_hotel`；`a.b.vpk` → `a.b`） |
| 拼接 | `prefix + stem`；**材料文件只取 basename**：`materials/x/y.vmt` → `materials/y`（不生成 `materials/x/y`）。理由：下载端只按清单里的 `key` 取对象、按 `dest` 落盘，源目录层级本来就不会传播；要保留层级时用户可在对话框显式改 key。这是**写死的一种**（不是两种自选） |
| 转义 | 空 stem / 含 `\` 或控制字符 → 退回用户手填，不猜 |
| 同 key 冲突 | 同 profile 已存在相同 key 的条目时**自动追加 `-2`、`-3`…**（首个不加），并在对话框里提示“已存在同名 key，已改为 …” |

以上全部只是**可编辑的建议值**：`EntryDialog` 里 key 始终可手改，前缀规则不写回 `dest`、不参与校验（用户改成任意合法 key 都允许）。

选“自动加后缀”而不是“报错”，理由：冲突只发生在**默认建议值**上，自动加后缀让正常路径零打断；而“同一 key 被多个条目引用”是 `publish.feature` 明确允许的合法情形（两个条目共用一个对象），它只能由用户**显式**把 key 改成相同值，不会被生成规则挡住。key 本身仍须过 4.1 全部规则。

### 4.1 `key`

| 规则 | 判定 | code | 理由 |
|---|---|---|---|
| 非空 / 字节上限 | `strip() != ""`；UTF-8 ≤ 1024 bytes | `KEY_EMPTY` / `KEY_TOO_LONG` | 空 key 在 S3 上指向桶根；1024 是 S3 硬上限且按字节计（中文 3 倍） |
| 禁止 URL | 无 `://` | `KEY_URL_SCHEME` | `configs/sync_map.toml` 明确"不要写成 http:// 或 s3://"；下载端按 raw key 取对象，写 URL 会变成字面 key 并被二次转义 |
| 禁止前导 `/` | 不以 `/` 开头 | `KEY_LEADING_SLASH` | 产生空首段；部分网关/CDN 折叠 `//`，对象"寻址不到" |
| 禁止 `\` / 控制字符 | 无 0x5C、无 0x00–0x1F 与 0x7F | `KEY_BACKSLASH` / `KEY_CONTROL_CHAR` | 与 dest 规则统一（Source 引擎部分路径处理把 `\` 当分隔符）；控制字符在 TOML/日志/HTTP 头里被截断 |
| `.`/`..` 段 | 任一段等于 `.` 或 `..` 即拒绝 | `KEY_DOT_SEGMENT` | 见下 |
| 空段 / 尾部 `/` | 无 `//`、不以 `/` 结尾 | `KEY_EMPTY_SEGMENT` / `KEY_PREFIX_ONLY` | 尾部 `/` 是前缀占位不是对象；`//` 会被网关规范化，字节语义漂移 |
| 首尾空白 / NFC | 仅 warning | `KEY_EDGE_WHITESPACE` / `KEY_NOT_NFC` | 合法但不可见；NFD 复制到 Linux 后字节不同会 404（只告警不改写） |

`..` 规则与理由：**直接拒绝任何 `.`/`..` 段**，而不是"规范化后检查逃逸"。key 是桶内不透明名字，
S3 不折叠 `..`，但任一 CDN/反代/兼容网关的 URL 规范化都可能把 `a/../b` 改写成 `b`——客户端写进去的
对象和下载端取到的对象就不是同一字节序列，而这在客户端无法检测。`dest` 不同（本地路径），
内部 `..` 可规范化。

### 4.2 `dest`

相对 **srcds 运行根目录**（`srcds_linux` 所在目录）的 POSIX 相对路径。

| 规则 | 判定 | code | 理由 |
|---|---|---|---|
| 空/仅空白 | 视为省略（默认推导） | — | 与 `configs` 示例 2 一致 |
| 禁止盘符 / 前导 `/` | 不匹配 `^[A-Za-z]:`、不以 `/` 开头 | `DEST_DRIVE` / `DEST_ABSOLUTE` | Windows 绝对路径在 Linux 上会变成文件名；前导 `/` 会写出服务器根，安全与逃逸双重问题 |
| 禁止 `\` / 控制字符 | 无 0x5C / 无 0x00–0x1F、0x7F | `DEST_BACKSLASH` / `DEST_CONTROL_CHAR` | 目标是 Linux，反斜杠只会成为字面文件名；换行会让 TOML/日志/运维复制失真 |
| 禁止逃逸 | 逐段规范化后 `..` 不得弹出根 | `DEST_ROOT_ESCAPE` | 与下载端一致："规范化后仍在根目录内" |
| 段长 / 总长 | 段 ≤ 255 bytes；总长 ≤ 1024（warning） | `DEST_SEGMENT_TOO_LONG` / `DEST_TOO_LONG` | ext4 单文件名 255 bytes，超了下载端 `ENAMETOOLONG` |
| `%XX` | `url` 模式下须为 `%[0-9A-Fa-f]{2}` | `DEST_BAD_PERCENT_ESCAPE` | 下载端会解码；非法转义各实现行为不一（保留字面 vs 报错） |

```text
normalize_dest:
1. url 模式先整体百分号解码一次；解码可能产生 "/" 与 "..", 必须从 2 重新开始。
2. 按 "/" 切段，丢弃空段与 "."。
3. 遇 ".."：栈空 -> DEST_ROOT_ESCAPE；否则弹栈。
4. "/" 重连得 normalized；若原 dest 以 "/" 结尾（目录语义），
   effective_dest = normalized + "/" + key 的 basename；否则 effective_dest = normalized。
5. 对最终值再判：非绝对、".." 已清零、非空、段长/总长合规。
```

覆盖 vs 重命名：`effective_dest` 的 basename 与 `key` 的 basename 相同 → 覆盖；不同 → 重命名
（下载端不删旧文件，客户端也**不**建议删）。`%XX` 边界：客户端看不到服务器 `bucket_sync.toml` 的
`filename_encoding`，故本地设置项 `sync_map.filename_encoding`（默认 `url`，与仓内默认一致）只用于
**本地校验与预览**；导出时**不写**该字段（它属于 `bucket_sync.toml`，客户端不改服务器配置）。

### 4.3 默认 `dest` 推导

`effective_dest = "left4dead2/addons/" + key 的 basename`（basename = 最后一个 `/` 之后的部分，
key 已禁尾部 `/`）。前缀固定（当前唯一目标游戏 L4D2；其它游戏须显式写 `dest`）。推导结果仍须过 4.2
全部规则（如 basename 含 `%20` 会被解码）。默认值**不写回** `dest` 列；导出时若 `effective_dest` 等于
该公式结果则省略 `dest`。

### 4.4 `sha256`

持久化与导出值必须匹配 `^[0-9a-f]{64}$`；输入可大写，存储前统一小写（归一化给 `SHA256_NORMALIZED`）；
非法给 `SHA256_INVALID_FORMAT`。允许为空（旧清单），但 `status=uploaded` 时必须非空，否则导出条目
缺强校验（服务端只剩大小/ETag 弱校验）。

### 4.5 重复 `dest`

比较对象：同 `profile_id` 下 `sync = true` 且未被排除条目的 `effective_dest`。

- **主比较：字节相等（大小写敏感）**。目标 srcds 在 Linux，ext4/overlayfs 区分大小写，`A.vpk` 与
  `a.vpk` 是两个文件，拒绝合法清单是错的。
- **附加：仅大小写不同 → `DEST_CASE_COLLISION`（warning，不阻断）**。客户端在 Windows 运行，用户看着
  一样；万一 addons 挂在 SMB/网络盘或将来有 Windows 侧服务端，两条目会真的互相覆盖。警告提示风险，
  但不篡改 Linux 语义。
- 字节相等 → `DEST_CONFLICT_DUPLICATE`（error），阻断导出与发布前置校验，列表标红两个条目；一个启用
  + 一个 `sync = false` 允许共存（停用不参与比较）。冲突不阻止**保存**（Gherkin 要求冲突条目可共存、
  只拦导出），所以库里没有 `UNIQUE(dest)`。
- 同一 `key` 被多个条目引用**不是冲突**：`publish.feature` 明确"只上传一次、共享对象记录、导出保留
  两个条目"，只要求它们的 `effective_dest` 不同。

### 4.6 导出闸门

| 条件 | 结果 |
|---|---|
| 任一 entry 级 error（含 `DEST_CONFLICT_DUPLICATE`；`sync=true` 条目另含 `ENTRY_LOCAL_FILE_MISSING`） | 拒绝导出并定位条目 |
| 过滤后条目数 0 / 导出目录不可写 | `EXPORT_EMPTY` / `EXPORT_TARGET_NOT_WRITABLE`（error），不写空文件、不产生半文件 |
| 只有 warning/info | 允许导出，报告里列出 |

导入条目在**绑定本地文件之前**不能发布也不能导出（除非 `sync=false`）：绑定走 `EntryService.attach_local_file(entry_id, path)`（见 §3 状态机与 §4.7 的 `ENTRY_LOCAL_FILE_MISSING`），绑定后 `size`/`sha256` 回填、`objects` 记录刷新、错误清除。

**范围裁决（R-23，关闭 §13-3；R2-08：不再引用已被改写的旧句）**：`publish.feature` 只要求**启用条目**在写入清单前已确认上传（`status=uploaded`），该要求只约束 `sync = true` 的条目；`sync = false` 的条目按 `map_entries.feature` 导出（含从未上传的，写 `sync = false` 并给 `EXPORT_NEVER_UPLOADED` warning，不阻断）。两个 feature 不冲突，是**同一规则的两半**：

```text
include = (sync == false) or (sync == true and status == uploaded)   # 停用的总是写 sync = false
exclude = sync == true and status ∈ {draft, failed}                  # 未上传/失败：绝不写半条清单
warning = include 且 status != uploaded 且从未上传过                  # EXPORT_NEVER_UPLOADED（仅报告）
排序    = (effective_dest, key) 升序                                  # 稳定可复现，与 entry.id 无关
```

### 4.7 `ValidationIssue.code` 表

`message_key` 由 code 机械派生：`KEY_*`/`DEST_*`/`SHA256_*` → `validation.` + 域 + `.` + 后缀（如 `KEY_DOT_SEGMENT` → `validation.key.dot_segment`），下表不重复该列。**三个命名空间例外**（R2-05，映射写死）：凭据类 `CRED_*` → `credential.*`（`CRED_SESSION_EXPIRED` → `credential.session_expired`、`CRED_MISSING` → `credential.missing`、`CRED_PARTIAL` → `credential.partial`、`CRED_DOTENV_UNREADABLE` → `credential.dotenv_unreadable`、`CRED_INVALID_DOTENV_LINE` → `credential.invalid_dotenv_line`）；上传类 `UPLOAD_*` → `upload.err.*`（见 [UPLOAD-PIPELINE.md](UPLOAD-PIPELINE.md) §10）；存储/导出类 `STORE_*`/`EXPORT_*` → `store.*`/`validation.export.*`。**code 永远是 UPPER_SNAKE 枚举，i18n 键永远不进 code 列**；`gate` 表示阻断哪个动作（`save`/`export`/`publish`/`import`/`-`），severity 是默认值，可由配置升级。

| code | sev | gate | params |
|---|---|---|---|
| `KEY_EMPTY` | error | save,export | — |
| `KEY_URL_SCHEME` | error | save,export | `scheme` |
| `KEY_LEADING_SLASH` | error | save,export | — |
| `KEY_BACKSLASH` | error | save,export | `index` |
| `KEY_CONTROL_CHAR` | error | save,export | `codepoint` |
| `KEY_DOT_SEGMENT` | error | save,export | `segment`,`index` |
| `KEY_EMPTY_SEGMENT` | error | save,export | `index` |
| `KEY_PREFIX_ONLY` | error | save,export | — |
| `KEY_TOO_LONG` | error | save,export | `bytes`,`limit` |
| `KEY_EDGE_WHITESPACE` / `KEY_NOT_NFC` | warning | - | `bytes_nfc` |
| `DEST_DRIVE` | error | save,export | `drive` |
| `DEST_ABSOLUTE` | error | save,export | — |
| `DEST_BACKSLASH` | error | save,export | `index` |
| `DEST_CONTROL_CHAR` | error | save,export | `codepoint` |
| `DEST_ROOT_ESCAPE` | error | save,export | `index` |
| `DEST_BAD_PERCENT_ESCAPE` | error | save,export | `escape` |
| `DEST_SEGMENT_TOO_LONG` | error | save,export | `bytes`,`limit`,`index` |
| `DEST_TOO_LONG` / `DEST_EDGE_WHITESPACE` | warning | - | `bytes`,`limit` |
| `SHA256_INVALID_FORMAT` | error | save,export | `length` |
| `SHA256_NORMALIZED` | warning | - | — |
| `SYNC_INVALID` | error | save | `value` |
| `DEST_CONFLICT_DUPLICATE` | error | export,publish | `other_entry_id`,`dest` |
| `DEST_CASE_COLLISION` | warning | - | `other_entry_id`,`dest` |
| `EXPORT_EMPTY` | error | export | `excluded` |
| `EXPORT_TARGET_NOT_WRITABLE` | error | export | `dir_name` |
| `EXPORT_ATOMIC_REPLACE_FAILED` | error | export | `attempts` |
| `EXPORT_NEVER_UPLOADED` | warning | - | `key`,`count` |
| `ENTRY_NOT_UPLOADED` | info | - | `status` |
| `ENTRY_LOCAL_FILE_MISSING` | error | publish（`sync=true` 时也拦 export） | `key`（必需）、`basename`（仅当有 `local_path` 时给）。发布前置：导入条目尚未 `attach_local_file` 或文件已删时兜底；`sync=false` 条目导出不受此拦（R2-15：无 `local_path` 时不能只给 basename） |
| `ENTRY_LOCAL_FILE_CHANGED` | info | - | `old_size`,`new_size` |
| `PART_SIZE_OUT_OF_RANGE` | error | save | `value`,`min`,`max` |
| `UPLOAD_PART_COUNT_OVERFLOW` | error | publish | `size`,`part_size`,`max_parts` |
| `UPLOAD_EMPTY_FILE` | error | publish | `key`（0 字节文件在**发布层**拒绝；i18n 键 `upload.err.empty_file`，与 U1/ADR-007 一致；引擎层允许单 PUT，S3 语义合法）（R2-12） |
| `UPLOAD_IN_PROGRESS` / `UPLOAD_NO_SUCH_UPLOAD` | error/warning | - | `key` |
| `UPLOAD_PART_RETRY_EXHAUSTED` | error | - | `part`,`attempts` |
| `UPLOAD_CHECKSUM_MISMATCH` | error | - | `key` |
| `IMPORT_SYNTAX_ERROR` | error | import | `line`,`column` |
| `IMPORT_MISSING_FILES` / `IMPORT_MISSING_KEY` | error | import | `index`,`line` |
| `IMPORT_UNKNOWN_FIELD` / `IMPORT_LEGACY_FIELD` | warning/info | - | `field`,`index` |
| `IMPORT_DUPLICATE_DEST` | warning | - | `dest`,`indexes` |
| `IMPORT_ENTRY_SKIPPED` | warning | - | `index`,`code` |
| `CRED_MISSING` / `CRED_PARTIAL` | error | publish | `keys` |
| `CRED_INVALID_DOTENV_LINE` | warning | - | `line` |
| `CRED_DOTENV_UNREADABLE` | error | publish | `path` |
| `CRED_SESSION_EXPIRED` | error | publish | `profile_id`（`BUCKET_SESSION_TOKEN` 过期；**code 是 `CRED_SESSION_EXPIRED`，`message_key = credential.session_expired`**，与 `upload.err.session_expired` 是两件事）（R2-05） |
| `STORE_CORRUPT` / `STORE_BUSY` | error | - | `path`,`timeout_ms` |
| `STORE_SCHEMA_TOO_NEW` | error | - | `db_version`,`app_version` |
| `STORE_WAL_UNAVAILABLE` | warning | - | `journal_mode` |

**失败类 code 不落库**：`UPLOAD_*`/`CRED_*`/`STORE_*` 只出现在 `JobFinished`/异常与日志里（§9），
库内没有任何错误文本列；`ENTRY_*` 仍是**保存/发布门禁**的稳定码（`ENTRY_LOCAL_FILE_MISSING` 拦发布、
`sync=true` 时也拦导出），它们的判定结果只体现为 `entries.status` 与 `needs_reexport`。无论哪一类，
**i18n 键与错误文本永远不进库**：UI 用 `message_key + params` 现翻。

## 5. `sync_map.toml` 契约

### 5.1 结构与写侧规则

```toml
[[files]]
key = "..."      # 必填
dest = "..."     # 可选：省略 = left4dead2/addons/<key basename>
sync = false     # 可选：省略 = true
sha256 = "..."   # 可选：省略 = 不做强校验
```

顶层只允许 `[[files]]`，条目内只允许这 4 个键（`docs/CONFIGURATION.md` 的 Allowed entry keys）；
无任何 `[[files]]` → `IMPORT_MISSING_FILES`；类型不符按语义错误处理，不做宽容转换。顺序固定
`key` → `dest` → `sync` → `sha256`，空行分条。省略规则：`key` 总写；`dest` 仅在
`effective_dest != 默认公式结果` 时写；`sync` 仅 `false` 时写；`sha256` 非空时写。省略是语义等价
而非丢信息（下载端按同规则推导），所以**不**因此置 `needs_reexport`；但导出是**规范形**：用户手写的
`dest = "left4dead2/addons/"` 在下次导出后会变成省略形态，导入报告注明"书写形式已规范化"。
字符串用 TOML basic string；非 ASCII 直写 UTF-8（不写 `\uXXXX`，避免假 diff）；`"`、`\`、控制字符必须转义。

### 5.2 读（`tomllib`）

```text
1. "rb" 读字节 -> tomllib.load(f)                      # 编码与 BOM 交给 tomllib
2. 语法错误：TOMLDecodeError 消息形如 "... (at line 12, column 5)"。
   3.11/3.12 只保证消息文本、不保证 lineno/colno 属性 -> 用
   r"at line (\d+), column (\d+)" 提取；失败则 line=column=0 并保留原文。
3. 任何语法错误 -> IMPORT_SYNTAX_ERROR，一条都不应用（全有或全无）。
4. 逐条语义校验：非法条目跳过并报 IMPORT_ENTRY_SKIPPED，其余入库为 draft
   （`origin='import'`、`local_path=NULL`、`size=NULL`）；
   sha256 原样保留（可空），不触发上传、不写 objects、不覆盖同 (profile,key) 的 status；
   同一 key 已有条目 → 仍按 `publish.feature` 保留多条目，不合并、不报冲突。
```

### 5.3 写（`tomlkit` + 原子替换）

```text
a. 已有文件 -> tomlkit.parse(原文)：保留注释/空行/表顺序；新文件才生成头部注释（此后永不重写）。
b. 按 (effective_dest, key) 重建 [[files]]；删除的块连同其上注释一起删；未知字段导出时丢弃并列入
   报告（服务器只认 4 字段，留着会让"客户端生成的文件服务器读不了"）。
c. 序列化 -> UTF-8 无 BOM、换行统一 LF（CRLF 也转 LF，否则 diff 会抖）。
d. 原子写：mkstemp(dir=target 同目录) -> write -> flush -> os.fsync -> close -> os.replace(tmp, target)
   -> 失败删 temp、旧文件不动、报 EXPORT_ATOMIC_REPLACE_FAILED。Windows 上目标被占用会 PermissionError，
   按 100/300/700 ms 重试 3 次（杀软/资源管理器持句柄）；os.replace 只在同文件系统内原子，temp 必须同目录。
e. 成功后开写事务把本次覆盖条目的 `needs_reexport` 置 0，并**写一行日志**记导出摘要（目标路径、条目数、
   `sync_map.toml` 的 sha256、耗时）。导出记录**不进库**：没有 settings 表，也没有 `last_export_*` 列。
```

### 5.4 与 `configs/sync_map.toml` 对齐的样例

```toml
# sync_map.toml —— 由 bucket_publisher 生成（bucketsync publisher 0.1.0）
# 根目录 = srcds 运行根目录（srcds_linux 所在目录）；dest 相对它。
[[files]]
key = "maps/c1m1_hotel.vpk"
dest = "left4dead2/addons/c1m1_hotel.vpk"
sha256 = "9f2c4d0b6a1e8c3f5d7b9a0c2e4f6a8b0c2d4e6f8a0b2c4d6e8f0a2b4c6d8e0f"

[[files]]
key = "maps/stu_campus_08.vpk"
sync = false

[[files]]
key = "maps/original_name.vpk"
dest = "left4dead2/addons/display_name.vpk"
```

第 2 条演示省略形态（省略 `dest`/`sha256`，只写 `sync = false`），第 3 条演示重命名语义，
与仓内示例 2/4/5 逐条对应。

### 5.5 何时必须重新导出

| 变更 | `needs_reexport` | 原因 |
|---|---|---|
| 新增/删除条目、改 `key`/`dest`/`sha256`/`sync` | 是 | 直接改变文件内容 |
| 上传成功（draft/failed → uploaded） / 上传失败 | 是 | 条目在"导出/不导出"之间切换 |
| `objects` 命中且字段无变化；仅改 `local_path`（同 size/sha256）；应用启动 | 否 | 文件内容不会变 |

`needs_reexport` 只是提示，不承担正确性：导出永远按当次 `PublishPlan` 重算。

## 6. SQLite schema

### 6.1 连接 PRAGMA（每连接都设）

| PRAGMA | 值 | 理由 |
|---|---|---|
| `journal_mode` | `WAL` | 单写多读，读不阻塞写；启动读回校验，不是 `wal` 则 `STORE_WAL_UNAVAILABLE` 并降级 |
| `foreign_keys` | `ON` | SQLite 默认关闭，必须每连接开启，否则级联删除失效 |
| `busy_timeout` | `5000` | 吸收短锁竞争，不靠应用层重试 |
| `synchronous` | `NORMAL` | WAL 下崩溃最多丢最后一个事务，不会损坏库 |
| `query_only` | 读连接 `ON` | 物理上防读路径误写 |

工作区必须在**本地盘**：WAL 依赖 `-shm` 共享内存，SMB/NFS 上不可靠；检测到 UNC/网络路径时持久警告。

### 6.2 DDL（v1，完整可执行）

> **逻辑模型**：[`schema/pgdesign/schema.toml`](../schema/pgdesign/schema.toml)（`meta.version = 17`；8 表 /
> 68 列 / 9 条显式 FD / 7 个枚举 / 9 个标量类型），由 pgdesign v0.27.1 `generate --strict-nf`（rc=0）与
> `check --all --ignore-warnings`（PASS `nf`）机检；FD、逐表判定与警告处置见
> [SCHEMA-NORMALIZATION.md](SCHEMA-NORMALIZATION.md) §10。0.27.1 镜像没有 SQLite 输出，所以下面的
> SQLite DDL 是物理实现目标，两份必须语义同步；改任一侧都要重跑审计。

```sql
-- workspace.sqlite，PRAGMA user_version = 1（v1 尚未发版；迁移器的 `_migrate_v1` 就是本围栏，
-- 既有库走 §6.5 的迁移流程）
-- 本围栏是物理目标；实现侧由 SQLAlchemy 2.0 ORM metadata 生成（ADR-022），两者必须语义同步：
-- 改这里必须同时改 infrastructure/catalog 的映射，并重跑 §6 快照测试与 pgdesign 审计。
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
PRAGMA synchronous = NORMAL;
CREATE TABLE profiles (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,     -- 删除不复用，旧 session 不会认错桶
  name       TEXT    NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 64),
  endpoint   TEXT    NOT NULL CHECK (length(trim(endpoint)) >= 1),
  region     TEXT    NOT NULL CHECK (length(trim(region)) >= 1),   -- v1 收紧：不再允许 ''
  bucket     TEXT    NOT NULL CHECK (length(trim(bucket)) >= 1
                                     AND bucket NOT LIKE '%/%'),
  path_style INTEGER NOT NULL DEFAULT 1 CHECK (path_style IN (0, 1)),
  revision   INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  UNIQUE (endpoint, bucket, region, path_style)     -- "同一个桶"的自然键
);
CREATE TABLE profile_capabilities (
  profile_id            INTEGER PRIMARY KEY
                        REFERENCES profiles (id) ON DELETE CASCADE,  -- 1:1，一行一 profile
  probe_version         INTEGER NOT NULL DEFAULT 0 CHECK (probe_version >= 0),
  probed_at             INTEGER NOT NULL,
  s3_standard           INTEGER NOT NULL CHECK (s3_standard IN (0, 1)),
  sha256_single_put     INTEGER NOT NULL CHECK (sha256_single_put IN (0, 1)),
  sha256_multipart_part INTEGER NOT NULL CHECK (sha256_multipart_part IN (0, 1)),
  multipart             INTEGER NOT NULL CHECK (multipart IN (0, 1)),
  revision              INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1)
);
CREATE TABLE profile_capability_degraded (
  profile_id INTEGER NOT NULL REFERENCES profiles (id) ON DELETE CASCADE,
  code       TEXT    NOT NULL CHECK (code <> ''),  -- 稳定 UPPER_SNAKE 降级码，不是自由文本
  PRIMARY KEY (profile_id, code)
) WITHOUT ROWID;
CREATE INDEX idx_profile_capability_degraded_profile
  ON profile_capability_degraded (profile_id);
CREATE TABLE entries (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id     INTEGER NOT NULL REFERENCES profiles (id) ON DELETE CASCADE,
  key            TEXT    NOT NULL CHECK (key <> ''),
  dest           TEXT    CHECK (dest IS NULL OR dest <> ''),
  sync           INTEGER NOT NULL DEFAULT 1 CHECK (sync IN (0, 1)),
  sha256         TEXT    CHECK (sha256 IS NULL
                         OR (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*')),
  local_path     TEXT    CHECK (local_path IS NULL OR local_path <> ''),
  size           INTEGER CHECK (size IS NULL OR size >= 0),
  origin         TEXT    NOT NULL DEFAULT 'manual'
                 CHECK (origin IN ('manual', 'import')),
  status         TEXT    NOT NULL DEFAULT 'draft'
                 CHECK (status IN ('draft', 'uploaded', 'failed', 'disabled')),
  revision       INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
  needs_reexport INTEGER NOT NULL DEFAULT 1 CHECK (needs_reexport IN (0, 1)),
  created_at     INTEGER NOT NULL,
  updated_at     INTEGER NOT NULL,
  CHECK (key NOT LIKE '%://%')      -- URL 形态的 key 在桶里会被二次转义（§4.1）
);
CREATE INDEX idx_entries_profile_status ON entries (profile_id, status, sync);
CREATE INDEX idx_entries_profile_key    ON entries (profile_id, key);
CREATE INDEX idx_entries_profile_dest   ON entries (profile_id, dest);
CREATE TABLE objects (
  profile_id      INTEGER NOT NULL REFERENCES profiles (id) ON DELETE CASCADE,
  key             TEXT    NOT NULL CHECK (key <> ''),
  size            INTEGER CHECK (size IS NULL OR size >= 0),
  etag            TEXT    CHECK (etag IS NULL OR etag <> ''),
  checksum_sha256 TEXT    CHECK (checksum_sha256 IS NULL
                            OR (length(checksum_sha256) = 64
                                AND checksum_sha256 NOT GLOB '*[^0-9a-f]*')),
  checksum_level  TEXT    NOT NULL DEFAULT 'none'
                  CHECK (checksum_level IN ('none', 'full_object', 'composite', 'local_only')),
  last_modified   INTEGER,
  last_seen_at    INTEGER NOT NULL,
  state           TEXT    NOT NULL DEFAULT 'unknown'
                  CHECK (state IN ('unknown', 'pending', 'uploaded', 'failed', 'corrupt')),
  drift           TEXT    NOT NULL DEFAULT 'unknown'
                  CHECK (drift IN ('unknown', 'clean', 'remote-missing', 'remote-drift')),
  revision        INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
  PRIMARY KEY (profile_id, key)
) WITHOUT ROWID;
CREATE TABLE upload_sessions (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id INTEGER NOT NULL REFERENCES profiles (id) ON DELETE CASCADE,
  key        TEXT    NOT NULL CHECK (key <> ''),
  size       INTEGER NOT NULL CHECK (size > 0),
  sha256     TEXT    NOT NULL CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  upload_id  TEXT    NOT NULL CHECK (upload_id <> ''),
  part_size  INTEGER NOT NULL CHECK (part_size >= 16777216),        -- 16 MiB
  state      TEXT    NOT NULL DEFAULT 'pending'
             CHECK (state IN ('pending', 'uploading', 'completing', 'completed', 'aborted', 'expired')),
  attempts   INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  revision   INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  CHECK (size <= part_size * 10000)                                 -- max_parts 硬上限
);
CREATE UNIQUE INDEX ux_upload_sessions_resumable
  ON upload_sessions (profile_id, key, sha256) WHERE state IN ('pending', 'uploading', 'completing');
CREATE INDEX idx_upload_sessions_profile_state ON upload_sessions (profile_id, state);
-- S-1（SCHEMA-NORMALIZATION）：upload_id 是语义候选键，补唯一索引把 BCNF 缺口落到结构上
CREATE UNIQUE INDEX ux_upload_sessions_upload_id ON upload_sessions (upload_id);
CREATE TABLE upload_parts (
  session_id      INTEGER NOT NULL REFERENCES upload_sessions (id) ON DELETE CASCADE,
  part_number     INTEGER NOT NULL CHECK (part_number BETWEEN 1 AND 10000),
  etag            TEXT    NOT NULL DEFAULT '',
  checksum_sha256 TEXT    CHECK (checksum_sha256 IS NULL
                            OR (length(checksum_sha256) = 64
                                AND checksum_sha256 NOT GLOB '*[^0-9a-f]*')),
  size            INTEGER NOT NULL CHECK (size > 0),
  state           TEXT    NOT NULL DEFAULT 'planned'
                  CHECK (state IN ('planned', 'uploading', 'uploaded', 'failed', 'unknown')),
  revision        INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
  updated_at      INTEGER NOT NULL,
  PRIMARY KEY (session_id, part_number),
  CHECK (state <> 'uploaded' OR etag <> '')
) WITHOUT ROWID;
-- 注意：这里**没有** settings / plugin_state / settings_kv / log / event 表，
-- 也没有任何 JSON 列。配置在 data_dir/config.toml 与 data_dir/ui.toml；
-- 插件元数据在 data_dir/plugins/；日志走 stdlib logging（§6.3 有"不要加回来"清单）。
CREATE TABLE schema_migrations (
  version     INTEGER PRIMARY KEY,
  applied_at  INTEGER NOT NULL,
  app_version TEXT    NOT NULL,
  checksum    TEXT    NOT NULL   -- 该版本 DDL 文本的 sha256，检测手改
) WITHOUT ROWID;

PRAGMA user_version = 1;
```

### 6.3 设计要点

`entries` **没有** `UNIQUE(profile_id, key)`（`publish.feature` 允许两个条目共用一个 key），也**没有**
`UNIQUE(profile_id, dest)`（Gherkin 要求重复 dest 共存、只拦导出，且 `dest` 可为 `NULL`，唯一约束表达
不了"生效值重复"）。`upload_parts` 用 `WITHOUT ROWID` 复合主键：天然按 `(session_id, part_number)` 聚簇，
ListParts 对齐与"补缺失分片"的差集都是索引顺序扫描。`ux_upload_sessions_resumable` 保证同一 key +
同一 sha256 只有一个可续传会话；换内容 → 新 sha256 → 新会话，旧的由 application 显式 `aborted`。
`size` 一律字节，**没有** `size_bytes` 别名（与统一表名一致）。`AUTOINCREMENT` 是刻意的：清空工作区后
id 不复用，旧 `upload_parts`/UI 选中项不会指到新条目。索引用途：`idx_entries_profile_status`（状态筛选/
批次选择）、`idx_entries_profile_key`（同 key 多条目、联查 objects）、`idx_entries_profile_dest`（冲突扫描）、
`idx_upload_sessions_profile_state`（未完成发布提示、切桶前检查）、
`idx_profile_capability_degraded_profile`（按 profile 取降级码，主键左前缀已可覆盖但保留以对齐逻辑模型）。

**表与索引清单（v1 一次建全，不存在"先 7 张再补"的中间态）**：8 张表 = `profiles`、`profile_capabilities`、
`profile_capability_degraded`、`entries`、`objects`、`upload_sessions`、`upload_parts`、`schema_migrations`；
7 个显式索引（见上）+ `profiles` 的 `UNIQUE` 自动索引；4 张 `WITHOUT ROWID`（`objects`、
`profile_capability_degraded`、`upload_parts`、`schema_migrations`）；6 条外键全部 `ON DELETE CASCADE`。
删一个 profile 会级联 6 张表（`entries`/`objects`/`profile_capabilities`/`profile_capability_degraded`/
`upload_sessions`/`upload_parts`），这是 pgdesign `W014` 的来源——处置是**保留 CASCADE + 删除须二次确认**，
不改 `RESTRICT`（孤儿条目/断点比误删更难修）。

**为什么四张表没有 `created_at`**（pgdesign `W005`）：`objects.last_seen_at`、`profile_capabilities.probed_at`、
`upload_parts.updated_at`、`schema_migrations.applied_at` 已经是各自生命周期的**第一个时间戳**；
再加 `created_at` 是同一事实的第二个存放点，会重新引入本仓库正在清理的冗余。

**已删除的表（不要加回来）**：
- `settings`：键值 + JSON 的 EAV 属性包，**整表移除**。应用配置在 `data_dir/config.toml`
  （`[workspace] active_profile_id`、`[upload]`、`[export]`、`[probe]`），UI 偏好在 `data_dir/ui.toml`
  （主题/语言/窗口几何/rail 折叠/onboarding/列宽）。配置是强类型、低频、字段集合固定的少量项，
  TOML 有字段名与类型，比 `key + JSON value` 更可约束。
- `plugin_state` 及任何插件元数据：插件启用态在 `data_dir/plugins/state.toml`，单插件配置在
  `data_dir/plugins/<id>/config.toml`，由 plugin host 独占写。工作区库对插件**零依赖**（拷走工作区
  不带走插件状态，反之亦然）。
- 任何日志/事件/审计表：日志走 stdlib `logging` → `data_dir/logs/publisher.log`（`RotatingFileHandler`，
  纯文本），诊断 JSONL 写同级目录；库内没有 `log`/`event`/`error` 表。**日志绝不进数据库**。
- 任何 JSON 列：全库 0 个。探测快照拆成 `profile_capabilities` 的列，降级原因拆成
  `profile_capability_degraded` 的行。

**连接状态（`ConnectivityState`）不落库**：它是进程内投影（内存）+ 日志。启动显示离线态只读内存投影与
`publisher.log` 末尾，**不探网、不查表**；一次成功探测更新内存并写日志，失败写 `JobFinished`/日志。
原 R2-14 的"三个 `connectivity.*` 键落 settings"方案随 `settings` 表一起取消（§13-6、§13-7）。

### 6.4 单写者队列

- **写**：进程内一个 `CatalogWriter` 线程、一个写连接；所有写经 `CatalogStore.write(fn)` 进
  `queue.Queue` 串行执行（`fn` 拿写连接、返回值原样传回；不做 UnitOfWork——单进程单写线程，事务边界就是
  “执行一次 fn”）；写事务用 `BEGIN IMMEDIATE`（避免读事务升级写事务时互等）。
- **读**：每个工作线程各自开连接（`query_only=ON`），WAL 下不与写互斥。UI 主线程只读 application
  给的内存投影，不自己查库。
- **为什么**：`busy_timeout` 只能吸收毫秒级竞争；4 个并发上传 + UI 编辑会产生数百次小写，靠重试
  必然出现 `database is locked` 与不可预测的慢。
- **多进程**：工作区根放 `.lock`（`msvcrt.locking`/`fcntl.flock` 独占）；拿不到锁 → 只读浏览，
  禁用发布与导出，而不是共享写库。

### 6.5 迁移

```text
版本源：PRAGMA user_version（权威）；schema_migrations 记录历史与 checksum（审计）。
- SCHEMA_VERSION = MIGRATIONS[-1].version；每个迁移独立函数 _migrate_vN(conn)，只做 v(N-1) -> vN；
  不调 domain/application、不读任何 TOML 配置（配置在库外，迁移只动 DDL）。
- BEGIN EXCLUSIVE 事务内串行执行；成功后在事务内写 schema_migrations 并 PRAGMA user_version = N
  （PRAGMA 不受事务保护，必须最后写；中途崩溃时取 user_version 与 max(version) 的较小值重放）。
- 新库也走迁移器：`_migrate_v1` 就是 §6.2 的围栏（含末尾 `PRAGMA user_version = 1`），从 v1 一路跑到
  最新，不做"只建最新表"的捷径（保证升级路径被测到）。§6.2 的围栏也可被 `sqlite3` 单独执行，
  用于文档/测试里的 schema 自检，两者必须字节语义一致。
- user_version > SCHEMA_VERSION -> STORE_SCHEMA_TOO_NEW，只读打开并提示客户端过旧，绝不降级写。
- 迁移前复制 workspace.sqlite -> workspace.sqlite.bak.v<from>，成功后保留最近 2 份，失败用备份覆盖
  并保留 .failed 现场。
```

| version | 内容 |
|---|---|
| 1 | 建 8 张表（`profiles`/`profile_capabilities`/`profile_capability_degraded`/`entries`/`objects`/`upload_sessions`/`upload_parts`/`schema_migrations`）+ 7 个显式索引 + 全部 CHECK/FK（6.2），并把 `user_version` 置 1。**一次性修正**：`objects.state` 含 `corrupt`、`entries.local_path/size` 可空且含 `origin`、`objects.checksum_level`、`entries.key` 禁 `://` |
| 2 | 预留：`file_hashes(path, size, mtime_ns, sha256, computed_at)`，若要跨 profile 共享摘要。**不含**任何配置/日志/插件表 |

**不做 v2 重建**：ADR-013 原本要求“`corrupt` 走 migration v2 重建 `objects`”，但 v2 已被 `file_hashes` 预留，
且 v1 尚未发版——正确做法是把这些修正**直接写进 v1 DDL**，不存在“v2 重建表”这条路径。后续任何改列约束
（只在发版后）才按 SQLite 官方 12 步：建 `_new` 表 → `INSERT SELECT` → 删旧表 → 重命名 → 重建索引 →
`PRAGMA foreign_key_check`；`PRAGMA foreign_keys` 只能在事务外切换。

### 6.6 ORM 与乐观锁（ADR-022，不可协商）

**访问方式**：`infrastructure/catalog` 用 SQLAlchemy 2.0 ORM（declarative mapping + `Session`）实现
`CatalogStore`；**禁止裸拼 SQL**（`f"SELECT ..."`、字符串拼接、`text("UPDATE ...")`）做数据访问。
只有 PRAGMA、`BEGIN IMMEDIATE`、`PRAGMA user_version` 与 DDL 生成可以使用方言级 API。表结构以 ORM
metadata 为准，本文 §6.2 是语义对照；`test_catalog_orm_policy.py` 扫描包内禁止 `import sqlite3`、
`.execute("SELECT/INSERT/UPDATE/DELETE` 与 `text("SELECT...`。

**乐观锁**：`profiles`、`profile_capabilities`、`entries`、`objects`、`upload_sessions`、`upload_parts`
六张可变表都有 `revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1)`；`profile_capability_degraded`
与 `schema_migrations` 是子表/追加表，分别随父行覆盖、迁移一次性写，不单列版本。

```text
读：SELECT 返回实体 + revision（UI/服务保存它，不自己造）
写：UPDATE/DELETE ... WHERE pk = ? AND revision = <读到的值>；影响 0 行 → RevisionConflict
    适配器在事务内先 compare 再 flush；SQLAlchemy `version_id_col` 在 flush 时再兜一层
插入：append-only，无期望值；同主键冲突由 UNIQUE 约束报错
```

| 操作 | 期望值来源 | 冲突行为 |
|---|---|---|
| `update(entry)` / `delete(entry_id, expected_revision)` | 调用方读取的 `entry.revision` | `RevisionConflict`，不写、不部分提交 |
| `delete_many(entries)` | 每行的 revision | 任一行不符 → 整个事务回滚 |
| `mark_reexported(entries)` | 每行的 revision | 不符的行留在 `stale_entry_ids`，不归零 |
| `capabilities.replace(cap, expected_revision)` | 上次探测行的 revision；无行时 `None` | 不符 → 旧快照原样保留 |
| `objects.insert/update`、`uploads.update`、`upload_parts.update` | 读取到的行 revision | 同上 |

失败原因只走 `JobFinished`/日志，**没有“强制覆盖”参数、没有 `force=True`、没有绕过版本检查的批量 UPDATE**。
需要“最后写入者胜”的场景一律先重读、再带新 revision 重试——重试由用例层显式决定，适配器不静默重试。

## 7. 缓存

**探测快照（`profile_capabilities` + `profile_capability_degraded`）**：`profile_capabilities` 是
**持久化的"最近一次探测结果"**（一行一 profile），不是 JSON blob：`probe_version`/`probed_at` 记录
"什么时候用哪版探测协议量的"，四个 bool 是能力位，降级原因落在子表。写入：只在"测试连接"或上传前的
显式探测时**整行覆盖**（同一事务内先删 degraded、再 `INSERT OR REPLACE` 快照与 degraded 行）；
读取：`[probe] cache_ttl`（`data_dir/config.toml`）内的快照直接复用，超过 TTL 只把 UI 标成"陈旧"，
**不自动重探**（启动不探网）。删 profile 时两张表随 `CASCADE` 消失；无行 = 从未探测。

**对象缓存（`objects`）**：键 `(profile_id, key)`——换 endpoint/bucket/region/path_style 就是新 profile，
"切桶不串缓存"由 schema 保证，不靠应用层记得清。写入：上传完成（`state=uploaded`、`drift=clean`）、显式刷新
（`clean`/`remote-drift`/`remote-missing`）；**导入清单不写**（导入不代表远端存在）。用途：给"跳过重复
上传"与远端元数据展示提供本地依据——`catalog.feature` 明确允许"本地大小/时间/SHA-256 一致就不
Head/List"，所以它是**跳过判断的本地依据**，但**不是远端权威**：显式刷新结果优先，`remote-missing`
后必须重传，缓存丢失/重建不影响桶内对象，写清单的 `sha256` 永远取 `entries.sha256`（本地整文件）、
绝不取 multipart composite。UI 的"陈旧"角标按 `last_seen_at` 与固定 TTL（默认 7 天，常量而非配置项）
比较，**只影响角标**，不触发自动网络请求（Gherkin：启动不自动列桶）；显式刷新只刷选中/当前页。

损坏（R-13）：`PRAGMA integrity_check` 失败或文件打不开时，**启动不自动改名、不自动建空库**——以只读打开并弹“工作区修复”对话框（从
`workspace.sqlite.bak.vN` 恢复 / 导出可读数据后新建 / 退出），保留原文件与现场。只有 `objects` 是纯缓存，
允许一键静默重建，但**重建只重建远端字段**：`state`/`drift` 是本地真值（`pending` 用于崩溃恢复），
必须先读出来再写回（`INSERT … SELECT profile_id,key,state,drift FROM objects` 之外再逐个 Head 刷新），
不能"清空再插入"；`entries`/`profiles`/`upload_sessions` 是用户数据，删除必须在该对话框内二次确认。

**文件摘要缓存**：键 `(local_path, size, mtime_ns)`，落库在 `entries` 的 `local_path + size + sha256`，
另加进程内 LRU（同一文件被多条目引用时省一次重算）。命中：`st_size` 与 `st_mtime_ns` 一致 → 复用
`entries.sha256`。失效：size/mtime 变 → 重算（结果相同只更新 size/mtime，不重传）；文件不存在 →
`ENTRY_LOCAL_FILE_MISSING`、`sha256` 置空、不参与发布；导入无 sha256 → 首次发布时算。FAT32/exFAT 的
mtime 只有 2 秒精度，`copy` 保留 mtime 时可能"内容变了但三元组没变"，故上传前对命中条目默认再做一次
"读文件算 sha256 与记录比对"（行为写死，不受配置/库内开关影响）。缓存**只能**用于跳过重算，导出/上传
的 sha256 必须是当前文件算出的或与三元组严格一致的值。

## 8. 凭据模型

`CredentialSource`（**运行期解析值，不落库**）：`env`（进程环境齐全）、`dotenv`（至少一键来自 `.env`）、`missing`
（缺至少一个必需键）。必需键 `BUCKET_ACCESS_KEY`、`BUCKET_SECRET_KEY`，可选 `BUCKET_SESSION_TOKEN`。
解析顺序（先命中的**完整**组合胜出，不混用来源）：

```text
1. 进程环境三键齐备            -> ENV
2. exe 同目录 .env：
     frozen(PyInstaller) -> Path(sys.executable).resolve().parent / ".env"
     源码运行            -> Path(__file__).resolve().parents[3] / ".env"   # publisher/ 项目根
3. 都没有 -> MISSING
```

**来源不进库**：`profiles` 没有 `credential_source` 列（v1 已删），来源在每次启动 / 每次上传前重新解析，
改 `.env` 或切 profile 立即生效，不存在"库里记的来源已过期"这类不一致。写进日志的只有来源类别与键名
形态，**永不写值**。

路径计算统一走 `infrastructure/packaging/paths.py`（ARCH §9）；这里的 `parents[3]` 是**文档基准值**，
实现只允许在 `paths.py` 里出现一次。文件位于 `publisher/src/bucket_publisher/infrastructure/credentials/`，
`parents[2]` 只到 `bucket_publisher/`，不是项目根——原写法深一层，`.env` 永远找不到。

路径规则：**从不用 CWD 搜索**（`distribution.feature` 要求"以 exe 所在目录定位"；快捷方式启动时 CWD
常是 `C:\Windows\System32`）；`resolve()` 后判断，`.env` 是目录则视为不可读；
`BUCKET_PUBLISHER_ENV_FILE` 可显式指定路径，**仅测试/开发**，不显示在 UI、不写库。`.env` 权限宽松
（其他用户可读）时 warning；路径可显示（不是秘密），值永不显示。

解析实现：用 `python-dotenv` 取值，外面套一层**行级预扫描**——`dotenv_values` 会静默丢弃非法行且
不给行号，而 `distribution.feature` 要求"报告行号和错误类型、不加载该行、其余合法键仍可用"。
预扫描：跳过空行与 `#`；`KEY=VALUE`（`=` 两侧允许空白）；可选 `export ` 前缀；成对引号才去引号；
非法行报 `CRED_INVALID_DOTENV_LINE`（只报行号与键名形态，**不回显值**）并继续。

| 分类 | 触发 | 表现 |
|---|---|---|
| `missing` | 一个必需键都没有 | 列出缺失键名 + "打开 .env 所在目录"；不发起上传 |
| `partial` | 只有部分键 | `CRED_PARTIAL`，params 只放缺失键名 |
| `invalid` | `.env` 不可读/行非法/值含 NUL | `CRED_DOTENV_UNREADABLE` 或 `CRED_INVALID_DOTENV_LINE`；保留已解析的合法键 |
| `session_expired` | 可选键 `BUCKET_SESSION_TOKEN` 已过期（服务端返回 `ExpiredToken`/`TokenRefreshRequired`） | `CRED_SESSION_EXPIRED`（error，params 仅 `profile_id`；`message_key = credential.session_expired`）；**不自动刷新**（无刷新端点），提示重新获取临时令牌；与 upload_id 失效的 `upload.err.session_expired` 是两个码 |

UI 只显示来源（`environment`/`.env`）、每个键"已配置/缺失"、`.env` 路径；**不显示任何前缀或掩码片段**
（AK 前缀本身可定位账号）。日志、`objects`、`entries`、`config.toml`/`ui.toml`、导出的 TOML 一律不含凭据值；
S3 原文进日志或 `JobFinished.error_detail` 前过滤 `Authorization`/`X-Amz-*` 头。

## 9. 错误与事件

| 分类 | 基类 | 携带 | 典型 code | i18n 前缀 |
|---|---|---|---|---|
| 校验 | `ValidationFailure` | `tuple[ValidationIssue,...]` | `KEY_*`/`DEST_*`/`SHA256_*` | `validation.*` |
| 冲突 | `ConflictError` | 冲突条目 id 列表 | `DEST_CONFLICT_DUPLICATE`/`UPLOAD_IN_PROGRESS` | `validation.dest.conflict_*`/`upload.*` |
| 存储 | `StorageError` | `path`、底层 `OSError` | `STORE_*`/`EXPORT_*` | `store.*`/`validation.export.*` |
| 凭据 | `CredentialError` | `missing_keys`、`source` | `CRED_*`（含 `CRED_SESSION_EXPIRED`） | `credential.*` |
| 未知 | `UnknownFailure` | `repr(exc)` | — | `error.unknown` |

领域错误只带 code + params，不带已翻译文本：UI 用 `issue.message_key` + `params` 走
`Translator.tr(key, default, **params)`（链 = 当前语言 → zh-CN → default → “—”，永不显示键名），运行中切语言无需重算错误。底层异常只进 `cause`/`JobFinished.error_detail` 与日志，
在详情折叠区显示英文原文、不翻译（`i18n.feature` 允许保留对象存储原始错误）。每个 code 必须有
zh-CN 与 en-US 词条；缺键由 `default` 兜底并计入 `missing_keys()`（CI 断言为空集）。

**错误详情只存在于事件与日志**：库内没有任何错误文本列（`entries.last_error` 已删除），
`status=failed` 只保留"结果"（§3）；要回答"为什么失败"只有两条路——订阅 `JobFinished`
（`error_code` + `error_detail`），或翻 `publisher.log`。这是刻意的：日志是可轮转、可脱敏、可外发的
诊断载体，数据库是业务真值，两者不互相兼职。

| 事件 | 载荷（**本表是唯一权威**） | 时机 | 频率 |
|---|---|---|---|
| `EntryChanged` | `entry_id`、`profile_id`、`change∈{created,updated,deleted,status}`、`fields`、`revision`、`at` | 条目写库成功后 | 每次写 |
| `JobProgress` | `job_id`、`entry_id`、`key`、`uploaded_bytes`、`total_bytes`、`part_states`、`bytes_per_sec`、`class_a_estimate` | 分片完成/失败、状态切换 | 节流 5–10 Hz |
| `JobFinished` | `job_id`、`entry_ids`、`outcome∈{succeeded,failed,canceled}`、`error_code`、`error_detail`、`class_a_estimate` | job 终态 | 每 job 一次 |
| `LocaleChanged` | `locale` | 切语言 | 每次切换 |
| `ProfileChanged` | `profile_id` | 切 profile / 改 endpoint | 每次切换（先于该 profile 的任何上传） |

`JobFinished.entry_ids` 是**列表**：同一 `(profile,key)` 的 N 个条目共享一次上传，job 成功后这些条目一并置
`uploaded`（R-11）。`part_states` 是长度 n 的枚举数组（`planned/uploading/uploaded/failed/paused`），UI 分片条带直接用。
`JobProgress` 的 `entry_id` 取该组第一条目（单条目时即它自己）；跨 job 合并由 UI 的 `EventPump` 负责。
`LocaleChanged`/`ProfileChanged` 只走事件，不再有 `on_locale_changed`/`on_profile_changed` 钩子（R-19）。

不变量：事件是 frozen dataclass、不含 secret、不含绝对 `local_path`（只放 basename）；`JobFinished`
必发且仅发一次（含取消与异常路径）；`JobProgress` 可丢帧，`EntryChanged`/`JobFinished` 不可丢。
application 只依赖 `EventBus.publish(event)`，Qt 信号适配只在 `ui/`。

## 10. 不变量与并发

| 数据 | 唯一合法写入方 | 说明 |
|---|---|---|
| `workspace.sqlite`（全部 8 张表） | `CatalogStore`（进程内 `CatalogWriter` 单写线程） | 唯一写入口；任何模块不得直连 sqlite 写（`ui/` 出现 `sqlite3` 即架构违规） |
| `entries.key/dest/sync` | application（`update_entry`） | UI 只提议，application 校验+写库+发事件 |
| `entries.status` | application | 见第 3 节；adapter 不得写 |
| `entries.sha256/size` | application（哈希/stat 结果） | UI 只读展示 |
| `entries.needs_reexport` | application | 由变更类型推导，不由 UI 置位 |
| `objects.*` | application（上传完成/显式刷新） | 只有 `drift` 的后两值由刷新写 |
| `profile_capabilities` / `profile_capability_degraded` | application（探测用例，整行覆盖） | 只有"测试连接"/显式探测写；启动不探网；`[probe] cache_ttl` 只影响"陈旧"标记 |
| `upload_sessions`/`upload_parts` | application（上传编排） | UI 只能发暂停/继续/取消/清理断点命令 |
| `profiles.*` | application（profile 增删改用例） | UI 通过用例改，不能 `UPDATE`；改桶参数视为新 profile（见第 11 节"profile 迁移"） |
| `data_dir/config.toml` | `ConfigStore` | 应用配置：`[workspace] active_profile_id`、`[upload]`、`[export]`、`[probe]`；原子替换写 |
| `data_dir/ui.toml` | `UiSettings` | UI 偏好：主题/语言/窗口几何/rail 折叠/onboarding/列宽；UI 只经它读写 |
| `data_dir/plugins/state.toml`、`data_dir/plugins/<id>/config.toml` | plugin host | 插件启用态与单插件配置；与工作区库完全隔离 |
| `data_dir/logs/publisher.log`（+ 诊断 JSONL） | 各模块的 stdlib logger | 只写文本；日志是诊断权威，库不存日志 |

- **UI 绝不直连 sqlite**：`ui/` 出现 `sqlite3` 视为架构违规（CI grep 拦）。这样同时消灭"UI 线程卡
  磁盘 I/O"与"绕过校验写状态"两类 bug。
- **单写者 + 读快照**：写全走 `CatalogWriter`，读各自连接；UI 展示 application 维护的内存投影，
  收事件增量更新。
- **导出/导入 vs 上传**：导出在一个**读事务**里取快照（entries+objects），**事务外**写 TOML
  （不长时间持锁）；写成功后开写事务把覆盖条目的 `needs_reexport` 置 0，并比对快照 revision——期间
  被改的条目重新置 1 并在报告里提示"导出后有改动，建议重新导出"。导入先完整解析+校验（纯内存），
  再在**一个**写事务里插入全部条目，失败则一条不进。
- **切桶/改 endpoint**：存在 `state ∈ {pending,uploading,completing}` 的 session，**或 `JobRegistry` 里有该 profile 的
  running job（含单 PUT）**时拒绝，提示先完成/取消/清理；通过后旧 profile 的 session **原样保留**（只停止自动续传，
  不标 `expired`、不 abort；`expired` 只用于 TTL 与 `NoSuchUpload`）。**单实例**：工作区 `.lock` 独占，第二实例只读；
  **上传中改同一条目**：`update_entry` 检查该 `(profile,key)` 是否有 running job，有则拒绝并报 `UPLOAD_IN_PROGRESS`。

## 11. 迁移与兼容

schema 升级见 6.5：失败必须回滚到备份并保留现场（`workspace.sqlite.failed-v<n>`）；不允许把"删库重建"
当默认修复路径（缓存可重建，`upload_sessions` 断点不能）。

| TOML 情况 | 策略 |
|---|---|
| 已知字段类型不符 | error，该条跳过，报 index/line |
| 未知字段（条目内/顶层） | warning `IMPORT_UNKNOWN_FIELD`；导入后保留在内存条目上供展示，导出时**丢弃**并列入报告 |
| 历史字段名 | `LEGACY_FIELD_MAP`（初始为空）；命中则 info `IMPORT_LEGACY_FIELD`，按新名使用 |
| `dest` 目录形态但语义等价 | 允许，导出时规范化（5.1） |
| 缺 `sha256` / 缺 `sync` | 允许；前者发布时补算并回填 `entries.sha256`，后者视为 `true` |
| `[[files]]` 以外的表 | warning + 忽略，不写入导出文件 |

理由：导出文件是**给下载端吃的**，写侧必须收敛到 4 个字段；读侧要宽容且可诊断（用户手改过、或来自
其它工具），但绝不在用户不知情时删数据——所有丢弃都进导出报告。

**profile 迁移**：`UNIQUE(endpoint, bucket, region, path_style)` 定义"同一个桶"，改任一项 = 新 profile；
旧 profile 及 `objects`/`upload_sessions` 保留（断点仍可回旧桶续传，符合"不把旧桶 upload_id 用于新桶"）。
`data_dir/config.toml` 的 `[workspace] active_profile_id` 是当前 profile 的**唯一权威**（QSettings 不再存
`profile/last_id`，见 ARCH §7/§9 与 UI §12），旧 profile 不删。**条目按 profile 隔离**：
`uploaded` 只能相对**某个桶**为真，条目跨桶共享会让导出到桶 B 的清单出现"从没上传到 B"的对象，
直接违反 `publish.feature`。跨桶复用走显式用例 `copy_entries_to_profile`：复制
key/dest/sync/local_path/sha256，`status` 重置 `draft`、`needs_reexport=1`，**不复制** `objects` 与
session。删除 profile 是 `ON DELETE CASCADE`，须二次确认（连带删条目与断点）。

| 操作 | 失败点 | 回滚 |
|---|---|---|
| 导出 | 写 temp / `os.replace` 失败 | 删 temp；旧文件不动；`needs_reexport` 不改 |
| 导入 | 解析/校验失败、写事务失败 | 未写库或 `ROLLBACK`，一条不应用 |
| 迁移 | 任意步骤失败 | 事务回滚 + 备份覆盖，保留 `.failed` 副本 |
| 上传 | 分片失败 | 不改 entry 状态；session/parts 保留断点 |
| 配置写入（`config.toml`/`ui.toml`） | 原子替换失败 / TOML 解析失败 | 旧文件不动、删 temp；UI 保留旧值并提示 |

## 12. 测试策略

- **domain 纯单测**（pytest，无 Qt/boto3/sqlite）：每个 code 至少一正一反例；覆盖/重命名/目录/省略四类；
  默认 dest 与 `map_entries.feature` 的 4 行例子逐条对齐；key 生成四步（按扩展名前缀/去扩展名/转义/`-N` 后缀）、
  `materials/x/y.vmt → materials/y` 与 `origin=import` 的 `local_path/size=NULL` 分支。
- **导入→绑定→发布**：`attach_local_file` 后 `size/sha256` 回填、`objects` 记录刷新、`ENTRY_LOCAL_FILE_MISSING` 消失且 `status` 不变；
  未绑定时发布前置逐条预检后聚合，整批阻断并**一次列出全部**违规条目；`size=NULL` 时 `PublishPlan.totals.unknown_size_count` 计数、
  `total_bytes` 不累加；0 字节走 `UPLOAD_EMPTY_FILE`（发布层拒绝、引擎层放行）。
- **DDL 快照**：v1 建表语句的 sha256 与 `schema_migrations.checksum`、`PRAGMA table_info` 断言的列集一致
  （防“文档改了、DDL 没改”的幽灵）；同时断言 `sqlite_master` 里**没有** `settings`/`plugin_state`/`log`/
  `event` 表，且没有任何列被声明为 JSON 文本容器（列类型只有 INTEGER/TEXT，约束全在 CHECK/FK 里）。
- **property-based**（hypothesis，生成器覆盖 `/`、`\`、`..`、`.`、`%2e%2e%2f`、`%`、控制字符、emoji、
  NFD、超长段）：P1 `effective_dest` 若产出则必为相对路径、无 `..` 段、不以 `/` 开头；P2
  `normalize_dest` 幂等；P3 任何逃逸构造（前导 `../`、`a/../../b`、`%2E%2E%2F`）必产
  `DEST_ROOT_ESCAPE` 或更早的 error；P4 解码引入的分隔符被重新校验（`%2F` 后接 `..` 不能绕过）；
  P5 冲突检测与 O(n²) 两两暴力比较的冲突集合一致；P6 任意 unicode 下 `validate_key` 不抛异常；
  P7 `sync_map` 输出的 `(key, dest_effective, sync, sha256)` 集合与输入计划语义相等（round-trip）。
- **TOML**：注释保留、字段顺序、省略规则、语法错误行列、CRLF/BOM/未知字段；原子写（monkeypatch
  `os.replace` 抛 `PermissionError` 后旧字节不变）。
- **SQLite**：空库迁移到最新、v1→vN、`user_version` 高于应用、FK 级联、部分唯一索引、多线程写无
  `database is locked`、WAL 读不阻塞写。
- **凭据**：frozen vs 源码路径、env 优先、partial、非法行行号、**secret 不回显**（捕获日志/异常文本
  断言不含值）。
- **门禁**：架构测试（`ast` 断言分层与禁止 import）；泄漏测试（设置哨兵凭据，跑完整导入/导出/上传
  模拟后扫描 DB 全部单元格、`config.toml`/`ui.toml`/`plugins/*.toml`、日志文本、导出 TOML，断言不含哨兵值）；
  adapter 用 moto server / MinIO（可选）测 multipart 续传、`NoSuchUpload` 重建、checksum 能力降级与
  `profile_capabilities` 覆盖写（旧降级码不残留）。
- **配置/日志边界**：`config.toml`/`ui.toml` 字段类型与未知字段拒绝（`ConfigStore` 用 `tomllib` 读、`tomlkit`
  写，原子替换）；日志断言"每个 job 恰好一行终态记录、无 secret、无绝对路径"；断言代码里没有任何
  打开库内 `settings` 表的 SQL（移除后的回归保护）。

## 13. 已裁决记录（原“待定问题”，只记录理由）

1. **条目是否按 profile 隔离**：隔离（`entries.profile_id`，ADR-004）。`uploaded` 只相对某个桶为真；换桶看不到
   旧条目、需要 `copy_entries_to_profile`，这是接受的成本。
2. **默认 dest 前缀是否可配**：固定 `left4dead2/addons/`（D2，当前唯一目标游戏），前缀常量写死
   （`DEFAULT_DEST_PREFIX`），**不设配置项**；其它游戏须显式写 `dest`，避免导出随设置漂移。
3. **`sync = false` 且从未上传的条目是否允许导出**：允许（D3 / R-23），代价是清单里可能出现桶中不存在的 key
   （服务器会跳过）。范围只约束 `sync=true` 条目；`publish.feature` 那句话已按此澄清。
4. **`DEST_CASE_COLLISION` 是否升级为 error**：warning（D4）。Linux 区分大小写，升级为 error 会拒绝合法清单；
   若运维把 addons 挂到 SMB/Windows，警告提示风险但不篡改语义。
5. **`BUCKET_SESSION_TOKEN` 是否进第一版**：进 v1 仅透传（D5），过期报 `CRED_SESSION_EXPIRED`（`message_key = credential.session_expired`）、不自动刷新
   （无刷新端点）；键名与状态已写入 §4.7 与 §8。
6. **`settings` 表是否保留**：**不保留，已删除**。早期结论"EAV 但刻意"作废：配置是强类型、低频、字段集合
   固定的少量项，放进 `data_dir/config.toml` / `data_dir/ui.toml` 有字段名与类型，库内只留业务实体。
   代价是"配置写入没有事务"，用原子替换 + 启动校验兜底。`workspace.active_profile_id` 也随之搬到
   `config.toml`（§11）。
7. **日志/错误详情是否入库**：**不入库**。日志走 stdlib `logging` → `data_dir/logs/publisher.log`
   （轮转文本），诊断 JSONL 同级；删除 `entries.last_error`、`plugin_state.last_error` 与任何
   `log`/`event` 表。失败原因的唯一权威是 `JobFinished`（`error_code`/`error_detail`）与日志（§3/§9）。
8. **插件元数据是否入库**：**不入库**。`data_dir/plugins/state.toml` 与 `data_dir/plugins/<id>/config.toml`
   由 plugin host 独占写；工作区库对它零依赖（拷走工作区不带走插件状态，删库不影响插件启用态）。
9. **探测快照是否留在 `profiles`**：**不**。`profile_capabilities`（1:1，一行一 profile，整行覆盖）+
   `profile_capability_degraded`（子表，一行一 code）；身份表与易变观测分离，降级原因满足 1NF。
   判定理由见 §2 与 [SCHEMA-NORMALIZATION.md](SCHEMA-NORMALIZATION.md) §6.7。
