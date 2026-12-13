# 评审问题处置表（REVIEW-RESOLUTION）

> **历史文档**：本表记录 2026-12-04 的评审处置。2026-12-05 的存储硬化（ADR-019/020）已删除 `settings` 与
> `plugin_state` 表、取消 JSON 列，并把配置/日志/插件元数据移出数据库；表中涉及这些对象的历史结论以
> [DOMAIN-MODEL.md](DOMAIN-MODEL.md) §6.3 与 [ARCHITECTURE.md](ARCHITECTURE.md) §7 的现行文本为准。

- 上游：[REVIEW-ARCHITECTURE.md](REVIEW-ARCHITECTURE.md)（R-01…R-32、§3 Gherkin 缺口、§4 跨文档不一致、§5 过度设计、§6 缺失项）。
- 范围：只改五份架构文档 + 本文 + `publisher/features/publish.feature` 的一句澄清；未改代码、未 commit。
- 状态口径：**已修** = 契约文本已改且引用同步；**部分** = 已做范围内改动，剩余明确标出；**不改** = 说明理由。
- 新增行（N-xx）是评审未覆盖、但修复中暴露出的新矛盾，按“最小改动 + 与已裁决一致”处理。

## 1. R-01…R-32 逐条处置

| 编号 | 处置 | 修改位置（文件:节） | 状态 |
|---|---|---|---|
| R-01 | 已修（第二轮 R2-01 再收紧）。摘要改为同目录旁车文件 `plugin.sha256`：内容 `sha256  <相对路径>`（两个空格，`sha256sum` 格式），覆盖 `<plugin_dir>/**/*.py`（排序，排除 `plugin.toml`/`plugin.sha256`/`__pycache__`）；**由插件作者随包提供**，宿主不做安装期记录、无首次信任（TOFU），生成/校验统一用 `python -m bucket_publisher.plugins.hash_plugin <dir> [--check]`；加载器 import 前比对，缺文件/登记缺失/多出未登记 `.py`/摘要不符 → `plugin.error.integrity` + quarantined；entry-point 插件无 manifest = 仅开发态、不做摘要、UI 标 `dev`；P3 改写为“作者提供、每次加载比对；防误改与半更新，不防恶意替换，不是签名” | PLUGIN-CONTRACT §2.1、§3（覆盖集/生成者/判定）、§4（加载步骤）、§5、§9.1、§12、§16；ARCHITECTURE §0 P3、§8 信任模型、§13 M3、§14 ADR-018 | 已修 |
| R-02 | 已修。以 UPLOAD §1 为唯一签名（`ByteSource`、`length`、`key/upload_id` 分离）；PLUGIN §2.2 与 §14 的 s3-storage 逐字回改；两处都写明签名快照测试（`inspect.signature`） | UPLOAD-PIPELINE §1（唯一签名块 + 说明）；PLUGIN-CONTRACT §0、§2.2、§14、§15.2-16；ARCHITECTURE §11 契约快照行 | 已修 |
| R-03 | 已修。`RLock` 改为非重入 `threading.Lock` + `_in_flight: set[tuple[plugin_id, EventKind]]`；同线程同 kind 在途即丢弃并计数；fixture #8 改写为同线程重入用例（在 `EntryChanged` 里再改条目） | PLUGIN-CONTRACT §7.2、§7.3（`_invoke` 伪码）、§15.1-8、§15.2-8；ARCHITECTURE §11 | 已修 |
| R-04 | 已修（方案①）。单一 `EventBus`（线程安全队列）+ `EventPump(QObject)` 在 T-main 用 `QTimer(50ms)` 泵；删除 `qt_bridge`；`ProgressSink` 只保留为引擎回调签名；`UiEventBridge` 全部改名 `EventPump`，UI 只做订阅/节流，不自建线程或信号桥；PLUGIN §7 写明 handler 一律 T-main、异常被 `guarded()` 吞掉并计入熔断 | ARCHITECTURE §3 目录、§4 时序 A/B、§6 执行体表与事件通道、§8、§14 ADR-017、§11；PLUGIN-CONTRACT §7/§7.3；UPLOAD-PIPELINE §8；UI-LAYER §0、§4.1、§4.2、§5 | 已修 |
| R-05 | 已修。全库统一 `Translator.tr(key, default, **params)`；链 = 当前语言 → zh-CN → default → “—”，永不显示键名；UI §14.1 待定项删除；`missing_keys()` 允许 default 兜底但必须为空集并进 CI | UI-LAYER §7、§11、§13、§14；PLUGIN-CONTRACT §10、§15.2-13、§16；DOMAIN-MODEL §9；ARCHITECTURE §9、§11 | 已修 |
| R-06 | 已修。v1 DDL 中 `local_path TEXT NULL`、`size INTEGER NULL`、新增 `origin NOT NULL DEFAULT 'manual' CHECK(origin IN ('manual','import'))`；导入条目 `size/local_path=NULL`、`sha256` 可空；publish/export 以 `ENTRY_LOCAL_FILE_MISSING` 兜底（publish 恒拦；export 仅拦 `sync=true`，否则与 R-23 的 `sync=false` 可导出冲突），gate 写清为发布前置 error | DOMAIN-MODEL §2、§3、§4.6、§4.7、§5.2、§6.2；ARCHITECTURE §15 | 已修 |
| R-07 | 已修。未发版，直接改 v1：`objects.state` CHECK 加 `corrupt`；`profiles.s3_standard`；ADR-013 改为“v1 一次性修正，无 v2 重建”；§6.5 版本表同步；删“7 张表”旧表述 | DOMAIN-MODEL §6.2、§6.3、§6.5；ARCHITECTURE §14 ADR-013、§16 | 已修 |
| R-08 | 已修。切 profile **保留** session；`expired` 仅用于 TTL 与 `NoSuchUpload`；切走只停止自动续传，切回旧 profile 仍可续；三处同文 | ARCHITECTURE §5.5；UPLOAD-PIPELINE §5；DOMAIN-MODEL §10、§11 | 已修 |
| R-09 | 已修。DOMAIN §4.7 补 `EXPORT_NEVER_UPLOADED`（warning，不阻断）与 `credential.session_expired`（error，params: `profile_id`）；i18n 命名空间统一 `credential.*`（§8/§9）；UPLOAD §10 保留 `upload.err.session_expired`（upload_id 失效）并加一行区分；PLUGIN §16 改为“已裁决记录” | DOMAIN-MODEL §4.7、§8、§9；ARCHITECTURE §9、§14 ADR-016；UPLOAD-PIPELINE §10；PLUGIN-CONTRACT §16 | 已修 |
| R-10 | 已修。`profiles.s3_standard` 落列；`capabilities` 定义强 schema `{probe_version, probed_at, s3_standard, sha256_single_put, sha256_multipart_part, multipart, path_style, degraded_reasons[]}`；DOMAIN §2/§6.2 写清 | DOMAIN-MODEL §2、§6.2、§6.3；UPLOAD-PIPELINE §1；ARCHITECTURE §15 | 已修 |
| R-11 | 已修。`PublishService.plan` 按 `(profile,key)` 分组：1 个 upload + N 个 `entry_ids`；`UPLOAD_IN_PROGRESS` 只拦“新批次 vs 正在跑的 job”；成功后同组 entry 一并置 `uploaded` | ARCHITECTURE §5.2、§15；DOMAIN-MODEL §2、§9；UPLOAD-PIPELINE §4；PLUGIN-CONTRACT §7 | 已修 |
| R-12 | 已修。端口 `list_parts(profile, key, upload_id, marker=None) -> PartPage(parts, is_truncated, next_marker)` 语义；`resume_one` 循环取完；补 3000 片/截断 fixture | UPLOAD-PIPELINE §1、§5、§13-11；ARCHITECTURE §5.3、§11；PLUGIN-CONTRACT §2.2 | 已修 |
| R-13 | 已修。启动不自动改名建空库：只读打开 + 修复对话框（从 `.bak.vN` 恢复 / 导出后新建 / 退出）；只有 `objects` 缓存允许静默重建，`entries` 必须用户确认 | ARCHITECTURE §5.1、§15、§16；DOMAIN-MODEL §7、§11 | 已修 |
| R-14 | 已修。Tier 0 只在“测试连接 / 上传前”触发；启动只读本地探测缓存，零网络；UPLOAD §2 表触发时机改为“读缓存（无网络）” | UPLOAD-PIPELINE §2；ARCHITECTURE §5.1、§15 | 已修 |
| R-15 | 已修。Tier 1 增加 `CreateMultipartUpload → ListParts(空) → Abort`（Class A 不变）；缺 ListParts 标 degraded（`probe_list_parts_missing`），不硬拒；PLUGIN §14 参考实现同步 | UPLOAD-PIPELINE §2、§13；PLUGIN-CONTRACT §14 | 已修 |
| R-16 | 已修。统一 `<exe_dir>/plugins/<id>/`（`paths.py` 单点）；PLUGIN §4/§12 与 ARCH §9/§12 路径表一致 | PLUGIN-CONTRACT §4、§12；ARCHITECTURE §9、§12 | 已修 |
| R-17 | 已修。不用 `sys.path`；`spec_from_file_location(f"bsp_plugin_{id}.{mod}", path)`，每插件独立命名空间；“临时追加”方案删除 | PLUGIN-CONTRACT §4（加载步骤与说明）、§12 | 已修 |
| R-18 | 已修。`network` 从 `capabilities` 移到独立 `permissions = ["network"]` 字段，不参与扩展点校验；capability 仍必须与扩展点一一对应；manifest 表、示例 toml、§9.1、ARCH P4 同步 | PLUGIN-CONTRACT §3、§9.1、§15.2-1；ARCHITECTURE §0 P4 | 已修 |
| R-19 | 已修。PLUGIN §16 删除“待拍板”，改为“已裁决记录（P1–P5 / ADR-006/011/017/018），只记录理由”；DOMAIN §13、UPLOAD §14、UI §14 同样改为“已裁决记录”，去掉全部“需要 lead 拍板” | PLUGIN-CONTRACT §16；DOMAIN-MODEL §13；UPLOAD-PIPELINE §14；UI-LAYER §14 | 已修 |
| R-20 | 已修。契约 §5 表与 §7.1 时序统一：T-load = discover → validate（含摘要）→ import；T-main = 构造入口对象 → `activate()` → registered；ARCH §6 同文 | ARCHITECTURE §6；PLUGIN-CONTRACT §2.1、§5、§7.1 | 已修 |
| R-21 | 已修。端口 DTO 改名 `RemoteObjectMeta`/`RemotePart`；校验级别唯一枚举 `ChecksumLevel{none, full_object, composite, local_only}`（`objects.checksum_level` 列同步）；`PlannedPart.sha256`；全库替换旧名，ADR-009 同步 | DOMAIN-MODEL §0、§2、§6.2；UPLOAD-PIPELINE §1、§3、§6；ARCHITECTURE §3、§14 ADR-009、§15 | 已修 |
| R-22 | 已修。以 DOMAIN §9 为权威：`JobProgress(job_id, entry_id, key, uploaded_bytes, total_bytes, part_states, bytes_per_sec, class_a_estimate)`、`JobFinished(job_id, entry_ids, outcome, error_code, error_detail, class_a_estimate)`；PLUGIN §7 与 UI §2/§4.2 按此改；加 dataclass 字段快照测试 | DOMAIN-MODEL §9；PLUGIN-CONTRACT §7、§15.2-17；UI-LAYER §4、§4.2、§5；ARCHITECTURE §11 | 已修 |
| R-23 | 已修。DOMAIN §4.6 与 ARCH D3 明写“`publish.feature` 该句只约束 `sync=true`；`sync=false` 按 `map_entries.feature` 导出”；关闭 §13-3；`publish.feature:21` 改为“只有已确认上传的启用条目和显式 sync = false 的条目才进入导出”（仅此一句） | DOMAIN-MODEL §4.6、§13；ARCHITECTURE §0 D3；UPLOAD-PIPELINE §12；features/publish.feature:21 | 已修 |
| R-24 | 已修。v1 DDL 新增 `plugin_state(plugin_id TEXT PK, enabled INTEGER NOT NULL CHECK (enabled IN (0,1)), reason TEXT, failure_count INTEGER NOT NULL DEFAULT 0, last_error TEXT, updated_at INTEGER NOT NULL)`——**6 列**（`plugin_id/enabled/reason/failure_count/last_error/updated_at`）；§6.5 版本表与“8 张表”表述同步（表数 8 无误）；PLUGIN §4 引用权威 DDL | DOMAIN-MODEL §6.2、§6.3、§6.5；ARCHITECTURE §7；PLUGIN-CONTRACT §4 | 已修 |
| R-25 | 已修。契约补齐 `snapshot()`、`stateChanged`、`notify()`、`themeChanged`；与 UI §11 成员表逐项一致；统一 `UiPluginHost`（Protocol）+ `PluginUiHost`（实现），删第三名 | PLUGIN-CONTRACT §11；UI-LAYER §0、§11 | 已修 |
| R-26 | 已修。公式改为 `max(900s, part_size*8/1Mbps + 30s)`，抽成可测函数 `read_timeout_for(part_size, floor=900)`；附录 A 同步；property test 写入 §13 | UPLOAD-PIPELINE §8、§13-14、附录 A | 已修 |
| R-27 | 已修（第二轮补齐）。指标改名为“请求数估算（Class A 口径；`ListParts` 实际按 Class B 计费）”，`class_a` → `class_a_estimate`，UPLOAD §11 与 §5/§6 注记同步；**STACK-ANALYSIS §3.5 已加计费注记**（“ListParts 按 Class B 计费，界面数字为 Class A 口径估算”），写权限范围在第二轮已含该文件 | UPLOAD-PIPELINE §5、§6、§11；STACK-ANALYSIS §3.5 | 已修 |
| R-28 | 已修。源码运行 `.env` 改 `parents[3]`，并写明统一经 `paths.py` 单点计算（此处只是文档基准值）；ARCH §9 路径表补 `.env` 行 | DOMAIN-MODEL §8；ARCHITECTURE §9 | 已修 |
| R-29 | 已修。QSettings 只留窗口/主题/语言/动效/列宽/rail 折叠/引导标记；`active_profile_id` 唯一权威在 `settings` 表；删除 `profile/last_id`；启动以 settings 表为准 | ARCHITECTURE §7、§9、§5.5；UI-LAYER §12；DOMAIN-MODEL §11 | 已修 |
| R-30 | 已修。二分类写清：运行时熔断 = 诊断页可手动启用、启用清零计数、不重启；加载期失败（manifest/import/integrity）= 必须重启；fixture/测试断言补入 | PLUGIN-CONTRACT §5、§7.2、§15.1、§15.2-4、§16；ARCHITECTURE §8 | 已修 |
| R-31 | 已修。明确单 PUT 不落 journal、崩溃后整对象重传；`objects.state` 开始置 `pending`、启动把无 session 的 `pending` 视为 `failed`；`JobRegistry`（running jobs）覆盖单 PUT，切桶检查查“session 或 running job” | UPLOAD-PIPELINE §3、§5、§13-13；ARCHITECTURE §5.3、§5.5；DOMAIN-MODEL §10 | 已修 |
| R-32 | 已修。硬规则：插件模块顶层不得创建 `QWidget`/`QApplication`/`QPixmap`，不得启动线程/进程；违反即 quarantined；AST 扫描与 fixture 补入 | PLUGIN-CONTRACT §2.1、§12、§15.1、§15.2-18；ARCHITECTURE §8、§11 | 已修 |

