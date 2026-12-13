# 架构文档对抗式评审（REVIEW-ARCHITECTURE）

- 评审对象：`ARCHITECTURE.md`（558 行）、`PLUGIN-CONTRACT.md`（499）、`DOMAIN-MODEL.md`（723）、`UPLOAD-PIPELINE.md`（557）、`UI-LAYER.md`（397）。
- 基线：`STACK-ANALYSIS.md`、`prototype/README.md`（271 行）、`features/*.feature`（6 个）、`publisher/README.md`。
- 方法：逐行通读五份文档 → 对每条关键声明回查 feature/STACK/prototype → 抽查 ADR 是否被正文执行 → 按 PySide6/PyInstaller 实际机制检查可实施性。未修改任何被评审文件，未运行代码。
- 结论基于"实现者只读这五份文档就能写对代码"这一标准；只记录了能指向具体行的问题。

## 1. 结论

**需修改（不通过）**：端口签名、插件重入保护、事件派发者、i18n 缺键链这四处是契约级矛盾，照文档写必然返工，其中 3 处无法通过"实现时再定"绕过。

## 2. 问题表

| 编号 | 严重级 | 位置 | 问题 | 证据 | 修改建议 |
|---|---|---|---|---|---|
| R-01 | Blocker | `PLUGIN-CONTRACT.md:179-209`、`:497`；`ARCHITECTURE.md:25`、`:336` | `plugin.toml` 自带自身 sha256 在逻辑上不可实现，P3 与"先校验后 import"因此落不了地 | manifest 字段表（196-207）没有 `sha256` 行，示例 toml（181-194）没有该字段；一个文件不能包含自己的摘要；entry-point 插件根本没有 `plugin.toml`；但 `:209` 与 `:469` 都要求"通过校验后才 import" | 定义被覆盖文件集：`sha256` 只覆盖 `<plugin_dir>/**/*.py`（显式排除 manifest 自身），或改为旁车文件 `plugin.toml.sha256`；entry-point 走"无摘要 = 仅开发态"；把 P3 重写为"安装期记录摘要、每次加载比对"，并写进 §9.1 |
| R-02 | Blocker | `UPLOAD-PIPELINE.md:35-52` vs `PLUGIN-CONTRACT.md:107`、`:455` | 同一个 `ObjectStorage` 端口有两套方法名和签名，插件契约与引擎契约不可能同时满足 | UPLOAD：`create_multipart(key, content_type, checksum)` / `complete(key, upload_id, parts)` / `abort(key, upload_id)` / `put_object(key, src, length, sha256, content_type)`；PLUGIN：`create_multipart_upload(key)` / `complete_multipart_upload(upload_id, parts)` / `abort_multipart_upload(upload_id)` / `put_object(key, path, sha256)`；后者还把 `ByteSource` 退化成文件路径 | 以 UPLOAD §1 为唯一签名（`ByteSource` + `length` + `key/upload_id` 分离），PLUGIN §2.2 与 §14 的 s3-storage 描述逐字回改；冻结前加一条"签名快照"契约测试（`inspect.signature` 比对） |
| R-03 | Blocker | `PLUGIN-CONTRACT.md:324`、`:330-346`、`:484` | 重入保护在 T-main 上恒失效，fixture #8「重入丢弃」永远无法通过 | `RLock.acquire(blocking=False)` 对**已持有该锁的同一线程**必然成功，而 §7（`:303`）规定所有事件都在 T-main 派发——"在 `EntryChanged` 里改条目"这类最需要拦的重入正好是同线程，`event_reentry` 永远不会触发 | 改用 `threading.Lock` + 显式 `_depth`/`_in_flight: set[EventKind]` 判断重入；或按 §7.2 的意图改为"同 kind 在途即丢弃"；补一条同线程重入的单测 |
| R-04 | Blocker | `PLUGIN-CONTRACT.md:303`、`:310-315`；`ARCHITECTURE.md:292`、`:276-286` | 没有任何组件负责把 EventBus 队列泵到 T-main，插件 handler 的线程保证是空的 | `inproc_bus` 只被描述成"线程安全队列"（ARCH §3 `:138`），三个线程名里没有派发者；若订阅回调在 publish 线程执行，所有插件 handler 跑在 T-worker，直接违反 §7 与 §2.1；ARCH §6 的执行体表也没有这一行 | 二选一并写死：①T-main 上 `QTimer(50-100ms)` 泵队列（登记进 §6 执行体表）；②取消队列，worker 只 `Signal.emit`，由 Qt 排队到 T-main。同步调用面（validator/exporter/storage）保持现状 |
| R-05 | Blocker | `ARCHITECTURE.md:494`（ADR-015）vs `UI-LAYER.md:257`、`:268`、`:393`；`PLUGIN-CONTRACT.md:404` | ADR-015 已裁决"永不显示键名、`tr(key, default, **params)`"，但被裁决的两份文档一个都没改 | UI 的冻结签名是 `def tr(self, key: str, /, **params)`，完全没有 `default`；查找链第三级仍是"`key` 本身"；UI §14.1 仍把它列为待定；插件侧回退链终点也是"键名本身"；而 `i18n.feature` 明写"不显示空白、键名或异常堆栈" | 三处统一为 `tr(key, default, **params)`，链 = 当前语言 → zh-CN → default → "—"；删 UI §14.1 待定项；`missing_keys()` 断言进 CI（否则 `default` 会掩盖缺键） |
| R-06 | Blocker | `DOMAIN-MODEL.md:434`、`:339`；`features/map_entries.feature`「导入已有 sync_map.toml」 | 导入条目无法入库，M1 的 ImportService 交付项被 schema 阻断 | `local_path TEXT NOT NULL CHECK (local_path <> '')`，而 `sync_map.toml` 只有 key/dest/sync/sha256，没有任何路径；§5.2 却要求"其余入库为 draft"；`ENTRY_LOCAL_FILE_MISSING` 只是 publish 级 error | `local_path` 改可空，新增 `origin ∈ {manual, import}`（把 §6.5 预留的 v3 前移为 v2 的一部分）；导入条目 `size=NULL`、`sha256` 可空；导出/publish 用 `ENTRY_LOCAL_FILE_MISSING` 兜底 |
| R-07 | Major | `ARCHITECTURE.md:492`（ADR-013）、`UPLOAD-PIPELINE.md:345`；`DOMAIN-MODEL.md:459-460`、`:547-551` | `objects.state='corrupt'` 在 v1 DDL 里写不进去，且 ADR 指定的 migration v2 与 DOMAIN 已占用的 v2 冲突 | CHECK 只有 `unknown/pending/uploaded/failed`；ADR-013 要求"v2 重建表"；DOMAIN §6.5 的 v2 已预留给 `file_hashes` | 尚未发版，直接改 v1 DDL 加 `corrupt`，把 ADR-013 的"v2 重建表"降级为"v1 修正"，并同步 §6.5 版本表 |
| R-08 | Major | `ARCHITECTURE.md:269` vs `DOMAIN-MODEL.md:676-677` vs `UPLOAD-PIPELINE.md:293-294` | 切 profile 后旧 session 存废有三种互斥说法 | ARCH/UPLOAD：切桶时"旧 profile 的 session 全部标 expired 并拒绝续传"；DOMAIN：旧 profile 保留，"断点仍可回旧桶续传" | 裁决：session 保留；`expired` 只用于 TTL 与 `NoSuchUpload`；切桶只停止"自动续传旧桶"，用户切回旧 profile 仍可续。三处同文 |
| R-09 | Major | `ARCHITECTURE.md:495`（ADR-016）；`DOMAIN-MODEL.md:262-303`、`:600-604` | ADR-016 要求补的两个 code 没有进任何表，命名空间还自相矛盾 | §4.7 无 `EXPORT_NEVER_UPLOADED`、无 `credential.session_expired`；§8 的 `CRED_*` 表也没有；§9 写 i18n 前缀是 `credentials.*`，ADR 用的是 `credential.` | 在 §4.7 补两行（sev/gate/params），§8 加"token 过期"行；命名空间统一为 `credential.*` 并回改 §9 表与语言包 |
| R-10 | Major | `ARCHITECTURE.md:51`、`:513`；`UPLOAD-PIPELINE.md:85`、`:112`；`catalog.feature`「记录桶类型」vs `DOMAIN-MODEL.md:410-425` | `s3_standard` 在整个持久化模型里没有落点 | `profiles` 无该列，§2 实体表也没有；`capabilities` 是自由 JSON，没有 schema；但"保存 profile 时硬拒绝"依赖这个值 | 给 `profiles.capabilities` 定义强类型 schema（含 `s3_standard`、`probe_version`、`probed_at`、`degraded_reasons`），或直接加 `s3_standard INTEGER NOT NULL DEFAULT 0` 列并写进 §2/§6.2 |
| R-11 | Major | `ARCHITECTURE.md:229` vs `publish.feature`「同一对象被多个条目引用」 | 批次内同 key 去重规则缺失，现有规则会把 feature 要求的场景判成冲突 | 文档写"每个 `(profile,key)` 建 UploadJob（同 key 已有 running → `UPLOAD_IN_PROGRESS`）"，同一个批次里第二条目立刻命中；也没有写"一次上传成功后把哪些 entry 置 uploaded" | `PublishService.plan` 按 `(profile,key)` 分组：1 个 upload + N 个 `entry_ids`；`UPLOAD_IN_PROGRESS` 只拦"新批次 vs 在跑 job"；补 application 用例测试 |
| R-12 | Major | `UPLOAD-PIPELINE.md:48`、`:249-268` | `list_parts` 无分页，10000 片对象的对账会静默截断在 1000 片 | S3 ListParts 单次最多返回 1000 项且带 `IsTruncated/NextPartNumberMarker`；端口签名 `list_parts(...) -> list[UploadPart]` 无法表达"还有下一页" | 端口改为返回 `(parts, is_truncated, next_marker)` 或接受 `marker` 参数；`resume_one` 循环取完；补 3000 片 fixture（用 `FaultyStorage` 截断响应） |
| R-13 | Major | `ARCHITECTURE.md:221` vs `catalog.feature`「目录损坏」、`DOMAIN-MODEL.md:566` | 启动时"改名 + 新建空库"会丢用户数据，而 feature 只授权"用户可以重建目录" | 一个 `workspace.sqlite` 同时装 `entries/profiles/upload_sessions`（用户数据）与 `objects`（缓存）；自动建空库等于无提示清空工作区；DOMAIN §11 又要求迁移失败"用备份覆盖并保留现场" | 启动只读打开 + 显式修复对话框（从 `.bak.vN` 恢复 / 导出后新建 / 退出）；只有 `objects` 允许静默重建，`entries` 必须用户确认 |
| R-14 | Major | `UPLOAD-PIPELINE.md:99`、`:108` vs `ARCHITECTURE.md:54`、`:218`；`catalog.feature`「离线启动」 | Tier 0 被定义为"每次启动发 HeadBucket"，与"启动不自动探网"直接冲突 | 表里 Tier 0 = `HeadBucket + GetBucketLocation`，触发时机"每次启动读缓存"；而 ARCH 两处都写启动不列桶、不探网；"零请求"与 HeadBucket 是网络请求（Class B）也矛盾 | 启动只读本地探测缓存，零网络；Tier 0 只在"测试连接 / 上传前"触发；表里把触发时机改成"读缓存（无网络）" |
| R-15 | Major | `UPLOAD-PIPELINE.md:85`、`:100-101`、`:112` | 声称能靠 Tier 1 发现"没有 ListParts"的后端，但 Tier 1 从不调用 ListParts | Tier 1 只有 `Create→Abort` 与 `PutObject(0B)→Delete`；缺 ListParts 的兼容后端会照样被判 `s3_standard=true`，续传时才炸 | Tier 1 增加一次 `Create → ListParts(空) → Abort`（Class A 不变），或明确写"该能力只在首次续传失败时回填，不阻塞保存" |
| R-16 | Major | `PLUGIN-CONTRACT.md:221`、`:429` vs `ARCHITECTURE.md:352` | 外部插件安装目录差一级，用户会装错位置 | PLUGIN 写 `<exe 父目录>/plugins/<id>/`，同时又写"exe 旁"；ARCH 路径表写 `<exe_dir>/plugins/<id>/` | 统一 `exe_dir/plugins/<id>/`（与 `paths.py` 单点计算一致），PLUGIN §4/§12 回改 |
| R-17 | Major | `PLUGIN-CONTRACT.md:230`、`:434` | "临时把插件根追加到 `sys.path` 再 `import_module`"会让所有插件的同名模块互相串用 | 插件目录里几乎必然都有 `plugin.py`；Python 按模块名缓存，第二个插件拿到的是第一个的模块对象（或直接失败）；契约把结果定义成"`plugin.error.import_failed`"，等于承认常规布局不可用 | 用 `importlib.util.spec_from_file_location(f"bsp_plugin_{id}.{mod}", path)` 建立唯一命名空间，不修改 `sys.path`；删除"临时追加"方案 |
| R-18 | Major | `ARCHITECTURE.md:25`（P4）vs `PLUGIN-CONTRACT.md:204`、`:209`、`:355` | `network` capability 与"capabilities 与扩展点一一对应"直接矛盾 | §3 规定每个 capability 必须是扩展点、声明却未注册 → `contract_mismatch`、未知 capability 拒绝加载；`network` 没有对应扩展点，声明它的插件必然被判违约 | 把 `network` 移到独立字段 `permissions = ["network"]`（不参与注册校验），或删掉 P4；两种做法都要改 §3 校验规则 |
| R-19 | Major | `PLUGIN-CONTRACT.md:493-499` vs `ARCHITECTURE.md:25` | 契约末尾 5 个"需要 lead 拍板"与已裁决的 P1–P5 完全重叠 | 同一批问题（id 覆盖、`ui_page` 开放、sha256 指纹、network、熔断阈值）在 ARCH §0 已"不再讨论，只执行"，并落到 ADR-006/011 | 删除 §16，或改成"已裁决（P1–P5 / ADR-006/011），此处只记录为何这样定"；否则实现者会按 §16 重新走一遍决策 |
| R-20 | Major | `ARCHITECTURE.md:288` vs `PLUGIN-CONTRACT.md:245`、`:257`、`:310` | `activate()` 的执行线程与执行者有三份说法 | ARCH：`activate()` 在 T-main、必须 200 ms 返回，T-load 只做发现/校验/import；契约 §7.1 时序把 `activate(注册)` 放在 T-load，§5 表又写 `loaded → registered` 执行者是"加载器" | 契约 §5/§7.1 统一为：T-load = discover → validate → import；T-main = 构造入口对象 → `activate` → registered。并把"入口对象构造"也标为 T-main |
| R-21 | Major | `DOMAIN-MODEL.md:66-70`、`:108-112` vs `UPLOAD-PIPELINE.md:20-33`、`:146-166`、`:334-340` | 同名类型两套定义，校验级别存在四套词汇 | `RemoteObject`/`UploadPart` 在实体与端口层同名不同字段；`checksum_kind(none/sha256/composite)`、`checksum_level(full_object/composite/local_only)`、`checksum_type(FULL_OBJECT/COMPOSITE)`、ADR-009 的 `checksum_kind` 并存；`PlannedPart.expected_sha256` 与 `.sha256` 也不一致 | 端口 DTO 改名 `RemoteObjectMeta`/`RemotePart`；校验级别收敛为一个枚举 `ChecksumLevel{none, full_object, composite, local_only}`，`objects` 列与 ADR-009 同步；`PlannedPart` 字段取 UPLOAD 版 |
| R-22 | Major | `DOMAIN-MODEL.md:627-629` vs `PLUGIN-CONTRACT.md:298-300` vs `UI-LAYER.md:100`、`:206` | `JobFinished`/`JobProgress` 的载荷字段三套，实现时无法同时满足 | `JobFinished` 分别叫 `outcome/error_key`、`state/error_code/error_detail`、`status`；`JobProgress` 分别 `bytes_done/bytes_total`、`uploaded_bytes/total_bytes`、`confirmed_bytes/total_bytes/part_states` | 以 DOMAIN §9 为权威载荷，PLUGIN §7 与 UI §4.2 按它改；加 dataclass 字段快照测试防漂移 |
| R-23 | Major | `DOMAIN-MODEL.md:252`、`:718-719` vs `publish.feature`「只有 uploaded 条目才进入导出的 sync_map.toml」 | 导出规则与 publish.feature 明文冲突，且冲突没有在正文裁决 | DOMAIN §4.6 选"`sync=false` 一律导出（含从未上传）"，与 map_entries.feature 一致；但 publish.feature 说"只有 uploaded 才进清单"；DOMAIN §13-3 又把这条列为待定，ADR-016 只加了 warning | 在 DOMAIN §4.6 与 ARCH §0 D3 明写"publish.feature 该句只约束 `sync=true` 条目"，关闭 §13-3；同步在 feature 注释或文档附录登记裁决 |
| R-24 | Major | `ARCHITECTURE.md:310`、`:441`；`PLUGIN-CONTRACT.md:237` vs `DOMAIN-MODEL.md:502-508` | `plugin_state` 表在权威 DDL 里根本不存在 | ARCH §7 把它列为工作区表，契约的禁用持久化（含 JSON 快照降级）依赖它；DOMAIN §6.2 只有 7 张表，§6.5 也没有对应迁移 | 加入 v1 DDL（`plugin_id PK, enabled, reason, failure_count, last_error, updated_at`），同步 §6.5 的 v1 描述与"7 张表"表述 |
| R-25 | Major | `PLUGIN-CONTRACT.md:420` vs `UI-LAYER.md:333-344` | 冻结的 `UiPluginHost` 面比 UI 实际提供的少了 4 个成员 | 契约只列 `tokens/tr/current_locale/selection/run_background/open_workspace_dir/diagnostic/style_namespace`；UI 另外提供 `snapshot()/stateChanged/notify/themeChanged`，而插件页要显示数据只能靠 `snapshot()` | 以 UI 实际需要回写契约（新增 `snapshot()`、`stateChanged`、`notify()`），否则 UI 与契约各说一套，插件作者按契约写就取不到数据 |
| R-26 | Major | `UPLOAD-PIPELINE.md:402-404`、`:554` | `read_timeout` 上限 900 s 与"随分片大小变"的论证自相矛盾 | 公式 `clamp(60s,900s, part_size*8/2Mbps+30s)`：583 MiB 分片在 2 Mbps 需约 2330 s，远超 900 s 上限，必然超时并触发文档自己反对的"重传风暴" | 上限改成 `max(900 s, part_size*8/1Mbps+30s)`，或对 >128 MiB 分片单独放宽；把公式抽成可测函数并进 property test |
| R-27 | Minor | `STACK-ANALYSIS.md:228-244`、`UPLOAD-PIPELINE.md:461`、`features/upload.feature`「续传时额外 ListParts 会多一个 Class A 请求」 | ListParts 的计费口径不一致且与 S3/R2 实际分类不符 | STACK 把 ListParts 列进 Class A 操作；S3/R2 计费中 ListParts 是 GET（Class B）；feature 与 UPLOAD §11 又把 +1 算进 `class_a` | 与 feature 保持一致的界面文案可保留，但把指标改名为"请求数估计"，或注明"按兼容后端口径估算，实际按 Class B 计费" |
| R-28 | Minor | `DOMAIN-MODEL.md:586` | 源码运行模式的 `.env` 路径深度算错一级 | 文件位于 `publisher/src/bucket_publisher/infrastructure/credentials/`，`Path(__file__).resolve().parents[2]` 是 `bucket_publisher/`，不是文档所称的项目根 | 改为 `parents[3]`，或统一走 `paths.py` 计算（ARCH §9 已要求单点计算路径） |
| R-29 | Minor | `ARCHITECTURE.md:310-311`、`UI-LAYER.md:369` vs `DOMAIN-MODEL.md:678` | 当前 profile 指针双写，违反 ARCH §7 自己的"双写禁令" | QSettings 存 `profile/last_id`，settings 表存 `workspace.active_profile_id`，两者语义重叠；启动时以谁为准没有规定 | QSettings 只留窗口/主题/语言；启动以 settings 表为准，QSettings 指针删除或降级为纯展示 |
| R-30 | Minor | `PLUGIN-CONTRACT.md:260`、`:322`；`ARCHITECTURE.md:25` | quarantine 的可恢复性有三种说法 | §5 表写"可恢复：否（写禁用列表）"；§7.2 写"重启仍禁用，直到用户在插件页手动启用"；ARCH 写"诊断页可重启启用（加载期失败须重启）"；熔断计数是否复位也未定义 | 二分类写清：运行时熔断 = 可手动启用且启用时清零计数；加载期失败（manifest/import）= 必须重启。补一条 fixture 断言 |
| R-31 | Minor | `UPLOAD-PIPELINE.md:123-128`、`:202`；`ARCHITECTURE.md:266` | 单 PUT 路径没有 journal，切桶检查会漏掉在途的单 PUT | 单 PUT 不建 session，而切桶拦截只查 `upload_sessions` 与 running job；此外未定义单 PUT 期间 `objects.state` 是否写 `pending` | 在 `jobs.py` 的 running job 注册表里覆盖单 PUT；显式写"单 PUT 不落 journal，崩溃后整对象重传" |
| R-32 | Minor | `PLUGIN-CONTRACT.md:111`、`:432`；`ARCHITECTURE.md:281` | 没有禁止"插件模块在 import 期创建 QWidget"，而 import 发生在 T-load | T-load 的约束只写在宿主侧执行体表；插件 import 时执行模块顶层代码，若实例化 `QWidget` 就在非主线程建控件 | 契约补一条硬规则 + AST 扫描（模块层 `QWidget(` / `QApplication(`），并说明违规等于 quarantined |

