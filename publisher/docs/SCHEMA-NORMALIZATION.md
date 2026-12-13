# Publisher 工作区 SQLite schema：范式与实体-属性分析

> **范围**：只分析 `publisher/docs/DOMAIN-MODEL.md` §6.2 的 v1 DDL（**8 张表、68 列、7 个显式索引 + 1 个 `UNIQUE` 自动索引、4 张 `WITHOUT ROWID`、6 条外键**；其中 6 张可变表各有一列 `revision`）。schema 已于 2026-12-05 按"无 EAV / 无 JSON / 无日志表 / 配置走 TOML / 插件元数据隔离"重做，逻辑模型是 [`schema/pgdesign/schema.toml`](../schema/pgdesign/schema.toml)（`meta.version = 17`）。
> **不改**：本文只做判定与登记，物理 DDL 以 DOMAIN-MODEL §6.2 为准；改 DDL 须重跑 §10 的机检。
> **关联**：[DOMAIN-MODEL.md](DOMAIN-MODEL.md) §2（实体字段）/§3（状态机）/§4（校验）/§5.5（重导出）/§6.3（已删除的表）/§7（缓存）、[ARCHITECTURE.md](ARCHITECTURE.md) §7（状态归属）。
> **图**：[diagrams/schema-pgdesign.svg](diagrams/schema-pgdesign.svg)（PNG 预览：[schema-pgdesign.png](diagrams/schema-pgdesign.png)），由 pgdesign v0.27.1 从 `schema.toml` 生成。
> **机检**：[§10](#10-pgdesign-机检v0271) 是**唯一权威**（pgdesign v0.27.1 实测）；§1–§9 的手工 FD / 范式分析与它一致。

## 0. 结论速览

| # | 问题 | 判定 |
|---|---|---|
| 1 | 是否满足 3NF / BCNF | **满足**。8 张表全部通过 1NF/2NF/3NF；**BCNF 无缺口**——`upload_sessions.upload_id` 的唯一索引（S-1）已落进 v1 DDL，`(endpoint,bucket,region,path_style)` 由 `UNIQUE` 强制。六张可变表的 `revision` 是**乐观锁版本号**，由主键唯一决定（不新增 FD），3NF/BCNF 判定不受影响 |
| 2 | `objects` 是否把“远端元数据”和“本地上传状态”混在一张表 | **混了，但不是范式问题**：三类属性都单值依赖 `(profile_id, key)`，3NF/BCNF 都干净。拆分是 1:1 垂直切分，零范式收益（§6.1、S-2 不建议） |
| 3 | `entries.dest` 是否派生列 | **不是**。`dest` 只存用户覆盖值，`effective_dest` 明确不落库 → 没有“派生值 + 源值”双份（§6.2） |
| 4 | `settings` 的 key-value + JSON 是否算 1NF | **该表已删除**（不再讨论“是否可接受”）：配置搬进 `data_dir/config.toml` 与 `data_dir/ui.toml`，库内零 EAV、零 JSON 列（§6.3） |
| 5 | `upload_sessions`/`upload_parts` 的传递依赖 | **没有传递依赖**：`upload_parts` 不冗余存 `profile_id/key` 是正确做法；`size/sha256/part_size` 是**快照列**，因为部分唯一索引不是候选键（§6.4） |
| 6 | 探测能力是否该塞回 `profiles` | **不该**。`profile_capabilities`（1:1 表）+ `profile_capability_degraded`（子表）把“身份”与“易变观测”分开，且降级原因满足 1NF（§6.7） |
| 7 | 建议改动数量 | 共评估 8 条：**已采纳 2 条**（S-1 `upload_id` 唯一索引已进 v1 DDL；S-6 在 DOMAIN §7 补了 objects 重建规则）、**已消解 3 条**（S-3/S-4/S-8，随 `settings` 删除与探测拆表而消失）、**仍建议 1 条**（S-5，文档/生成器级）、低优先 1 条（S-7）、明确不建议 1 条（S-2）；**0 条必须改** |

一句话：**v1 满足 3NF/BCNF，且没有任何逃逸接口——没有 EAV 表、没有 JSON 列、没有日志表、没有插件元数据表；剩下的是有明确权威来源的工程性冗余（快照、缓存、提示位），不是设计缺陷。**

## 1. 方法与工具

### 1.1 工具尝试链（按时间盒执行）

| 方案 | 动作 | 结果 | 结论 |
|---|---|---|---|
| A. pgModeler | `sudo dnf list pgmodeler`（RHEL 10.3 + EPEL 10 已启用） | `No matching Packages`（pgModeler 不在 RHEL/EPEL 源） | 无包 |
| A. pgModeler | GitHub release AppImage/rpm | `api.github.com` 无响应、`objects.githubusercontent.com` 12 s 超时；`pgmodeler.io/download` 仅 302 跳 GitHub | release 资产不可达 → 放弃 |
| B. pgAdmin4 | `sudo dnf list pgadmin4` | `No matching Packages` | 无包 |
| B. pgAdmin4 | `pip3 install --user --dry-run pgadmin4` | **仅依赖解析就 >100 s 未收敛**（Authlib 等长依赖树，被 120 s 超时杀掉） | 远超 10 min 预算；且其 ERD 工具需 live PostgreSQL，本机未装 → 放弃 |
| C. Python + graphviz | `sudo dnf install -y graphviz`（RHEL 10 AppStream） | 成功，`dot` 9.0.0 | **采用** |

`eralchemy2` 未采用：它从 SQLite 反射推断关系，对复合主键、partial UNIQUE、`WITHOUT ROWID` 与“逻辑关系（无 FK）”的表达力不足，出图不可控。改用“DDL 内省 → 自写 DOT”，可精确控制 8 张表、PK/FK、候选键、派生标记与虚线逻辑关系。

### 1.2 实际生成流程（ERD）

```text
1. 从 DOMAIN-MODEL.md §6.2 抽取 ```sql 围栏（唯一 DDL 源头，避免手抄漂移）
2. 在 sqlite3 :memory: 执行该 DDL（Python 3.12 / SQLite 3.46.1）→ 顺带验证 DDL 可执行
3. 内省：PRAGMA table_xinfo（列/类型/NOTNULL/PK 序号）、foreign_key_list（FK 与列映射）、
   index_list + index_info（候选键 UNIQUE 与 partial 标记）
4. 叠加手工登记的 2 条“逻辑关系（无 FK）”：entries→objects、upload_sessions→entries
   （旧图还登记了 `settings→profiles`，该表已删除，现在是 2 条）
5. 合成 DOT（HTML-like label，分组配色：IDENTITY/CATALOG/REMOTE CACHE/UPLOAD/META）→ `dot -Tpng -Gdpi=170`
```

（上述是**改版前**的 graphviz 流程，旧图已删除，不再维护；当前 ERD 见 §10.1。下面这行自检是**改版后**对现行 §6.2 DDL 重跑的结果。）

DDL 执行验证结果（改版后的现行数字，可作为一次“schema 自检”记录）：**8 张表全部建成、68 列（含 6 列 `revision`）、7 个显式索引 + 1 个 `UNIQUE` 自动索引、4 张 `WITHOUT ROWID`（`objects`/`profile_capability_degraded`/`upload_parts`/`schema_migrations`）、6 条外键（6 张表带 FK）、`sha256` 值域 CHECK 出现 4 次、`PRAGMA user_version` 执行后为 1、删一个 profile 级联清空 6 张子表**（与 §10 的 pgdesign 机检一致）。

### 1.3 工具限制（必须记录）

1. **没有做真正的 reverse-engineering**：无 PostgreSQL → 无 pgModeler/pgAdmin 的“导入库 → 自动布局 → 导出”链路；本 ERD 是“DDL 内省 + DOT 模板”，可信度等同于 DDL 本身，但不是 GUI 工具输出，也无工具自带的正交路由。
2. **无中文字体**（WSL 侧 `fc-list` 无 CJK 字体）→ 图内文字全部英文；中文说明留在本文。
3. **未用 GUI/WSLg**：`DISPLAY=:0` 可用，但 A/B 均不可行，为不卡在截图上直接用 CLI 导出 PNG（任务书允许）；图也不表达 CHECK 与应用层不变量（如“`status=uploaded` ⇒ `sha256 IS NOT NULL`”）。
4. **SQLite 缺“域”与命名约束**：同一 `sha256` 值域必须逐列手写 CHECK（4 份），也导致列名出现 `sha256`/`checksum_sha256` 两套（§6.5）。这是方言限制而非建模错误——恰是 pgModeler 一类有 domain 支持的工具的优势点，但本环境用不到。

## 2. 实体清单

| 表 | 概念（DOMAIN §2） | 角色 | 主键 | 候选键 | 备注 |
|---|---|---|---|---|---|
| `profiles` | `BucketProfile` | **权威实体** | `id` | `id`；`(endpoint, bucket, region, path_style)` | 自然键由 `UNIQUE` 强制；**不含**探测结果、不含凭据来源（`region` 收紧为非空） |
| `profile_capabilities` | `ProfileCapability` | **派生快照（1:1）** | `profile_id`（同时是 FK） | 同主键 | 一行一 profile，重复探测整行覆盖；无行 = 从未探测 |
| `profile_capability_degraded` | `ProfileCapabilityDegraded` | **弱实体 / 重复组归一** | `(profile_id, code)` | 同主键 | 1NF：一行一个 code（0..N 行）；`WITHOUT ROWID`；无独立属性 ⇒ 不登记 FD |
| `entries` | `MapEntry` | **权威实体** | `id` | `id` | **刻意无** `UNIQUE(profile_id,key)`、无 `UNIQUE(profile_id,dest)`；因允许同 key/同 dest 多条，`(profile_id,key)` **不是候选键** |
| `objects` | `ObjectRecord` | **缓存关系**（远端对象 + 本地状态） | `(profile_id, key)` | 同主键 | `WITHOUT ROWID`；允许一键静默重建（DOMAIN §7） |
| `upload_sessions` | `UploadSession` | **权威事务实体** | `id` | `id`；`upload_id`（`UNIQUE` 索引强制）；`(profile_id,key,sha256)` 仅 partial UNIQUE | 与 `entries` 是“计划时刻快照”关系，非子类型 |
| `upload_parts` | `UploadPart` | **弱实体** | `(session_id, part_number)` | 同主键 | 依赖 `upload_sessions`，`ON DELETE CASCADE`；`WITHOUT ROWID` |
| `schema_migrations` | `SchemaMigration` | **审计/账本** | `version` | `version` | `WITHOUT ROWID`；与 `PRAGMA user_version` 同义但权威不同（§6.6） |

**不再有** `settings`（EAV 属性包）、`plugin_state`（插件元数据）、任何 `log`/`event` 表：配置在
`data_dir/config.toml`/`ui.toml`，插件元数据在 `data_dir/plugins/`，日志走 stdlib `logging`
（DOMAIN §6.3 有“不要加回来”清单）。这四类东西本来就不是“工作区业务实体”，放进库只会给库增加
无 FK、无类型、无谓词的逃逸口。

关系（ERD 中实线=外键，虚线=逻辑关系）：

- `entries.profile_id → profiles.id`、`objects.profile_id → profiles.id`、
  `profile_capabilities.profile_id → profiles.id`、`profile_capability_degraded.profile_id → profiles.id`、
  `upload_sessions.profile_id → profiles.id`、`upload_parts.session_id → upload_sessions.id`（6 条，均 `ON DELETE CASCADE`）
- **逻辑关系（无法建 FK）**：`entries(profile_id,key) ⇄ objects(profile_id,key)`、
  `upload_sessions(profile_id,key) ⇄ entries(profile_id,key)`。没有 FK 可建是**业务规则的直接结果**：
  `entries` 允许同 key 多行 ⇒ `(profile_id,key)` 不是 `entries` 的键 ⇒ 不能作为 `objects` 的 FK 目标。
  这不是疏忽，是 schema 对“一个对象 N 个条目”的诚实表达（R-11 分组上传的前提）。
  旧图的第三条 `settings['workspace.active_profile_id'] → profiles.id` 随 `settings` 删除而消失——现在
  “当前 profile”是 `config.toml` 的强类型字段，不需要库内引用。

**为什么 ERD 看起来像树**：6 条 FK 里 5 条指向 `profiles`、1 条指向 `upload_sessions`，这是**聚合根 + 子实体**
的拓扑（工作区的一切都属于某个桶），不是范式结构。3NF 判的是**同一关系内属性间的函数依赖**，与外键形状无关。
把 FK 画成关系图（`rel-graph`，8 节点 / 6 条 FK + 1 条逻辑连接）和把 FD 画成属性图（`fd-graph`，决定因素→属性）
是两张不同的图：

![外键关系图](diagrams/rel-graph.png)

![函数依赖图](diagrams/fd-graph.png)

- `rel-graph`：实线 = FK（全部 `ON DELETE CASCADE`），虚线 = 无法建 FK 的逻辑连接
  （`entries(profile_id,key) ⇄ objects(profile_id,key)`）。树是**引用拓扑**，不是范式证据。
- `fd-graph`：每个菱形是一个候选键（`id`、自然键、`upload_id`、复合主键），箭头指向被它决定的属性块；
  唯一的键→键边是 `upload_id → id`。**没有任何非键决定因素、没有属性→属性的传递链**——这才是 3NF/BCNF
  的“图”应该呈现的形状：深度 1 的星，而不是树。

## 3. 属性表

图例：**来源** = `权威`（业务真值）/ `派生`（可由他处算出）/ `缓存`（可重建）/ `快照`（计划时刻冻结）/ `提示`（不承担正确性）。所有时间列为 epoch 毫秒 `INTEGER`（R2-09）。

### 3.1 `profiles`（9 列）+ 探测快照两表

| 属性 | 类型 | 可空 | 键 | 来源 | 说明 |
|---|---|---|---|---|---|
| `id` | INTEGER | 否 | PK | 权威 | `AUTOINCREMENT`，删除不复用（避免旧 session 认错桶） |
| `name` | TEXT | 否 | — | 权威 | 1–64 字符；**无 UNIQUE**，重名合法（仅显示用） |
| `endpoint` | TEXT | 否 | CK¹ | 权威 | 候选键 ¹ = `(endpoint, region, bucket, path_style)` |
| `region` | TEXT | 否 | CK¹ | 权威 | **非空**（v1 收紧）；无区域的网关须填其要求的占位值 |
| `bucket` | TEXT | 否 | CK¹ | 权威 | 不含 `/` |
| `path_style` | INTEGER | 否 | CK¹ | 权威（策略） | 0/1；**只在身份里出现一次**（探测表不再复制它，旧 `capabilities` 双份已消解） |
| `revision` | INTEGER | 否 | — | 权威（乐观锁） | 每次写 +1；由 PK `id` 唯一决定（非独立 FD），`CHECK (revision >= 1)` |
| `created_at` / `updated_at` | INTEGER | 否 | — | 权威 | 单调不减；改桶参数 = 新 profile |

`profiles` 也**不再有** `credential_source`（凭据来源运行期解析，DOMAIN §8）、`probe_state`/`s3_standard`/
`capabilities`（探测结果独立成下表）。这三样是“身份表塞进了易变观测/运行期配置”的典型，拆走后
`profiles` 的每一列都只在“这个桶是谁”这一个谓词里。

`profile_capabilities`（1:1，探测快照；每次“测试连接”整行覆盖）：

| 属性 | 类型 | 可空 | 键 | 来源 | 说明 |
|---|---|---|---|---|---|
| `profile_id` | INTEGER | 否 | PK/FK | 权威（身份） | `ON DELETE CASCADE`；主键即外键 ⇒ 1:1 |
| `probe_version` | INTEGER | 否 | — | 权威 | 探测协议版本，覆盖写时递增 |
| `probed_at` | INTEGER | 否 | — | 权威 | 最近一次探测时刻；该表的“第一个时间戳” |
| `s3_standard` | INTEGER | 否 | — | 派生（最近探测） | 完整 S3 语义；`false` 拒绝保存 profile（应用层） |
| `sha256_single_put` | INTEGER | 否 | — | 派生 | 单 PUT 的 `x-amz-checksum-sha256` 能力 |
| `sha256_multipart_part` | INTEGER | 否 | — | 派生 | per-part checksum 能力 |
| `multipart` | INTEGER | 否 | — | 派生 | multipart 支持 |
| `revision` | INTEGER | 否 | — | 权威（乐观锁） | 整行覆盖时 +1；由 PK `profile_id` 唯一决定，`CHECK (revision >= 1)` |

`profile_capability_degraded`（降级原因，1NF 重复组拆行）：

| 属性 | 类型 | 可空 | 键 | 来源 | 说明 |
|---|---|---|---|---|---|
| `profile_id` | INTEGER | 否 | PK/FK | 权威（身份） | `ON DELETE CASCADE` |
| `code` | TEXT | 否 | PK | 权威（探测结论） | 稳定 UPPER_SNAKE 常量（如 `CHECKSUM_CRC32C_UNSUPPORTED`）；同 profile 内唯一；0 行 = 无降级 |

### 3.2 `entries`（14 列）

| 属性 | 类型 | 可空 | 键 | 来源 | 说明 |
|---|---|---|---|---|---|
| `id` | INTEGER | 否 | PK | 权威 | 唯一候选键 |
| `profile_id` | INTEGER | 否 | FK | 权威 | `ON DELETE CASCADE` |
| `key` | TEXT | 否 | — | 权威 | 用户原文（仅去首尾空白）；**允许与同 profile 其他行重复** |
| `dest` | TEXT | **是** | — | 权威（用户覆盖值） | `NULL`/空串 = 省略，按 §4.3 推导 `effective_dest`；**推导值不落库** |
| `sync` | INTEGER | 否 | — | 权威 | `false` 仍保留、仍导出（R-23） |
| `sha256` | TEXT | 是 | — | 派生（文件内容） | 64 hex 小写；导入条目可空；`status=uploaded` 时必须非空（应用层不变量） |
| `local_path` | TEXT | 是 | — | 权威 | 绝对路径；导入条目为 `NULL`；日志只记 basename |
| `size` | INTEGER | 是 | — | 派生（文件 stat） | 与 `sha256` 同源；导入条目为 `NULL` |
| `origin` | TEXT | 否 | — | 权威 | `manual/import` |
| `status` | TEXT | 否 | — | 权威（状态机） | `draft/uploaded/failed/disabled`，只由 application 转移（§3） |
| `revision` | INTEGER | 否 | — | 权威（乐观锁） | 每次写 +1，供事件与乐观并发；由 PK `id` 唯一决定（不新增 FD），`CHECK (revision >= 1)` |
| `needs_reexport` | INTEGER | 否 | — | **提示（派生）** | “只是提示，不承担正确性”（§5.5）；导出恒按当次 `PublishPlan` 重算 |
| `created_at` / `updated_at` | INTEGER | 否 | — | 权威 | — |
| — | — | — | — | — | **没有** `last_error` 列：失败原因只进 `JobFinished` 与日志（DOMAIN §3/§9）；`status=failed` 只是结果 |

### 3.3 `objects`（11 列）

| 属性 | 类型 | 可空 | 键 | 来源 | 说明 |
|---|---|---|---|---|---|
| `profile_id` | INTEGER | 否 | PK/FK | 权威（身份） | 换桶=换 profile，“切桶不串缓存”由 schema 保证 |
| `key` | TEXT | 否 | PK | 权威（身份） | 无 FK 指向 `entries`（见 §2） |
| `size` | INTEGER | 是 | — | **缓存（远端）** | 来自 Head/ListObjects；multipart 完成前不可信 |
| `etag` | TEXT | 是 | — | 缓存（远端） | 不透明版本串，**永不当作 SHA-256** |
| `checksum_sha256` | TEXT | 是 | — | 缓存（远端/拼接） | 单 PUT=整对象，multipart=composite |
| `checksum_level` | TEXT | 否 | — | 缓存（远端来源标记） | `none/full_object/composite/local_only`，是上面这列的**来源判别器** |
| `last_modified` | INTEGER | 是 | — | 缓存（远端） | 远端修改时间 |
| `last_seen_at` | INTEGER | 否 | — | 本地（观测时刻） | 写该行的时刻，用于 UI“陈旧”角标 |
| `state` | TEXT | 否 | — | **本地权威**（上传流程） | `unknown/pending/uploaded/failed/corrupt`；**唯一不能从远端重建的属性**（§6.1 风险点） |
| `drift` | TEXT | 否 | — | **派生**（跨表判断） | `unknown/clean/remote-missing/remote-drift`；后两者只由显式刷新写 |
| `revision` | INTEGER | 否 | — | 权威（乐观锁） | 缓存行每次写 +1；由复合 PK `(profile_id, key)` 唯一决定，`CHECK (revision >= 1)` |
| — | — | — | — | — | 派生式：`drift = f(entries.sha256[同 profile,key], objects.checksum_sha256, size/etag, last_seen_at)` |

### 3.4 `upload_sessions`（12 列）

| 属性 | 类型 | 可空 | 键 | 来源 | 说明 |
|---|---|---|---|---|---|
| `id` | INTEGER | 否 | PK | 权威 | — |
| `profile_id` | INTEGER | 否 | FK | 权威 | 与 `upload_id` 必须同桶 |
| `key` | TEXT | 否 | — | 权威 | 与条目 key 一致 |
| `size` | INTEGER | 否 | — | **快照** | 计划时刻的本地文件大小；与 `entries.size` 可能已不同（条目被改过也该保留断点） |
| `sha256` | TEXT | 否 | — | **快照** | 断点身份的一部分：内容变了就必须新 session |
| `upload_id` | TEXT | 否 | **CK** | 权威（S3 返回） | `UNIQUE` 索引强制（S-1 已采纳，v1 DDL 内） |
| `part_size` | INTEGER | 否 | — | **快照（策略）** | 权威是 session 行，不是 `config.toml`（G-11“以 `session.part_size` 为准”；配置改了要 replan，不能拿新值续旧 session） |
| `state` | TEXT | 否 | — | 权威（状态机） | `pending/uploading/completing/completed/aborted/expired` |
| `attempts` | INTEGER | 否 | — | 权威 | 按 session 累计 |
| `revision` | INTEGER | 否 | — | 权威（乐观锁） | 状态/attempts 每次写 +1；由 PK `id` 唯一决定（不新增 FD），`CHECK (revision >= 1)` |
| `created_at` / `updated_at` | INTEGER | 否 | — | 权威 | — |
| — | — | — | — | — | 表级 `CHECK (size <= part_size*10000)`：这是**跨列不变量**，不是 FD |

### 3.5 `upload_parts`（8 列）

| 属性 | 类型 | 可空 | 键 | 来源 | 说明 |
|---|---|---|---|---|---|
| `session_id` | INTEGER | 否 | PK/FK | 权威（身份） | `ON DELETE CASCADE` |
| `part_number` | INTEGER | 否 | PK | 权威（身份） | 1..10000，须连续 |
| `etag` | TEXT | 否 | — | 权威（S3 返回，分片级） | `state='uploaded'` 时必须非空 |
| `checksum_sha256` | TEXT | 是 | — | 权威（分片自算） | **分片自身**摘要，不是整文件 |
| `size` | INTEGER | 否 | — | 权威（分片计划） | 除末片外 = `part_size` |
| `state` | TEXT | 否 | — | 权威 | `planned/uploading/uploaded/failed/unknown` |
| `revision` | INTEGER | 否 | — | 权威（乐观锁） | 每次状态写 +1；由 PK `(session_id, part_number)` 唯一决定，`CHECK (revision >= 1)` |
| `updated_at` | INTEGER | 否 | — | 权威 | — |
| — | — | — | — | — | **正确地没有** `profile_id`/`key`/`part_size`：那会引入传递依赖（§6.4） |

### 3.6 账本表：`schema_migrations`（4 列）

| 表.属性 | 类型 | 可空 | 键 | 来源 | 说明 |
|---|---|---|---|---|---|
| `schema_migrations.version` | INTEGER | 否 | PK | 权威 | 已应用版本 |
| `schema_migrations.applied_at` | INTEGER | 否 | — | 权威 | 迁移时刻（该表的“第一个时间戳”，故无 `created_at`） |
| `schema_migrations.app_version` | TEXT | 否 | — | 权威 | 执行迁移的客户端版本 |
| `schema_migrations.checksum` | TEXT | 否 | — | 派生（DDL 文本） | 该版本 DDL 文本的 sha256，检测手改 |

`settings`（EAV 属性包，3 列）与 `plugin_state`（插件元数据，6 列）**已从库内删除**：配置在
`data_dir/config.toml`/`ui.toml`，插件元数据在 `data_dir/plugins/`（§6.3、DOMAIN §6.3）。

## 4. 函数依赖集

记 `A → B` 为 `A` 函数决定 `B`。`CK` 标注候选键。

```text
profiles
  F1  id → name, endpoint, region, bucket, path_style, revision, created_at, updated_at    [CK]
  F2  {endpoint, bucket, region, path_style} → id                                [CK, UNIQUE 强制]
  —   name ⇏ id（无 UNIQUE(name)，重名合法）
  —   探测结果不在本表：它是 profile_capabilities 的一行，不是 profiles 的属性

profile_capabilities（1:1 快照）
  F3  profile_id → probe_version, probed_at, s3_standard, sha256_single_put,
            sha256_multipart_part, multipart, revision                           [CK]
  —   无 row = 从未探测；覆盖写不产生历史行（不是时态表）

profile_capability_degraded（重复组归一）
  —   非主属性：无。除主键 (profile_id, code) 外没有属性 ⇒ 不登记 FD
      （pgdesign 对这张表输出 "No functional dependencies declared"）

entries
  F4  id → profile_id, key, dest, sync, sha256, local_path, size, origin,
            status, revision, needs_reexport, created_at, updated_at             [CK]
  —   {profile_id, key} ⇏ id：feature 允许同 key 多条目 ⇒ 不是候选键
  —   {profile_id, dest} ⇏ id：重复 dest 共存，只在导出闸门拦（§4.5/§6.2）
  —   外部函数：file(local_path, t) ⇒ size, sha256（决定因素在库外，见 §7）

objects
  F5  {profile_id, key} → size, etag, checksum_sha256, checksum_level,
            last_modified, last_seen_at, state, drift, revision                 [CK]
  —   drift = g(entries.sha256[profile_id,key], objects.checksum_sha256,
                objects.size, objects.etag, objects.last_seen_at)
      ← 跨关系派生，未落表达式，不算库内 FD

upload_sessions
  F6  id → profile_id, key, size, sha256, upload_id, part_size, state,
            attempts, revision, created_at, updated_at                         [CK]
  F7  upload_id → id                                                          [CK, UNIQUE 索引强制]
  —   {profile_id, key, sha256} 不是全局 FD：ux_upload_sessions_resumable 是
      **partial** UNIQUE（仅 active 状态），历史行可重复 ⇒ 不登记 FD。
      早期草案把它误声明成 FD，pgdesign 仍 PASS（它信任声明），本次已删除；
      这是“机检 PASS 不等于语义正确”的反例。

upload_parts
  F9  {session_id, part_number} → etag, checksum_sha256, size, state,
            revision, updated_at                                               [CK]
  —   反例（v1 没有犯）：若存 profile_id/key，则 session_id → {profile_id,key} 传递

schema_migrations
  F10 version → applied_at, app_version, checksum                                [CK]
  —   max(version) 与 PRAGMA user_version 同义（跨存储冗余，权威=user_version，§6.6）
```

**闭包要点**：上式中 **9 条**显式 FD 的决定因素全部是候选键（`id`/`(endpoint,bucket,region,path_style)`/
`profile_id`/`(profile_id,key)`/`upload_id`/`(session_id,part_number)`/`version`）。非库内依赖有三类：
`objects.drift` 的跨关系派生、`file()` 外部函数、以及 **partial unique 子集**（不作为 FD，见 F8 注）。
这是下面 3NF/BCNF 判定的依据，也与 `schema.toml` 里声明的 **9 条** `dependencies` 逐条对应。

`revision` 没有新增 FD：它只出现在既有候选键的 `dependent` 列表里。**`revision` 是乐观锁版本号
（optimistic-lock version），由主键函数决定（functionally determined by the PK，no new FD），
3NF/BCNF 判定不受影响**；`profile_capability_degraded` 与 `schema_migrations` 不参与乐观锁，故无此列。

## 5. 范式判定

前提：候选键见 §2；判定只用 §4 的 FD 集，不引入“业务上应该唯一”的假设。

| 表 | 1NF | 2NF | 3NF | BCNF | 判定依据 / 违反项 |
|---|---|---|---|---|---|
| `profiles` | ✅ | ✅（单列 PK） | ✅ | ✅ | 两个候选键都决定全部非主属性；无传递依赖。探测结果已移出本表，连“决定因素在库外”的说明都不需要了 |
| `profile_capabilities` | ✅ | ✅（单列 PK） | ✅ | ✅ | `profile_id` 是 PK 兼 FK，8 列全依赖它；无部分/传递依赖 |
| `profile_capability_degraded` | ✅ | ✅ | ✅ | ✅ | 只有键属性，无非主属性 ⇒ 平凡满足；降级原因不再是一个单元格里的数组 |
| `entries` | ✅ | ✅（单列 PK） | ✅ | ✅ | 唯一决定因素 `id` 是候选键。`dest` 只存覆盖值；`effective_dest` 不落库 ⇒ 无“派生列 + 源列”；无错误 blob 列 |
| `objects` | ✅ | ✅ | ✅ | ✅ | 复合 PK 下无部分依赖（`size/etag` 离开 profile 无意义）；`drift` 是跨关系派生，属冗余不属传递依赖 |
| `upload_sessions` | ✅ | ✅（单列 PK） | ✅ | ✅ | `upload_id → id`（F7）由 `ux_upload_sessions_upload_id` 强制 ⇒ 是超键，BCNF 完整 |
| `upload_parts` | ✅ | ✅ | ✅ | ✅ | 全属性依赖整个 `(session_id, part_number)`；未冗余存 session 的列 |
| `schema_migrations` | ✅ | ✅ | ✅ | ✅ | 账本表，4 列依赖 `version` |

补充判定：

1. **1NF 已无争议**：库内 **0 个 JSON 列**，也**没有重复组**。旧文档里的 4 个 JSON 列
   （`profiles.capabilities`、`settings.value`、`entries.last_error`、`plugin_state.last_error`）随改版**全部消失**：
   探测拆成列、降级拆成子表行、错误原因移到事件与日志、整张 EAV 表删除。每个单元格都是原子的且被
   CHECK/类型约束住，不再有“结构化标量、校验在应用层”这种半规范化状态。
2. **2NF 只对复合主键表有约束**（`objects`、`profile_capability_degraded`、`upload_parts`）。三者都通过：
   无“只依赖主键一部分”的属性。
3. **3NF 的关键仍是三个“看起来像传递依赖”的地方**：`entries.size/sha256`（决定因素是库外文件）、
   `upload_sessions.size/sha256/part_size`（决定因素被 partial 索引限制在 active 子集，不是全局 FD）、
   `objects.drift`（跨关系派生）。三者都不是库内传递依赖 ⇒ **不违反 3NF**，但都属于“同一事实的第二个
   存放点”，列入 §7 的权威登记表与 §8 的建议。
4. **BCNF 无缺口**：`upload_sessions.upload_id` 的候选键身份已由唯一索引落到结构上（S-1 已采纳）；
   `profiles` 的自然键由 `UNIQUE` 强制；其余表的决定因素全是候选键。
5. **`revision` 不改变范式判定**：六张可变表（`profiles`、`profile_capabilities`、`entries`、`objects`、
   `upload_sessions`、`upload_parts`）各有一列 `revision`。它是**乐观锁版本号**，取值由该行主键唯一决定
   （`id` / `profile_id` / `(profile_id,key)` / `(session_id,part_number)`），因此只是既有候选键 FD 的
   一个 dependent，**不构成新的 FD、不是非键决定因素，也不引入传递链**；每表的 `CHECK (revision >= 1)`
   只收紧值域。3NF/BCNF 结论均不变。

## 6. 逐点裁决（任务书列出的疑点）

### 6.1 `objects`：远端元数据与本地上传状态混在一张表

**事实**：一张表里确实有四类属性——(a) 远端快照 `size/etag/checksum_*/last_modified`（来源 Head/ListObjects）；(b) 本地观测时刻 `last_seen_at`；(c) 本地上传状态 `state`（`pending`/`uploaded`/`corrupt`，唯一不能从远端重建的属性）；(d) 跨关系派生判断 `drift`。

**范式判定**：四类属性都单值依赖 `(profile_id, key)`，无部分依赖、无库内传递依赖 ⇒ **3NF/BCNF 全部满足，“混存”不是范式问题**。

**但有一个真实的语义风险**：`state` 是**本地真值**，而 DOMAIN §7 把 `objects` 列为“纯缓存、允许一键静默重建”。重建时若按“清空再插入”的写法，`state='pending'`（R-31 崩溃恢复要用）会丢失。这不是范式缺陷，是**重建语义与缓存定义的冲突**，处理建议见 S-6（文档级，不必改 DDL）。

**拆分评估**：拆成 `objects`（远端事实）+ `object_state(profile_id,key,state,drift)` 是 **1:1 垂直切分**——两表行数恒等、没有一个属性被两个元组共享，因此**不消除任何冗余、不修复任何更新异常**，只增加一次 join（“跳过上传”这条热路径）和两表一致的写负担。⇒ **不建议**（S-2）。

### 6.2 `entries.dest` 是否派生列

**不是**，而且这是 v1 里做得最干净的取舍之一：

- 列里只存**用户覆盖值**；`NULL`/空串表示“省略”。
- `effective_dest`（= `"left4dead2/addons/" + basename(key)`，或 `normalize_dest(dest)`）是派生值，**明确不落库**（DOMAIN §2 末段：“派生值不落库——入库会在规则改进后留下旧值”）。
- 导出时若 `effective_dest` 等于公式结果就省略 `dest`（§4.3）⇒ 磁盘上的 `sync_map.toml` 也不带冗余。

**如果**同时存 `dest` 与 `effective_dest`，那才是 3NF 意义上的“同一事实两个存放点 + 传递依赖”（`id → dest → effective_dest`）。v1 没有这个问题。
**代价（已知且接受）**：`normalize_dest` 的规范化结果不落库 ⇒ 无法为“生效 dest 冲突”建唯一索引，重复 dest 只能在应用内存里扫（§4.5/§6.3 已写明这是需求：重复 dest 共存、只拦导出）。这是**用“不落派生值”换“无法用约束表达冲突扫描”**，正确的一方是前者。

### 6.3 `settings` 的 key-value + JSON：已删除

**现状：这张表不存在了。** 旧结论“形式 1NF、本体是 EAV、属有意的工程取舍”**作废**——2026-12-05 的
裁决是**不留逃逸接口**，配置搬出库。

为什么 EAV 在这类数据上不可接受：

- **一个关系一个谓词**：`settings` 的每个 key 都是不同的谓词（`workspace.active_profile_id` 是指针、
  `connectivity.*` 是连接事实、`plugin.<id>.<name>` 是插件配置、并发/分片是策略参数）。压进
  `(key, value)` 后这张表没有单一含义，任何约束都只能落在个别行上。
- **没有类型、没有引用完整性、没有 CHECK**：value 是 `TEXT(JSON)`，`active_profile_id` 建不了 FK
  （删 profile 会留悬垂指针），策略参数无法限制取值域，读写两侧都要手写校验。
- **查询要 `json_extract`**：把关系数据当文档查，索引与约束一起退化。

**替代落点（都在库外，且各有强类型）**：`data_dir/config.toml`（`[workspace] active_profile_id`、
`[upload] single_put_threshold_mib=48 / part_size_mib=48 / max_parts_in_flight=4 / max_concurrent_jobs=1`、
`[export] sync_map_filename`、`[probe] cache_ttl`）、`data_dir/ui.toml`（主题/语言/窗口几何/rail 折叠/
onboarding/列宽）、`data_dir/plugins/state.toml` 与 `data_dir/plugins/<id>/config.toml`（插件元数据）。
三者都由各自的写者独占（DOMAIN §10 的写者表：`ConfigStore` / `UiSettings` / plugin host），
库内不出现任何一个键。

旧后果的清理情况：

1. `workspace.active_profile_id` 的“无 FK 悬垂指针”问题**消失**：它现在是 `config.toml` 的强类型字段，
   启动时按 `profiles` 存在性校验，查不到就回落到第一个 profile 并记一条 warning 日志——不再是库内状态。
2. `connectivity.*` 的“无实体归属 + 切 profile 被覆盖”问题**消失**：连接状态不再持久化，只在进程内存
   + 日志（DOMAIN §6.3），不存在“上一桶的连通性记录覆盖当前桶”。
3. JSON 值无 schema 的问题**消失**：TOML 配置由 `ConfigStore` 按 dataclass 字段声明解析，未知字段拒绝、
   类型不符报错；日志是自由文本，本来就不需要 schema。

### 6.4 `upload_sessions` / `upload_parts` 的传递依赖

- **`upload_parts`：干净。** 它没有冗余存 `profile_id`/`key`/`part_size`。如果存了，`session_id → {profile_id, key, part_size}` 就是典型 3NF 违反（非主属性经 `session_id` 传递依赖于复合主键）。v1 通过 join 拿这些值，代价是一次 join，收益是无更新异常。
- **`upload_sessions`：`size`/`sha256`/`part_size` 是快照，不是传递依赖。** 关键论证：`ux_upload_sessions_resumable` 是 **partial** UNIQUE（`WHERE state IN ('pending','uploading','completing')`），历史行不受约束 ⇒ 同一 `(profile_id, key, sha256)` 可以有多行、`part_size` 可以不同 ⇒ **`{profile_id,key,sha256}` 在全局关系上不是决定因素**，F8 的传递依赖不成立。
- **`size` 与 `entries.size` 的关系**：不是“同一事实的两份”，而是**同一事实在两个时间点的值**（session 冻结计划时刻，条目后来可能被改）。这属于有意的时态快照（SCD-1），与范式无关；判断标准是“能不能用旧值算对”——续传必须用 session 的值，所以必须存。
- **`part_size` 与配置的关系**：同上。权威是 **session 行**（G-11：分片大小配置变了要 replan，不能拿新配置去续旧 session）；现在配置在 `config.toml` 的 `[upload]` 段，库内没有“当前分片大小”的全局副本。

### 6.5 `schedule` / `checksum` 的“重复列”

**`schedule` 列不存在。** v1 DDL 里与“调度”相关的只有 `entries.sync`（是否同步导出）、`entries.needs_reexport`（提示位）、`upload_sessions.state`。任务书这条假设不成立，无需处理。

**真正重复的是 `checksum` 家族**，分四种情况，只有一种算冗余：

| 现象 | 是否冗余 | 说明 |
|---|---|---|
| `sha256` 值域 CHECK（`length=64 AND NOT GLOB '*[^0-9a-f]*'`）出现 **4 次**（`entries.sha256`、`objects.checksum_sha256`、`upload_sessions.sha256`、`upload_parts.checksum_sha256`） | **是（DDL 层 DRY 问题）** | SQLite 无 `DOMAIN`，只能逐列抄；改一处忘一处就会出现“同域不同约束”。建议见 S-5 |
| 列名 `sha256` vs `checksum_sha256` 两套 | **否** | 语义确实不同：`sha256` = 本地整文件摘要（导出权威）；`checksum_sha256` = 远端/分片摘要（缓存与校验级别）。ARCH §7 明确“导出 `sha256` 永远取 `entries.sha256`” |
| `entries.sha256` 与 `objects.checksum_sha256` 同时存在 | **否** | 不是同一事实：前者本地算、后者远端报；两者相同时才 `drift=clean`，不同时是 `remote-drift`（这就是 drift 的用途） |
| `profiles.s3_standard`/`path_style` 与 `capabilities` JSON 里的同名键 | **已消解** | 探测结果搬进 `profile_capabilities` 后不再有 JSON；`path_style` 只留在身份表，`s3_standard` 只留在快照表，各出现一次（S-3 已随拆分关闭） |

**新增的列级重复（有意且必要）**：`entries.key` 与 `objects.key`/`upload_sessions.key` 都存 key；
`entries.key` 带 `CHECK (key NOT LIKE '%://%')`，另外两处只是同名副本——它们不构成冗余，因为
`objects`/`upload_sessions` 的 key 是“对象身份”的一部分，删掉就得 join 回 `entries`，而 `entries` 允许
同 key 多行、无法唯一确定一行。

### 6.6 `schema_migrations` 与 `PRAGMA user_version`

跨存储冗余：`max(version)` 与 `user_version` 表达同一事实。v1 已明确规定权威与恢复规则（DOMAIN §6.5：
`user_version` 权威；中途崩溃取两者较小值重放），所以这是**有规则的复制**，不是缺陷。

### 6.7 探测能力：为什么是 1:1 表 + 子表，而不是塞回 `profiles`

**为什么不能塞回 `profiles`**（旧方案：`probe_state` + `s3_standard` 三列 + `capabilities` JSON）：

- **1:1 不等于同表**：探测行的 7 个属性都依赖 `profile_id`，范式上放进 `profiles` 也满足 3NF；但
  `profile_id → 探测结果` 与 `profile_id → 身份` 是**两个谓词**。混在一张表里，每次探测都要 `UPDATE`
  身份表，`profiles.updated_at` 会被探测刷新——“桶的定义变了”与“桶最近一次被探测过”从此无法区分，
  profile 比较/diff/迁移全部失真。
- **易变 vs 稳定**：身份列在 profile 生命周期内基本不变（改了就是新 profile）；探测结果是**每次“测试连接”
  整行覆盖**的易变观测。分开后覆盖写只碰快照表，身份表零写放大。
- **可空性**：从未探测的 profile 不该有 `s3_standard=false` 这种“假值”。独立表用“无行 = 未探测”表达，
  不需要 `probe_state` 枚举，也不必在列上区分“false 因为不支持”与“false 因为没测过”。
- **删除语义**：`ON DELETE CASCADE` 让快照随 profile 消失，与身份表的生命周期解耦。

**为什么降级原因必须是子表**：

- 它是 **0..N 的重复组**。放在 `capabilities.degraded_reasons` 数组（旧方案）或 `degraded_codes TEXT`
  逗号串里都违反 1NF：一个单元格承载多个值，既不能按 code 建索引，也无法用 `PK/UNIQUE` 约束“同一
  code 不重复”，更没法回答“哪些 profile 都缺 CRC32C”。
- 拆成 `profile_capability_degraded(profile_id, code)` 后：`PK(profile_id, code)` 天然去重，
  `idx(profile_id)` 支持按 profile 取全部降级码，`code` 的非空由列 CHECK 保证。
- **为什么不需要字典表**：`code` 的取值集合由探测协议固定（版本在 `probe_version`），是代码常量而非
  用户输入；为它建 `capability_code(code, description)` 只会引入没人维护的第二份真值。

## 7. 实体-属性分析

### 7.1 属性分类

| 类别 | 属性 | 判定理由 |
|---|---|---|
| **实体属性**（自身真值） | `profiles.{id,name,endpoint,region,bucket,path_style}`、`profile_capabilities.{probe_version,probed_at}`、`profile_capability_degraded.code`、`entries.{id,profile_id,key,dest,sync,origin,status}`、`upload_sessions.{id,profile_id,key,upload_id,state,attempts}`、`upload_parts.*`、`schema_migrations.*` | 取值即事实；不依赖其他行或其他系统 |
| **乐观锁属性**（并发控制） | `profiles.revision`、`profile_capabilities.revision`、`entries.revision`、`objects.revision`、`upload_sessions.revision`、`upload_parts.revision` | 每行一个版本号，由该行主键单值决定；写路径 +1，读路径用它做 `WHERE revision = ?` |
| **关系属性**（引用/配对） | `entries.profile_id`、`objects.profile_id`、`profile_capabilities.profile_id`、`profile_capability_degraded.profile_id`、`upload_sessions.profile_id`、`upload_parts.session_id`；逻辑关系 `entries(profile_id,key) ⇄ objects(profile_id,key)` | 表达“属于/指向”；前六个有 FK 强制，逻辑关系只能靠应用（因 `entries` 允许同 key 多行，`(profile_id,key)` 不是键） |
| **状态属性**（流程真值） | `entries.status`、`objects.state`、`upload_sessions.state`、`upload_parts.state` | 是流程的**唯一权威**，不能由别的列算出；只能由唯一写者转移（ARCH §7） |
| **派生属性**（可算出） | `entries.size`、`entries.sha256`、`profile_capabilities.{s3_standard,sha256_single_put,sha256_multipart_part,multipart}`、`objects.drift`、`schema_migrations.checksum` | 有明确输入；存在理由是“避免每次重算/重探/重读 DDL” |
| **缓存属性**（可重建） | `objects.{size,etag,checksum_sha256,checksum_level,last_modified,last_seen_at}` | 远端事实的本地副本；丢了只需再 Head 一次（DOMAIN §7 允许静默重建） |
| **快照属性**（时间点冻结） | `upload_sessions.{size,sha256,part_size}` | 正确性要求用“计划时刻”的值，不能用当前值（否则续传会错） |
| **提示属性**（不承担正确性） | `entries.needs_reexport` | §5.5 原话：“只是提示，不承担正确性，导出永远按当次 `PublishPlan` 重算” |

**已不再属于本库的属性**：`credential_source`（运行期解析，DOMAIN §8）、`probe_state`（无行即未探测）、
`connectivity.*`（内存 + 日志）、`plugin_state.*`（`data_dir/plugins/`）、`last_export_*`（日志）、
`entries.last_error`（事件 + 日志）。它们不是“缓存在库里的配置”，而是根本不该有库内落点。

### 7.2 缓存/派生列权威登记表

这是本文最该被后续代码遵守的部分：**每一列“不是自己算出来的”值，都必须写清权威与刷新时机**。

| 列 | 输入（决定因素） | 权威来源 | 刷新时机 | 失效条件 | 失真后果 |
|---|---|---|---|---|---|
| `entries.size` | 文件 `stat` | **当前文件** | attach_local_file / 首次发布前 | 文件被替换 | 计划字节数错，`unknown_size_count` 兜不住（有 `size` 就不算 unknown） |
| `entries.sha256` | 文件内容 | **当前文件内容** | 同上 + 发布前默认复核一次 | size/mtime 变 | 传错内容/跳过判断误命中（最严重的一列） |
| `entries.needs_reexport` | §5.5 变更表 | **当次 `PublishPlan` 重算** | 每次写条目 | — | 仅是角标；不影响正确性 |
| `*.revision`（6 张可变表） | 上一次成功写后的版本号 | **写路径自己**（`UPDATE … SET revision = revision + 1`） | 每次成功写 | 事务回滚（版本号随行回滚） | 乐观锁比较落空 → `RevisionConflict`，写被拒绝而不是静默覆盖 |
| `profile_capabilities.*` | 最近一次探测 | **最近一次探测结果** | 仅“测试连接”/显式探测（整行覆盖） | 凭据或网络变化、`[probe] cache_ttl` 过期（只标陈旧） | 误判是否支持 multipart/checksum；启动不探网是明文需求 |
| `profile_capability_degraded.code` | 最近一次探测 | **最近一次探测结果** | 与快照同事务先删后插 | 同上 | 残留旧降级码 → 显示假的“降级/已恢复” |
| `objects.*`（除 state） | Head/ListObjects | **远端桶** | 上传完成 / 显式刷新 | TTL 过期、远端变更 | 跳过判断误命中 → `remote-drift` 由刷新纠正 |
| `objects.state` | 本地上传流程 | **本地上传流程（不可重建）** | 计划/完成/失败/corrupt | 静默重建会丢 | 崩溃恢复丢 `pending` 标记（S-6） |
| `objects.drift` | `entries.sha256` vs 远端 checksum | **显式刷新的比较结论** | 显式刷新 | 任一侧变化 | 显示“干净”但实际漂移 |
| `upload_sessions.size/sha256/part_size` | 计划时刻的条目与 `config.toml` 策略 | **session 行自身** | 创建 session 时 | — | 用新配置续旧 session → Complete 失败 |
| `schema_migrations.checksum` | 该版本 DDL 文本 | **代码里的 DDL 文本** | 迁移时写 | DDL 被手改 | 检测手改 |
| `max(schema_migrations.version)` | 已应用版本 | **`PRAGMA user_version`** | 迁移事务内 | — | 降级/重放判断错 |

**一处具体缺口（未变）**：DOMAIN §7 把文件摘要缓存定义为键 `(local_path, size, mtime_ns)`，但表里只有
`local_path + size + sha256`，**没有 `mtime_ns` 列** ⇒ 数据库层只能校验 `size`，“内容变了但字节数没变”
不可发现，只能靠“上传前默认再算一次”兜底。这不是范式问题，是**派生属性的失效键缺失**（§8 S-7）。

### 7.3 跨存储的属性归属（库外三件套）

库内不再有“没有实体归属的属性”；但有三类状态本来就不属于工作区库，必须写清落点，否则又会被塞回：

1. `config.toml`（`ConfigStore` 独占写）：`[workspace] active_profile_id`（当前选择，启动时按 `profiles`
   存在性校验）、`[upload]` 四个策略参数、`[export] sync_map_filename`、`[probe] cache_ttl`。
2. `ui.toml`（`UiSettings` 独占写）：主题、语言、窗口几何、rail 折叠、onboarding 完成标记、表格列宽——
   纯用户偏好，删除只影响体验，不影响任何业务判定。
3. `plugins/state.toml` + `plugins/<id>/config.toml`（plugin host 独占写）：插件启用态与单插件配置；
   与工作区库完全隔离（拷走工作区不带走插件状态）。
4. 日志 `logs/publisher.log`（+ 诊断 JSONL）：`JobFinished` 的错误详情、导出摘要、探测结果摘要。
   它是**可轮转、可脱敏、可外发**的诊断载体，不是业务真值。
5. 仍留在库内的工作区级属性只剩 `entries.needs_reexport`：它描述“相对上次导出的差异”，只因条目级
   事件驱动才落在条目行（§7.2 已登记，且明确“不承担正确性”）。

## 8. 分解建议与代价

“不破坏契约”= 不改已有列语义、不改 `sync_map.toml` 格式、不改 ARCH §7 的写者归属、不改已定稿的版本口径。凡涉及 DDL 的都在 v1 发版前一次性并入（§6.5 已裁定“v1 一次性修正、无 v2 重建”）。

| 编号 | 问题 | 建议 | 代价 / 风险 | 结论 |
|---|---|---|---|---|
| **S-1** | `upload_id` 是语义候选键但无 `UNIQUE`（F7、BCNF 缺口） | 加 `CREATE UNIQUE INDEX ux_upload_sessions_upload_id ON upload_sessions (upload_id);` | 1 个二级索引，写放大可忽略；S3 multipart 语义下 `upload_id` 不会复用 | **已采纳**（已进 v1 DDL，DOMAIN §6.2） |
| **S-2** | `objects` 混存远端缓存/本地状态/派生判断 | 拆 `objects` + `object_state` | 1:1 垂直切分：0 冗余消除、热路径 +1 join、两表写一致、需 12 步迁移 | **不建议** |
| **S-3** | `capabilities` JSON 与 `s3_standard`/`path_style` 两处存同一事实（§6.5） | 旧建议是“补写侧一致性”；新 schema 直接把探测搬进 `profile_capabilities`，`path_style` 只留在身份表 | 已随拆表消失，无需额外校验 | **已消解**（§6.7） |
| **S-4** | `settings` 是 EAV 属性包；`connectivity.*` 无实体归属且切 profile 被覆盖 | 不做“拆 4 张强类型表”，而是**整表删除**：配置进 `config.toml`/`ui.toml`，连接状态只留内存 + 日志 | 新增两个 TOML 写者；换来库内零 EAV、零 JSON | **已消解**（§6.3） |
| **S-5** | `sha256` 值域 CHECK 抄 4 份；列名两套 | 在 §6.2 DDL 上方注明“4 处 CHECK 同域，改则四处同改”，或由生成器统一发；保留 `sha256`/`checksum_sha256` 的语义区分 | 0 风险、0 运行时成本 | **建议**（文档/生成器级） |
| **S-6** | `objects` 被定为“可静默重建”，但 `state` 不可重建 | 在 DOMAIN §7 补一句：重建 `objects` 必须 `INSERT … SELECT profile_id,key,state,drift FROM objects`（只重建远端字段） | 文档 1 句；实现侧一条 SQL 写法约束 | **已采纳**（文档级，DOMAIN §7 已补） |
| **S-7** | 派生列 `entries.sha256/size` 缺失效键 `mtime_ns`（§7 的缓存键是三元组） | 走已预留的 v2 `file_hashes(path,size,mtime_ns,sha256,computed_at)`；v1 若要补，加 `mtime_ns INTEGER NULL` | 加列 = 迁移 + 写侧改动；改 v1 DDL 需 lead 决定 | **低优先**（v2 落地即可） |
| **S-8** | `plugin_state` 的条件属性无约束（`enabled=1` 却带 `reason`/非零 `failure_count`） | 旧建议是补 CHECK 或靠 application；新 schema 把插件元数据整表移出到 `data_dir/plugins/state.toml` | 0（表已不存在） | **已消解**（DOMAIN §6.3） |

**统计**：评估 8 条 → **已采纳 2 条**（S-1 DDL/索引、S-6 文档级）、**已消解 3 条**（S-3/S-4/S-8）、**仍建议 1 条**（S-5，文档/生成器级）、低优先 1 条（S-7）、明确不建议 1 条（S-2）。**没有一条是“必须改”**。

## 9. 结论

1. **当前 v1 满足 3NF 且 BCNF 完整**（8/8 表；pgdesign v0.27.1 `generate --strict-nf` rc=0、`check --all`
   PASS `nf`，见 §10）。**没有 EAV 表、没有 JSON 列、没有日志表、没有插件元数据表**——这是本次改版
   与上一版最根本的差别：不是“把 EAV 说成可接受”，而是直接删掉。
2. 表里“看起来脏”的地方**全部是工程性冗余，不是设计缺陷**：快照（`upload_sessions.size/sha256/part_size`，
   正确性要求冻结计划时刻的值）、缓存（`objects` 除 `state` 外的远端列，DOMAIN §7 已声明“不是远端权威”）、
   派生（`entries.size/sha256`、`profile_capabilities.*`、`objects.drift`，避免每次重算/重探）、
   提示（`entries.needs_reexport`，已明确“不承担正确性”）。**不再有“通用容器”这一类**。
3. 每一处冗余都有 §7.2 的权威登记表；只要代码遵守“唯一写者 + 权威来源”，3NF 的更新异常就不会出现在
   这个库上（单进程单写线程 + `BEGIN IMMEDIATE` 已消掉大部分并发异常面）。
4. **设计层面的待改进项只剩 1 个，且是文档/生成器级**：`sha256` CHECK 的 4 份复制（S-5）。`upload_id`
   唯一性已落进 DDL（S-1），`objects` 可重建与 `state` 的冲突已在 DOMAIN §7 写清（S-6）。**不要为了
   “更范式”去拆 `objects`**：收益是 0 个范式级别，代价是热路径 join 与迁移风险；**也不要以任何形式
   把 `settings` 加回来**——那是本次改版明确删除的逃逸口。

### 9.1 还剩下哪些“不干净”，为什么留着

3NF 只保证“非键属性完全依赖候选键”，不保证“没有冗余存储”。下面这些列看似重复，但都是**键的单值属性**
或**刻意的快照**，不是传递依赖；每一行都有权威来源（§7.2）：

| 列 / 结构 | 看起来像什么 | 真实依赖 | 为什么保留 |
|---|---|---|---|
| `entries.size` / `entries.sha256` | 与 `objects.size` / `objects.checksum_sha256` 重复 | `file(local_path, t)` 的外部函数结果，属于 entry | 同 `(profile,key)` 可有多条目、可重新上传；`objects` 是远端缓存，不能反推某个 entry 的本地文件摘要 |
| `entries.needs_reexport` | 可从其他列推导的提示位 | 应用层的“导出后是否改过”标记 | 已明确**不承担正确性**，只驱动 UI 提示；导出永远按当次计划重算 |
| `*.revision`（6 张可变表） | 看起来像可从历史推导的计数器 | 每行主键的**单值乐观锁版本** | 并发写需要一个原子比较值；它不可由其他列重建、不参与业务判定，写路径唯一（ORM `version_id_col`） |
| `upload_sessions.size/sha256/part_size` | 与 `entries` / `config.toml` 重复 | 计划时刻的**快照**，单值依赖 session id | 续传必须以当时的计划为准；文件或配置变了要 replan，不能拿新值续旧 upload_id |
| `upload_parts.size` | 求和等于 session.size | 每片的计划长度（末片例外） | 续传按片对账需要逐片长度；总和是聚合，不落库 |
| `objects` 的远端列 | 远端元数据缓存 | `(profile_id,key)` 的缓存属性 | 跳过重复上传的本地依据；`state`/`drift` 是本地真值，`remote-*` 只由显式刷新写 |
| `schema_migrations.checksum` | 可从 DDL 文本重算 | DDL 文本的 sha256 | 审计用：检测手改 DDL；迁移器自己写，不参与业务判断 |
| `profiles.path_style` | 既在自然键又像普通属性 | 自然键的一部分 | 键属性必须留在关系里；自然键 `UNIQUE` 强制它只出现一次 |
| `profile_capabilities`（1:1 表） | 垂直拆表，是不是过度设计 | `profile_id → 全部`，单值 | 探测是易变观测，和身份写入频率/生命周期不同；拆开避免每次探测 UPDATE 身份行（§6.7），不是冗余 |

**没有的**：EAV 表、JSON 列、日志表、插件元数据表、`last_error`、`settings`、`entries.status` 之外的
“状态副本”。`entries.status` 是**工作流状态**（draft/failed/disabled 不是从对象状态推出来的），不是
`objects.state` 的副本。

### 9.2 一次真实的误判（已修）

早期把 `(profile_id, key, sha256) → id` 声明成 FD。它**不成立**：`ux_upload_sessions_resumable` 是
**partial** unique（只覆盖 `pending/uploading/completing`），completed/aborted/expired 的历史会话可以重复
同一三元组。pgdesign 仍然 PASS，因为它审计的是**声明出来的 FD**，不替你验证声明的真伪。现在该 FD 已从
`schema.toml` 删除，`generate --strict-nf` 仍 rc=0（见 §10），`design` 从 40 降到 39。

这也是“机检 PASS ≠ 语义正确”的边界：工具能证明“你声明的 FD 满足 3NF”，不能证明“你声明了正确的 FD”。

## 10. pgdesign 机检（v0.27.1）

2026-12-05，用 WSL 中已有的 `localhost/pgdesign:0.27.1` 镜像重做了范式审计。运行身份是 **mathlab** 角色（`mathctl` 把 `/home/mathlab/workspace` 挂成 `/work`，drop 全部 capabilities），不使用默认账户。

逻辑模型：[`schema/pgdesign/schema.toml`](../schema/pgdesign/schema.toml)（**8 表、68 列、9 条显式 FD**、7 个枚举、9 个标量类型；`meta.version = 17`）。它是**逻辑模型**；SQLite 物理 DDL 是 [DOMAIN-MODEL.md](DOMAIN-MODEL.md) §6.2——因为 **0.27.1 镜像没有 SQLite 输出**（文档写了 `sqlite`，二进制与项目配置都拒绝），**物理 DDL 仍以 DOMAIN §6.2 为准**。

### 10.1 证据

| 命令 | 结果 |
|---|---|
| `pgdesign generate --strict-nf /work/schema.toml` | **rc=0**（68 列，含 6 列 `revision`），输出 PG DDL；无 W101/W102/W103 |
| `pgdesign check --all --project-config /work/pgdesign.toml` | **rc=1**（默认把 warning 计为失败）；除 warning 外全部 PASS，`nf` = no normal form violations |
| `pgdesign check --all --project-config /work/pgdesign.toml --ignore-warnings` | **rc=0**；PASS `nf`、`structural`、`build`、`revision`；WARN `validation` **7**、`coverage` **14**、`design` **39** |
| 反例：`entries` 临时增加 `profile_name` 列与 `profile_id -> profile_name` | **rc=1**，`W102`（3NF 传递依赖）+ `W103`（BCNF），拒绝生成 DDL |
| `pgdesign build --no-auto-commit` | rc=0，生成 `schema.pg.sql` / `.d2` / `.svg` / `.md` |

反例证明这道门不是恒 PASS：同一份 schema 只多一条非键 FD，就从 rc=0 变成 rc=1。该反例**跑在当前
68 列 schema 上**（它的 `entries` 行集没有 `last_error`，但有 `revision`；`profile_name` 是反例临时加的列）。
原始输出在 [`schema/pgdesign/evidence/`](../schema/pgdesign/evidence/)：`generate-strict-nf.txt`（rc=0 + 全部警告原文）、
`check-all.txt`（两次 `check --all` 的 PASS/WARN 汇总与各自 rc）、`counterexample-transitive.txt`（W102/W103）。
三份 transcript 都是真实运行输出（`set -x` 记录命令与 rc，仅去掉了 ANSI 颜色控制符）。ERD 见
[diagrams/schema-pgdesign.svg](diagrams/schema-pgdesign.svg)（PNG 预览：[schema-pgdesign.png](diagrams/schema-pgdesign.png)）。

### 10.2 7 条 validation warning 的处置

| 警告 | 对象 | 处置 |
|---|---|---|
| W002 orphan table（1 条） | `schema_migrations` | **不补 FK**：账本是进程级元数据，没有可引用的父实体（`version` 是标量版本号，不指向业务行）。 |
| W003 4 个 boolean 像状态机（1 条） | `profile_capabilities`（`s3_standard`/`sha256_single_put`/`sha256_multipart_part`/`multipart`） | **不改成枚举**：四个能力位互相独立（能否单 PUT 校验、能否分片校验、能否 multipart、是否完整 S3 语义），不是互斥取值。压成枚举会把 2⁴ 种组合编码成字符串，既不能按位查询，也无法为单个能力建索引。 |
| W005 missing `created_at`（4 条） | `schema_migrations`、`objects`、`profile_capabilities`、`upload_parts` | **不补列**：`applied_at`/`last_seen_at`/`probed_at`/`updated_at` 已经是各自生命周期的第一个时间戳，再加 `created_at` 是同一事实的第二份（§5 补充判定 1 的“零冗余”要求）。 |
| W014 级联面过大（1 条） | `profiles` 级联 6 表（`entries`/`objects`/`profile_capabilities`/`profile_capability_degraded`/`upload_sessions`/`upload_parts`） | **保留 CASCADE**：删 profile 是显式、带二次确认的操作；改 `RESTRICT` 会留下无法清理的孤儿断点与缓存，比误删更难修。风险用 UI 二次确认 + 备份兜底，不用 schema 变换。 |

`design` 的 39 条主要是 `I002 unreferenced column`（大量业务列）与 `I001 natural key candidate`：
前者不是缺陷（列由应用读写，没有 CHECK/索引引用是正常的），后者恰好是 `profiles` 的自然键与
`upload_sessions.upload_id` / `(profile_id,key,sha256)`——前两者已由 `UNIQUE` 强制，后者的 partial
性质见 §6.4。`coverage` 的 **14** 条是 `C100`（仅剩 `schema_migrations` 表无 CHECK）与 `C104`（建议按
`created_at/updated_at` 建 join 索引），与“不补 `created_at`”的裁决一致，不采纳。

**`revision` 相关 warning 的处置**：加 5 列 `revision` 并各带 `CHECK (revision >= 1)` 后，
`validation` 仍是 **7** 条（没有新增 W 类警告），`design` 仍是 **39** 条，`coverage` 由 **17** 降到 **14**
——因为 `objects`、`profile_capabilities`、`upload_sessions` 原本各有一条 `C100`（表无 CHECK），
新增的 revision CHECK 让它们不再是“无 CHECK 表”。新增的 5 个 `revision` 列**没有**出现在 `I002`
unreferenced column 里：每列都被自己的 CHECK 引用。因此不需要任何 suppression，`pgdesign.toml`
也未新增 `[suppress]`/W100 配置。

### 10.3 与 SQLite 物理 DDL 的差异（必须人工保持同步）

| 项 | 逻辑模型 | SQLite DDL |
|---|---|---|
| 主键生成 | `auto_id`（PG identity） | `INTEGER PRIMARY KEY AUTOINCREMENT` |
| 行存储 | 普通表 | `objects`/`profile_capability_degraded`/`upload_parts`/`schema_migrations` 用 `WITHOUT ROWID` |
| 时间列 | `epoch_ms` 域（`>= 0`） | `INTEGER` + epoch 毫秒约定（不再逐列写 `>= 0`；域约束由 `NOT NULL` + 应用保证） |
| `revision` 默认值 | `counter` 域，PG 投影为 `DEFAULT 0` + 表级 `CHECK (revision >= 1)` | `INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1)`；默认值 1 由物理 DDL/ORM 保证，逻辑模型只声明类型与下界 |
| 短文本/引用域 | `short_text`（非空）、`ref_id`（`> 0`） | 关键列手写 `length(trim(x)) >= 1`（`endpoint`/`region`/`bucket`/`key`/`code`）；`ref_id > 0` 由 FK 隐含（父 id 从 1 起） |
| sha256 CHECK | `length=64 AND lower` | `length=64 AND NOT GLOB '*[^0-9a-f]*'`（SQLite 专有，更严） |
| JSON 列 | **无**（0 个） | **无**（0 个） |
| 部分唯一索引 | `where = state IN (...)` | 原生 partial index |
| 无 `UNIQUE(profile_id,key)` | 保持（Gherkin 允许两个条目同 key） | 保持 |
| `user_version` | 不建模 | DDL 末尾 `PRAGMA user_version = 1`（v1 未发版，新库直接建成 v1） |

**结论**：pgdesign 的 `nf PASS` + `generate --strict-nf` rc=0 与本文 §5 的手工判定一致；**新 schema 满足
3NF/BCNF，且没有任何 EAV / JSON 列 / 日志表 / 插件元数据这种逃逸口**。逻辑模型与物理 DDL 是两份必须
同步维护的产物，改动任一侧都要跑一次 `generate --strict-nf` 并对照本表；本节是机检的**唯一权威**。

## 附录 A：graphviz ERD（已废弃）

改版前的 `schema-erd.png` 由 SQLite DDL 内省 + graphviz 生成，含已删除的 `settings` / `plugin_state`，
与当前 8 表结构不一致；该文件已删除，不再维护。当前 ERD 由 pgdesign 生成：
[`diagrams/schema-pgdesign.svg`](diagrams/schema-pgdesign.svg)（生成方式见 §10.1、`../schema/pgdesign/README.md`）。

## 附录 B：为什么不是 pgModeler / pgAdmin（限制清单）

1. **pgModeler**：RHEL 10 + EPEL 10 无包；AppImage/rpm 只在 GitHub release 资产（`objects.githubusercontent.com`，本环境 12 s 超时），`pgmodeler.io/download` 只做 302 跳转。即使装上，reverse engineering 也要求先有 PostgreSQL（`postgresql-server` 需 initdb + 起服务 + 把 SQLite 方言移植成 PG 方言），20 分钟时间盒内不可控。
2. **pgAdmin4**：无 dnf 包；pip 依赖解析 100 s 仍未收敛，且其 ERD 工具同样依赖 live PostgreSQL；WSLg/Firefox 截图还需要额外链路。按“安装 <10 分钟”门槛直接放弃。
3. **没有 GUI 截图**：ERD 为 CLI 导出（任务书允许）。因此图中不含工具自带的正交路由与自动避让，长边（`→profiles`）会横穿画布下沿——这是布局审美问题，不影响信息完整。
4. **SQLite 方言限制**：无 `DOMAIN`（`sha256` 值域 4 份复制）、无命名 CHECK、`WITHOUT ROWID` 与 partial index 在多数 ER 工具里表达不出来（这也是自写 DOT 的另一个理由）。
5. **本文的边界**：只判定范式与属性归属，不评判索引是否够用、不评判 `objects` 的 TTL 策略、不评判迁移 12 步流程——这些属于 [ARCHITECTURE.md](ARCHITECTURE.md)/[UPLOAD-PIPELINE.md](UPLOAD-PIPELINE.md) 的职责。