## 2. 新增处置（评审未覆盖的新矛盾）

| 编号 | 处置 | 修改位置（文件:节） | 状态 |
|---|---|---|---|
| N-01 | 退出等待预算三处不一致（ARCH 3+3+2 s、UPLOAD `wait(5 s)`、UI 另弹框）。统一为 ARCH §6 一处定义（3 s + 3 s + 2 s，最坏 8 s），UPLOAD/UI 引用同文 | ARCHITECTURE §6；UPLOAD-PIPELINE §9；UI-LAYER §5 | 已修 |
| N-02 | R-29 禁止 QSettings 存业务指针后，“最近工作区”没有落点（sqlite 打开前就需要定位）。新增 `data_dir/workspace.json` 由 `app.py` 单点读写，不放进 QSettings、不放进工作区自身 | ARCHITECTURE §5.1、§7、§9；UI-LAYER §12 | 已修 |
| N-03 | REVIEW §4 的跨文档符号清单（`ObjectStore`、`adapters/`、`cancelled`、`entries.state`、`plugins/<plugin_id>/<name>`、`UiPluginContext`）不在 R 编号内，但会留下幽灵。全部回改并顺手修掉 `entries.state` 写法（第二轮 R2-10 补掉 UI §0/§5 两处 `storage/` 残留） | DOMAIN-MODEL §1；UPLOAD-PIPELINE §1、§4、§9、§12；UI-LAYER §0、§11；ARCHITECTURE §14 ADR-012/014 | 已修 |
| N-04 | 插件设置项持久化位置未定义（REVIEW §6 缺失项）。写明落 `settings` 表 `plugin.<id>.<name>`，按 `SettingField` 声明做类型/范围/schema 校验，未声明字段拒绝 | PLUGIN-CONTRACT §2.5、§6；DOMAIN-MODEL §6.3；UI-LAYER §11 | 已修 |
| N-05 | 三份子文档末尾的“待定问题（需要 lead 拍板）”与 ARCH §0 已裁决项重叠，且会诱发二次决策。统一改为“已裁决记录”，逐条对应 U/D/I 编号 | DOMAIN-MODEL §13；UPLOAD-PIPELINE §14；UI-LAYER §14 | 已修 |
| N-06 | 事件与 `lifecycle` 的双通道：删除 `on_locale_changed`/`on_profile_changed` 后，`LocaleChanged`/`ProfileChanged` 在事件表里没有定义。补进 DOMAIN §9 与 PLUGIN §7，并同步 §7.1 时序、ADR-005/017 措辞 | DOMAIN-MODEL §9；PLUGIN-CONTRACT §2.5、§7、§7.1；ARCHITECTURE §8、§14 ADR-005 | 已修 |
| N-07 | `upload_sessions.state` 的 CHECK 没有 `failed`，但 DOMAIN §3 写了“session→failed”。改为“session 保持原状态（断点保留）”，与 UPLOAD §4 一致 | DOMAIN-MODEL §3 | 已修 |
| N-08 | R-08 裁定 `expired` 只用于 TTL 与 `NoSuchUpload`，但本地文件变化分支仍写 `expired`。改为 `aborted`（自动收尾旧断点），三处同步（第二轮 R2-07 补掉 UPLOAD §4 表与 §5 第 4 条） | UPLOAD-PIPELINE §4、§5；ARCHITECTURE §5.3 | 已修 |