### 2.1 ADR 落地抽查（8 条）

| ADR | 要求 | 正文现状 | 判定 |
|---|---|---|---|
| ADR-002 | 插件进程内、无沙箱、不承诺安全 | ARCH §8、PLUGIN §9.1 措辞一致且诚实（"安装插件 = 任意代码执行"） | 遵守 |
| ADR-003 | boto3 手动 multipart、SDK 重试关闭 | UPLOAD §7 `total_max_attempts=1`、端口方法对齐 boto3 能力 | 遵守 |
| ADR-004 | 条目按 profile 隔离 | DOMAIN §2 `entries.profile_id`、§11 与 DDL 一致 | 遵守 |
| ADR-007/008 | 0 字节发布层拒绝；默认 1 job / 4 part | ARCH §0、UPLOAD 附录 A、UI 并发下拉一致 | 遵守 |
| ADR-010 | SheetHead 固定、断点 1400、margin 重排 | UI §1 两处决策 + §8 表格逐条落实，并解释"1280 断点永不触发" | 遵守 |
| ADR-009 | composite 绝不当整文件 SHA | 规则遵守，但校验级别词汇分裂成四套 | 部分（见 R-21） |
| ADR-011 | 50/200 ms 预算、3 超时/5 异常熔断 | 阈值一致；但 quarantine 恢复与计数复位不一致 | 部分（见 R-30） |
| ADR-012/013/014/015/016 | 五条"冲突与裁决" | 全部未落到被裁决的文档：`adapters/`、`corrupt`、`cancelled`、`tr(key,**params)`、两个新 code | 未遵守（R-05/07/09、§4 表） |

