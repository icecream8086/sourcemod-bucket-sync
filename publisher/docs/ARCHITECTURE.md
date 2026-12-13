# Publisher 架构总纲

- 状态：**设计已定稿；M1 目录/CRUD/TOML、M2 上传引擎、M3 插件宿主已在 Windows 上实现（996 tests）**。五页全部接真实数据（Overview/Entries/Upload/Buckets/Settings），按 HTML 草案做了 field-sheet 视觉统一；Windows PyInstaller/onedir 已可导出（`packaging/README.md`），Wine 交叉构建仍推迟。数据库访问为 SQLAlchemy ORM + 乐观锁（ADR-022），UI 为**标准 MVC**（ADR-021、§4.1）。
- 读者：第一个写代码的人（提交前必须读完 §10 与 §14）、评审者（查契约一致性）、维护者（查 ADR 与依赖规则）。
- 上游：[../README.md](../README.md)、[../features/*.feature](../features)、[../prototype/README.md](../prototype/README.md)、[STACK-ANALYSIS.md](STACK-ANALYSIS.md)。
- 同批文档：[PLUGIN-CONTRACT.md](PLUGIN-CONTRACT.md)、[DOMAIN-MODEL.md](DOMAIN-MODEL.md)、[UPLOAD-PIPELINE.md](UPLOAD-PIPELINE.md)、[UI-LAYER.md](UI-LAYER.md)。

## 0. 文档定位

本文是**索引与约束**，不是第五份契约。四份子文档各自拥有细节的最终解释权：插件扩展点签名看
[PLUGIN-CONTRACT.md](PLUGIN-CONTRACT.md)，实体/表/TOML/错误码看 [DOMAIN-MODEL.md](DOMAIN-MODEL.md)，端口、分片、重试、续传看
[UPLOAD-PIPELINE.md](UPLOAD-PIPELINE.md)，控件树、控制器、主题、i18n 看 [UI-LAYER.md](UI-LAYER.md)。本文只回答子文档都不回答的四类问题：**它们之间怎么拼、谁依赖谁、线程归谁、先做哪块**，并在四份文档出现措辞分歧时记录裁决（§14）。

| 你想知道的 | 权威文档 | 本文只保留 |
|---|---|---|
| 插件 manifest 字段、8 个扩展点签名、熔断阈值 | PLUGIN-CONTRACT.md | 分层位置、线程、失败后果的一览表（§8） |
| 实体字段、DDL、`sync_map.toml` 读写规则、issue code | DOMAIN-MODEL.md | 谁写谁读的状态归属（§7） |
| `ObjectStorage` 方法集、part 计划、重试矩阵 | UPLOAD-PIPELINE.md | 调用链与线程拓扑（§5/§6） |
| 五个页面、控制器方法、主题 token、i18n 键 | UI-LAYER.md | MVC 映射与时序（§4） |

**已拍板决定的落点**（不再讨论，只执行）：

| 组 | 决定 | 落点 |
|---|---|---|
| 插件 | P1 第三方不得用同 id 覆盖内置，内置永远优先；P2 v1 开放 `ui_page`（experimental）、`ui_action`、`settings_section`；P3 摘要用同目录旁车文件 `plugin.sha256`（**插件作者随包提供**，格式 `sha256  <相对路径>`，覆盖 `<plugin_dir>/**/*.py`，加载前比对；缺文件/登记缺失/多出未登记 `.py`/摘要不符 → `plugin.error.integrity` + quarantined；**宿主不做安装期记录、无首次信任（TOFU）**，生成/校验用 `python -m bucket_publisher.plugins.hash_plugin <dir> [--check]`；entry-point 插件无 manifest = 仅开发态、不做摘要、UI 标 `dev`），不声称可信；P4 `network` 从 capability 移到独立 `permissions = ["network"]` 字段，不参与扩展点校验；P5 钩子目标 <50ms、>200ms warning，连续 3 次超时或 5 次异常 → quarantined，静默禁用 + 诊断页可**不重启**手动启用（加载期失败须重启） | §8、ADR-006/011/017/018 |
| 上传 | U1 0 字节在发布层拒绝 `upload.err.empty_file`，引擎层允许；U2 `max_concurrent_jobs` 默认 1（1–4）、`max_parts_in_flight` 默认 4（2/4/6/8）；U3 session TTL 7 天、不自动 abort、启动横幅 + 一键清理、桶生命周期更短时警告；U4 Tier 2 深度探测默认关，仅按钮触发；U5 校验不符标 `corrupt`，不自动整对象重传，提供显式“重新上传整个对象” | §5.2、§7、ADR-007/008/013 |
| UI | I1 `Translator.tr(key, default, **params)` 走 当前语言 → zh-CN → default → “—”，**永不显示键名**；I2 `SheetHead` 固定不滚动，接受 112px 损失；I3 rail 折叠断点 1400；I4 margin 跨断点 re-parent 并手动恢复滚动位置；I5 队列 v1 只用 `QScrollArea + TaskCard` | §4、ADR-010/015 |
| 领域 | D1 条目按 profile 隔离；D2 默认 addons 前缀固定 `left4dead2/addons/`，设置项保留不暴露；D3 `sync=false` 且从未上传可导出 + `EXPORT_NEVER_UPLOADED` warning（`publish.feature` 对“已确认上传”的要求只约束 `sync=true` 条目，`sync=false` 条目按 `map_entries.feature` 导出，范围裁决见 DOMAIN §4.6）；D4 dest 仅大小写不同 → warning；D5 `BUCKET_SESSION_TOKEN` 进 v1 仅透传，过期报 `CRED_SESSION_EXPIRED`（message_key `credential.session_expired`），不自动刷新 | §3、§9、ADR-004/016 |

## 1. 系统上下文

```text
        ┌───────────────────────────────┐   HTTPS/SigV4   ┌──────────────────────────┐
        │ publisher.exe (Windows 单文件)│────────────────▶│ S3 / R2 / MinIO 桶        │
        │  PySide6 GUI + 工作区 sqlite  │                 │  maps/*.vpk, materials/* │
        │  boto3 手动 multipart         │                 └───────────▲──────────────┘
        └──────┬─────────────────┬──────┘                             │ GetObject
               │ 只读本地素材    │ 生成 sync_map.toml                │
               ▼                 ▼                                    │
        ┌──────────────┐  ┌──────────────────────┐        ┌──────────┴──────────────┐
        │ 本地文件系统 │  │ 导出目录             │        │ srcds + bucket_sync 扩展│
        │ *.vpk/*.vmt  │  │ sync_map.toml（唯一）│        │ （C++，本仓）           │
        └──────────────┘  └──────────┬───────────┘        └──────────▲──────────────┘
                                     │ 用户用 WinSCP 手工上传        │ 读清单
                                     └───────────────────────────────┘
```

边界事实（每条都决定了一个“不实现”）：

- **publisher 不接触服务器**：不连 srcds、不实现 RCON、不需要 SSH/SFTP 凭据、不写 `bucket_sync.toml`。理由：服务器侧配置属于运维，客户端一旦接管就会产生两套真相；用户只需要把**一个文件**放进 `left4dead2/addons/`。
- **桶是唯一远端依赖**：只有 S3 标准语义（`s3_standard=false` 拒绝保存 profile）。理由见 [STACK-ANALYSIS.md](STACK-ANALYSIS.md) §3；WebDAV 没有 multipart 语义，续传契约无法成立。
- **`sync_map.toml` 是产品**：`sha256` 永远是整文件 SHA-256，`dest` 相对 srcds 运行根目录；下载端契约以 `../../configs/sync_map.toml` 与 `../../docs/CONFIGURATION.md` 为准。
- **exe 是分发单元**：Windows 单文件 exe（Linux 只保证源码可跑）。凭据只来自进程环境或 exe 同目录 `.env`，从不从 CWD 搜索。
- **离线可用**：启动不列桶、不自动探网；断网时仍可浏览工作区、编辑条目、导出清单（上传与远端刷新禁用）。

## 2. 架构风格

**MVC + 用例层 + 端口适配器**，三者不是并列选项，而是同一件事的三层切法：MVC 切“界面/状态/交互”，用例层切“一次业务动作”，端口适配器切“外部世界”。

```text
                    ┌──────────────────────────────────────────┐
                    │ ui/  views · controllers · models        │ ← 唯一可碰 QWidget 的层
                    └───────────────┬──────────────▲───────────┘
              命令（同步方法调用）  │              │ 状态（信号 / 事件快照）
                    ┌───────────────▼──────────────┴───────────┐
                    │ application/  用例 + 服务门面            │ ← 无 Qt、无 SDK、无 SQL
                    │ CatalogService EntryService PublishService│
                    │ ExportService ConnectionProbeService      │
                    │ UploadEngine（纯 Python 状态机）          │
                    └───────┬──────────────────────▲───────────┘
              依赖 Protocol │                      │ 实现接口
                    ┌───────▼────────────┐  ┌──────┴─────────────────┐
                    │ ports/             │  │ infrastructure/        │
                    │ ObjectStorage      │◀─│ storage/s3_boto3       │
                    │ CatalogStore ...   │  │ catalog/sqlite_catalog │
                    └───────┬────────────┘  └────────────────────────┘
                    ┌───────▼──────────────────────────────────────┐
                    │ domain/ 实体·值对象·状态机·纯校验（出度 0）   │
                    └──────────────────────────────────────────────┘
     app.py = 唯一组装点：读配置 → 建 adapter → 注入端口 → 建服务 → 建控制器 → 建窗口
```

为什么**不是**“Qt 控件直接调 boto3”的那种 MVC：

1. 上传是**可跨越进程重启的长事务**。状态必须落在 journal 表里，而 `QWidget` 生命周期只有一次运行；把 `upload_id`/part ETag 的生命周期绑到控件上，续传就永远做不对（`upload.feature` “进程中断后继续”直接失败）。
2. 并发上限是**全局**的（`max_parts_in_flight` 是进程级信号量），不是每控件一个。控件各自调 SDK 会得到 `N 个窗口 × N 个任务` 的在途数，`upload.feature` “任意时刻最多 N 个分片请求在途”无法保证。
3. 校验规则要被三处复用（保存条目、发布前置、导出闸门），还要被 property test 直接打。规则留在 `domain/` 才能不启 GUI 就跑 8 类逃逸构造；留在 `QDialog` 里只能靠点击验证。
4. 更换后端（未来 `storage_backend` 插件）与更换导出格式必须不动 UI。端口 + `app.py` 组装让“换实现”变成换一行构造。

依赖方向（可执行版本见 §10）：`ui → application → ports → domain`；`infrastructure → ports, domain`；`plugins → ports, domain, plugin_api`；**没有任何层 import `infrastructure`，除了 `app.py`**。

## 3. 包结构

```text
publisher/
  pyproject.toml                     # 依赖：PySide6、boto3、tomlkit、python-dotenv；dev: pytest/pytest-qt/moto/hypothesis/import-linter
  containers/windows-builder.Dockerfile
  docs/  features/  prototype/
  src/bucket_publisher/
    __main__.py                      # python -m bucket_publisher → app.main()
    app.py                           # 组合根：QApplication、adapter、服务、控制器、加载器
    plugin_api.py                    # v1 冻结的插件公开面（不 import PySide6）
    constants.py                     # APP_VERSION、PLUGIN_API_VERSION、单实例键、默认值
    domain/
      models.py                      # BucketProfile MapEntry EntryStatus ObjectRecord UploadSession UploadPart PublishPlan PlanItem
      validation.py                  # validate_entry / 全部 KEY_* DEST_* SHA256_* issue
      dest.py                        # normalize_dest / resolve_dest / effective_dest
      part_plan.py                   # part_size 公式、PlannedPart、estimated_class_a
      status.py                      # EntryStatus 转移表、needs_reexport 推导
      errors.py                      # ValidationFailure ConflictError StorageError CredentialError UnknownFailure
      events.py                      # EntryChanged JobProgress JobFinished PluginDiagnostic（frozen dataclass，载荷以 DOMAIN §9 为准）
    ports/
      object_storage.py              # ObjectStorage ByteSource RemoteObjectMeta RemotePart PartPage StorageCapabilities ChecksumLevel + 端口异常
      catalog.py                     # CatalogStore（write(fn)；无 UnitOfWork）
      settings.py                    # ConfigStore（业务配置端口 → config.toml）、UiSettings（UI 偏好端口 → ui.toml）
      credentials.py                 # CredentialSource、CredentialHandle
      sync_map.py                    # SyncMapGateway（只做字节读写与原子替换；render/parse 唯一归 exporter）
      events.py                      # EventBus、EventKind（含 locale/profile 变更）、ProgressSink（仅引擎回调签名）
      clock.py                       # Clock（注入，测试不 sleep）
      plugin_extensions.py           # 8 个扩展点的 Protocol（转出 plugin_api）
    application/
      catalog_service.py             # profile 读写、统计、内存投影
      entry_service.py               # 条目 CRUD、probe_file、set_sync、refresh_remote
      publish_service.py             # 批次选择、计划、UploadEngine 编排、并发上限
      export_service.py              # 快照 → exporter 链 → 原子写 → needs_reexport 归零
      import_service.py              # 解析 + 校验（纯内存）→ 单事务入库
      probe_service.py               # ConnectionProbeService（Tier 0/1/2）
      upload_engine.py               # plan/resume_one/verify/retry/suspend（零 Qt）
      credential_resolver.py         # 三键解析顺序、partial/missing 分类
      jobs.py                        # JobRegistry（running jobs，含单 PUT）+ UPLOAD_IN_PROGRESS 守卫
      connectivity.py                # ConnectivityState（运行期在线/离线；探测结果读 profile_capabilities，失败原因只走日志与事件，不落库）
    infrastructure/
      storage/s3_boto3.py            # boto3 multipart + 异常映射（唯一 import boto3 的地方）
      catalog/sqlite_catalog.py      # DDL、迁移、CatalogWriter 单写线程、读连接
      catalog/migrations.py          # _migrate_vN + schema_migrations
      config/toml_config.py          # config.toml 读写（业务配置；mkstemp→fsync→os.replace；缺键取默认）
      config/ui_settings.py          # ui.toml 读写（UiSettings 适配器：主题/语言/几何/列宽/rail/onboarding）
      logging/setup.py               # stdlib logging + RotatingFileHandler → data_dir/logs/publisher.log（纯文本，绝不进 DB）
      sync_map/toml_gateway.py       # tomlkit 写 / tomllib 读 + 原子替换
      credentials/dotenv_source.py   # env → exe 旁 .env（行级预扫描）
      events/inproc_bus.py           # 进程内 EventBus（线程安全队列；唯一的跨线程事件通道）
      packaging/paths.py             # exe_dir / data_dir / cache / plugins / locales
    ui/
      main_window.py shell.py rail.py margin.py router.py
      theme/  i18n/  controllers/  models/  views/  widgets/  delegates/  dialogs/
      event_pump.py tasks.py shortcuts.py a11y.py plugin_host.py debug.py
      #   UI 偏好不再有自己的封装：UiSettings 实现在 infrastructure/config/ui_settings.py，由 app.py 注入
    plugins/
      builtin/BUILTIN_PLUGINS.py     # 静态元组（onefile 下唯一可靠的内置注册方式）
      builtin/s3_storage/  builtin/local_files_source/  builtin/toml_exporter/
      loader.py registry.py manifest.py diagnostics.py breaker.py   # 宿主侧，只 import ports/domain/plugin_api
      state_store.py                 # 写 data_dir/plugins/state.toml（enabled/reason/failure_count/last_error/updated_at）
                                     #   原子替换；不碰 sqlite、不写 workspace DB（ADR-020）
    resources/
      locales/zh-CN.json en-US.json  fonts/CascadiaMono*.ttf  icons/  style.qss.tmpl
  tests/  (unit/ application/ infrastructure/ ui/ plugins/ fixtures/plugins/)
```

| 子包 | 职责 | 允许依赖 | 禁止依赖 |
|---|---|---|---|
| `domain/` | 实体、值对象、状态机、dest 推导、纯校验、事件 dataclass | 标准库 `dataclasses/enum/re/unicodedata/posixpath/datetime` | PySide6、boto3、sqlite3、tomllib、tomlkit、dotenv、`os`、`pathlib`、任何其它子包 |
| `ports/` | Protocol 与跨层 DTO、端口异常 | `domain`、标准库 `typing` | 全部第三方运行时、全部其它子包 |
| `application/` | 用例、编排、事务边界、并发上限 | `domain`、`ports`、`threading/queue/hashlib` | PySide6、boto3、sqlite3、tomlkit、`infrastructure`、`ui`、`plugins` |
| `infrastructure/` | 把 I/O 翻译成端口语义 | 任意第三方、`domain`、`ports` | `application`、`ui`、`plugins` |
| `ui/` | View + Controller + 表模型 + 主题 + i18n | `application`、`domain`、`ports`、PySide6 | sqlite3、boto3、tomlkit、dotenv、`infrastructure`（`app.py` 注入的实例除外） |
| `plugins/` | 宿主加载器 + 3 个内置插件 | `ports`、`domain`、`plugin_api`、标准库 | `application`、`infrastructure`、`ui` 的内部实现 |
| `resources/` | 语言包、字体、图标、QSS 模板、`.env.example` | — | 代码 |

理由：`plugins/` 与 `infrastructure/` 都可能被第三方替换，方向必须单向（实现依赖抽象）。`ui/` 允许 import `ports` 只为拿到 `EventBus` 协议，避免控制器把 Qt 信号当总线用。

## 4. MVC 映射

| 角色 | 落点 | 职责 | 不做 |
|---|---|---|---|
| Model | `domain/` + `application/` + `ports/` | 实体与规则、用例与事务、端口抽象、内存投影（`EntryRow`、`UploadJob` 快照） | 不知道控件、不发 Qt 信号、不读 `ui.toml` |
| View | `ui/views/` + `ui/widgets/` + `ui/models/` + `ui/theme/` | 渲染只读投影、收集输入、`retranslateUi`、无障碍名 | 不算业务、不查库、不发网络、不写文件 |
| Controller | `ui/controllers/` | 把用户意图翻译成用例调用；把事件翻译成信号；持有 `Translator` 与 `TaskRunner` | 不持有 `QWidget`、不拼 SQL、不建线程 |
| 插件 | `plugins/` + `ui/plugin_host.py` | 横切扩展：经端口注入 Model 侧能力，经描述符注入 View 侧挂载点 | 不属于 MVC 任何一层，**不得穿透**：拿不到 `CatalogStore`/`QApplication`/控制器 |

一条命令、一条状态，两条腿不混：命令用方法调用（返回轻量结果或 `TaskHandle`），状态用信号（视图不轮询）。控制器只在 UI 线程被调用（`ui/debug.py: assert_ui_thread()`）。

**时序 A：新增条目**

```text
用户    EntriesView     EntriesController   TaskRunner(io_pool)   EntryService   CatalogStore  EventBus   EventPump   EntriesTableModel
 点新增 →|                  |                     |                   |              |            |            |               |
         |--new_entry()---->| 打开 EntryDialog（无 IO）                 |              |            |            |               |
 选文件 →|--probe_file()-->|--submit(fn)-------->| stat + sha256      |              |            |            |               |
         |                  |                     |--probe_file------▶|──read sha───▶|            |            |               |
         |<-probeFinished---|◀──signal(queued)────|                   |              |            |            |               |
 点保存 →|--save_entry()-->| 域层 validate（纯函数，UI 线程）           |              |            |            |               |
         |                  |--create(draft)─────────────────────────▶|──BEGIN IMMEDIATE→entries   |            |               |
         |                  |                     |                   |──publish EntryChanged─────▶|            |               |
         |                  |◀──────────────────── queued ───────────────────────────────────────────|──apply───────▶| beginInsertRows
         |<-entrySaved(id)--| 高亮新行 / 计数 / toast                    |              |            |            |               |
```

**时序 B：上传完成 → 状态更新**

```text
part 线程     UploadEngine      CatalogStore(写队列)   objects/entries     ProgressSink→EventBus    EventPump   UploadView/EntriesView
  │ finalize →|                        |                    |                    |                    |              |
  │           |--complete + head 复核─▶ ObjectStorage（端口）                 |                    |              |
  │           |--单事务：objects.state=uploaded, entries.status=uploaded, 删 session 行────────────▶|              |
  │           |--JobFinished(succeeded)───────────────────────────────────────▶|                   |              |
  │           |                        |                    |                    |--queued emit──────▶|--jobFinished→ TaskCard 终态
  │           |                        |                    |                    |--EntryChanged(separate)────────▶| 状态列/计数/导出预览失效
```

注意两个事件的**顺序不可依赖**：`EntryChanged` 与 `JobFinished` 都经队列投递，UI 必须幂等（按 `entry_id`/`job_id` 覆盖写，不做增量累加）。理由：并发下事件来自不同线程，任何“先 A 后 B”的假设都会在 4 并发时偶发失败。

### 4.1 标准 MVC 通知（2026-12-05）

为**确保架构良好与可扩展性**，团队统一按**标准 MVC** 落地；本节的规则对后续所有提交生效，评审按此检查：

| 角色 | 唯一落点 | 必须做 | 禁止做 |
|---|---|---|---|
| Model | `domain/` + `application/` + `ports/` | 实体与规则、用例与事务边界、端口抽象 | Qt、控件、直接读写文件/网络/SQL |
| View | `ui/views/`、`ui/widgets/`、`ui/models/` | 渲染只读投影、收集输入、`retranslate` 就地换文案 | 调用 Service、查库、发网络、写文件、持有业务状态 |
| Controller | `ui/controllers/` | 把用户意图翻译成 Service 调用；把结果/事件翻译成 Qt 信号 | 持有 QWidget、拼 SQL、建线程、写业务规则 |

铁律：

1. **单向调用**：View → Controller → Application → Port → Infrastructure；不允许反向依赖与跨层调用。`app.py` 是唯一组装点。
2. **View 不碰 Model 实现**：视图只拿控制器给的只读投影（`EntryRow`/`PlanItem` 等）；`ui/models/*` 是 Qt 表模型（presentation model），不是领域模型。
3. **Controller 不碰 I/O**：需要耗时操作时提交给 `ui/tasks.py` 的 TaskRunner（QThreadPool），结果用信号回到 T-main；控制器自身不 `new QThread`。
4. **业务规则只在 Model**：校验、状态迁移、`needs_reexport`、dest 推导、上传计划都不能在 View/Controller 里重写一份。
5. **可测性**：View 用假 Controller 测，Controller 用假 Service 测，Service 用假 Port 测；任何一层都不需要真网络/真数据库才能测。
6. **插件仍横切**：plugin host 不属于 MVC 任何一层，只能经 `ports/plugin_extensions.py` 提供能力；`ui_page` 描述符由控制器消费，host 不建控件。

与 ADR-001 的关系：MVC 是 UI 侧的协作模式；Model 内部仍保持“用例层 + 端口适配器（六边形）”的依赖方向。两者不冲突：标准 MVC 规定**谁调谁**，端口适配器规定**依赖朝哪指**。

## 5. 关键流程

统一形态：`Controller → Service → Port → Adapter → Event → Controller/View`。所有流程都遵守“**先落库再发事件**”——事件是通知，不是事实来源。

**5.1 冷启动**（`app.py`，T-main + 一个 T-load）

```text
QApplication → 定位 exe_dir/data_dir（paths.py 单点，配置与日志都在 data_dir 下）
→ 读 data_dir/ui.toml（[appearance] theme/motion、[i18n] language、[window] geometry/state、[entries] 列宽、[shell] rail、[onboarding]）
→ 读 data_dir/workspace.json 的最近工作区；无则 FirstRunWizard 第 0 步选目录（拒绝 UNC/网络盘）
→ 读 data_dir/config.toml（[workspace] active_profile_id、[upload] 阈值与并发、[probe] 缓存 TTL、[export] 默认目录；缺键即 constants.py 默认值）
  —— 不打开 settings 表；库里没有 settings 表可打开，也没有 QSettings INI 可读（ADR-019）
→ 打开/迁移 workspace.sqlite（拿不到 .lock 则只读模式）→ 读 data_dir/plugins/state.toml 的禁用快照（纯文件，不查库、ADR-020）
→ 读 profile_capabilities(active_profile_id) 的上次探测结果（probed_at + 各 flag + profile_capability_degraded）——零网络，启动不探网，R2-14
→ CatalogService.load_projection()
→ 构造并 show() 主窗口外壳占位：5 个控制器 + Router + 五个空页/加载态，rail 与 chrome 可用，不阻塞启动
→ 启动 EventPump(T-main, QTimer 50ms) 泵 EventBus → 扫描 upload_sessions
  (pending/uploading/completing) + running jobs → 有则显示“N 个未完成发布”横幅（不自动续传、不自动 abort）
→ [T-load] 并行：读 state.toml 跳过禁用插件 → discover → validate manifest → validate plugin.sha256 → import（builtin → disk → entry point）
→ [T-main] 构造插件入口对象 → activate() → on_loaded（按加载顺序）→ 收集页面/动作描述符 → on_app_ready(host)
```

启动顺序的**唯一口径**（R2-06，与 [PLUGIN-CONTRACT.md](PLUGIN-CONTRACT.md) §7.1 同文：同顺序、同语义）：`T-load` 并行做发现/校验/import，主窗口**先**构造并显示外壳占位（页面为空或加载态），`T-main` 随后构造入口对象、`activate`、收集页面/动作，最后 `on_app_ready`。**外壳显示与插件加载是并行的**，页面/动作填充发生在 `activate` 之后；旧稿里“窗口先出、插件后载”的串行描述作废，以本段为唯一口径。

失败分支（R-13）：启动**不自动改名、不自动建空库**。打不开或 `STORE_CORRUPT` 时以只读打开，弹“工作区修复”对话框，三个选项：① 从 `workspace.sqlite.bak.vN` 恢复（迁移前备份，保留现场）② 导出可读数据后新建工作区 ③ 退出。只有 `objects`（纯缓存）允许一键静默重建；`entries`/`profiles`/`upload_sessions` 属用户数据，任何删除都必须在该对话框内二次确认。`STORE_SCHEMA_TOO_NEW` → 只读打开并提示客户端过旧；凭据缺失不阻塞启动（只是发布按钮禁用）。

**5.2 发布批次**

```text
UploadController.start([ids]) → PublishService.start(request)
  → EntryService.validate_for_publish()  # 逐条预检：空 key/URL key/逃逸 dest/重复启用 dest/非法 sha256/0 字节
                                         #   /ENTRY_LOCAL_FILE_MISSING（导入条目未绑定本地文件）
                                         #   → 先跑完全部条目的预检再聚合 issue；任一 error 即整批发请求为 0，
                                         #     并把**全部**违规条目一次列出（不是只报第一条）
  → PublishService.plan()                # 选 draft+failed；跳过判断只由 application 读 objects（size/sha 一致 → skip_cached）；
                                         #   端口 head_or_none 只做远端 Head，不参与“要不要跳过”的判断（R2-13）
  → 按 (profile,key) 分组：1 个 UploadJob + N 个 entry_ids（同 key 多条目共享一次上传）
  → UPLOAD_IN_PROGRESS 只拦“新批次 vs 正在跑的 job”，不拦同批次第二条目
  → 0 字节：发布层拒绝 UPLOAD_EMPTY_FILE（i18n upload.err.empty_file；引擎仍允许，S3 合法）
  → 全局 BoundedSemaphore(max_parts_in_flight=4) + max_concurrent_jobs=1 个 job 线程
  → UploadEngine.plan() 预处理（顺序读一遍，产 whole_sha256 + 逐片摘要）→ part 线程池发 PUT/POST
  → CompleteMultipartUpload → head 复核 → 单事务把这些 entry 一并置 uploaded + 删 session → JobFinished
  → 批次结束统一 ExportService.export()：导出失败不回滚上传（对象有效，提示重新导出）
```

**5.3 跨重启续传恢复**

```text
启动/每个 job 前：CatalogStore.list_resumable_sessions() → resume_one(job)
  1. 本地身份：size 必比；size/mtime 变 → 重算 sha → 与 session.sha256 不同 → session=aborted + drop parts + abort_safely + replan
  2. 分片大小：一律以 session.part_size 为准；当前配置与之不同也不 replan、不改已确认分片边界（只有第 1 条的本地文件变化会 replan，按新配置重计划）
  3. 远端对账：ObjectStorage.list_parts(key, upload_id, marker) 循环取完（+1 Class A，实际按 Class B 计费）→ NoSuchUpload → session=expired + replan(keep_sha)
  4. 逐片匹配：编号 + 长度 + checksum（无 checksum 退 ETag）→ 命中即 uploaded，不重传
  5. 其余（uploading/unknown/failed/planned）→ 回 planned 重传
  6. Complete 已成功但崩溃（session=completing）→ 先 head_object 判活，存在且 size（单 PUT 加 sha）匹配即 completed
```

本地 journal 只是缓存，**远端 `list_parts` 是唯一真相**；`upload_id` 过期是正常路径不是故障。session TTL 7 天：超过标 `expired` 并提示“N 个过期断点可清理”，**不自动 abort**（abort 不可逆），桶生命周期短于 TTL 时在设置页给警告。单 PUT 不落 journal：崩溃后没有断点，整对象重传（`objects.state` 由 `pending` 回 `failed`，见 [UPLOAD-PIPELINE.md](UPLOAD-PIPELINE.md) §3）。

**5.4 只导出清单**（不上传）

```text
SettingsController.export_now() → ExportService.export(profile_id)
  → 读事务取快照（entries+objects+profiles）→ 事务外渲染（exporter 链，内置 toml-exporter 垫底）
  → CatalogStore.write：覆盖条目 needs_reexport=0（单事务，只动实体）
  → ConfigStore 另写 config.toml [export] last_path/last_sha256/last_at（独立原子替换，**不进库**）
  → 写事务里比对快照 revision，期间被改过的条目重新置 1 并提示“导出后有改动”
  → 返回 ExportArtifact(path, size, sha256) → SettingsController.exportFinished → 视图显示路径并提示 WinSCP 目标 left4dead2/addons/
```

导出闸门：任一 entry 级 error（含 `DEST_CONFLICT_DUPLICATE`）拒绝；`D3` 允许 `sync=false` 且从未上传的条目导出并给 `EXPORT_NEVER_UPLOADED` warning（不阻止）。原子写用 `mkstemp(同目录) → fsync → os.replace`，失败删 temp、旧文件不动。

**5.5 上传中切桶被阻止**

```text
SettingsController.set_profile(target_id)（或改 endpoint/bucket/region）
  → 先查 CatalogStore：存在 state ∈ {pending,uploading,completing} 的 session，或 JobRegistry 里的 running job（含单 PUT）
      → 存在：拒绝（ConflictError），提示“先完成/取消/清理”，不发 profile 变更事件
      → 不存在：写 config.toml [workspace] active_profile_id（唯一权威）→ EventBus.publish(ProfileChanged) → EventPump → 各页面刷新
  → 通过后：旧 profile 的 session 原样保留；只停止“自动续传旧桶”，不标 expired、不 abort。用户切回旧 profile 时断点仍可续
```

session 存废的唯一口径（R-08）：`expired` 只用于 TTL 到期与 `NoSuchUpload`；切 profile 既不产生 `expired` 也不删除 session。理由：`upload_id` 与 profile 绑定在列上，旧桶的 upload_id 不可能用于新桶，保留不会串桶，删掉则丢失续传能力。

event 顺序硬约束：`ProfileChanged` 必须先于该 profile 的任何上传任务（[PLUGIN-CONTRACT.md](PLUGIN-CONTRACT.md) §7.1）。

## 6. 线程与并发

只有三个线程名字（契约词汇）：`T-main`（Qt 主线程）、`T-worker`（上传/IO）、`T-load`（启动一次性加载）。实现上展开为下表的具体执行体：

| 执行体 | 归属 | 数量 | 干什么 | 绝不干什么 |
|---|---|---|---|---|
| `T-main` | Qt 事件循环 | 1 | 控件、控制器、表模型、`Translator`、信号槽；构造插件入口对象并执行 `activate()` | SQL、网络、SHA-256、TOML 写盘、目录遍历 |
| `T-load` | `plugins/loader.py` | 1（启动期，之后退出） | 发现 manifest、校验（含 `plugin.sha256`）、建 `bsp_plugin_<id>` 包对象 + `spec_from_file_location` import（插件内相对导入） | 构造入口对象、执行 `activate()`、触碰 `QWidget` |
| `EventPump` | `ui/event_pump.py` | 1（住在 T-main，`QTimer(50ms)`） | 把 `EventBus` 队列泵到 T-main，派发给插件 handler 与控制器，跨 job 合并进度 | 自建线程或第二套信号桥；在 T-worker 跑 handler |
| `CatalogWriter` | `infrastructure/catalog` | 1 | 所有写事务（`BEGIN IMMEDIATE`）串行执行 | 被其它线程直接写库；被 UI 线程同步等待 |
| `TaskRunner.io_pool` | `ui/tasks.py` | `max(4, concurrency)` | 用例：探测、哈希、导出写盘、刷新远端 | 碰 Qt 对象（结果经信号回主线程） |
| `aux_pool` | `ui/tasks.py` | 2 | 导出写盘、目录重建 | 长时间网络 |
| job 线程 | `UploadEngine` | `max_concurrent_jobs`（默认 1） | 计划、对账、Complete、`wait()` | 依赖 Qt（引擎零 Qt） |
| part 线程 | `UploadEngine` | `max_parts_in_flight`（默认 4） | 单次 PUT/UploadPart | 写库（只入写队列）、发信号（只调 `ProgressSink`） |

- **线程归属只有一份**：`T-load` = 发现 → 校验 → import；`T-main` = 构造入口对象 → `activate()` → `registered`（[PLUGIN-CONTRACT.md](PLUGIN-CONTRACT.md) §2.1/§5/§7.1 同文）。`activate()` 必须 200ms 内返回，理由是注册期间要创建 `QObject` 派生对象。
- **读连接**：每个读线程各自开 `query_only=ON` 连接；WAL 下读不阻塞写。UI 主线程**不查库**，只读 application 维护的内存投影。
- **在途上限**是全局 `BoundedSemaphore(max_parts_in_flight)`，不是 `max_workers`；多 job 时每 job 最多 `max(1, max_parts // active_jobs)` 个在途 part，避免 7 片 job 饿死 2 片 job。
- **boto3 边界**：`Session`/`client` 不是线程安全对象，每线程一个（`threading.local()` 懒建）；凭据一次读入不可变 dataclass。
- **事件通道唯一**：worker 只 `EventBus.publish(event)`；`ui/event_pump.py: EventPump(QObject)` 住在 `T-main`，`QTimer(50ms)` 从线程安全队列取事件，逐个经 `host.guarded()` 调插件 handler，再转成 Qt 信号给控制器；payload 一律 frozen dataclass 快照。**没有 `qt_bridge`，没有第二条总线**：`ProgressSink` 只是 `UploadEngine` 的回调签名，由 application 适配到 `EventBus.publish`。
- **插件 handler 一律在 T-main 执行**：`EventPump` 对每个 handler 用 `guarded()` 包装，异常被吞掉、计入熔断并写 `plugin.error.handler_raised`，绝不 re-raise 回 Qt 事件循环（Qt 槽漏异常会走 `qFatal`）。
- **节流**：引擎侧每 100ms 或每完成一个 part 发一次 `JobProgress`（5–10Hz）；`JobFinished` 立即发且**恰好一次**（含取消/异常路径）。`EntryChanged` 不丢，`JobProgress` 可丢帧；UI 侧只由 `EventPump` 做跨 job 合并，`JobFinished` 前先 flush 该 job 的终值。

禁止事项（评审时逐条看）：

1. `T-main` 上出现 `sqlite3`/`socket`/`hashlib` 大文件/`open(...,'w')`——违反项在 CI 用 AST 与 `sys.modules` 断言拦。
2. 非 `T-main` 线程构造或读取 `QWidget`/`QPixmap`/`QMessageBox`；Qt 槽里漏出异常（会走 `qFatal`）。
3. `QThread.terminate()`、`atexit` 里做 I/O、`sys.exit` 从 worker 调。
4. 插件自建线程/进程（唯一并发入口 `host.run_background`）、插件共享宿主 boto3 client。
5. 在 part 线程里直接拿到写连接；或在 `JobProgress` 回调里写条目（会触发重入）。
6. 引入 asyncio/qasync；也不新增第四个线程名字。

退出（唯一预算定义，UPLOAD/UI 引用此处）：`MainWindow.closeEvent → ShutdownCoordinator`：停 `EventPump` 节流与探针定时器 → `request_stop()` → `job_done.wait(3s)` → `io_pool.waitForDone(3000)`/`aux_pool.waitForDone(2000)` → 仍有任务则提示“断点已保存，下次继续”（最坏等待 8 s，不无限阻塞）。已提交事务 durable，杀进程安全；超时未返回的 part 保持 `uploading`，下次由 `list_parts` 裁决。

## 7. 状态归属

| 存储 | 内容 | 唯一写者 | 读者 | 禁止 |
|---|---|---|---|---|
| `workspace.sqlite`（**权威工作区，只放实体**） | 恰好 8 张表：`profiles` `profile_capabilities` `profile_capability_degraded` `entries` `objects` `upload_sessions` `upload_parts` `schema_migrations`（`publisher/schema/pgdesign/schema.toml` 是唯一 DDL 源） | `application` 经 `CatalogStore.write(fn)`；迁移只由 `infrastructure/catalog` | application（自有连接）；UI 只读内存投影 | UI 直连 sqlite；adapter 写 `entries.status`；把 secret / 失败原因 / 配置 / 插件状态写进任何列 |
| `data_dir/config.toml`（**业务配置**） | `[workspace] active_profile_id`、`[upload]`（`single_put_threshold`/`part_size`/`max_parts_in_flight`/`max_concurrent_jobs`/`session_ttl`/重试与超时）、`[probe]` 缓存 TTL、`[export]` 默认目录与 `last_path`/`last_sha256`/`last_at` | `infrastructure/config/toml_config.py`（`ConfigStore` 适配器；原子替换） | `app.py`（冷启动）、application、`SettingsController` | 存实体、条目状态、`upload_id`、凭据、UI 偏好 |
| `data_dir/ui.toml`（**UI 偏好**） | `[window]` geometry/state、`[appearance]` theme/motion、`[i18n]` language、`[entries]` column_widths、`[shell]` rail_collapsed、`[onboarding]` done | `infrastructure/config/ui_settings.py`（`UiSettings` 适配器；原子替换） | UI 与 `Translator` | 存业务配置（并发/分片/`active_profile_id`）、实体、凭据 |
| `data_dir/plugins/state.toml` + `data_dir/plugins/<id>/config.toml`（**插件元数据**） | `state.toml`：`id`/`enabled`/`reason`/`failure_count`/`last_error`/`updated_at`；`<id>/config.toml`：该插件声明式设置值 | `plugins/state_store.py`（宿主独占）与 `PluginSettings`（只写自己那一份） | 加载器（下次启动）、诊断页；插件只读自己的 `config.toml` | 宿主或插件把插件状态写进 workspace DB；插件直接开 sqlite、直接写 `state.toml` |
| `data_dir/logs/*.log`（**文本日志**） | 结构化行文本 `ts level event job_id session_id profile_id key part_number attempt bytes duration_ms class_a error_code retry_after_s state`（§9） | `infrastructure/logging/setup.py` 的 stdlib logging + `RotatingFileHandler` | 用户、排障者、诊断包 | 把日志行写进任何表（**日志绝不进 DB**）；写 secret、绝对 `local_path`、traceback（除 `BSP_DEV=1`） |
| `data_dir/diagnostics/`（**诊断包**） | `plugin-diagnostics.jsonl`（宿主侧插件诊断）+ `diagnostics-<ts>.zip` | 日志门面与诊断生成器（插件诊断经 `redact`） | 用户、排障者 | 写 scope 之外的 secret；写绝对 `local_path`；落盘 traceback（除 `BSP_DEV=1`） |
| `data_dir/workspace.json` | 最近工作区路径（引导与重开用；**指针，不是配置**） | `app.py`（唯一定位点） | `app.py`、`FirstRunWizard` | 存业务数据；工作区路径不允许进 `config.toml`/`ui.toml`（R-29 双写禁令） |
| `sync_map.toml`（**导出产物**） | `key/dest/sync/sha256` 四个字段 | `ExportService`（唯一） | 下载端（srcds 扩展）、用户 | 手写编辑后当成事实源；写 `filename_encoding`；写 composite checksum |

**存储边界**：表中的 `config.toml`、`ui.toml`、`plugins/*`、`logs`、`diagnostics` 是 `data_dir` 下的五类**非实体**存储，彼此不重叠、不与工作区库双写；`workspace.sqlite` 只放实体，`sync_map.toml` 只是导出产物，`workspace.json` 只是工作区指针。四条不可协商的边界（评审逐条看，ADR-019/020 承载理由）：

1. **数据库不留逃逸接口**：SQLite 只有 8 张实体表，每张都是实体或实体间关系；**没有 `settings`/EAV/k-v 表、没有 JSON 列、没有日志表**。新增“某类可变属性”时先建实体（或子表），不许开 JSON 兜底。`profiles` 只存身份/路由，探测结果在 `profile_capabilities` + `profile_capability_degraded`。
2. **配置走 TOML**：业务配置 `data_dir/config.toml`、UI 偏好 `data_dir/ui.toml`，取代 `settings` 表与 `QSettings` INI；两者原子替换（`mkstemp(同目录) → fsync → os.replace`）。`active_profile_id` 的唯一权威是 `config.toml [workspace] active_profile_id`，`ui.toml` 不保留 `profile/last_id`。
3. **日志绝不进 DB**：日志只经 logging 框架写文本到 `logs/publisher.log`；**失败原因的唯一出口是 `JobFinished` 事件与日志**，库里没有 `entries.last_error`，诊断页与详情面板读事件/日志，不 `SELECT` 错误列。
4. **插件元数据与 workspace DB 隔离**：插件启用状态与设置只在 `data_dir/plugins/`（`state.toml` + `<id>/config.toml`）；宿主不写 DB，插件不能 `import sqlite3`。因此删掉/损坏一个插件不需要动工作区，迁移数据库也不需要迁移插件状态。

补充：`objects` 与 `entries` 不互为来源——跳过判断读 `objects`，导出 `sha256` 永远取 `entries.sha256`。工作区根放 `.lock`（`msvcrt.locking`/`fcntl.flock`），第二实例只读、禁用发布与导出。

## 8. 插件体系总览

**v1 只实现宿主 + 3 个内置插件；第三方插件在 M3 之后开放。** 接口是预留的，不是等以后再设计——`s3-storage`/`local-files-source`/`toml-exporter` 必须**只用**同一套接口实现，任何需要额外参数或绕过 `ctx` 的地方都说明接口有洞，先改契约再写代码。

| 扩展点 id | 层 | 调用线程 | 稳定性 | 失败后果 |
|---|---|---|---|---|
| `storage_backend` | Model（经端口注入） | `capabilities()` 任意；`probe()/open()` 及返回对象 `T-worker` | stable | 该 profile 不可用 + 诊断；发布按钮禁用，主窗口正常 |
| `source_provider` | Model | `describe()` 任意；`scan()/fetch()` `T-worker` | stable | 该来源卡禁用，其它来源不受影响 |
| `exporter` | Model（`ExportService` 协作者） | `render()/parse()` `T-worker` | stable | `replace` 沿链下一位→最终内置；`augment` 丢该段 + warning |
| `validator` | Model（`EntryService` 规则） | 调用方线程（`T-main`）同步 | stable | 本轮跳过 + warning；`error` 级 issue 阻断发布/导出 |
| `ui_page` | View | 描述符/工厂 `T-main` | **experimental** | 页面降级为错误占位 + 禁用，不弹崩溃框 |
| `ui_action` | View→Controller | 描述符/`invoke()` `T-main` | stable | 置灰 + toast + 诊断；同动作 60s 内 ≥3 次失败只禁该动作 |
| `settings_section` | View（声明式） | 声明/变更 `T-main` | stable | 该 section 隐藏 + 诊断，其余正常 |
| `lifecycle` | 无（宿主生命周期） | `T-main` | stable | 跳过 + 计入熔断；`on_shutdown` 超时不等待，只记诊断 |

- **分级理由**：`ui_page` 冻结控件树、主题 token、无障碍名与 i18n 四处一致性，破坏面最大，所以标 experimental 且 v1 仅开放给已内置验证过的实现（P2）。`ui_action`/`settings_section` 只交描述符与数据，宿主渲染，失败可局部降级。
- **生命周期**：`discovered → validated → loaded → registered → activated → deactivated`，任一阶段异常 `quarantined`。**“卸载” = 本次运行禁用 + 写 `data_dir/plugins/state.toml` 的禁用条目 + 下次启动不 import**（Python 无法真正 unload 模块，强行 `del sys.modules[...]` 会造成两份同名类）。改插件代码同样要重启。生命周期钩子只留 `on_loaded`/`on_app_ready`/`on_shutdown`；`on_locale_changed`/`on_profile_changed` 并入 `EventKind`（`LocaleChanged`/`ProfileChanged`），事件与钩子只有一条通道。
- **quarantine 二分类**（R-30）：**运行时熔断**（超时/异常）→ 本次运行静默禁用，`state.toml` 记 `reason="crash"`，诊断页可**手动启用**，启用即清零 `failure_count`、不重启；**加载期失败**（manifest 非法 / import 失败 / 摘要不符）→ 写 `state.toml`，**必须重启**才可能恢复（模块已 import 或目录内容已变，热恢复没有意义）。
- **插件元数据落点**（ADR-020）：`data_dir/plugins/state.toml`（`id`/`enabled`/`reason`/`failure_count`/`last_error`/`updated_at`，TOML 原子替换）与 `data_dir/plugins/<id>/config.toml`（声明式设置值）。**注意两个 `plugins` 目录不同源**：代码在 `<exe_dir>/plugins/<id>/`（用户可替换、宿主永不写），状态与设置在 `data_dir/plugins/`（宿主写、插件只读自己那份）。宿主**不**在 workspace DB 里建插件表；`catalog` 打不开也不影响禁用状态（它不依赖库）。
- **发现路径与优先级**：`builtin`（代码内静态元组，onefile 唯一可靠）→ `$BSP_PLUGIN_PATH` → `<exe_dir>/plugins/<id>/`（`paths.py` 单点计算）→ `entry points`（仅开发态）。**同 id 冲突时序号小者胜，输者 quarantined，不合并 capabilities**（P1：内置永远优先，否则 `upload.feature` 行为不可复现）。
- **版本策略**：`PLUGIN_API_VERSION = 1` 整数；接受 `1 <= plugin.api_version <= PLUGIN_API_VERSION`，两方向 fail closed；未知 capability 拒绝加载并点名。语义化比较自实现，不引 `packaging`。
- **信任模型**（P3，R-01/R2-01）：摘要放在插件目录旁的 `plugin.sha256` 旁车文件，**由插件作者随包提供**（宿主不做安装期计算或记录，**没有首次信任 TOFU**），内容为每行 `sha256  <相对路径>`（两个空格，`sha256sum` 格式），覆盖 `<plugin_dir>/**/*.py`（排序，不含 `plugin.toml`/`plugin.sha256`/`__pycache__`）；生成/校验用宿主命令 `python -m bucket_publisher.plugins.hash_plugin <dir>`（`--check` 只校验）。加载器在 import **之前**比对，缺文件、登记的文件缺失、多出未登记 `.py`、摘要不符 → `plugin.error.integrity` + quarantined。entry-point 安装的插件没有 manifest → 仅开发态、不做摘要、插件页标 `dev`。这只是**作者提供、每次加载比对的完整性校验，防误改与半更新，不是签名**，不防恶意替换，不能声称“可信”；安装插件等于允许其以当前用户身份运行任意代码。插件页显示来源路径、版本与摘要，`plugins/` 目录权限与 `.env` 同级提示。
- **横切约束**：插件是横切扩展，**不属于 MVC 任一层，也不得穿透层**——不 import `application/`、`infrastructure/`、`ui/` 内部，不碰 `QApplication`/主窗口/`QAbstractItemModel`/`CatalogStore`/`CredentialSource`，不自建线程与进程，只能 publish `plugin.<id>.*`；**插件永远不能 `import sqlite3`，也不能要求宿主把插件元数据存进 workspace DB**（ADR-020；`import sqlite3` 由 import-linter 与 AST 扫描双重拒绝）。**import 期硬规则**（R-32）：插件模块顶层不得创建 `QWidget`/`QApplication`/`QPixmap`，不得启动线程/进程（`T-load` 不是主线程），违反即 quarantined，CI 用 AST 扫描拦截。签名、熔断、重入、redact、i18n 合并、诊断、fixture 清单以 [PLUGIN-CONTRACT.md](PLUGIN-CONTRACT.md) §2–§15 为准。

## 9. 横切关注点

- **配置优先级**（高 → 低）：命令行/显式参数（仅测试/开发）> `data_dir/config.toml`（用户配置）> 代码默认值（`constants.py`）。`ui.toml` 只覆盖 UI 偏好，**不参与业务优先级**；环境变量只影响路径类开关（`BSP_*`），不覆盖业务值；profile 的桶参数是**实体数据**（`profiles` 列）、探测结果是 `profile_capabilities` 行，都不在这条配置链上。理由：配置是**应用级**的、跟着 `data_dir` 走，不再随工作区库漂移；一个工作区被拷到另一台机器时，不会把别人的并发策略一起带过去。
- **配置读写**：`config.toml`/`ui.toml` 由 `infrastructure/config/` 两个适配器独占；一次读取得到不可变 dataclass 快照，写入 `mkstemp(同目录) → fsync → os.replace`（失败删 temp、旧文件不动）。TOML 解析失败 → 回退内置默认值 + `WARNING config.invalid`，**不覆盖坏文件**（留给用户与诊断包），设置页 banner 显示路径。新增配置项只加默认值（缺键 = 默认），不做版本化迁移；只有语义变更才升 `config_version` 并在启动时改写一次（先备份 `config.toml.bak.vN`）。
- **凭据解析**：三键齐备的**完整组合**胜出、不混用来源；顺序 = 进程环境 → exe 同目录 `.env`（源码运行取项目根，路径经 `paths.py` 计算，不再各处写 `parents[N]`）→ `MISSING`。从不从 CWD 搜索（快捷方式启动 CWD 常是 `System32`）。`BUCKET_SESSION_TOKEN` 进 v1，仅透传（D5）；过期映射 `CRED_SESSION_EXPIRED`（`ValidationIssue.code`，UPPER_SNAKE）＋ `message_key = credential.session_expired`（params 只有 `profile_id`），不自动刷新（无刷新端点可用时静默重试等于放大 403）。`.env` 行级预扫描保留行号（`python-dotenv` 会静默丢行）；UI 只显示来源与“已配置/缺失”，不显示任何前缀或掩码片段。
- **日志**：stdlib `logging` + `RotatingFileHandler` 写**纯文本** `data_dir/logs/publisher.log`（5 MiB × 3 轮转），**不进数据库、不建日志表**（日志绝不进 DB 是不可协商约束，ADR-019）。每行结构化 `ts level event job_id session_id profile_id key part_number attempt bytes duration_ms class_a error_code retry_after_s state`；`event` 用稳定英文键（可 grep），摘要可本地化。级别：`ERROR` 用户可行动故障、`WARNING` 降级/预算超限、`INFO` 生命周期与状态转移、`DEBUG` 请求级（默认关）。`T-main` 只入队、写盘在 `QueueListener` 的日志线程（`T-main` 不做文件 I/O）；脱敏在写入前统一执行，命中 `Authorization`/`X-Amz-Security-Token`/签名 query/已知明文 secret 一律 `***`。失败原因（`error_code`/`error_detail`）的唯一出口是 `JobFinished` 事件 + 这些文本行；库里没有 `entries.last_error` 这样的列，UI 不查库取错误。
- **错误分类到 i18n**：领域错误只带 `code + params`，不带已翻译文本；`ValidationIssue.message_key` 由 code 机械派生（`KEY_*`/`DEST_*`/`SHA256_*` → `validation.<域>.<后缀>`），三个命名空间例外见 DOMAIN §4.7：凭据类 `CRED_*` → `credential.*`（**code 是 `CRED_SESSION_EXPIRED`，i18n 键是 `credential.session_expired`**）、上传主文案 `UPLOAD_*` → `upload.err.*`（[UPLOAD-PIPELINE.md](UPLOAD-PIPELINE.md) §10 的映射表）、`STORE_*` → `store.*`；插件用 `plugin.error.*`。底层 `ClientError` 原文只进详情区与日志，不翻译。所有取词走 `Translator.tr(key, default, **params)`：链 = 当前语言 → zh-CN → `default` 文本 → “—”，**永不显示键名**；`missing_keys()` 允许 `default` 兜底但必须为空集，断言进 CI。
- **路径规则**（全部经 `infrastructure/packaging/paths.py` 单点计算，禁止各处 `Path(__file__)`）：

| 用途 | frozen（onefile） | 源码运行 | 可写 |
|---|---|---|---|
| `exe_dir` | `Path(sys.executable).resolve().parent` | 项目根 | 否（用户目录除外） |
| `data_dir` | `%LOCALAPPDATA%\BucketSync\Publisher` | `./.local` | 是（配置、日志、诊断、插件状态、`workspace.json`） |
| `config.toml` | `<data_dir>/config.toml` | 同左 | 是（业务配置；只由 `infrastructure/config/toml_config.py` 原子替换） |
| `ui.toml` | `<data_dir>/ui.toml` | 同左 | 是（UI 偏好；只由 `infrastructure/config/ui_settings.py` 原子替换） |
| `plugins/state.toml` | `<data_dir>/plugins/state.toml` | 同左 | 是（插件 `enabled`/`reason`/`failure_count`/`last_error`/`updated_at`；只由 `plugins/state_store.py` 写） |
| `plugins/<id>/config.toml` | `<data_dir>/plugins/<id>/config.toml` | 同左 | 是（插件声明式设置值；宿主经 `PluginSettings` 写，插件只读） |
| `logs` | `<data_dir>/logs/publisher.log` | 同左 | 是（只由 logging 写，纯文本） |
| `diagnostics` | `<data_dir>/diagnostics/`（`diagnostics-<ts>.zip`、`plugin-diagnostics.jsonl`） | 同左 | 是 |
| 工作区 | 用户选择，必须在**本地盘** | 同左 | 是（WAL 依赖 `-shm`，UNC 上不可靠） |
| `.env` | `<exe_dir>/.env` | 项目根 `.env` | 否（只读） |
| `plugins_dir`（**代码**） | `<exe_dir>/plugins/<id>/` | `publisher/plugins-external/`（`paths.py` 的源码运行覆盖，等价于 frozen 的 `<exe_dir>/plugins/<id>/`） | 是（用户可替换；**宿主永不写**） |
| `locales` | `<bundle>/bucket_publisher/resources/locales`（`importlib.resources`） | `src/bucket_publisher/resources/locales` | 否 |
| `_MEIPASS` | 只读临时解压目录 | — | **禁止**写用户数据（退出即删） |

**两个 `plugins` 目录不可混**：`<exe_dir>/plugins/<id>/` 是插件代码（作者交付，含 `plugin.toml` + `plugin.sha256`，用户可整目录替换）；`<data_dir>/plugins/` 是宿主写的状态与设置（`state.toml` + `<id>/config.toml`）。删掉代码目录只会让插件下次不出现，删掉 `data_dir/plugins/` 只丢禁用记录与设置值——两者都不碰工作区库。

- **诊断包** `diagnostics-<ts>.zip`：app/OS 版本、能力探测 JSON（含 `probe_version`）、最近 500 行日志、活跃 session 摘要（`upload_id` 只留前 8 位）、脱敏后的 profile 配置、脱敏后的 `config.toml`/`ui.toml`/`plugins/state.toml` 原文（配置类问题必须能看到“实际生效的文件”）、sqlite `user_version` 与行数统计（含表集合断言：恰好 8 张实体表）、插件状态与最近诊断。不含对象内容与凭据。
- **未捕获异常**：`T-main` 装 `sys.excepthook` + `threading.excepthook`，写 `data_dir/crash-<ts>.log`（脱敏后）+ 弹一次“已保存诊断，可重启”而非静默退出；`faulthandler.enable(file=...)` 捕获原生崩溃栈；Qt 槽内异常由 `host.guarded()` 兜住不 re-raise。

## 10. 依赖规则

规则写成两套：可执行的 import-linter 契约（CI 门禁）+ 一条 AST 测试兜底（不依赖第三方工具，`pre-commit` 也能跑）。

```toml
# pyproject.toml
[tool.importlinter]
root_package = "bucket_publisher"

[[tool.importlinter.contracts]]
name = "domain 是纯的"
type = "forbidden"
source_modules = ["bucket_publisher.domain"]
forbidden_modules = ["PySide6", "boto3", "botocore", "sqlite3", "tomllib", "tomlkit", "dotenv",
                     "os", "pathlib", "bucket_publisher.application", "bucket_publisher.ports",
                     "bucket_publisher.infrastructure", "bucket_publisher.ui", "bucket_publisher.plugins"]

[[tool.importlinter.contracts]]
name = "application 不碰 IO 与上层"
type = "forbidden"
source_modules = ["bucket_publisher.application"]
forbidden_modules = ["PySide6", "boto3", "botocore", "sqlite3", "tomllib", "tomlkit", "dotenv",
                     "bucket_publisher.infrastructure", "bucket_publisher.ui", "bucket_publisher.plugins"]

[[tool.importlinter.contracts]]
name = "ui 不碰后端"
type = "forbidden"
source_modules = ["bucket_publisher.ui"]
forbidden_modules = ["boto3", "botocore", "sqlite3", "tomllib", "tomlkit", "dotenv",
                     "bucket_publisher.infrastructure", "bucket_publisher.plugins.loader"]

[[tool.importlinter.contracts]]
name = "ports 只依赖 domain"
type = "forbidden"
source_modules = ["bucket_publisher.ports"]
forbidden_modules = ["PySide6", "boto3", "botocore", "sqlite3", "tomlkit", "dotenv",
                     "bucket_publisher.application", "bucket_publisher.infrastructure",
                     "bucket_publisher.ui", "bucket_publisher.plugins"]

[[tool.importlinter.contracts]]
name = "infrastructure 不反向依赖"
type = "forbidden"
source_modules = ["bucket_publisher.infrastructure"]
forbidden_modules = ["bucket_publisher.application", "bucket_publisher.ui", "bucket_publisher.plugins"]

[[tool.importlinter.contracts]]
name = "plugins 只用公开面"
type = "forbidden"
source_modules = ["bucket_publisher.plugins"]
forbidden_modules = ["bucket_publisher.application", "bucket_publisher.infrastructure",
                     "bucket_publisher.ui", "sqlite3", "PySide6"]     # 例外见下
# sqlite3 是硬拒绝：插件元数据与设置在 data_dir/plugins/（ADR-020），插件不得碰工作区库

[[tool.importlinter.contracts]]
name = "组装点唯一"
type = "forbidden"
source_modules = ["bucket_publisher.application", "bucket_publisher.ui", "bucket_publisher.domain",
                  "bucket_publisher.ports", "bucket_publisher.plugins"]
forbidden_modules = ["bucket_publisher.infrastructure"]

[[tool.importlinter.contracts]]
name = "分层单向"
type = "layers"
layers = ["bucket_publisher.ui", "bucket_publisher.application", "bucket_publisher.ports",
          "bucket_publisher.domain"]
```

两条已声明的有意例外（写进契约注释，评审时不再重新讨论）：`bucket_publisher.plugins.loader` 允许 `PySide6` 仅为 `isinstance(obj, QWidget)` 校验——它由 `ui/plugin_host.py` 调用，不参与业务；`bucket_publisher.app` 允许 import `infrastructure`，因为它就是组装点。等价做法是把插件 UI 校验移到 `ui/plugin_host.py`，实现时优先选后者，契约即可删掉该例外。

AST 兜底测试（`tests/test_layering.py`，不依赖 import-linter）：解析 `src/bucket_publisher/**/*.py` 的 `Import/ImportFrom`，对每个子包断言“顶层模块名 ∈ 白名单”，并单独断言 `domain/` 中不出现 `os`/`pathlib`、`ui/` 与 `plugins/` 的 `**/*.py` 中不出现字符串 `sqlite3`（插件侧这是硬规则，ADR-020）；再加一条 `sys.modules` 测试：只 import `domain`/`application` 后 `boto3`、`PySide6` 不得出现在 `sys.modules`。

## 11. 测试策略

| 层 | 工具 | 覆盖 | 数量级 |
|---|---|---|---|
| domain 单测 | pytest，无 Qt/无 boto3/无 sqlite | 每个 issue code 一正一反、4 类 dest 例子逐条对齐、状态机转移表、part_size 公式 | 最快、最多 |
| property | hypothesis | `effective_dest` 必经校验、`normalize_dest` 幂等、逃逸构造必报错、`%2F` 后新分隔符重校验、冲突检测 = O(n²) 暴力、`sync_map` round-trip | 中 |
| application | pytest + `FakeBus`/`InMemoryCatalog`/`FaultyStorage` | 批次选择、`(profile,key)` 分组去重、跳过判断、`resume_one` 四种崩溃窗口 + `list_parts` 分页、熔断、导出闸门、切桶拦截（session + running job） | 中 |
| adapter 契约 | moto `ThreadedMotoServer` + MinIO（固定 tag） | create/list_parts/complete/abort、`list_parts` 3000 片截断、单 PUT 崩溃重传、`NoSuchUpload` 重建、checksum 能力降级、原子写（monkeypatch `os.replace` 抛 `PermissionError`） | 慢、按需 |
| GUI | pytest-qt（`QT_QPA_PLATFORM=offscreen`） | 模型角色与 `rowsInserted`、proxy 排序筛选、控制器注入 Fake 且不 import boto3、`Translator` 回退、节流合并、shell 断点、导入对话框、清空工作区二次确认、插件降级不弹框 | 中 |
| 契约快照 | pytest `inspect.signature` / `dataclasses.fields` | `ObjectStorage` 端口签名、`JobProgress`/`JobFinished` 字段集、`Translator.tr` 签名、`ChecksumLevel` 取值、`UiPluginHost` 成员 | 快 |
| 配置 TOML | pytest + `tmp_path` | `config.toml`/`ui.toml` 原子写（monkeypatch `os.replace` 抛 `PermissionError` → 旧字节不变、temp 被删）、缺键回退代码默认值、坏 TOML 不覆盖原文件且回退默认、`active_profile_id` 只在 `config.toml`、两文件键集不交集、`config_version` 语义变更只改写一次且幂等、`os.replace` 前 `fsync`（monkeypatch 断言调用） | 快 |
| 存储边界（不可协商） | pytest + `PRAGMA table_info` 快照 | sqlite 表集合**恰好** 8 张实体表（无 `settings`/EAV/k-v 表、无插件元数据表、无日志表）、`entries` 无 `last_error` 列、无 JSON1 列；日志只出现在 `logs/*.log`（DB 全单元格扫描不含 `ERROR`/`Traceback` 行）；插件状态只出现在 `data_dir/plugins/state.toml`（删掉工作区库后禁用状态仍生效）；`plugins/` AST 拒绝 `import sqlite3` | 快、CI 门禁 |
| 插件契约 | pytest + `tests/fixtures/plugins/` 12 个 fixture | manifest 表驱动、发现优先级、`plugin.sha256` 四态（缺失文件/登记缺失/多出 `.py`/摘要不符）、多文件相对导入、并发回调、禁用列表重启生效、熔断、同线程重入丢弃、import 期建控件、redact 8 类、路径分离、**插件状态与 DB 隔离（禁 `sqlite3`、设置只落 `plugins/<id>/config.toml`）** | 中 |
| 打包冒烟 | 构建产物在干净 Windows（或 Wine）跑 | 启动 → 出主窗口 → 语言包/字体/Qt 插件齐全 → 自检 JSON | 每 release |

CI 门禁（任一失败即红）：`import-linter lint`（含 `plugins` 禁 `sqlite3`）+ AST 分层测试；`pytest -m "not gui"`；`pytest tests/ui`；泄漏测试（注入哨兵凭据后跑完整导入/导出/上传模拟，扫描 DB 全单元格、日志、导出 TOML 断言不含哨兵）；**存储边界断言**（`PRAGMA table_info` 表集合 == 8 张实体表、无 JSON 列、无日志表；`logs/*.log` 之外的任何文件不含日志行；`state.toml` 之外无插件状态）；**配置原子写测试**；`tests/test_memory_budget.py`（`tracemalloc`，峰值增量 ≤ `max_parts×4 MiB + 64 MiB`）；Gherkin 可解析；`BUILTIN_PLUGINS` 与 PyInstaller `hiddenimports` 逐项一致；`missing_keys() == set()`（允许 `default` 兜底但缺键必须为零）；`ObjectStorage` 签名与事件 dataclass 字段快照；插件模块顶层 AST 扫描（禁止 `QWidget(`/`QApplication(`/`QPixmap(`/线程/进程）；覆盖率达到 domain ≥ 95%、application ≥ 85%。

不做：截图像素 diff 当门禁（字体回退、ClearType、DPI、Windows 版本都会改像素，维护成本高于收益，只留 3 张基准图人工评审）；真机 S3 凭据入 CI（用 MinIO）；`QThread` 竞态的压力回归（用确定性 `Event` 编排代替）。

## 12. 打包与部署

PyInstaller `--onefile --windowed`，在 Linux 容器内经 Wine + Windows CPython 构建（**运行时模拟，不是交叉编译**）。

| 项 | 做法 | 理由 |
|---|---|---|
| `hiddenimports` | `BUILTIN_PLUGINS` 的 3 个模块逐项列出 + `boto3`/`botocore`/`s3transfer`/`tomlkit`/`dotenv` | onefile 只有 `FrozenImporter`，内置插件必须显式 import；`--collect-submodules bucket_publisher.plugins.builtin` 兜底，且契约测试断言两者一致 |
| Qt 插件 | `--collect-all PySide6` + 显式 `platforms/qwindows.dll`、`imageformats`、`styles`、`tls` | 缺 `qwindows.dll` 是双击无窗口的最常见原因 |
| 语言包 | `--add-data src/bucket_publisher/resources;bucket_publisher/resources`（Windows 用 `;`；统一由 `foundation.paths` 解析） | 业务文案用 JSON 语言包，不用 `.qm`（ADR-005） |
| `.qm` | 只收集 `qtbase_zh_CN.qm`/`qtbase_en.qm` 到 `translations/` | 仅 Qt 内建对话框用 |
| 字体 | 只打包 `CascadiaMono*.ttf`（OFL）；Bahnschrift 按族名引用，缺失回退 Segoe UI | Bahnschrift 是 Windows 系统字体，不可再分发 |
| 内置插件 | 随 exe 冻结，代码内元组注册 | 保证 `s3-storage` 永远可用，不被第三方同名顶替（P1） |
| 外部插件 | `<exe_dir>/plugins/<id>/`（含旁车 `plugin.sha256`），**不打包**、不进 `_MEIPASS` | onefile 每次启动解压到临时目录、退出即删，写在那里等于“装上就没了” |
| 资源 | `.env.example`（不含真实 `.env`）、`LICENSE`、Qt LGPL 声明 | 分发合规与首启引导 |

Wine 构建验证点（缺一不可）：空 PySide6 窗口 PoC 能双击出窗；`QT_QPA_PLATFORM=offscreen` 下分析阶段不挂；产物在干净 Windows 上 5 秒内出主窗口；启动自检把“Qt 平台插件是否加载、语言包文件数、字体族是否命中、`APP_VERSION`”写进 `startup-selfcheck.json`，冒烟测试读它；`PySide6/Qt 插件打包失败则构建失败`，绝不产出可疑 exe。**失败回退**：退回 Windows 构建机（同一 PyInstaller spec），不走 Nuitka（不做交叉编译）；若 exe 体积被硬性限制击穿，退化到 Tkinter 的决策点在 M0 之前，不在 M4 之后。

发布通道：exe + `.env.example` + `CHANGELOG`；代码签名与更新检查 v1 明确不做（见 §16）。

## 13. 里程碑

| 里程碑 | 交付 | 退出标准（可验证） |
|---|---|---|
| **M0 骨架** | `app.py` 组装、`EventBus`、`paths.py`、空主窗口（`ShellBody`+`RailNav`+5 个 `QStackedWidget` 空页）、`Translator` 读 JSON | `python -m bucket_publisher` 出空窗口且 `Ctrl+1..5` 切页；`pytest tests/test_layering.py` 与 `import-linter lint` 绿；EventBus 发布/订阅单测绿；切语言无需重启 |
| **M1 目录 CRUD + TOML** | `sqlite_catalog`（DDL v1 + `CatalogWriter` + 迁移，**8 张实体表**）、`EntryService`、`ExportService` + `toml-exporter`、导入（`ImportService` + `EntriesController.import_map` + `ImportDialog`）、清空工作区（`SettingsController.clear_workspace` + 二次确认）、**`infrastructure/config/toml_config.py`（`config.toml`）与 `infrastructure/config/ui_settings.py`（`ui.toml`）+ `infrastructure/logging/setup.py`** | DOMAIN-MODEL §4.1/4.2 全部 code 有正反例；导出与 `../../configs/sync_map.toml` 语义 round-trip；`os.replace` 失败后旧文件字节不变；v1→最新迁移与 `user_version` 高于应用两条测试绿；导入 `sync_map.toml` 只建本地条目且不写 `objects`；**`config.toml`/`ui.toml` 原子写、缺键回退、坏文件不覆盖三条测试绿；`PRAGMA table_info` 断言表集合恰好 8 张且无 `settings`；日志只落 `logs/publisher.log` 且 DB 全单元格不含日志行** |
| **M2 上传（单 PUT + 续传）** | `s3_boto3`、`UploadEngine`（plan/resume/verify/retry）、`ConnectionProbeService` Tier 0/1 | UPLOAD-PIPELINE §13 的 10 条必测全绿（MinIO）；0 字节在发布层被拒、引擎层通过；`NoSuchUpload` 不重算摘要（断言 hashlib 调用次数）；内存预算测试绿；**阈值/并发/`session_ttl` 只从 `config.toml [upload]` 读（缺键回落附录 A 默认值）** |
| **M3 插件宿主 + 诊断** | `plugin_api`、loader/registry/breaker、**`plugins/state_store.py`（`data_dir/plugins/state.toml`，原子写；宿主不建插件表）**、`s3_storage`/`local_files_source`/`toml_exporter` 改为插件形态、插件页、诊断包 | 12 个 fixture 全绿；同 id 冲突内置胜；`plugin.sha256` 缺失文件/登记缺失/多出未登记 `.py`/摘要不符四种情况都 quarantined 且 import 计数为 0；多文件插件相对导入成功且 `sys.path` 未变；并发回调 fixture 通过；**`state.toml` 写入后重启不加载、删掉工作区库仍生效、`state.toml` 语法坏时保守全禁用且不崩**；`diagnostics-<ts>.zip` 可生成且不含哨兵；第三方插件开放开关（默认关）就位 |
| **M4 打包与发布** | Wine 构建、onefile、自检、发布包 | 干净 Windows 双击可用、无管理员权限；`startup-selfcheck.json` 全绿；发布包含 `.env.example`、不含真实 `.env`、不含 secret（哨兵扫描）；卸载/重装不影响工作区 |

依赖关系：M0 → M1 → M2 → M3 → M4 严格串行；M4 的 Wine PoC 必须在 M0 之后立刻并行做一次（它是否可行会反向影响 GUI 框架选择）。

## 14. ADR 索引

| ADR | 决策 | 理由 | 代价 |
|---|---|---|---|
| ADR-001 | 采用 MVC + 用例层 + 端口适配器，`app.py` 唯一组装 | 上传是跨进程长事务、并发上限全局、规则要被三处复用；见 §2 四条 | 多一层 Protocol 与一个组装点；新人要先读 §10 才能加 import |
| ADR-002 | 插件进程内运行，**无沙箱**、不做权限降级 | Python 无可靠进程内隔离；做子进程沙箱会毁掉 `ui_page`/`exporter` 的同步调用语义（返回值与顺序） | 安装插件 = 任意代码执行；只能靠契约约束 + AST 扫描 + 失败隔离，不能承诺安全 |
| ADR-003 | boto3 **手动 multipart**，不用 OpenDAL/s3fs/高层 API | 需要持久化 `upload_id` 与 part ETag 才能跨重启只补失败分片；OpenDAL Python 面不暴露这些 | 自己维护分片状态机与重试；exe 多 botocore 体积 |
| ADR-004 | 条目按 profile 隔离（`entries.profile_id`） | `uploaded` 只相对某个桶为真；跨桶共享会让导出到桶 B 的清单出现“从没上传到 B”的对象 | 换桶看不到旧条目，复用要 `copy_entries_to_profile`；已记 DOMAIN-MODEL §13 |
| ADR-005 | i18n 用 JSON 语言包 + `Translator` 门面；`.qm` 只给 Qt 内建 | 业务文案要运行时热切、缺键诊断、插件文本合并，`QTranslator` 三者都别扭 | 插件文本也走同一个 `Translator`（键空间 `plugin.<id>.`），没有独立的 `PluginI18n` 层；两套机制并存（JSON 业务包 + Qt 内建 `.qm`），偏离 STACK-ANALYSIS §6 |
| ADR-006 | `ui_page` v1 开放但标 **experimental**；同批开放 `ui_action`/`settings_section` | 契约成本最高（控件树/主题/无障碍/i18n），但完全不开会让扩展面只有 Model 侧，UI 插件在 M3 后被迫大改 | experimental 意味着 API 可能随 minor 变动；文档与插件页必须标注 |
| ADR-007 | 0 字节文件在**发布层**拒绝（`upload.err.empty_file`），引擎层允许 | 0 字节 VPK 必是选错文件；但 S3 语义合法，压到引擎会让“单 PUT 路径”多一个特例 | 想要发布空文件（如占位）的用户无解；将来需配置开关 |
| ADR-008 | `max_concurrent_jobs` 默认 **1**，`max_parts_in_flight` 默认 4 | 上行带宽是唯一瓶颈，单对象打满比多对象争抢更可预测；进度语义简单 | 大量小文件批次总时长更长；用户可调到 4 |
| ADR-009 | composite checksum **绝不**当整文件 SHA-256；清单只写本地整文件摘要 | 二者数学上不同，混用会让下载端强校验必然失败 | `objects` 要同时存 `checksum_level`（`ChecksumLevel{none, full_object, composite, local_only}`），UI 要解释“composite/local_only” |
| ADR-010 | `SheetHead` 固定不滚动；断点 1400；margin 跨断点 re-parent | 页头动作按钮滚动时消失会导致“动作找不到”；最小窗口 1280 让 1280 断点永不触发 | 800px 高度下正文少 112px（I2 已接受）；跨断点滚动位置需手动恢复 |
| ADR-011 | 插件钩子 <50ms 目标、>200ms warning、3 次超时/5 次异常 quarantined；quarantine 分两类：**运行时熔断**（超时/异常）= 本次运行静默禁用 + 诊断页**手动启用、清零 `failure_count`、不重启**；**加载期失败**（manifest / import / `plugin.sha256`）= 写禁用列表、**必须重启**（§8 二分类） | 插件 bug 不能变成主窗口崩溃或上传中断；静默禁用比弹框更不打扰；两类失败的恢复条件不同，混成一句会让用户以为诊断页能救所有插件 | 用户可能“不知道为什么某功能消失”；必须靠诊断页与横幅补足；加载期失败没有热恢复路径，只能重启 |
| ADR-012 | **冲突与裁决**：`adapters/` 统一为 `infrastructure/` | DOMAIN-MODEL §1/§6 用 `adapters/`，lead 决定与 PLUGIN-CONTRACT §0/§1.3 用 `infrastructure/`；两份主文档同向，取 `infrastructure/` | DOMAIN-MODEL 的目录名已按本裁决回改，读文档不再需要心译 |
| ADR-013 | **冲突与裁决**：**v1 一次性修正**（未发版，不做 v2 重建）：`objects.state` 加 `corrupt`、探测结果建强 schema 表 `profile_capabilities`（含 `s3_standard`）+ `profile_capability_degraded` 降级码子行、`entries` 的 `local_path`/`size` 可空并加 `origin`；`profiles` 只存身份/路由（**不放 `s3_standard`、不放 JSON**，插件禁用持久化也不在库里——见 ADR-020） | UPLOAD-PIPELINE §6 与 U5 要求标 `corrupt`；`s3_standard` 没有落点就无法“硬拒绝保存 profile”；导入条目没有本地路径（R-06/R-07/R-10/R-24）；探测结果是强 schema 实体，放 JSON 列就没法约束 | 尚未发版，直接改 v1 DDL，不写 migration v2；`file_hashes` 仍留在 v2 预留 |
| ADR-014 | **冲突与裁决**：端口名 `ObjectStore` → `ObjectStorage`；`canceled` 为唯一拼写 | UPLOAD-PIPELINE §1 与 PLUGIN-CONTRACT §0 定义 `ObjectStorage`，DOMAIN-MODEL §1 曾写 `ObjectStore` 但其自身声明“非固定端口允许改名”；`cancelled/canceled` 在 DOMAIN-MODEL §3 内部混用 | DOMAIN §1 已回改；枚举值与 i18n 键需一次性对齐，避免 UI 文案与日志各写一种 |
| ADR-015 | **冲突与裁决**：`Translator.tr` 签名改为 `tr(key, default, **params)`，查找链 = 当前语言 → zh-CN → `default` 文本 → “—”，**永不显示键名** | UI-LAYER §7 旧文第三级是“`key` 本身”，与 `i18n.feature`“不显示键名或异常堆栈”直接冲突（UI §14.1 曾列出该问题）；lead 取 I1，缺键写开发日志并计入 `missing_keys()`；本裁决已把 UI/PLUGIN 两处回改并关闭该问题 | 每个调用点必须给 `default` 文本，键缺失时用户看到的是英文兜底而非键名；“两包键集一致”的测试要允许 `default` 兜底掩盖缺键，故必须另跑 `missing_keys() == set()` 断言 |
| ADR-016 | **冲突与裁决**：新增 `EXPORT_NEVER_UPLOADED`（warning）与 `CRED_SESSION_EXPIRED`（error，`message_key = credential.session_expired`），统一 `credential.*` 命名空间 | D3 要求“可导出但给警告”，D5 要求“token 过期报专用码”，而 DOMAIN-MODEL §4.7 的 code 表与 §8 的 `CRED_*` 表都没有这两个名字；`ValidationIssue.code` 是 UPPER_SNAKE 枚举、`message_key` 由 code 派生（R2-05），不能把 i18n 键直接写进 code 列 | 新增 i18n 词条（zh-CN/en-US 各一条）并更新 §4.7 表；凭据类唯一命名空间是 i18n 的 `credential.*`，`CRED_*` 只是 code；`upload.err.session_expired` 保留给 upload_id 失效 |
| ADR-017 | **冲突与裁决**：事件派发唯一方案 = 单一 `EventBus`（线程安全队列）+ `EventPump(QObject)` 在 T-main 用 `QTimer(50ms)` 泵；删除 `qt_bridge`；`ProgressSink` 只保留为引擎回调签名 | 原设计没有组件负责把队列泵到 T-main，插件 handler 的线程保证是空的；两条进度通道（EventBus + Qt Signal）让线程归属无法审 | 多一个 50ms 的派发延迟（进度条用 100ms 节流本来就看不出）；`UiEventBridge`/`qt_bridge` 名字作废，统一叫 `EventPump` |
| ADR-018 | **冲突与裁决**：插件完整性摘要改为同目录旁车文件 `plugin.sha256`，覆盖 `<plugin_dir>/**/*.py`，**由插件作者随包提供**（格式 `sha256  <相对路径>`；工具 `python -m bucket_publisher.plugins.hash_plugin <dir> [--check]`） | `plugin.toml` 不能包含自身摘要；entry-point 插件没有 manifest；摘要若只覆盖 manifest，防不住代码替换（R-01）；宿主安装期记录会退化成 TOFU——首次发现时文件必然不存在（R2-01） | 缺文件/登记的文件缺失/多出未登记 `.py`/摘要不符一律 quarantined；entry-point 插件只能标 `dev`、不做摘要；作者改代码后必须重新生成 |
| ADR-019 | **删除 `settings` 表，配置走 TOML**：业务配置 `data_dir/config.toml`、UI 偏好 `data_dir/ui.toml`，两者取代 `settings` 表（scalar k-v + JSON 值）与 `QSettings` INI；日志改为 stdlib logging 写文本 `data_dir/logs/publisher.log`，**日志绝不进 DB** | `settings` 是给三级范式开后门的逃生接口：一行一个 key、值塞 JSON，类型/范围/外键/索引全都没有，等到第 N 个功能才发现约束不了；UI 偏好混在业务库里还会让“换工作区”与“换机器”语义纠缠；把日志塞进表更糟——它增长模式与实体表完全不同，备份/迁移/修复都会为它让路 | 两个原子写适配器 + 缺键回退 + 坏文件不覆盖；配置是应用级（跟着 `data_dir`），不再随工作区文件拷走；存量 `QSettings` INI 不自动导入（v1 未发版，无存量）；诊断包必须收脱敏后的 TOML 原文 |
| ADR-020 | **插件元数据与 workspace DB 隔离**：`data_dir/plugins/state.toml`（`id`/`enabled`/`reason`/`failure_count`/`last_error`/`updated_at`，原子写）+ `data_dir/plugins/<id>/config.toml`（声明式设置）；宿主**不**在 workspace DB 建任何插件表，插件**永远不能** `import sqlite3`，也不能要求宿主代存元数据 | 插件是**可替换、可损坏、可整目录删除**的东西；把启用状态放进权威实体库，会让“插件坏了”升级成“库坏了”（迁移、备份、修复对话框都得为插件让路），也给插件开了一个直通共享可变状态的入口；文件独立后 `catalog` 打不开也能正确决定加载哪些插件 | 插件状态不再事务性（一个插件一份文件，写失败只影响该插件）；诊断页读文件而非 SQL；并发写同一 `state.toml` 需 `os.replace` + 进程内单写者（见 §16 风险） |
| ADR-021 | **标准 MVC**：Model = `domain/`+`application/`+`ports/`，View = `ui/views|widgets|models/`，Controller = `ui/controllers/`；调用单向 View→Controller→Application→Port→Infrastructure，`app.py` 唯一组装；View 不调 Service、Controller 不碰 I/O、业务规则只在 Model（§4.1） | 上传/目录/导出是多步骤用例，若允许 View 直接调 Service 或 Controller 写 SQL，规则会分叉、线程归属会失控、无法用假对象测试；MVC 把“谁调谁”钉死，端口适配器把“依赖朝哪指”钉死，二者正交 | 每个动作多一层转发；Controller 要维护信号与节流；新人必须先读 §3/§4.1 才能加文件 |
| ADR-022 | **数据库访问一律 ORM + 乐观锁**：`infrastructure/catalog` 用 SQLAlchemy 2.0 ORM 实现 `CatalogStore`，**禁止裸拼 SQL** 做数据访问；所有可变实体带 `revision`，update/delete 必须带读取时的 revision，适配器在事务内比对，不符抛 `RevisionConflict` | 字符串 SQL 无法被类型检查/重构，也把 schema 知识散落在 f-string 里；手工拼 WHERE 的并发检查迟早漏一条分支。ORM 把表映射与版本列集中到一处，`version_id_col` 让“漏检查”在框架层不可能发生 | 引入 SQLAlchemy 依赖与 ORM 映射层；复杂查询要写 ORM 表达式；迁移/DDL 由 metadata 生成，与手写 DDL 文档需保持同步 |

## 15. Gherkin 追溯矩阵

每个场景组都必须有承接模块与测试层；**没有“无承接”的场景**。

| feature / 场景组 | 承接模块 | 测试层 |
|---|---|---|
| catalog：首次保存桶配置只探测一次 | `ConnectionProbeService` + `profile_capabilities`（强 schema：`probe_version`/`probed_at`/各 flag）+ `profile_capability_degraded`（降级码子行）+ `config.toml [probe]` 缓存 TTL | adapter 契约（moto） |
| catalog：未变化文件重复发布不查远端 | `PublishService.plan`（`objects` 命中 → `skip_cached`）+ `EntryService` | application |
| catalog：本地文件变化重算摘要 | `EntryService`/FileHasher（`(path,size,mtime_ns)` 缓存） | application + domain |
| catalog：显式刷新 / remote-drift / remote-missing | `EntryService.refresh_remote` + `ObjectStorage.head_or_none` + `objects.drift` | adapter 契约 + application |
| catalog：切桶不串缓存 / 离线启动 / 目录损坏 | `profiles` 命名空间 + `CatalogService` + `sqlite_catalog`（只读打开 + 修复对话框）+ `ConnectivityState`（在线/离线由 `profile_capabilities.probed_at` 与本次运行探测结果推导；**失败原因只进日志与诊断，不落库**；Overview 离线态 + 手动重试，启动零网络） | adapter + pytest-qt |
| map_entries：新增条目 / 修改 key·dest / 启停 | `EntryService.create/update/set_sync` + `domain/status.py`（`needs_reexport`）+ `EntryService.probe_file`（默认 key 生成：按扩展名取 `maps/`/`materials/`/`addons/` 前缀、去扩展名、同 key 加 `-2`） | application + domain |
| map_entries：默认 dest 4 例、字段校验、重复 dest | `domain/dest.py`、`domain/validation.py`、`ExportService` 闸门 | domain（表驱动）+ application |
| map_entries：删除条目（远端二次确认） | `EntryService.delete(delete_remote)` + `DeleteDialog` | pytest-qt + adapter |
| map_entries：导入 / 导出 / 清空工作区 | `ImportService` + `EntriesController.import_map(path)` + `ImportDialog`、`ExportService`+`SyncMapGateway`、`SettingsController.clear_workspace()`（二次确认） | application + adapter + pytest-qt |
| map_entries：导入→绑定→发布 | `EntryService.attach_local_file(entry_id, path)`（`origin=import` 可用：补 `local_path`、重算 `size`/`sha256`、刷新 `objects` 记录、清 `ENTRY_LOCAL_FILE_MISSING`）+ `EntryDialog` 的“选择本地文件…”按钮（未绑定时显示“未绑定”）+ 发布前置逐条预检后聚合全部 error（整批阻断时一次列出全部违规条目） | application + pytest-qt |
| map_entries：只用 WinSCP 上传一个文件 | `SettingsView` 指引文案 + `ExportArtifact` | pytest-qt |
| upload：拒绝非 S3 后端 | `ConnectionProbeService`（`s3_standard=false` 拒绝保存） | adapter 契约 |
| upload：32 MiB 单 PUT / 91 MiB 2 片 / 300 MiB 7 片 / 请求数预估 | `domain/part_plan.py` + `UploadEngine.plan` + `PlanItem.class_a_estimate` | domain + application |
| upload：分片并发受控 | 全局 `BoundedSemaphore` + part 线程池 | application（`FaultyStorage` 计时） |
| upload：进程中断续传 / upload_id 失效 | `UploadEngine.resume_one` + `list_parts(marker)` 循环 + `NoSuchUpload` replan + `session.part_size` 优先 | adapter 契约（MinIO）+ application |
| upload：分片重试/熔断 / 取消/清理断点 | 重试矩阵 + `cancel()` + `abort_breakpoint()` + journal 保断点 | application |
| upload：分片大小边界 / 超 10000 片 | `part_plan` 公式（`ceil_div(size,9000)`、取整到 MiB）+ PLAN 列 tooltip / `QueueStatsBar` 显示实际 part size | property + pytest-qt |
| upload：单 PUT 整对象 SHA / 逐片 SHA / composite 不等于整文件 | `s3_boto3` + `UploadEngine.verify()` + `objects.checksum_level` | adapter 契约（MinIO） |
| upload：degraded 后端 / 校验失败标 corrupt | `StorageCapabilities.degraded_reasons` + `verify()` + `objects.state=corrupt` + `UploadController.open_details(job_id)` 详情面板显示 checksum level | adapter + application + pytest-qt |
| publish：首次发布 / 发布全部（只 draft+failed） | `PublishService.start`（批次选择、跳过已上传、`(profile,key)` 分组：1 upload + N entry_ids） | application |
| publish：失败不产生半条清单 / 部分成功重试 | `entries.status=failed` + 导出过滤 + 复用 session | application |
| publish：待发布期间文件变化 / 重复点击 | 哈希快照比对 + `UPLOAD_IN_PROGRESS`（只拦“新批次 vs 在跑 job”） | application |
| publish：发布中退出 / 切桶被阻止 | `ShutdownCoordinator` + journal；`SettingsController` 拦截（session 或 running job，含单 PUT） | pytest-qt + application |
| publish：只导出清单 / 发布前兼容性检查 / 同对象多条目 / 服务器同名对象 | `ExportService`、前置 `validate`、`objects` 共享上传一次（分组上送）、不 List 桶 | application + adapter |
| i18n：首启选语言 / 运行中切换 | `FirstRunWizard`（第 0 步工作区、第 1 步语言）+ `ui.toml [i18n] language` + `Translator` + `retranslateUi` | pytest-qt |
| i18n：缺键回退 / 语言包损坏 | `Translator.tr` 链（当前语言 → zh-CN → default → “—”） | ui 单测 |
| i18n：不硬编码 / 数值单位本地化 / 无障碍 | 字符串扫描、`LocaleFormatter`、`a11y.py` | CI lint + pytest-qt |
| i18n：清单字段不本地化 / exe 内含语言包 | `guards.PROTOCOL_FIELD_NAMES` + exporter；`--add-data` + 启动自检 | domain + 打包冒烟 |
| config：配置优先级 / 坏文件回退 / 写坏保护 | `infrastructure/config/toml_config.py` + `ConfigStore` 端口 + 设置页 banner | 单测（`tests/infrastructure/test_toml_config.py`） |
| plugin：禁用列表跨重启 / 插件状态与 DB 隔离 | `plugins/state_store.py`（`data_dir/plugins/state.toml`）+ 加载器 + 诊断页 | 插件契约（fixture `state_isolation`） |
| distribution：双击启动 / Linux 源码运行 | `app.py` 路径分支 + `FirstRunWizard` 第 0 步工作区选择（拒绝 UNC）+ onefile | 打包冒烟 |
| distribution：env 凭据 / .env 凭据 / env 优先 / 缺失 / 格式错误 | `CredentialResolver` + `dotenv_source`（行级预扫描、行号） | adapter + application |
| distribution：密钥不回显 | `redact()` + 哨兵泄漏测试 | CI 门禁 |
| distribution：Linux 容器 Wine 构建 | `containers/windows-builder.Dockerfile` | 构建流水线 |

## 16. 风险与未决

| 类别 | 风险 | 缓解 |
|---|---|---|
| 技术 | Wine + PySide6 打包不可行 → 无发布产物 | M0 后立刻做空窗口 PoC；失败回退 Windows 构建机；spec 文件与 CI 解耦，两条路径共用 |
| 技术 | `config.toml`/`ui.toml`/`state.toml` 写坏（断电、半写、手工编辑语法错） | 一律 `mkstemp(同目录) → fsync → os.replace`，绝不原地 truncate；解析失败**不覆盖原文件**、回退代码默认值 + `config.invalid` 诊断 + 设置页 banner 指路径；诊断包收原始文件副本（脱敏后）；`state.toml` 语法坏 → 全部插件按 `enabled=false` 保守启动（不静默当启用）+ `plugin.error.state_corrupt` |
| 技术 | 多实例/多线程并发写同一 TOML（`ui.toml` 尤其：几何、列宽、rail 折叠都往这里写） | 单写者原则：`ui.toml` 只在关窗与显式设置时写，进程内一把锁 + `os.replace`；第二实例只读（§7 `.lock`）；`state.toml` 由宿主 `state_store.py` 独占，插件侧没有写句柄；写前比对 `(mtime, size)`，不一致就重读重写一次，仍冲突记 `config.concurrent_write` 并**放弃本次写、保留旧文件** |
| 技术 | 配置迁移（默认值变更、键改名、`[upload]` 语义变化） | 只做加法：新键缺省 = 代码默认，不写回文件；必须改语义时升 `config_version` 并**一次性**改写（先备份 `config.toml.bak.vN`）；测试断言“读到 v1 文件能升到 vN 且幂等”“未知键保留不丢” |
| 技术 | v1 DDL 与实现漂移（`corrupt`/`s3_standard`/`origin` 不在 CHECK 或不在表里） | 未发版，按 ADR-013 一次性修正 v1 DDL，不写 v2 重建；DDL 快照测试与 `schema_migrations.checksum` 拦住后续手改；**表集合断言 = 8 张实体表**（ADR-019） |
| 技术 | multipart composite 与整文件 SHA 混淆导致下载端校验必失败 | 类型上分离（`Sha256` vs `CompositeSha256` 不互转）；导出前断言清单 sha 来自 `entries.sha256`；ADR-009 落地为 code review 检查项 |
| 技术 | `QScrollArea + TaskCard` 在 100 任务时掉帧（I5） | 常驻卡按 `job_id` 建一次、只改属性；进度 10Hz 合并；M2 末跑 100 任务性能测试，不达标再议虚拟列表 |
| 技术 | SQLite 在 UNC/网络盘上 WAL 不可靠 | 工作区选择步骤（`FirstRunWizard` 第 0 步）直接拒绝 UNC/网络路径；`.lock` 保证单实例；导出仍可用 |
| 产品 | 用户以为“上传完就发布完了”，忘传 `sync_map.toml` | 发布完成页把“只需上传一个文件”作为主 CTA；`last_export_path` 与导出时间常驻 Overview |
| 产品 | 离线/只读模式下按钮禁用原因不可见 | 禁用一律带 tooltip 与横幅原因；诊断页列出“为什么不能发布”的完整 issue 列表 |
| 分发 | exe 体积 80–150 MB 与杀软误报 | 体积 PoC 前置到 M0；签名与 `--standalone` 目录分发作为备选（未决议：代码签名与更新通道不在 v1 范围） |
| 分发 | `.env` 明文泄露 | 只从 exe 同目录读、权限宽松时警告、发布包只带 `.env.example`、DB/日志/TOML 哨兵扫描 |
| 未决 | 代码签名与更新检查、跨 profile 复制条目（D1 后置）、`filename_encoding` 设置项是否暴露 | 均不阻塞 M0–M4；跨 profile 复制在 M1 后作为独立用例补，不改进状态机；技术类未决已收敛到 REVIEW-RESOLUTION.md（R-01…R-32） |

## 17. 交付顺序建议

1. **先写能当“真理源”的东西**：`domain/models.py` + `domain/dest.py` + `domain/validation.py` + `domain/part_plan.py`（无依赖、可直接被 property test 打，且 M1/M2 都要用）。
2. 紧跟 `ports/`（Protocol 与 DTO）与 `constants.py`——它们冻结后其它层才能并行。
3. `infrastructure/catalog/sqlite_catalog.py`（DDL + 迁移 + `CatalogWriter`）优先于任何 UI：工作区是权威状态，先有它才有可测的 CRUD。**紧跟 `infrastructure/config/toml_config.py` 与 `infrastructure/config/ui_settings.py`**：配置是冷启动的第一个读取点（§5.1），且 M3 的 `state_store.py` 会复用同一套原子写惯用法，先把它做对一次。
4. `application/` 按 `catalog_service → entry_service → export_service → import_service` 顺序；上传相关的 `publish_service`/`upload_engine` 等 M2。
5. `ui/` 先 `shell.py`/`rail.py`/`router.py`/`theme/`（外壳不稳则每页都要返工），再 `EntriesView`（唯一有编辑与冲突逻辑的页），最后 Upload/Settings。
6. **可后置**：`source_provider` 的 Folder/tar.zst/Workshop 实现（占位即可）、`augment` 型 exporter、插件热重载、跨 profile 复制、代码签名、`--standalone` 分发形态。
7. **不要提前做**：多桶并行发布、虚拟列表、WebDAV、自动 abort 过期 session、`ui_page` 的第二套主题 token——每一条都会在 M2–M3 被真实需求替换。