## 3. 评审 §3 Gherkin 缺口补录

| 编号 | 场景 | 承接落点 | 状态 |
|---|---|---|---|
| G-01 | `map_entries`：导入已有 sync_map.toml | `EntriesController.import_map(path)` + `ImportDialog`（M1 交付）；UI §2/§4/§9/§13、ARCH §13 M1、ARCH §15 | 已修 |
| G-02 | `map_entries`：清空工作区 | `SettingsController.clear_workspace()` + `ConfirmDialog` 二次确认；UI §2/§4/§9/§12、ARCH §15 | 已修 |
| G-03 | `map_entries`：新增条目客户端生成 key | DOMAIN §4.0：前缀常量 `maps/`、去扩展名、同 key 自动 `-2/-3` 后缀（写死一种）；ARCH §15 | 已修 |
| G-04 | `publish`：同一对象多条目 | R-11 分组（1 upload + N `entry_ids`）；ARCH §5.2/§15、UPLOAD §4 | 已修 |
| G-05 | `catalog`：离线启动显示离线状态 | 新增 `ConnectivityState`（最近成功/失败时间、手动重试）→ `OverviewController`；ARCH §3/§6/§15、UI §2/§4 | 已修 |
| G-06 | `catalog`：目录损坏用户可重建 | R-13 只读打开 + 修复对话框；ARCH §5.1、DOMAIN §7 | 已修 |
| G-07 | `catalog`：首次保存记录桶类型 | R-10 `profiles.s3_standard` + capabilities 强 schema | 已修 |
| G-08 | `distribution`：冷启动选择工作区 | `FirstRunWizard` 第 0 步 + 拒绝 UNC（`paths.py` 校验）；ARCH §5.1/§9/§15、UI §12 | 已修 |
| G-09 | `upload`：超 10000 片显示调整后的分片大小 | PLAN 列 tooltip + `QueueStatsBar` 实际 part size；UI §2/§3、ARCH §15 | 已修 |
| G-10 | `upload`：degraded 对象详情显示校验级别 | `UploadController.open_details(job_id)` + `ObjectDetailsDialog`；UI §2/§4/§9/§13、ARCH §15 | 已修 |
| G-11 | `upload`：分片大小变化后断点识别 | 以 `session.part_size` 为准，配置不同则 replan；UPLOAD §5、ARCH §5.3 | 已修 |
| G-12 | `i18n`：缺键回退默认语言包 | R-05 的 `default` 链；UI §7、PLUGIN §10 | 已修 |