### 2.2 五个"看起来解决了、其实没有"的点（展开）

1. **R-03/R-04 合起来才是真问题**：契约承诺"插件 bug 不拖垮窗口"，但决定这一点的三件事分散在三处且互不衔接——handler 在哪个线程（PLUGIN §7）、异常在哪里被兜住（§7.3 只给了 `_invoke` 伪码，没写异步事件派发是否也走它）、谁把队列泵到 T-main（ARCH §6 没有这一行）。UI §11 的 `host.guarded` 只覆盖 UI 扩展点；`UiEventBridge` 槽 → 插件 handler 这一段既没有包装约定，也没有"handler 抛异常不 re-raise 回 Qt"的硬约束。按现文实现，只要 EventBus 派发者落在 T-main 的槽里，一个在 `EntryChanged` 里抛异常的插件就会把异常抛回 Qt 事件循环。
2. **R-12 的后果比"少一页数据"严重**：10000 片对象第二次启动对账时 `list_parts` 只回前 1000 片，引擎把"远端没有"当作"没上传"，于是重传 9000 片——恰好是"续传只补失败分片"这条产品承诺最坏的反例，同时 Class A 翻倍。这个 bug 只在真正有超大对象时出现，正好躲过 91 MiB/300 MiB 的常规测试。
3. **R-14/R-15 是同一团迷雾**：三层探测同时要满足"离线可用""只支持标准 S3""不产生意外请求"三条承诺，但文档没有给出"启动时到底发不发请求"的唯一答案——ARCH §1/§5.1 说不发，UPLOAD Tier 0 说每启动发 `HeadBucket`，`catalog.feature` 只写"不自动列出整个桶"（列桶 ≠ HeadBucket，措辞留了口子）。另外 Tier 1 不调 `ListParts` 却声称能发现"没有 ListParts"的后端，等于把最危险的兼容性判断留到第一次续传。
4. **R-17 在 onefile 下更糟**：冻结环境里 `sys.path` 已被 `FrozenImporter` 接管，`import_module("plugin")` 既可能命中主程序包内同名模块，也会被前一个插件的缓存命中。按文档写法，第二个外部插件起就不可用，而这个坑要到 M3 之后（第三方插件开放）才暴露。
5. **R-01 连"校验时机"都没算清**：manifest 校验在 import 之前，但"摘要覆盖代码文件"意味着 T-load 必须先遍历并读取插件目录所有 `.py`；如果摘要只覆盖 `plugin.toml`，它防不住代码被替换，等于只防手滑。两种口径的工作量与安全结论完全不同，必须先选一种。

## 3. Gherkin 覆盖缺口

| feature | 场景 | 现状 | 建议承接模块 |
|---|---|---|---|
| map_entries | 导入已有 sync_map.toml | UI 明写"导入尚未实现，按钮禁用"（`UI-LAYER.md:99`），且无 controller/dialog；与 ARCH M1 交付项冲突 | `ImportService` + `EntriesController.import_map(path)` + `ImportDialog` |
| map_entries | 清空工作区 | 只有 `CatalogStore.clear`，没有任何 UI 入口或 controller 方法 | `SettingsController.clear_workspace()` + 二次确认 |
| map_entries | 新增条目"客户端生成 key" | 全文档没有 key 生成规则（前缀、去扩展名、冲突处理） | DOMAIN §4 新增一节；`EntryService.probe_file` 承担 |
| publish | 同一对象被多个条目引用 | 批次去重规则缺失，反被 `UPLOAD_IN_PROGRESS` 拦住（R-11） | `PublishService.plan` 分组 |
| publish | "只有 uploaded 才进入清单" vs `sync=false` | 两 feature 冲突，只在 DOMAIN §4.6 单方裁决，DOMAIN §13-3 仍待定 | 裁决写入 DOMAIN §4.6 + ARCH D3（R-23） |
| catalog | 离线启动"显示离线状态" | 没有组件计算在线/离线；启动又不探网，只能在上传失败后才知道 | 新增 `ConnectivityState`（最近成功/失败 + 手动重试）→ `OverviewController` |
| catalog | 目录损坏"用户可以重建目录" | 启动自动改名 + 建空库，用户没有选择且条目随之丢失（R-13） | 启动只读 + 修复对话框 |
| catalog | 首次保存"记录桶类型" | `s3_standard` 无落点（R-10） | `profiles.capabilities` 强类型化 |
| distribution | 双击启动"缺少工作区时引导选择目录" | 冷启动流程（ARCH §5.1）没有选工作区步骤；FirstRunWizard 第 1 步是语言、第 2 步是桶 | `FirstRunWizard` 第 0 步 + `paths.py` |
| upload | 超 10000 片"在 UI 中显示调整后的分片大小" | UI 无展示位（PLAN 列只有 mode/parts/requests） | 条目 PLAN 列 tooltip 或 `QueueStatsBar` 增加实际 part size |
| upload | degraded"对象详情中显示校验级别" | `UploadController.open_details(job_id)` 没有对应视图 | 新增对象/任务详情面板 |
| upload | 分片大小变化后断点识别 | 未定义 resume 用 `session.part_size` 还是新配置；"无法识别时重新开始"没有归属 | `UploadEngine.resume_one` 补规则：session 优先，配置不同则 replan |
| i18n | 翻译键缺失"回退到默认语言包同键" | 文档改成显示键名（R-05） | `Translator.tr` 的 default 链 |

### 3.1 其余场景组的承接核对（独立复核 ARCH §15，不是照抄）