## 4. 第二轮 R2 处置（REVIEW-ARCHITECTURE §8）

- 来源：[REVIEW-ARCHITECTURE.md](REVIEW-ARCHITECTURE.md) §8.2（R2-01…R2-17）与 §8.3（自述不符）。
- 状态口径同本文开头：**已修** = 正文已改且所有签名/示例/矩阵/ADR 引用同步；本轮不遗留“部分”项。
- 范围：五份文档 + 本文 + `STACK-ANALYSIS.md` §3.5 一句注记；未改代码、未 commit。

| 编号 | 处置 | 修改位置 | 状态 |
|---|---|---|---|
| R2-01 | 已修。摘要生成者写死为“**插件作者随包提供**”：格式每行 `sha256  <相对路径>`（两个空格，`sha256sum` 等价），覆盖 `**/*.py`、排序、排除 `plugin.toml`/`plugin.sha256`/`__pycache__`；宿主提供生成/校验命令 `python -m bucket_publisher.plugins.hash_plugin <dir> [--check]`；删掉“安装期首次记录/TOFU”，**缺 `plugin.sha256` 同样 quarantined**；entry-point 保持 `dev`；给出格式示例与等价 shell 命令；明确防误改/半更新、不是签名 | PLUGIN §3（覆盖集/生成者/判定）、§4、§5、§9.1、§12、§16；ARCH §0 P3、§8 信任模型、§14 ADR-018 | 已修 |
| R2-02 | 已修。写死“**同一插件对象可能被并发调用**”（最多 `max_parts_in_flight` 路 `T-worker` + `T-main` 事件），宿主**不按 `plugin_id` 串行化**，插件必须自保共享状态；新增回调线程表逐项标 `T-main`/`T-worker`/并发数；补 `concurrent_calls` fixture 与契约测试 20 | PLUGIN §7.2（含线程表）、§15.1、§15.2-20 | 已修 |
| R2-03 | 已修。加载步骤 3 改为：先建 `bsp_plugin_<id>` 包对象（`__path__=[plugin_dir]`、写 `sys.modules`）→ `spec_from_file_location(f"bsp_plugin_<id>.{entry_mod}")` 载 entry；插件内部**必须相对导入**（`from . import helpers`），**不支持** `import helpers`、**不改 `sys.path`**；§4 与 §12 同文；补 `multi_file_plugin` fixture 与测试 19 | PLUGIN §4（步骤 3 + 说明段）、§12、§15.1、§15.2-19 | 已修 |
| R2-04 | 已修。新增 `EntryService.attach_local_file(entry_id, path)`（`origin=import` 可用）：补 `local_path`、重算 size/sha、刷新 `objects` 记录、清 `ENTRY_LOCAL_FILE_MISSING`，不改 `status`；EntryDialog 加“选择本地文件…”按钮、导入条目默认显示“未绑定”；发布前置逐条预检后聚合全部 error，整批阻断时**一次列出全部违规条目**；ARCH §15 加“导入→绑定→发布”行 | DOMAIN §3、§4.6、§4.7、§12；UI §2、§4、§9、§13；ARCH §5.2、§15；PLUGIN（无改动） | 已修 |
| R2-05 | 已修。code 改 `CRED_SESSION_EXPIRED`（UPPER_SNAKE），`message_key = credential.session_expired`；§4.7 表头补三组命名空间映射（`CRED_*`→`credential.*`、`UPLOAD_*`→`upload.err.*`、`STORE_*`/`EXPORT_*`）；§9 前缀表保持 `credential.*`；ARCH §0 D5、§9、ADR-016 与 UPLOAD §10 同步“code 是 `CRED_*`、i18n 键是 `credential.*`” | DOMAIN §4.7、§8、§9、§13；ARCH §0 D5、§9、§14 ADR-016；UPLOAD §10 | 已修 |
| R2-06 | 已修。启动顺序统一：`T-load` 并行 discover→validate→import；主窗口先构造并 `show()` 外壳占位；`T-main` 构造入口对象 → `activate` → `on_loaded`（按加载顺序）→ 收集页面/动作 → `on_app_ready`；删除“先显示主窗口再加载插件”的相反表述，ARCH §5.1 与 PLUGIN §7.1 同文（同顺序、同语义） | ARCH §5.1；PLUGIN §7.1 | 已修 |
| R2-07 | 已修。UPLOAD §4 replan 行与 §5 第 4 条改为：本地 sha 变化 → `aborted`；`NoSuchUpload`/TTL → `expired`；`expired` 只剩 TTL 与 `NoSuchUpload` | UPLOAD §4、§5 | 已修 |
| R2-08 | 已修。三处幽灵引用（ARCH §0 D3、DOMAIN §4.6、UPLOAD §12）改为引用现句/只写结论，不再引旧句 | ARCH §0 D3；DOMAIN §4.6；UPLOAD §12 | 已修 |
| R2-09 | 已修。`plugin_state.updated_at` 改 `INTEGER NOT NULL`（epoch 毫秒）、`enabled` 补 `CHECK (enabled IN (0,1))`；§2 表示约定写死“所有落库时间列 epoch 毫秒 INTEGER（含 `plugin_state.updated_at`）” | DOMAIN §2、§6.2、§6.3 | 已修 |
| R2-10 | 已修。UI §0 禁止 import 清单的 `storage/` → `infrastructure/`；§5 的 `storage/` → `infrastructure/catalog`（单写线程） | UI §0、§5 | 已修 |
| R2-11 | 已修。ADR-011 改为“**运行时熔断**：诊断页手动启用、清零、**不重启**；**加载期失败**：**必须重启**”并引用 §8 二分类；ADR 行按编号排序（ADR-017/018 移到 ADR-016 之后） | ARCH §14 ADR-011、ADR 排序 | 已修 |
| R2-12 | 已修。DOMAIN §4.7 补 `UPLOAD_EMPTY_FILE`（error，gate=publish，params: `key`）；UPLOAD §10 错误表补一行（i18n `upload.err.empty_file`）；ARCH §5.2 的 0 字节分支改用该 code | DOMAIN §4.7；UPLOAD §10；ARCH §5.2 | 已修 |
| R2-13 | 已修。端口 `stat()` 更名 `head_or_none(key)`，只做远端 Head、**不做 catalog 查找**；跳过判断只由 application 读 `objects`；同步 UPLOAD §1、PLUGIN §2.2/§14、ARCH §5.2/§15 | UPLOAD §1；PLUGIN §2.2、§14；ARCH §5.2、§15 | 已修 |
| R2-14 | 已修。`ConnectivityState` 持久化到 `settings` 表：`connectivity.last_ok_at`/`last_error_at`/`last_error_code`；启动只读它显示离线态、**不探网**；DOMAIN §6.2/§6.3、UI §2/§12、ARCH §5.1/§7 同步 | DOMAIN §6.3；UI §2、§12；ARCH §5.1、§7 | 已修 |
| R2-15 | 已修。`ENTRY_LOCAL_FILE_MISSING.params` 加必需 `key`（有 `local_path` 时才带 `basename`）；UI 的 SIZE/PLAN 对 NULL 显示 `—`、`SortRole` 用 `-1` 排末尾；`PublishPlan.totals` 增 `unknown_size_count`，NULL 不计入 `total_bytes` | DOMAIN §2、§4.7；UI §3、§9；ARCH §15 | 已修 |
| R2-16 | 已修。默认 key 前缀按扩展名：`.vpk/.bsp → maps/`、`.vmt/.vtf → materials/`、其它 → `addons/`；`materials/x/y.vmt` **写死生成 `materials/y`**（只取 basename，客户端只按清单取对象），并说明建议值可编辑 | DOMAIN §4.0；ARCH §15 | 已修 |
| R2-17 | 已修。领域实体 `RemoteObjectMeta` 改名 `ObjectRecord`（端口 DTO 保持 `RemoteObjectMeta`），全库替换并写明两者类型身份 | DOMAIN §1、§2；ARCH §3 | 已修 |

### 4.1 REVIEW-ARCHITECTURE §8.3“自述与正文不符”的修正

| 项 | 修正 |
|---|---|
| 1 | R-24 的“8 列”改为 **6 列**（`plugin_id/enabled/reason/failure_count/last_error/updated_at`）；“8 张表”经核对**正确**（`profiles/entries/objects/upload_sessions/upload_parts/settings/schema_migrations/plugin_state`），保留不动 |
| 2 | N-03 的 `storage/` 残留已清（UI §0/§5），自述现在与正文一致 |
| 3 | R2-07 的 `expired` 已清（UPLOAD §4/§5），`expired` 只剩 TTL 与 `NoSuchUpload` |
| 4 | R-27 状态改“已修”：STACK-ANALYSIS §3.5 已加“`ListParts` 按 Class B 计费，界面数字为 Class A 口径估算”，本轮写权限已含该文件 |
| 5 | §1 的结论段同步：不再有“部分”项 |

## 5. 过度设计项的落地（只做与契约一致性相关的部分）

| 项 | 处置 |
|---|---|
| EventBus + ProgressSink + `qt_bridge` + `UiEventBridge` 四件套 | 删 `qt_bridge`/`UiEventBridge`，留 `EventBus` + `EventPump`，`ProgressSink` 降为引擎回调签名（R-04） |
| 四层翻译（`Translator` + `QTranslator` + `PluginI18n` + Qt 回退） | 删独立 `PluginI18n` 层：插件文本走同一 `Translator`，键空间 `plugin.<id>.`（PLUGIN §10、UI §7） |
| `CatalogStore.write(uow)` + UnitOfWork | 简化为 `write(fn)`（ARCH §3/§7、DOMAIN §6.4） |
| `SyncMapGateway` 与 exporter 职责重叠 | 端口只留字节读写与原子替换，render/parse 唯一归 exporter（ARCH §3） |
| `source_provider` 三个占位 | 只保留 `PLACEHOLDER_SOURCES` 常量（UI §2 原文已是该写法，未再扩） |
| `lifecycle` 5 钩子 | 保留扩展点，`on_locale_changed`/`on_profile_changed` 并入 `EventKind`（PLUGIN §2.5/§7、DOMAIN §9） |
| 8 个扩展点 | 保留（用户明确要求预留插件接口），未删 |