| feature / 场景组 | 承接 | 判定 |
|---|---|---|
| catalog：首次保存只探测一次 / 记录桶类型 | `ConnectionProbeService` + `profiles.capabilities` | 弱：`s3_standard` 无落点（R-10） |
| catalog：未变化文件重复发布不查远端 | `PublishService.plan`（`objects` 命中 → skip） | 覆盖 |
| catalog：本地文件变化重算摘要 | `EntryService` + FileHasher 三元组缓存 | 覆盖 |
| catalog：显式刷新 / remote-drift / remote-missing | `EntryService.refresh_remote` + `head` + `objects.drift` | 覆盖 |
| catalog：切桶不串缓存 | `profiles` 命名空间 | 覆盖（session 存废另见 R-08） |
| map_entries：新增 / 改 key·dest / 启停 | `EntryService` + `domain/status.py` | 覆盖（key 生成规则缺口） |
| map_entries：默认 dest 4 例 / 字段校验 / 重复 dest | `domain/dest.py`、`validation.py`、导出闸门 | 覆盖（4 例与 DOMAIN §4.3 逐条一致） |
| map_entries：删除条目（远端二次确认） | `EntryService.delete(delete_remote)` + `DeleteDialog` | 覆盖 |
| map_entries：只用 WinSCP 上传一个文件 | `SettingsView` 指引 + `ExportArtifact` | 覆盖 |
| upload：拒绝非 S3 后端 | `ConnectionProbeService` | 弱：依赖 R-10 的存储落点 |
| upload：32/91/300 MiB 与请求数预估 | `part_plan` + `PlanItem.class_a_estimate` | 覆盖（计费口径见 R-27） |
| upload：分片并发受控 | 全局 `BoundedSemaphore` + part 线程池 | 覆盖 |
| upload：进程中断续传 / upload_id 失效 | `resume_one` + `list_parts` + replan | 弱：分页缺失（R-12） |
| upload：分片重试 / 熔断 / 取消与清理断点 | 重试矩阵 + `cancel` + `abort_breakpoint` | 覆盖 |
| upload：单 PUT 整对象 SHA / 逐片 SHA / composite ≠ 整文件 | `s3_boto3` + `verify()` | 覆盖（词汇分裂见 R-21） |
| publish：首次发布 / 发布全部（只 draft+failed） | `PublishService.start` | 覆盖 |
| publish：失败不产生半条清单 / 部分成功重试 | `status=failed` + 导出过滤 + 复用 session | 覆盖 |
| publish：待发布期间文件变化 / 重复点击 | 快照比对 + `UPLOAD_IN_PROGRESS` | 覆盖 |
| publish：发布中退出 / 切桶被阻止 | `ShutdownCoordinator` + `SettingsController` | 覆盖（单 PUT 漏检见 R-31） |
| publish：只导出清单 / 前置兼容性检查 / 服务器同名对象 | `ExportService`、`validate`、不 List 桶 | 覆盖 |
| i18n：首启选语言 / 运行中切换 | `FirstRunWizard` + `Translator` + `retranslateUi` | 覆盖 |
| i18n：不硬编码 / 数值单位 / 无障碍 | CI 字符串扫描 + `LocaleFormatter` + `a11y.py` | 覆盖 |
| i18n：清单字段不本地化 / exe 内含语言包 | `guards.PROTOCOL_FIELD_NAMES` + `--add-data` + 启动自检 | 覆盖 |
| distribution：双击启动 / Linux 源码运行 | `app.py` 路径分支 + onefile | 弱：缺工作区选择（§3 缺口表） |
| distribution：env / .env / 优先级 / 缺失 / 格式错误 | `CredentialResolver` + `dotenv_source` | 弱：`parents[2]` 算错（R-28） |
| distribution：密钥不回显 | `redact()` + 哨兵泄漏测试 | 覆盖（扫描面含 DB/日志/TOML，定义完整） |
| distribution：Linux 容器 Wine 构建 | `containers/windows-builder.Dockerfile` | 覆盖（与 STACK §2 一致） |

## 4. 跨文档不一致清单

| 符号 | 出现位置 | 应统一为 |
|---|---|---|
| `ObjectStore` / `ObjectStorage` | `DOMAIN-MODEL.md:26` vs UPLOAD §1、PLUGIN §0 | `ObjectStorage`（ADR-014） |
| `adapters/` / `infrastructure/` | `DOMAIN-MODEL.md:18`、`:28` vs 其余四份 | `infrastructure/`（ADR-012） |
| `cancelled` / `canceled` / `canceling` | `UPLOAD-PIPELINE.md:183/204/419` vs `DOMAIN-MODEL.md:154` | `canceled` 为唯一拼写，`canceling` 保留为"等在途归零"中间态（ADR-014） |
| `entries.state` / `entries.status` | `UPLOAD-PIPELINE.md:480` vs DOMAIN §6.2 | `entries.status` |
| `plugin.<id>.<name>` / `plugins/<plugin_id>/<name>` | `PLUGIN-CONTRACT.md:163` vs `UI-LAYER.md:331` | `plugin.<id>.<name>` |
| `<exe 父目录>/plugins` / `<exe_dir>/plugins` | `PLUGIN-CONTRACT.md:429` vs `ARCHITECTURE.md:352` | `exe_dir/plugins/<id>/` |
| `UiPluginHost` / `PluginUiContext` / `PluginUiHost` | PLUGIN §11 / UI §11 / ARCH §3 | 一个 Protocol `UiPluginHost` + 一个实现 `PluginUiHost`，删第三名 |
| `JobFinished.outcome` / `.state` / `.status` | DOMAIN §9 / PLUGIN §7 / UI §2 | `outcome`（+ `error_code`） |
| `checksum_kind` / `checksum_level` / `checksum_type` | DOMAIN §2 / UPLOAD §6 / UPLOAD §1 | 见 R-21 |
| `StorageCapabilities` 字段名 | `UPLOAD-PIPELINE.md:83-91` vs `PLUGIN-CONTRACT.md:455` | 以 UPLOAD §1 为准（`sha256_single_put`、`degraded_reasons`） |
| `probe_cache` 落点 `/settings/probe_cache` | `ARCHITECTURE.md:503` | `profiles.capabilities` + `settings.probe_cache`（写清键名） |
| `profile/last_id` / `workspace.active_profile_id` | `ARCHITECTURE.md:311` vs `DOMAIN-MODEL.md:678` | settings 表唯一权威（R-29） |
| `PlannedPart.expected_sha256` / `.sha256` | `DOMAIN-MODEL.md:108` vs `UPLOAD-PIPELINE.md:154` | `.sha256` |
| `upload.err.session_expired` / `credential.session_expired` | `UPLOAD-PIPELINE.md:443` vs ARCH ADR-016 | 前者保留给 upload_id 失效，后者给 token；在 §10 表加一行区分说明 |

## 5. 过度设计清单

| 项 | 理由 | 建议 |
|---|---|---|
| 8 个扩展点同时冻结 | v1 只有 3 个内置实现，第三方 M3 后开放；`ui_page`/`ui_action`/`settings_section`/`lifecycle` 没有第二个真实实现来验证接口 | 保留 `storage_backend`/`source_provider`/`exporter`/`validator`；UI 三件套降到"v1.1 草案"，不进 `plugin_api` |
| `lifecycle` 5 个钩子 | 只有时间点语义，`on_locale_changed`/`on_profile_changed` 与 `events` 订阅完全重叠，还要单独算熔断 | 合并进 `EventKind`（locale/profile 事件），删 `lifecycle` 扩展点 |
| `SyncMapGateway` 端口 + `exporter` 扩展点 | 两者都声称负责 `sync_map.toml` 的 render/parse，职责重叠，出问题时分不清是谁渲染的 | 端口只留"读字节/原子替换"，内容生成唯一归 `exporter` |
| EventBus + ProgressSink + `qt_bridge` + `UiEventBridge` 四件套 | 同一条进度有两个候选通道，线程归属难查（R-04 的根因） | 一个 `EventBus` + 一个 T-main 泵；删 `qt_bridge`，`ProgressSink` 只作为引擎回调签名 |
| 双层进度节流（引擎 10 Hz + UI `ProgressThrottle` 100 ms） | 引擎已节流到 5–10 Hz，UI 再合并只对"多 job 批量"有意义，却增加终值丢失面 | 保引擎节流；UI 只做跨 job 合并，并把"finished 前必 flush"写成测试 |
| 四层翻译（`Translator` + `QTranslator` + `PluginI18n` + `QCoreApplication.translate` 回退） | 插件回退到 Qt translator 既不可测也不必要，还制造第二套键空间 | 插件只走 `PluginI18n.t`，删除 `.qm` 回退分支 |
| `CatalogStore.write(uow)` + UnitOfWork | 单进程单写线程，事务边界就是"执行一次 fn"，UoW 没有跨仓储聚合 | 简化为领域专用方法（`create_entry/update_entry/...`）或 `write(fn)` |
| `Clock` 端口 + 事件 `at` 字段 | 测试可用 monkeypatch 时钟，端口只增加注入点 | `Clock` 只在 application 内部用；事件时间戳由 application 填 |
| 三个 `source_provider` 占位（Folder/tar.zst/Workshop） | 无实现、无 manifest、不激活，现在只是 UI 常量 | 只保留 `sources_registry.PLACEHOLDER_SOURCES`，接口等 M3 后再冻结 |