## 6. 复审门槛 8 条逐条确认

| # | 门槛 | 确认 |
|---|---|---|
| 1 | **R-01**：插件摘要方案定稿（覆盖文件集 + 时机 + entry-point 例外），并改写 P3 | ✅ `plugin.sha256` 覆盖 `**/*.py`、加载前比对、entry-point 标 `dev`；P3 与 ARCH §0/§8/ADR-018 同文 |
| 2 | **R-02**：`ObjectStorage` 签名唯一化（以 UPLOAD §1 为准），PLUGIN §2.2/§14 回改，加签名快照测试 | ✅ UPLOAD §1 标注“唯一签名”，PLUGIN 两处逐字一致，ARCH §11/PLUGIN §15.2-16 有 `inspect.signature` 快照 |
| 3 | **R-03 + R-04**：重入保护改为非重入锁或 in-flight 集合；明确 EventBus 的 T-main 派发者并登记进 ARCH §6 | ✅ `threading.Lock` + `_in_flight`（同线程同 kind 丢弃）；`EventPump` 进 ARCH §6 执行体表并删除 `qt_bridge` |
| 4 | **R-05**：`Translator.tr(key, default, **params)` 全库落地，UI/PLUGIN 删除“显示键名”与待定项 | ✅ UI §7/§11、PLUGIN §10、DOMAIN §9 同签名；链终点为 default/“—”；`missing_keys()==set()` 进 CI |
| 5 | **R-06**：导入条目的 schema 表示（`local_path` 可空 + `origin`）写进 DDL 与迁移 | ✅ v1 DDL 三列齐备（`local_path`/`size` 可空 + `origin` CHECK），§5.2/§4.7 兜底语义写清，无 v2 迁移依赖 |
| 6 | **R-07 + R-24**：v1 DDL 一次性修正（`corrupt`、`plugin_state`、`s3_standard`），取消 ADR-013 的 v2 借口 | ✅ `objects.state` 含 `corrupt`、`plugin_state` **6 列**（`plugin_id/enabled/reason/failure_count/last_error/updated_at`）进 v1、`profiles.s3_standard` 进 v1；ADR-013 改为 v1 一次性修正，§6.5 无 v2 重建 |
| 7 | **R-08 + R-23**：旧 session 存废、`sync=false` 导出两条裁决写进 DOMAIN 正文并关闭 §13-3 / §6.5 冲突 | ✅ session 保留口径三处同文；DOMAIN §4.6 明写 `publish.feature` 只约束 `sync=true`，§13-3 已归档为已裁决；feature 第 21 行同步 |
| 8 | **R-09 + R-19**：补两个 code 与 i18n 命名空间；删除 PLUGIN §16 的“待拍板” | ✅ `EXPORT_NEVER_UPLOADED` 与 `CRED_SESSION_EXPIRED`（i18n `credential.session_expired`）进 §4.7，命名空间统一 `credential.*`；PLUGIN §16 改为已裁决记录，另三份子文档同处理 |

**结论**：8 条门槛全部关闭；第二轮 R2-01…R2-17 全部关闭（§4），R-27 的 STACK-ANALYSIS §3.5 注记已补，本文不再有“部分”项。剩余可延后事项见 §4.1 与 REVIEW-ARCHITECTURE §8.4 的建议。