## 6. 缺失项清单

| 项 | 为什么现在就要 | 建议补到 |
|---|---|---|
| 工作区创建/选择流程 | feature 明确要求；WAL 本地盘限制必须在这一步校验，否则用户选到 UNC 才发现 | `UI-LAYER.md` §12 + `ARCHITECTURE.md` §5.1 |
| 在线/离线状态来源 | 离线场景只有展示要求，没有判定者；启动不探网又意味着必须由"最近一次请求结果"推导 | `ARCHITECTURE.md` §6 + `OverviewController` |
| 单 PUT / 取消的崩溃窗口与 `objects` 写序 | 只有 multipart 有 journal；切桶检查只看 session（R-31） | `UPLOAD-PIPELINE.md` §3/§5 |
| `activate()` 部分注册失败的回滚 | 第 3 个 `register_*` 抛异常时前两个是否生效、是否需要 unregister，未定义 | `PLUGIN-CONTRACT.md` §6 |
| 插件设置项持久化位置 | 契约说键是 `plugin.<id>.<name>`，但没写存 `settings` 表还是 `plugin_state`，也没写 schema 校验 | `DOMAIN-MODEL.md` §6 + PLUGIN §2.5 |
| 插件自带依赖策略 | 插件 import 自己的 boto3/botocore 会与主程序版本冲突，现在没有任何约束 | `PLUGIN-CONTRACT.md` §12 |
| 导入条目的 `local_path/size` 表示 | 阻塞 M1 导入（R-06） | `DOMAIN-MODEL.md` §6 |
| 对象/任务详情视图 | feature 要求显示校验级别，`open_details` 无页面（R-32 相关） | `UI-LAYER.md` §2 |
| 退出等待时间统一 | ARCH 写 3 s + 3 s + 2 s，UPLOAD 写 `wait(5 s)`，UI 又弹确认框；用户实际会等多久说不清 | `ARCHITECTURE.md` §6 一处定义，其余引用 |
| 大分片 `read_timeout` 公式 | 直接决定大批次能否跑完（R-26） | `UPLOAD-PIPELINE.md` 附录 A |

### 6.1 任务清单专项核查

**上传管线**（逐条回查 `UPLOAD-PIPELINE.md` §5/§6/§9）：

| 核查点 | 结论 |
|---|---|
| "已上传但未 journal"的 part | 通过：`plan` 阶段已把每片摘要写入 `upload_parts(state='planned')`，所以对账时 `expected` 一定存在该编号，checksum/长度可比，能判 `uploaded`；这是全文最扎实的一段 |
| `NoSuchUpload` 重建 | 通过：显式 `expired` + `drop_parts` + `replan(keep_sha=True)`，并用"断言 hashlib 调用次数"守住不重算 |
| Complete 后崩溃 | 部分：`head` 判活 + `NoSuchUpload` 再 head 兜底是对的；但 multipart 只能比 size，之后条目照样置 `uploaded`，"没有整文件证据"这层必须写进文档，否则等于暗示已校验 |
| 0 字节 | 通过：发布层拒绝、引擎层允许，两层边界清晰（ADR-007） |
| `>5 GiB` / `>5 TiB` | 通过：强制 multipart、超 5 TiB 拒绝，公式与 `max_parts` 一致 |
| 10000 part | 部分：`ceil_div(size,9000)` 留余量正确，但对账分页缺失（R-12） |
| 暂停时在途 part 记账 | 部分：写清"等在途归零、session 保持 `uploading`"；但"暂停中进程被杀"与"暂停后改分片大小"没有规则（§3 缺口表） |

**UI**（逐条回查 `UI-LAYER.md` §3/§5/§8/§11）：

| 核查点 | 结论 |
|---|---|
| `QAbstractTableModel` 在 worker 线程更新 | 安全，但前提是 R-04 先解决：现文所有更新都在 T-main 的 `UiEventBridge` 槽里，模型本身不跨线程；一旦 EventBus 派发者定错线程，这条保证整体失效 |
| 进度节流是否丢终值 | 通过：`JobFinished` 前强制 flush，且引擎侧"finished 立即发"是双保险；UI 层再合并一层属冗余（§5） |
| rail 折叠与最小窗口 1280 | 已解决：断点改 1400 + ADR-010 解释"1280 断点永不触发"；遗留问题是 `ui/rail_collapsed` 的"显式优先"与 `apply_breakpoint` 谁最后生效未写（小） |
| 插件页异常是否真不拖垮窗口 | 部分：`PluginErrorPage` 降级链路完整，但契约缺 `snapshot()/notify()`（R-25），页面即使建起来也拿不到数据；`page_descriptor()` 每帧调用也没有缓存约定 |

**领域模型**（逐条回查 `DOMAIN-MODEL.md` §3/§6）：

| 核查点 | 结论 |
|---|---|
| DDL 与 UPLOAD 的 session 状态 | 一致：`pending/uploading/completing/completed/aborted/expired` 与 §3 表格逐项对齐 |
| `objects.state` 与 `corrupt` | 冲突：DDL CHECK 写不进 `corrupt`（R-07），且 ADR-013 的 v2 与 §6.5 已占用的 v2 撞车 |
| 迁移 v2 可行性 | 不可行按现文：同一版本号被两处占用；好在尚未发版，可回到 v1 一次性改 |
| `sync=false` 导出与 publish.feature | 已裁决但没写回 feature，且 §13-3 仍挂"待定"，读文档的人会得到两个结论（R-23） |

## 7. 复审门槛（必须修完才能进入实现，≤8 条）

1. **R-01**：`plugin.toml` 摘要方案定稿（覆盖文件集 + 时机 + entry-point 例外），并改写 P3。
2. **R-02**：`ObjectStorage` 签名唯一化（以 UPLOAD §1 为准），PLUGIN §2.2/§14 回改，加签名快照测试。
3. **R-03 + R-04**：重入保护改为非重入锁或 in-flight 集合；明确 EventBus 的 T-main 派发者，并登记进 ARCH §6。
4. **R-05**：`Translator.tr(key, default, **params)` 全库落地，UI/PLUGIN 删除"显示键名"与待定项。
5. **R-06**：导入条目的 schema 表示（`local_path` 可空 + `origin`）写进 DDL 与迁移。
6. **R-07 + R-24**：v1 DDL 一次性修正（`objects.state` 加 `corrupt`、补 `plugin_state`、补 `s3_standard` 落点），取消 ADR-013 的 v2 借口。
7. **R-08 + R-23**：旧 session 存废、`sync=false` 导出两条裁决写进 DOMAIN 正文并关闭 §13-3 / §6.5 冲突。
8. **R-09 + R-19**：补两个 code 与 i18n 命名空间；删除 PLUGIN §16 的"待拍板"。

## 8. 复审结果（第二轮）

- 复审对象：五份文档改动后全文（ARCH 571 行、DOMAIN 789、PLUGIN 535、UPLOAD 622、UI 406）、`REVIEW-RESOLUTION.md`、`features/publish.feature:21`。**未以处置表自述为准**，逐条回查正文与行号。
- 结论：**通过（有条件）**。8 条门槛全部关闭，无 Blocker；新发现 6 条 Major（集中在插件契约三处、导入后发布路径、code 命名、启动顺序），均不阻塞 M0–M2 开工，但 M3 前必须闭环。

### 8.1 复审门槛逐条核对

| # | 门槛 | 结果 | 依据（回查正文） |
|---|---|---|---|
| 1 | R-01 插件摘要方案 | 通过（带遗留 R2-01） | `plugin.sha256` 覆盖 `**/*.py`、加载前比对、entry-point 标 `dev`，ARCH §8/ADR-018 同文；但 §3 的"缺失即 quarantined"与"安装期记录摘要"互斥，且无摘要生成者 |
| 2 | R-02 端口签名唯一化 | 通过 | UPLOAD §1（43-63）逐方法对齐 PLUGIN §2.2（109）与 §14（486）：方法名、`ByteSource`、`*` 关键字、`PartPage` 全部一致；`inspect.signature` 快照写进 ARCH §11/PLUGIN §15.2-16 |
| 3 | R-03 + R-04 重入与事件泵 | 通过 | PLUGIN §7.2（348）改 `threading.Lock` + `_in_flight`，§7.3 伪码一致，fixture #8 改为同线程重入；`EventPump` 进 ARCH §6 执行体表（287）与 §3 目录，`qt_bridge`/`UiEventBridge` 已删，UI §5 只订阅 |
| 4 | R-05 `Translator.tr` | 通过 | UI（257）`tr(key, default, /, **params)`、PLUGIN（295、430）、DOMAIN（675）同签名；链终点 default/“—”，无"键名"分支；`missing_keys()==set()` 进 CI；四处"待定"已删 |
| 5 | R-06 导入条目 schema | 通过 | DDL（464-467）`local_path`/`size` 可空 + `origin CHECK`；§5.2（367）、§3（145）同步；无 v2 依赖 |
| 6 | R-07 + R-24 v1 DDL 修正 | 通过 | `objects.state` 含 `corrupt`（492）、`profiles.s3_standard`（450）、`plugin_state` 6 列（534-541）；§6.5 明确"不做 v2 重建"；ADR-013 已改写 |
| 7 | R-08 + R-23 两条裁决 | 通过（带遗留 R2-07） | session 保留口径在 ARCH 5.5（272-275）、DOMAIN §10（716-718）/§11（739）、UPLOAD §5（341-343）四处同文；§4.6 明写"publish.feature 只约束 sync=true"、§13-3 已归档，feature:21 与 map_entries 场景字面一致；但 UPLOAD §4 表与 §5 第 4 条仍写 `expired` |
| 8 | R-09 + R-19 code 与命名空间 | 通过（带遗留 R2-05） | §4.7 补 `EXPORT_NEVER_UPLOADED`（316）与 `credential.session_expired`（333），§8 增加 `session_expired` 分类；PLUGIN §16 改为"已裁决记录"，另三份同步 |

### 8.2 新发现问题

| 编号 | 严重级 | 位置 | 问题 | 修改建议 |
|---|---|---|---|---|
| R2-01 | Major | `PLUGIN-CONTRACT.md:199`、`:220`、`:245-249`；`ARCHITECTURE.md:345` | 摘要方案自相矛盾且没有"生产者"：§3 说缺 `plugin.sha256` 即 `integrity` + 不 import，§3 又说"安装期（用户把插件放进目录）记录摘要"——首次发现时文件必然不存在；全文没有任何生成摘要的命令/UI/流程，插件作者也无从得知格式 | 二选一写死：①插件作者随包提供（给出 `sha256sum` 输出格式与一段示例命令，明确 `plugin.toml`/`plugin.sha256` 本身不参与）；②宿主提供"安装插件"动作（先 TOFU 记录、再逐次比对，并说明首次信任语义）。删掉"安装期首次发现记录"这句 |
| R2-02 | Major | `PLUGIN-CONTRACT.md:346-348`、`:353-374` | 删掉 `RLock` 的串行语义后，没有任何条款说明"同一插件对象可能被并发调用"：事件 handler 在 T-main，`storage_backend`/`exporter` 同步面在 T-worker/io_pool，同一插件可同时被两条路径进入（`_in_flight` 只按 `(plugin_id, kind)` 拦同 kind 重入） | 明确一条：插件实现必须假设"回调可被并发调用（最多 N 路），共享状态自加锁"；或宿主按 `plugin_id` 串行化（代价：T-worker 可能阻塞在 T-main 的回调上）。补一个并发 fixture |
| R2-03 | Major | `PLUGIN-CONTRACT.md:248-251`、`:463` | 多文件插件的兄弟模块导入不可行：只对 entry 模块做 `spec_from_file_location("bsp_plugin_<id>.<mod>")`，未把 `<plugin_dir>` 放进 `sys.path`，也未建立包对象，因此插件里 `import helpers` 与 `from . import helpers` 都会失败；而 `plugin.sha256` 覆盖全部 `.py`，说明多文件是预期形态 | loader 先创建 `bsp_plugin_<id>` 包对象（`__path__ = plugin_dir`，写入 `sys.modules`）并把目录下全部 `.py` 预注册为子模块，再 `exec` entry 模块；把这套规则写进 §4 步骤 3 与 §12 |
| R2-04 | Major | `DOMAIN-MODEL.md:62-64`、`:109-110`、`:145`、`:318`；`UI-LAYER.md:99`、`:107`、`:306` | 导入条目 `local_path=NULL`，但没有任何用例/对话框能为它绑定本地文件（EntryDialog 只有 key/dest/sync + 只读 size/sha）；而 `ENTRY_LOCAL_FILE_MISSING` 是发布前置 error，且"任一 error 即整批不发请求"——导入的 `sync=true` 条目从此既不能发布、还会连带阻断同批其它条目 | 新增 `EntryService.attach_local_file(entry_id, path)`（`origin=import` 也可用）+ EntryDialog 的"选择本地文件"入口；把"导入→绑定→发布"写进 ARCH §15 追溯矩阵，并说明整批阻断前的逐条预检顺序 |
| R2-05 | Major | `DOMAIN-MODEL.md:333` vs `ARCHITECTURE.md:353`、`ADR-016` | `credential.session_expired` 被当成 `IssueCode` 值写进 §4.7 的 code 列，但 ARCH 明说"`CRED_*` 只是 code、`credential.*` 是 i18n 命名空间"，而 `ValidationIssue.code` 是 UPPER_SNAKE 枚举、`message_key` 由 code 机械派生——同一错误会出现两个"code"写法 | code 改为 `CRED_SESSION_EXPIRED`，在 §4.7 增列 `message_key`（或加一行映射说明 `CRED_SESSION_EXPIRED → credential.session_expired`），并与 §9 前缀表一致 |
| R2-06 | Major | `ARCHITECTURE.md:217-219` vs `PLUGIN-CONTRACT.md:335-336` | 启动顺序两份文档相反：ARCH 冷启动是"展示主窗口 → T-load 插件加载"，契约 §7.1 是"构造入口对象 → activate → 主窗口构造 → on_loaded"；`ui_page` 描述符收集与 `on_app_ready` 的前置条件因此不确定 | 统一为一条并两处同文：`T-load` 并行发现/校验/import → 主窗口构造（外壳可先显示占位）→ T-main 构造入口对象 + `activate` + 页面/动作收集 → `on_app_ready` |
| R2-07 | Minor | `UPLOAD-PIPELINE.md:246`、`:331-333` vs `:278` | 本地文件变化导致的 replan 在两处仍写"旧 session 标 `expired`"，与 R-08/N-08 裁定（`aborted`）冲突；处置表 N-08 称"三处同步"实际未同步 | §4 表与 §5 第 4 条改为 `aborted`（本地 sha 变化），`expired` 只留 TTL 与 `NoSuchUpload` |
| R2-08 | Minor | `ARCHITECTURE.md:28`、`DOMAIN-MODEL.md:271`、`UPLOAD-PIPELINE.md:543` | 三处仍在引用 `publish.feature` 已被改写掉的旧句"只有 uploaded 才进清单"，读者按引用去查会对不上原文 | 改为引用现句"只有已确认上传的启用条目和显式 sync=false 的条目…"，或直接去掉引号、只写结论 |
| R2-09 | Minor | `DOMAIN-MODEL.md:540`、`:534-541` | `plugin_state.updated_at TEXT`（ISO-8601）与全库"domain datetime → epoch 毫秒 INTEGER"约定不一致；`enabled` 也缺 `CHECK (enabled IN (0,1))`（其它布尔列都有） | 改 `INTEGER`；补 CHECK；同步 §2 表示约定 |
| R2-10 | Minor | `UI-LAYER.md:14`、`:213` | 仍写 `storage/`（ADR-012 已统一 `infrastructure/`）；处置表 N-03 声称"全部回改"不实 | 改为 `infrastructure/catalog`（单写线程）与 `infrastructure/`（禁止 import 清单） |
| R2-11 | Minor | `ARCHITECTURE.md:501`（ADR-011） | ADR-011 仍写"静默禁用 + 诊断页重启启用"，与 §8 的"运行时熔断手动启用、不重启；加载期失败才重启"二分类矛盾；另外 ADR-017/018 插在 ADR-014 之前，编号乱序 | ADR-011 改为引用 §8 二分类；ADR 行按编号排序（017/018 移至 016 之后） |
| R2-12 | Minor | `ARCHITECTURE.md:232`、`UPLOAD-PIPELINE.md:594` | `upload.err.empty_file` 被三处依赖（0 字节发布层拒绝），但 DOMAIN §4.7 没有对应 code、UPLOAD §10 错误表也没有该行，实现时不知道该抛哪个 issue | §4.7 补 `UPLOAD_EMPTY_FILE`（error，gate=publish），§10 表补一行 |
| R2-13 | Minor | `UPLOAD-PIPELINE.md:45`、`:67-69` | 端口 `stat()` 定义为"先查本地 catalog、未命中才发网络"，把 application 的跳过判断放进 adapter；ARCH §5.2 的跳过判断又直接读 `objects`，两处职责重复（该端口方法可能成为死代码） | 二选一：`stat` 只做远端 Stat/Head（更名 `head_or_none`），或删掉 `stat` 并在端口注释里写明"跳过判断只由 application 读 `objects`" |
| R2-14 | Minor | `UI-LAYER.md:106`、`:98` vs `ARCHITECTURE.md:131` | `ConnectivityState` 只出现在 `application/connectivity.py`，未定义持久化；UI 声称"启动不探网也能显示上次结果"，内存态做不到 | 明确落点（`settings` 表 `connectivity.last_ok_at/last_error_at` 或 `profiles.probe_state` + 缓存），写进 DOMAIN §6.2 |
| R2-15 | Minor | `DOMAIN-MODEL.md:318`、`:63` | `ENTRY_LOCAL_FILE_MISSING.params=basename`，但导入条目没有 basename（无 local_path），文案参数无来源；`entries.size=NULL` 时 UI `SIZE`/`PLAN` 列与 `PublishPlan.totals.total_bytes` 的 None 处理也未定义 | params 增加 `key`；UI 对 NULL 显示"—"；`totals` 定义"NULL 不计入 total_bytes 并单列 unknown_size_count" |
| R2-16 | Nit | `DOMAIN-MODEL.md:176-188` | 默认 key 前缀固定 `maps/`，对 `.vmt/.vtf` 素材语义不对（feature 里 `materials/x/y.vmt` 会生成 `maps/y`） | 按扩展名给默认前缀（`.vpk/.bsp` → `maps/`，`.vmt/.vtf` → `materials/`），或在对话框提示"默认前缀是 maps/" |
| R2-17 | Nit | `DOMAIN-MODEL.md:69` vs `UPLOAD-PIPELINE.md:23` | 领域实体与端口 DTO 都叫 `RemoteObjectMeta` 但字段集不同（有无 `profile_id`/`last_seen_at`），同名不同形状，类型身份仍会混 | 实体改名 `ObjectRecord`，或端口 DTO 改名 `RemoteObjectSnapshot`，二选一 |

### 8.3 处置表自述与正文不符（提示 lead 复核 REVIEW-RESOLUTION）

1. N-08 声称"三处同步"，实际 UPLOAD §4 表与 §5 第 4 条仍是 `expired`（R2-07）。
2. R-24 写"`plugin_state` 8 列进 v1"，DDL 实际 6 列（plugin_id/enabled/reason/failure_count/last_error/updated_at）。
3. N-03 声称幽灵符号"全部回改"，`UI-LAYER.md:14` 与 `:213` 仍有 `storage/`。
4. R-27 明确是"部分"（STACK-ANALYSIS §3.5 计费注记未加，受写权限限制）——接受为已知残留，需单独一轮跟进，不计入门槛。

### 8.4 剩余建议

- 插件契约的 R2-01/02/03 建议合成一次 §2–§12 修订（同一批读者：第三方插件作者），并在 M3 准入前补对应的 3 个 fixture（缺摘要/并发回调/多文件导入）。
- `publish.feature:21` 的改写与 `map_entries.feature` 已字面对齐，本轮未发现新冲突；但 feature 与文档的引用关系应改成"引用条款名"而非"引用原句"，以免下次改写再次产生 R2-08 这类幽灵引用。
- 8 个扩展点仍保留（用户明确要求预留），`source_provider` 占位、`lifecycle` 三钩子是合理边界；本轮不再要求删减。
- 可以把 `origin`/`ENTRY_LOCAL_FILE_MISSING`/`attach_local_file` 与 `ConnectivityState` 落库一起并入 M1 的 DDL/用例清单，避免 M2 上传阶段返工。

### 8.5 必须再修的最小集合（M3 准入前，≤5）

1. **R2-01**：`plugin.sha256` 的生成者与"缺失即拒绝"口径二选一写死（含格式与示例）。
2. **R2-02 + R2-03**：插件并发调用规则 + 多文件插件导入规则（同一节修订，补 fixture）。
3. **R2-04**：导入条目绑定本地文件的用例与 UI 入口（否则导入功能只能"看"不能"发"）。
4. **R2-05**：`CRED_SESSION_EXPIRED` 与 `credential.session_expired` 的 code/message_key 分工写进 §4.7。
5. **R2-06**：统一插件 `activate` 与主窗口构造的先后顺序（ARCH §5.1 与 PLUGIN §7.1 同文）。
