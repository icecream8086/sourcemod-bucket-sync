# 插件契约（Plugin Contract）v1

- 状态：设计定稿，`PLUGIN_API_VERSION = 1`。实现未开始；本文件是实现与评审的唯一契约源。
- 上游一致：`docs/STACK-ANALYSIS.md`、`features/*.feature`、`prototype/README.md` 第 4/5 节、`configs/sync_map.toml`。
- 规范词汇（只增、不改名）：包 `bucket_publisher`；层目录 `domain/ application/ ports/ infrastructure/ ui/ plugins/`；类型 `BucketProfile, MapEntry, EntryStatus, UploadJob, UploadState, PartPlan, ObjectKey, DestPath, Sha256, StorageCapabilities, RemoteObjectMeta, RemotePart, PartPage, ChecksumLevel, UploadSession`；端口 `ObjectStorage, CatalogStore, ConfigStore（业务配置 → data_dir/config.toml）, UiSettings（UI 偏好 → data_dir/ui.toml）, CredentialSource, EventBus, Clock`；服务 `CatalogService, EntryService, PublishService, ConnectionProbeService, ExportService, UploadEngine`；控制器 `EntriesController, UploadController, SettingsController, SourcesController, OverviewController`；事件 `EntryChanged, JobProgress, JobFinished, PluginDiagnostic`（另有 `EventKind` 词汇 `LocaleChanged`/`ProfileChanged`）。
- 术语：**宿主** = 主程序；**插件** = 进程内 Python 包；**扩展点** = 插件可实现的一个接口槽位。
- 线程只有三个名字：`T-main`（Qt 主/UI 线程，唯一可触碰 `QWidget`）、`T-worker`（`UploadEngine`/`QThreadPool`）、`T-load`（启动时一次性加载）。**插件不得自建线程或子进程。**

## 1. 目标与非目标

### 1.1 为什么预留插件接口

v1 只做 S3 + Local files + `sync_map.toml`，但三处已知会变：来源（Folder / tar.zst / Steam Workshop 是占位）、导出格式变体、条目校验规则。不预留，未来每变一次都要改 `PublishService` 与 `EntriesController` 内部。

代价：`plugin_api` + 加载器 + 诊断页约 800–1200 行（不含插件），以及一个必须冻结的公开面。收益：`s3-storage` 自身就用这套接口实现（§14），接口在 v1 被真实使用，不是空架子。

### 1.2 v1 明确不开放的扩展点

| 不开放 | 理由 | 代价（接受） |
|---|---|---|
| 自定义 `CredentialSource` | 凭据是信任根；能实现凭据源的插件可伪造任意 profile 的凭据 | 接不了 Vault/KMS，只能靠宿主的 env/.env |
| 替换 `CatalogStore` 或直接开 sqlite | 目录是共享可变状态，写坏它会让 `catalog.feature` 的跳过判断失真；插件元数据本来就在 `data_dir/plugins/`，不需要库 | 接不了外部资产库；需要时走 `source_provider` + 导入 |
| 替换 `UploadEngine` 的分片/重试/续传算法 | `upload.feature` 的 Class A 预估、`upload_id` 复用、只补失败分片是产品承诺 | 语义不同的后端（如 WebDAV）只能整个不做 |
| 接管主窗口/主题/导航 | 主题 token、无障碍、i18n 的可验证性依赖单一窗口树 | 插件页只能沿用宿主组件风格 |
| 在 `domain/` 内回调插件 | `domain/` 是纯数据 + 纯函数层，插件属于适配层 | 领域规则不可扩展，只能被 `validator` 追加 |
| 插件之间直接 import | 隐式耦合会让“一个插件失败不拖垮别人”失效 | 需要协作时用事件而非 import |

`Folder` / `tar.zst` / `Steam Workshop` 是 `source_provider` 的**占位**：manifest 可以存在，但不激活，UI 只显示“未启用”，不产生假进度。

### 1.3 与 MVC 分层对齐

```text
   ui/ ─────► application/ ─────► domain/
    │              ▲  ▲
    ▼              │  └──── ports/（Protocol 在此）
 plugins/ ─────────┘  （只允许 import ports/ domain/ plugin_api/）
    └──► infrastructure/  ✗ 禁止
```

`domain/`、`application/` 禁止 import `PySide6`/`boto3`/`sqlite3`/`tomlkit`；`application/` 禁止 import `plugins/`（只看 `ports/plugin_extensions.py`）；组装只发生在 `app.py`。

| 扩展点 | MVC 侧 | 为什么不能跨层 |
|---|---|---|
| `storage_backend` / `source_provider` | Model（经端口注入） | `ui/` 只读 `UploadJob` 与 `StorageCapabilities`，控件不感知 boto3；条目状态由 `EntryService` 决定 |
| `exporter` | Model（`ExportService` 协作者） | 只产出文本与摘要；原子写盘与冲突校验留在 `application` |
| `validator` | Model（`EntryService` 规则） | 只返回 issue，不能改条目 |
| `ui_page` | View | 纯视图，数据来自 Controller 的只读快照 |
| `ui_action` | View→Controller 入口 | 只能调 Controller 公开方法，不直接操作模型 |
| `settings_section` | View（声明式） | 值由宿主写入 `data_dir/plugins/<id>/config.toml`（不写 DB） |
| `lifecycle` | 无（宿主生命周期） | 只有时间点语义，不参与业务 |

理由不是洁癖：`ui_page` 若拿到 `CatalogStore`，就会在 `paintEvent` 里做 I/O，`T-main` 卡死；`exporter` 若拿到 `QWidget`，就能在 `T-worker` 里碰 Qt 对象直接崩溃。边界把这两类事故变成“契约测试失败”。

## 2. 扩展点清单

签名在 `bucket_publisher/plugin_api.py`（v1 冻结）。该模块**不 import PySide6**：UI 类型用 `object` + `Protocol` 描述，保证 Linux 源码运行与 headless 测试不依赖 Qt。

| 扩展点 | 用途 | MVC | 调用线程 | 调用时机 | 多实例 | 排序 | 失败后果 |
|---|---|---|---|---|---|---|---|
| `storage_backend` | 提供 `ObjectStorage` 实现与能力声明 | Model | `capabilities()` 任意；`probe()/open()` 及返回对象 = `T-worker` | 保存/测试桶配置、上传任务开始 | 是（按 `profile.backend_id` 选一） | 精确匹配 → `(-priority, backend_id)` | 该 profile 不可用 + 诊断；发布按钮禁用，主窗口正常 |
| `source_provider` | 枚举/拉取来源文件 | Model | `describe()` 任意；`scan()/fetch()` = `T-worker` | 新增条目、刷新来源 | 是 | `(-priority, source_id)` | 该来源卡禁用 + 诊断，其它来源不受影响 |
| `exporter` | 生成/解析 `sync_map.toml` | Model | `render()/parse()` = `T-worker` | 导出、预览、导入 | 是（`replace` 每 `format_id` 一个生效，`augment` 可多个） | `(-priority, exporter_id)`，内置垫底 `-1000` | `replace` 失败→沿链下一位→最终内置；`augment` 失败→丢该段 + warning |
| `validator` | 追加条目校验规则 | Model | 调用方线程（`T-main`）同步 | 保存、发布前、导出前 | 是 | `(-priority, validator_id)` | 本轮跳过 + warning；`severity="error"` 阻止发布/导出 |
| `ui_page` | 新增导航页 | View | 描述符 + 工厂 = `T-main` | 主窗口构造后、`on_app_ready` 前 | 是 | `(order, page_id)` | 降级为错误占位 + 禁用，不弹崩溃框 |
| `ui_action` | 菜单/按钮动作 | View→Controller | 描述符 + `invoke()` = `T-main` | 启动收集；点击调用 | 是 | `(menu, order, action_id)` | 置灰 + toast 本地化错误 + 诊断 |
| `settings_section` | 声明式设置区 | View | 描述符 / 变更 = `T-main` | 设置页构造、保存设置 | 是（每插件一个） | `(order, section_id)` | 该 section 隐藏 + 诊断，其余正常 |
| `lifecycle` | 就绪/退出钩子（语言与切 profile 走 `EventKind`） | 无 | `T-main` | 见 §7.1 | 否 | 加载顺序 | 跳过 + 计入熔断；`on_shutdown` 超时只记诊断 |

`priority` 来自 manifest（int，`-1000..1000`，默认 0），**数值大者先**；同值按扩展点 id 字典序，保证可复现。

### 2.1 入口

```python
PLUGIN_API_VERSION = 1

class Plugin(Protocol):                      # manifest.entry 指向它的实例
    manifest: PluginManifest
    def activate(self, ctx: PluginContext) -> None: ...    # 唯一注册时机
    def deactivate(self, reason: DeactivateReason) -> None: ...

# DeactivateReason: shutdown | user_disabled | failure | reload
```

`activate()` 在 `T-main`，必须 200 ms 内返回；`register_*` 只在此函数内可用，返回后注册表关闭（再调抛 `RegistrationClosedError`）。**入口对象的构造也在 `T-main`**：`T-load` 只做发现 → 校验 → import，导入完成后回到 `T-main` 才 `construct` + `activate()` + `registered`（§5/§7.1 同文）。

**import 期硬规则**（R-32）：插件模块顶层（含 import 时执行的任何模块级代码）**不得**创建 `QWidget`/`QApplication`/`QPixmap`，不得启动线程或子进程，不得打开 GUI 对话框。import 发生在 `T-load`（非主线程），建控件会在错误线程创建 `QObject`；CI 用 AST 扫描模块层调用，命中即 `quarantined`（诊断码 `plugin.error.import_side_effect`），不进入 `loaded`。

### 2.2 `storage_backend` 与 `source_provider`

```python
class StorageBackendPlugin(Protocol):
    backend_id: str                      # "s3"
    display_name_key: str
    def capabilities(self, profile: BucketProfile) -> StorageCapabilities: ...
    def probe(self, profile: BucketProfile, *, creds: CredentialHandle,
              cancel: CancelToken) -> ProbeResult: ...
    def open(self, profile: BucketProfile, *, creds: CredentialHandle,
             cancel: CancelToken) -> ObjectStorage: ...

class SourceProviderPlugin(Protocol):
    source_id: str                       # "local-files"
    display_name_key: str
    def describe(self) -> SourceDescriptor: ...
    def scan(self, hint: SourceHint, *, cancel: CancelToken) -> ScanResult: ...
    def fetch(self, ref: SourceRef, *, staging_dir: Path,
              cancel: CancelToken, progress: ProgressSink) -> FetchedFile: ...
```

`ObjectStorage` v1 方法集**以 [UPLOAD-PIPELINE.md](UPLOAD-PIPELINE.md) §1 为唯一签名**（逐字一致，冻结前有 `inspect.signature` 快照测试）：`probe() -> StorageCapabilities`、`head_or_none(key)`、`list(prefix="", after=None, limit=1000)`、`put_object(key, src: ByteSource, *, length: int, sha256: Sha256 | None, content_type: str) -> RemoteObjectMeta`、`create_multipart(key, *, content_type: str, checksum: bool) -> str`、`upload_part(key, upload_id, part_number, src: ByteSource, *, length: int, sha256: Sha256 | None) -> RemotePart`、`list_parts(key, upload_id, marker=None) -> PartPage`、`complete(key, upload_id, parts) -> RemoteObjectMeta`、`abort(key, upload_id) -> None`；不支持的能力显式抛 `UnsupportedCapability`。`ByteSource` 是 `open(offset, length)` 的可重复窗口（重试要新句柄），不是文件路径；`key` 与 `upload_id` 分开传，`length` 显式给（端口不猜文件大小）。**`head_or_none` 只做远端 HeadObject（Class B），不查本地 catalog**：是否跳过上传只由 application 读 `objects` 决定，端口不参与“要不要打网络”的判断（R2-13，详见 UPLOAD §1）。

阈值 `single_put_threshold=48 MiB`、`part_size=48 MiB`、`max_parts=10000` **不写进插件**，由 `UploadEngine` 依 `capabilities()` 校验并生成 `PartPlan`；代价是后端自带特殊分片语义时只能拒绝实现（符合“只支持 S3 标准语义”）。

`scan()` 只允许 `stat`/列目录，**不允许哈希**：整文件 `Sha256` 由 `EntryService` 计算并写 `CatalogStore`（`upload.feature` 要求清单 `sha256` 始终是整文件摘要）。文件选择对话框由宿主在 `T-main` 调起，插件不弹窗（否则 `QFileDialog` 会在 `T-worker` 崩）。

### 2.3 `exporter` 与 `validator`

```python
class ExporterPlugin(Protocol):
    exporter_id: str
    format_id: str                       # "sync_map.toml"
    mode: Literal["replace", "augment"]
    def render(self, entries: Sequence[MapEntry], *,
               options: ExportOptions) -> ExportArtifact: ...
    def parse(self, text: str, *, origin: str) -> ParseOutcome: ...

class ValidatorPlugin(Protocol):
    validator_id: str
    def validate(self, entry: MapEntry,
                 ctx: ValidateContext) -> Sequence[ValidationIssue]: ...
```

`replace` 对同一 `format_id` 只有一个生效（排序取第一），失败沿链下一位，最后回退内置 `toml-exporter`；`augment` 全部执行，额外段按排序追加在 `[[files]]` 之后。原子写盘（`tempfile` + `os.replace`）在 `ExportService`，插件只返回文本，因此“失败不破坏上一版文件”不可能被插件破坏。

`validate()` 同步、禁止 I/O/网络/DB，单条 < 10 ms，只能追加 issue，没有 veto。内置规则（空 key、URL key、dest 逃逸、重复启用 dest、非法 sha256）在 `domain/validation.py`，不经插件——否则插件一坏就没人校验。

### 2.4 `ui_page` 与 `ui_action`

```python
class UiPagePlugin(Protocol):
    def page_descriptor(self) -> UiPageDescriptor: ...        # 纯数据
    def create_page(self, host: UiPluginHost) -> object: ...   # 必须是 QWidget

# UiPageDescriptor(page_id, title_key, icon="", order=100, requires_profile=False)

class UiActionPlugin(Protocol):
    def action_descriptors(self) -> Sequence[UiActionDescriptor]: ...
    def invoke(self, action_id: str, host: UiPluginHost,
               selection: SelectionSnapshot) -> None: ...

# UiActionDescriptor(action_id, title_key, menu(entries|upload|sources|settings|tools),
#                    order=100, requires_selection=False)
```

返回类型标 `object` 而非 `QWidget`，让 `plugin_api` 不依赖 Qt；运行时 `isinstance(obj, QWidget)` 为假即降级。`invoke()` 在 `T-main`，100 ms 内返回；长任务只能 `host.run_background(fn, ...)`。`SelectionSnapshot` 是冻结只读快照（`entry_ids`, `job_ids`），不是控件引用。

### 2.5 `settings_section` 与 `lifecycle`

```python
class SettingsSectionPlugin(Protocol):
    def settings_descriptor(self) -> SettingsSectionDescriptor: ...
    def on_settings_changed(self, changed: frozenset[str]) -> None: ...

# SettingField(name, type(bool|int|float|str|enum|duration_s), default, min=None,
#              max=None, choices=(), label_key="", help_key="", advanced=False)
# name 是相对名；实际键 = "plugin.<id>.<name>"

class LifecycleHooks(Protocol):
    def on_loaded(self) -> None: ...
    def on_app_ready(self, host: HostInfo) -> None: ...
    def on_shutdown(self, deadline_ms: int) -> None: ...
```

`on_locale_changed`/`on_profile_changed` **不在这里**：语言切换与切 profile 统一走 `EventKind.LocaleChanged`/`EventKind.ProfileChanged` 订阅，避免事件与钩子双通道各自算熔断。

设置 v1 只允许声明式字段，没有 `create_widget()` 逃生口：代价是复杂设置页做不了，收益是主题、i18n、校验、持久化、脱敏全部可审计（表单由宿主渲染）。

**插件设置值的落点**（ADR-019/020）：`data_dir/plugins/<id>/config.toml` 的 `[settings]` 表，键名就是 `SettingField.name` 相对名（不再拼前缀）；写入前按 `SettingField` 声明做类型/范围/schema 校验，未声明字段拒绝。`plugin.<id>.` 前缀**只用于 UI 分组与 i18n 键空间，不是数据库命名空间**——插件设置不写 `settings` 表、不写 workspace DB、不写 `ui.toml`。宿主保留未知键（作者降级版本后不丢配置），并把坏文件当“全部取默认值 + `plugin.error.settings.corrupt`”，不静默清空。

钩子全部可选（`hasattr` 探测）、全部 `T-main`、全部计入熔断。`on_shutdown` 必须在 `deadline_ms` 内返回：宿主逐个调用、累计超时后不再等待，只记诊断——Python 无法强杀线程，等待只会让关窗卡住。

## 3. manifest 描述符

内置插件用代码里的 `PluginManifest`；外部插件用 `<plugin_dir>/plugin.toml`，解析后转成同一 dataclass。**manifest 不自带自身摘要**：完整性摘要放在同目录的旁车文件 `plugin.sha256`（§4）。

```toml
# plugins/com.example.workshop-source/plugin.toml
[plugin]
id = "com.example.workshop-source"
name = "Steam Workshop Source"
version = "0.1.0"
api_version = 1
min_app_version = "0.1.0"
entry = "workshop_source:plugin"          # module:attribute
capabilities = ["source_provider", "settings_section"]
permissions = ["network"]                 # 独立字段：只做提示与审计，不参与扩展点校验
locales = ["zh-CN", "en-US"]
priority = 0
description = "Browse and pull Workshop collections as map entries."
```

同目录还必须有旁车文件 `plugin.sha256`（覆盖该目录下全部 `.py`，格式见下文）；缺它即 `plugin.error.integrity`，不 import。

| 字段 | 类型 | 必填 | 校验规则 | 失败键 |
|---|---|---|---|---|
| `id` | str | 是 | 反向域名 `^[a-z0-9]+(?:[.-][a-z0-9][a-z0-9-]*)+$`，≥2 段、≤96 字符；禁止前缀 `bucket_publisher`/`sys`/`builtin` | `plugin.error.manifest.bad_id` |
| `name` | str | 是 | 1–64 字符非空 | `plugin.error.manifest.missing_field{field="name"}` |
| `version` | str | 是 | 语义化 `MAJOR.MINOR.PATCH[-pre][+build]` | `plugin.error.manifest.bad_version` |
| `api_version` | int | 是 | `1 <= api_version <= PLUGIN_API_VERSION` | `plugin.error.manifest.api_too_new` / `api_too_old` |
| `min_app_version` | str | 是 | 语义化；低于宿主版本则拒绝 | `plugin.error.app_too_old` |
| `entry` | str | 是 | `module:attr`；`module` 不得以 `bucket_publisher` 开头（防冒充内置） | `plugin.error.manifest.entry_missing{module}` |
| `capabilities` | list[str] | 是 | 每项 ∈ `KNOWN_CAPABILITIES` 且**与扩展点一一对应**；空列表 = 无扩展 | `plugin.error.manifest.unknown_capability{cap}` |
| `permissions` | list[str] | 是 | 每项 ∈ `{network}`；空列表 = 无额外权限。**不参与扩展点校验**，只用于插件页提示与审计 | `plugin.error.manifest.unknown_permission{perm}` |
| `locales` | list[str] | 否 | BCP-47，且能回退到 zh-CN | `plugin.error.manifest.bad_locale` |
| `priority` | int | 否 | `-1000..1000`，默认 0 | `plugin.error.manifest.bad_priority` |
| `description` / `description_key` | str | 否 | ≤512 字符；有 key 时优先语言包；key 必须以 `plugin.<id>.` 开头 | `plugin.error.manifest.bad_key` |

校验顺序固定：**先读 manifest → 校验 manifest → 校验 `plugin.sha256` → 通过后才 import**。这不构成安全边界（插件终究是任意代码），但把“写错 manifest”“文件被误改/半更新”的插件挡在 import 之前，减少启动期副作用。`capabilities` 与扩展点一一对应：声明了却没注册 → `plugin.error.contract_mismatch{point}`；注册了却没声明 → `activate()` 期间立即抛 `ContractMismatch`。`permissions` 不参与这套校验（`network` 没有对应扩展点，也不该有）。

**摘要覆盖集、生成者与判定**（R-01/R2-01，P3）：
- 格式：`plugin.sha256` 每行 `sha256  <相对路径>`——**两个空格分隔**（与 `sha256sum` 的输出逐字相同），路径相对 `<plugin_dir>`、正斜杠、按字典序排序。**覆盖 `<plugin_dir>/**/*.py` 全部文件**，排除 `plugin.toml`、`plugin.sha256` 与 `__pycache__/`；`.py` 之外的资源不参与。
- **生成者是插件作者，随包提供**：宿主不在安装期计算/记录摘要，**没有首次信任（TOFU）**，也没有“安装插件”动作。宿主只提供同一条命令的两个用途：`python -m bucket_publisher.plugins.hash_plugin <dir>` 生成/覆盖 `plugin.sha256`；加 `--check` 只校验不写。

  ```text
  # 作者侧（等价于 shell 的 sha256sum 写法；GNU find，-printf '%P' 去掉 ./ 前缀）：
  cd <plugin_dir>
  find . -name '*.py' -not -path '*/__pycache__/*' -printf '%P\n' \
    | LC_ALL=C sort | xargs sha256sum > plugin.sha256

  # 宿主提供同一条命令（推荐，跨平台、排序规则与加载器一致）：
  python -m bucket_publisher.plugins.hash_plugin <plugin_dir>           # 生成/覆盖
  python -m bucket_publisher.plugins.hash_plugin <plugin_dir> --check    # 只校验，退出码非 0 即失败
  ```

  示例内容（每行 = 64 位小写 hex + **两个空格** + 相对路径）：`d2a4…9f  __init__.py`、`7c1e…04  workshop_source.py`。
- 判定：加载器在 import **之前**逐文件重算并比对；**缺 `plugin.sha256` / 登记的文件在磁盘上缺失 / 多出未登记的 `.py` / 任一摘要不符** → `plugin.error.integrity` + `quarantined`，本次运行不 import。没有“首次发现先记录、以后比对”的路径——首次发现缺文件同样拒绝，作者必须随包提供（R2-01）。
- 语义：只防**误改与半更新**（漏拷文件、编辑后忘更新、更新到一半崩溃），**不防恶意替换，不是签名**；安装插件仍等于允许其以当前用户身份运行任意代码（§9.1）。
- `entry points` 安装的插件没有 `plugin.toml`/`plugin.sha256`：仅开发态，不做摘要，插件页来源标 `dev`。

## 4. 发现与加载

```text
                 同 id 冲突时序号小者胜（输者 quarantined）
 ┌ 1. builtin ──────────────────────────────────────────────────────┐
 │ bucket_publisher/plugins/builtin/BUILTIN_PLUGINS: tuple[Spec,...] │
 │ 代码内静态注册，随 exe 冻结；onefile 下必须可用                    │
 ├ 2. on-disk ──────────────────────────────────────────────────────┤
 │ $BSP_PLUGIN_PATH 各根（os.pathsep 分隔，先出现者胜）               │
 │ <exe_dir>/plugins/<id>/plugin.toml + plugin.sha256                 │
 │ exe_dir = Path(sys.executable).resolve().parent（paths.py 单点）    │
 ├ 3. entry points ─────────────────────────────────────────────────┤
 │ importlib.metadata, group="bucket_publisher.plugins"（开发态）     │
 └──────────────────────────────────────────────────────────────────┘
```

| 路径 | 存放 | 加载方式 | 适用 | 备注 |
|---|---|---|---|---|
| builtin | 源码 `plugins/builtin/<name>/` | 静态元组 + 显式 `import` | 发布态必须可用 | 不用 `pkgutil.iter_modules`：onefile 只有 `FrozenImporter`，无目录可扫 |
| on-disk | `<exe_dir>/plugins/<id>/`（`paths.py` 计算） | 读 `plugin.toml` → 校验 manifest → 校验 `plugin.sha256` → 建 `bsp_plugin_<id>` 包对象（`__path__=[plugin_dir]`）→ `spec_from_file_location(f"bsp_plugin_<id>.{entry_mod}", path)` 载 entry，兄弟模块走相对导入 | 发布态第三方 | 用户可写可替换；`.py` 目录，不冻结；**不改 `sys.path`** |
| entry point | 已安装发行版 | `importlib.metadata` 发现后 `entry.load()` | 仅开发态（无 manifest、无摘要，UI 标 `dev`） | 冻结进 exe 的发行版没有 dist-info，天然不可用 |

**加载步骤（顺序固定，任一步失败即后续步骤不再执行）**：
0. 读 `data_dir/plugins/state.toml`：`enabled=false` 的 `id` 直接跳过（**不校验摘要、不 import**，状态记 `quarantined` 且 `reason="user_disabled"`）；文件缺失 = 无禁用记录，文件坏 = 全部保守禁用（§4 末段）；
1. 读 `<plugin_dir>/plugin.toml` → 校验 manifest（§3）；
2. 校验 `<plugin_dir>/plugin.sha256`（覆盖集、缺失、多出 `.py`、摘要不符，§3）；
3. **先建包对象，再载 entry**（R2-03）：`pkg = types.ModuleType(f"bsp_plugin_{id}")`、`pkg.__path__ = [str(plugin_dir)]`、`pkg.__package__ = f"bsp_plugin_{id}"`，写入 `sys.modules[f"bsp_plugin_{id}"]`；然后用 `importlib.util.spec_from_file_location(f"bsp_plugin_{id}.{entry_mod}", plugin_dir / f"{entry_mod}.py")` 载入 entry（`module_from_spec` + `exec_module`），兄弟模块按需以 `bsp_plugin_<id>.<兄弟模块>` 名登记；
4. 全部 import 成功 → `loaded`；回到 `T-main` 构造入口对象并 `activate()`。

第 3 步是硬要求（R-17/R2-03）：**先有 `bsp_plugin_<id>` 包对象（`__path__=[plugin_dir]`）再载 entry**，多文件插件才能用**相对导入**——插件内部一律写 `from . import helpers` / `from .helpers import x`；**不支持** `import helpers` 这种绝对导入（宿主**不改 `sys.path`**，也不做任何插件目录注入）。不建包对象时两种写法都会失败：`from . import helpers` 找不到父包，`import helpers` 找不到模块。也**不**用 `sys.path` 追加 + `import_module("plugin")`：那会让所有插件的同名模块互相串用（Python 按模块名缓存，第二个插件拿到第一个的模块对象），onefile 下 `FrozenImporter` 还会命中主程序同名模块。命名空间前缀固定 `bsp_plugin_<id>.`；`plugin.sha256` 覆盖目录下**全部** `.py`（含兄弟模块），与“多文件插件是一等形态”一致。

**id 冲突**：不静默覆盖、不合并 capabilities。低优先级进 `quarantined`，诊断 `plugin.error.manifest.duplicate_id` 附两个来源路径与版本。理由：内置 `s3-storage` 被同名插件顶替会让 `upload.feature` 的行为不可复现；合并 capabilities 会让“声明即事实”失效。

**禁用列表持久化（ADR-020，插件的唯一状态落点）**：`data_dir/plugins/state.toml`，TOML，宿主独占（`plugins/state_store.py`：`mkstemp(同目录) → fsync → os.replace`，绝不原地 truncate）。

```toml
# data_dir/plugins/state.toml —— 插件元数据，与 workspace DB 完全隔离
# 注意：这是 data_dir 下的宿主状态，不是 <exe_dir>/plugins/<id>/ 里的插件代码目录

[[plugin]]
id = "com.example.workshop-source"
enabled = false
reason = "crash"            # crash | integrity | manifest | import | user_disabled | ok
failure_count = 5
last_error = "plugin.error.handler_raised"   # i18n 键（稳定英文，可 grep），不是堆栈
updated_at = 1735689600000  # UTC epoch 毫秒
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | str | 与 manifest `id` 一致；文件内唯一 |
| `enabled` | bool | `false` = 下次启动不 import |
| `reason` | enum | `crash`/`integrity`/`manifest`/`import`/`user_disabled`/`ok`，决定能否免重启手动启用（§5） |
| `failure_count` | int | 熔断计数；手动启用时清零 |
| `last_error` | str | 最近诊断 `code`（i18n 键），**不含 traceback、不含 secret** |
| `updated_at` | int | UTC epoch 毫秒 |

要点：
- **不进数据库**：工作区库里没有任何插件表（ADR-020）；`data_dir/plugins/` 与工作区库互不引用，所以删掉/损坏工作区库不影响禁用状态，反过来也不影响。
- **不写 `<exe_dir>/plugins/<id>/`**：代码目录是作者交付物（含 `plugin.toml` + `plugin.sha256`），宿主永不写；状态与设置在 `data_dir/plugins/`。
- **语法坏就保守**：解析失败 → 全部插件按 `enabled=false` 启动 + `plugin.error.state_corrupt` 诊断，不猜“大概是启用的”。
- **旧稿的 `plugins.state.json` 降级快照作废**：当初是为了“catalog 打不开时还能读禁用状态”，而 `state.toml` 本身就不依赖 catalog，降级路径不再需要。
- 禁用立即生效于**下次启动**；运行中只有 `activated → deactivated`。按钮旁必须写“重启后生效”。

## 5. 生命周期状态机

```text
discovered ──读 manifest（不 import）──► validated ──失败──► quarantined
                                            │ 通过（manifest + plugin.sha256）
                                            ▼
loaded（import 成功；入口对象未构造、未注册）
                                            │ [T-main] 构造入口对象 → activate(注册)
                                            ▼
                      registered（register_* 完成、注册表关闭）
                                            │
                                            ▼
activated ──异常/超时熔断/用户禁用──► deactivated（本次运行不再激活）
   │                                      │
   └──关窗／重启后按禁用列表───────────────┴──► [*] 进程退出
```

| 转移 | 触发 | 执行者 | 可恢复 |
|---|---|---|---|
| `discovered → validated` | 读到 manifest + `plugin.sha256` 比对通过 | 加载器 `T-load` | — |
| `validated → loaded` | import 成功（入口对象尚未构造） | 加载器 `T-load` | 否，本次运行放弃 |
| `loaded → registered` | 构造入口对象 + `activate(ctx)` 成功返回 | `T-main`（加载器交接） | 否 |
| `registered → activated` | `on_app_ready` 后统一激活 | `PluginRegistry`（`T-main`） | — |
| `activated → deactivated` | 关窗 / 用户禁用 / 熔断 | 宿主 | 运行时熔断：诊断页手动启用（清零计数、不重启）；用户禁用：**重启后生效** |
| `* → quarantined` | 任一阶段异常 | 宿主 | 运行期熔断可手动启用；加载期失败（manifest / import / integrity）必须重启 |

**Python 无法真正 unload 模块**：`importlib` 不能安全回收模块对象（其他插件可能持引用、类身份会分裂、插件可能已 import 了 boto3）。强行 `del sys.modules[name]` 会造出两份同名类，`isinstance` 随即失效——MVC 层的类型检查开始随机崩。

所以契约只有一条：**“卸载” = 本次运行禁用 + 写禁用列表 + 下次启动不 import**。改插件代码同样需要重启；开发态用 `RELOAD` 原因走“标记 + 重启”，不做热重载。

## 6. 注册表窄接口

`activate(registry: PluginContext)` 收到的是**唯一**对象，没有第二个入口。

| 能给 | 类型 | 说明 |
|---|---|---|
| `plugin_id` / `app_version` / `api_version` | `str` / `str` / `int` | 只读 |
| `log` | `PluginLogger` | `info(event_key, **fields)`；输出前强制 `redact` |
| `i18n` | `Translator` 门面 | `tr(key, default, **params)`，键空间固定 `plugin.<id>.`；与主程序同一条查找链，没有第二套 `PluginI18n` |
| `settings` | `PluginSettings` | `get/set`；只接受 `settings_descriptor()` 声明过的字段，落 `data_dir/plugins/<id>/config.toml` 的 `[settings]`，写入前按声明校验类型/范围；**永不写 workspace DB** |
| `events` | `PluginEvents` | `subscribe(kind, handler)`；kind ∈ `EventKind` 或自有 `plugin.<id>.*` |
| `redact` / `clock` / `paths` | 见 §9 | `paths` 给 `data_dir`、`cache_dir`、只读 `plugin_dir` |
| `register_*` | 8 个方法 | 按 manifest capabilities 白名单校验 |

| 拿不到 | 理由 | 执行手段 |
|---|---|---|
| `QApplication` / 主窗口 / 现有 `QWidget` | 改控件树会让主题、无障碍、i18n 不可验证 | 注册表不暴露 + AST 扫描 |
| `QAbstractItemModel` | 直接改模型 = 绕过 `EntryService` 状态机 | 只给 `SelectionSnapshot` |
| `CatalogStore` / `sqlite3.Connection` | 写坏目录会让跳过判断失真；插件元数据本来就不在库里（ADR-020） | `ports` 无可注入入口；import-linter + AST 双重拒绝 `import sqlite3` |
| 宿主业务配置（`config.toml`）全表 | 业务配置是宿主的，插件改它等于越权改并发/分片/当前 profile | `PluginSettings` 只包自己的 `plugins/<id>/config.toml` |
| `CredentialSource` | 凭据按 profile 作用域发，由宿主解析后以参数传入 | `plugin_api` 不 export |
| 共享 `boto3` Session/client | client 线程安全边界不清，共享会串配置 | 插件自建 client |
| 自建线程/进程、`atexit`、`sys.exit` | 宿主无法管理生命周期，关窗会被卡死 | 唯一并发入口 `host.run_background` |
| 任意事件 `publish` | 只允许 `plugin.<id>.*` 与 `PluginDiagnostic` | `PluginEvents.publish` 校验前缀 |
| `os.environ` 里的 secret | 契约要求走 host | AST 扫描命中敏感名 → 拒绝激活 |

最后一条要诚实：这是**契约约束**，不是安全边界（插件能 `import os`）。它的价值是让“怎么拿凭据”只有一个正确答案，且能在评审时被机械检查。

**不可协商的两条**（写进 §16 裁决、ADR-019/020，不随版本重开讨论）：

1. **插件永远不能 `import sqlite3`**（也不经任何间接通道拿连接/游标）。工作区库只放实体，写它会让跳过判断、状态机与导出闸门同时失真；manifest 声明不了这项权限，`PluginContext` 也不暴露。执行手段：`pyproject.toml` 的 import-linter 契约把 `sqlite3` 放进 `plugins` 的 `forbidden_modules`，再加一条 AST 扫描（命中即拒绝激活，`plugin.error.contract_mismatch`）。
2. **插件也不能要求宿主把插件元数据存进 workspace DB**：启用状态、`failure_count`、`last_error`、设置值一律在 `data_dir/plugins/`（`state.toml` + `<id>/config.toml`）。理由：插件目录可以整块删除/替换，把它的状态放进权威实体库会让“插件坏了”升级成“库坏了”，还会让库迁移为插件让路。任何“能不能加个表存插件 X 的 Y”的需求，答案是加文件，不是加表。

## 7. 事件与钩子

| 事件 | 载荷（权威定义见 [DOMAIN-MODEL.md](DOMAIN-MODEL.md) §9） | 投递线程 | 订阅者 | 节流 |
|---|---|---|---|---|
| `EntryChanged` | `entry_id, profile_id, change(created/updated/deleted/status), fields, revision, at` | `T-main` | 任意插件 | 不节流 |
| `JobProgress` | `job_id, entry_id, key, uploaded_bytes, total_bytes, part_states, bytes_per_sec, class_a_estimate` | `T-main` | 任意插件 | 合并到 10 Hz |
| `JobFinished` | `job_id, entry_ids, outcome(succeeded/failed/canceled), error_code, error_detail, class_a_estimate` | `T-main` | 任意插件 | 不节流 |
| `LocaleChanged` / `ProfileChanged` | `locale` / `profile_id` | `T-main` | 任意插件 | 不节流 |
| `PluginDiagnostic` | 见 §13 | `T-main` | **只有宿主** | 同 `code+plugin_id` 1 s 内合并 |

**全部异步投递（queued）**：`T-worker` 发出的事件先进 `EventBus` 的线程安全队列，由 `T-main` 上的 `EventPump(QObject)` 用 `QTimer(50ms)` 泵出并派发（[ARCHITECTURE.md](ARCHITECTURE.md) §6 执行体表）。`ProgressSink` 只是 `UploadEngine` 的回调签名，由 application 适配到 `EventBus.publish`，**不是第二条总线**。理由：`JobProgress` 天然来自 worker，在 `T-worker` 跑 handler 会拖慢分片；在 UI 线程跑则要求 handler 必须短小（§7.2）。`JobFinished.entry_ids` 是列表，因为一个上传服务多个共享同 key 的条目（R-11）。

**handler 的线程与异常保证**：插件 handler 一律在 `T-main` 执行，且**全部经 `guarded()` 包装**——异常被吞掉、写 `plugin.error.handler_raised` 诊断、计入熔断，绝不 re-raise 回 Qt 事件循环（Qt 槽漏异常会走 `qFatal`，等于关窗）。这条对同步调用面同样成立。

**失败原因的唯一结构化出口是 `JobFinished`**：`JobFinished.error_code`/`error_detail` 是插件判断“这次为什么失败”的全部依据。工作区库里**没有** `entries.last_error` 这样的列，插件也不能去查库补错误信息；进程重启后历史失败原因只在 `data_dir/logs/publisher.log`（宿主诊断页给入口）。需要长期留存失败信息的插件应自己写文件到 `data_dir/plugins/<id>/`（仍受 §9.3 的 secret 禁令约束），不要试图让宿主加表。

**同步调用面**只有：`validator.validate`、`exporter.render/parse`、`storage_backend.*`、`settings.on_settings_changed`、`ui_page.create_page`、`ui_action.invoke`——它们不是事件，调用方需要返回值或顺序保证。

### 7.1 钩子顺序

生命周期顺序与 [ARCHITECTURE.md](ARCHITECTURE.md) §5.1 **同文**（R2-06：同顺序、同语义，两份文档不得各写一套）：

```text
T-load:  并行 discover → validate manifest → validate plugin.sha256 → import
         （builtin → BSP_PLUGIN_PATH → exe_dir/plugins → entry-point 发现顺序不变）
主窗口:  先构造并 show() 外壳占位：五个页面为空/加载态，rail 与 chrome 可用，不阻塞启动
T-main:  构造入口对象 → activate(注册) → on_loaded（按加载顺序）→ 收集页面/动作描述符
         → on_app_ready(host) → EventKind.ProfileChanged(初始 profile)
运行期:  EventKind.LocaleChanged / EventKind.ProfileChanged（切桶、改 endpoint）走事件订阅
关窗:    deactivate(SHUTDOWN) → on_shutdown(deadline_ms) → 退出
```

即：**主窗口外壳先显示占位，插件 `activate` 之后才填充页面/动作**。`T-load` 在后台并行跑发现/校验/import，`T-main` 只做构造、注册、页面/动作收集，然后 `on_app_ready`；`ui_page` 描述符在 `on_loaded` 之后、`on_app_ready` 之前收集，因此 `create_page()` 时主窗口已存在（外壳已 show），插件页可以正常挂载。旧稿的串行描述（窗口与插件加载谁先谁后）作废，以本段与 ARCH §5.1 为唯一口径。

`ProfileChanged` 必须先于该 profile 的任何上传任务；`publish.feature` 的“发布中切换桶要阻止”由 `SettingsController` 拦截，插件只被告知结果。语言切换同样只发 `LocaleChanged`，不再有 `on_locale_changed` 钩子（避免事件与钩子双通道）。

### 7.2 预算、熔断、重入

- **目标 < 50 ms**；`> 200 ms` 记 `plugin.error.handler_budget{scope, ms}` warning。
- **连续 3 次超时 或 连续 5 次异常** → `quarantined`：本次运行禁用 + 写 `data_dir/plugins/state.toml` 的 `reason="crash"`（不写 DB）。**运行时熔断可由用户在诊断页手动启用，启用即清零 `failure_count`、不重启**；加载期失败（manifest / import / `plugin.sha256`）不走这条路，必须重启（§5）。
- 熔断按**插件**计数而非按 handler：一个插件两个 handler 交替失败也触发，共同点是“作者的代码在这台机器上不工作”。
- **重入保护**（R-03）：每个插件一把非重入 `threading.Lock` + `_in_flight: set[tuple[plugin_id, EventKind]]`。理由：所有事件都在 `T-main` 派发，`RLock.acquire(blocking=False)` 对**已持有该锁的同一线程**必然成功，等于没有保护；而“在 `EntryChanged` 里改条目”正是同线程重入。规则：同一线程、同一 kind 已在途 → 直接丢弃并计数 `plugin.error.event_reentry`（不排队、不延迟）。
- **并发调用是契约明写的常态**（R2-02）：**同一个插件对象可能被并发调用**，宿主**不按 `plugin_id` 串行化**。上线是 `max_parts_in_flight` 路 `T-worker`（默认 4，可配 2/4/6/8）＋ `T-main` 的事件/同步回调；`_in_flight` 只拦“同线程同 kind 重入”，**不拦跨 kind、跨线程**。因此插件必须自己保证线程安全：共享可变状态自加锁（或只用局部变量/不可变快照），不得假定“上一次回调已经返回”。反过来，插件**不得**在回调里阻塞等待另一条回调（会与 worker 互等），也不得自建线程。

回调线程表（逐项写死，与 §2 表同源；“并发”列 = 同一插件对象可能同时在跑的调用数）：

| 回调 | 线程 | 并发 | 备注 |
|---|---|---|---|
| `EntryChanged` / `JobProgress` / `JobFinished` / `LocaleChanged` / `ProfileChanged` | `T-main`（`EventPump`） | 1（事件串行派发） | 但可与下列 `T-worker` 回调**同时**发生 |
| `lifecycle.on_loaded` / `on_app_ready` / `on_shutdown` | `T-main` | 1 | 各一次（`on_app_ready` 在页面/动作收集之后） |
| `ui_page.page_descriptor` / `create_page`、`ui_action.*`、`settings_section.*` | `T-main` | 1 | 与事件同线程，但同样可能与 worker 回调并发 |
| `validator.validate` | 调用方线程（`T-main`）同步 | 1 | 单条 < 10 ms，禁止 I/O |
| `exporter.render` / `parse` | `T-worker` | 1（导出串行） | 与上传并行时同一插件仍可能被两边进入 |
| `storage_backend.capabilities` | 任意（调用线程） | 可达 4 | 只读，必须无共享写 |
| `storage_backend.probe` / `open` 及返回的 `ObjectStorage` 方法 | `T-worker` | **最多 `max_parts_in_flight` 路** | `put_object`/`upload_part`/`list_parts`/`complete` 可同时在跑；client 由插件按线程自理（§9.2 不共享宿主 client） |
| `source_provider.scan` / `fetch` | `T-worker` | 可达 4 | 多个来源可并行 |

对应验收 fixture：`concurrent_calls`（§15.1）——同一插件对象在 `probe()` 与一个事件 handler 里**同时**进入，断言插件侧共享状态不损坏、宿主不串行化、两条调用都拿到结果。

### 7.3 异常隔离调用约定

```python
def _invoke(plugin, kind, scope, fn, *args, **kwargs):
    key = (plugin.id, kind)                    # kind: EventKind 或同步 scope
    with plugin.lock:                          # threading.Lock，非重入
        if key in plugin._in_flight:           # 同线程同 kind 在途 = 重入
            diag.emit(plugin.id, "warning", "plugin.error.event_reentry", scope=scope)
            breaker.record_reentry(plugin.id, scope)
            return None
        plugin._in_flight.add(key)
    started = monotonic()
    try:
        return fn(*args, **kwargs)
    except (KeyboardInterrupt, SystemExit):
        raise                                  # 不吞进程级信号
    except BaseException as exc:               # 插件 bug 一律不逃出去
        breaker.record_failure(plugin.id, scope, exc)
        diag.emit(plugin.id, "error", "plugin.error.handler_raised",
                  scope=scope, exc=type(exc).__name__, detail=redact(str(exc)))
        return None
    finally:                                   # > 0.2 s 记超时并计入熔断
        plugin._in_flight.discard(key)
        breaker.record_elapsed(plugin.id, scope, monotonic() - started)
```

`EventPump` 对每个事件 handler 都调用 `_invoke`；`guarded()` 是它在 UI 扩展点侧的同一实现别名。返回值一律可空：调用方（`UploadEngine`、`ExportService`、`ui/plugin_host.py`）必须定义“没有结果”时的行为，即 §2 表的失败后果列。

## 8. 版本兼容

- `PLUGIN_API_VERSION = 1` 是整数，不是范围字符串。
- 接受规则：`1 <= plugin.api_version <= PLUGIN_API_VERSION`。v1 只接受 `1`：`0` 拒绝（`api_too_old`），`2+` 拒绝（`api_too_new`）。两个方向都 **fail closed**：不加载、不部分注册、不猜测降级。
- 未来规则先写死：v2 面世时接受 `PLUGIN_API_VERSION - 1`，再下一个主版本移除。一个 API 版本至少活两个主版本，移除必须走新文档而不是“到时候再说”。
- **未知 capability 拒绝加载**，不忽略：静默忽略会让作者以为 UI 页存在、能力成立，行为与预期不同且无法诊断；拒绝时诊断必须点名是哪个 capability。
- 语义化比较不引入 `packaging`（3.11 无标准库实现，且增加 exe 体积与 PyInstaller 依赖面）：

```python
def version_tuple(v: str) -> tuple[int, int, int]:
    parts = v.split("+", 1)[0].split("-", 1)[0].split(".")   # 忽略 build / prerelease
    if not 1 <= len(parts) <= 3 or not all(p.isdigit() for p in parts):
        raise ManifestError("plugin.error.manifest.bad_version", value=v)
    return tuple(int(p) for p in (parts + ["0", "0"])[:3])   # → (major, minor, patch)

if version_tuple(plugin.min_app_version) > version_tuple(APP_VERSION):
    raise ManifestError("plugin.error.app_too_old",
                        need=plugin.min_app_version, have=APP_VERSION)
```

- 废弃流程：标 `deprecated`（诊断 warning + 插件页徽标）→ 跨一个 minor → 从协议与 `KNOWN_CAPABILITIES` 移除，旧插件届时以 `unknown_capability` / `contract_mismatch` fail closed。代价：移除是破坏性的，必须提前一整个 minor 通知；收益：不出现“半支持”的协议分支。

## 9. 信任与凭据边界

### 9.1 安全立场（原样写进用户文档）

**安装插件 = 允许其以当前用户身份运行任意代码。** v1 没有沙箱、没有权限降级、没有签名验证。宿主承诺的是**失败隔离**（一个插件抛异常不拖垮主窗口、不中断上传），不是**安全隔离**。因此插件页必须显示来源路径与 `plugin.sha256` 的摘要，`plugins/` 目录权限与 `.env` 同级提示。声明了 `permissions = ["network"]` 的插件，插件页额外标注“会访问网络”，但**不拦截**（P4：没有对应扩展点，也不该有）。

### 9.2 凭据只按 profile 作用域发

`PluginContext` **没有**凭据字段，`CredentialSource` 不对插件开放。`ConnectionProbeService` / `UploadEngine` 向 `CredentialSource` 解析出 `CredentialHandle(profile_id, access_key_id, secret_access_key, session_token, issued_at, ttl_s)`，作为**参数**传给 `probe()` / `open()`。`CredentialHandle.__repr__`/`__str__` 恒为 `CredentialHandle(profile=dev:redacted)`；插件不得缓存超过一次操作，不得写进任何持久化结构、日志或条目字段。禁止插件读 `os.environ` 里的 `BUCKET_*`：AST 扫描命中即拒绝激活，`plugin.error.credential_bypass`。

### 9.3 插件不得持久化 secret

`ctx.settings` 三道闸：字段名匹配 `(?i)(secret|token|password|passwd|credential|private_key|access_key)` → 声明阶段拒绝（`plugin.error.settings.secret_field`）；写入值 > 4 KiB 或含本次已知 secret 明文 → 拒绝（`plugin.error.secret_store_rejected`）；所有写入落盘前过 `redact`。落点是 `data_dir/plugins/<id>/config.toml`（原子替换），**不落 workspace DB、不落 `config.toml`、不落 `ui.toml`**；插件不得自己 `open(...,'w')` 这个文件（与宿主互相踩写），只能经 `ctx.settings`。

### 9.4 `redact()` 约定

```python
def redact(text: str) -> str:
    """幂等；占位符固定 "***"；不抛异常；bytes 先按 utf-8 近似解码。"""
    # 1) KnownSecretRegistry：本次运行出现过的 secret 明文精确匹配（最长优先）
    # 2) Authorization / Cookie / X-Amz-Security-Token 头部值
    # 3) URL query: X-Amz-Signature / X-Amz-Credential / X-Amz-Security-Token
    # 4) (?i)((?:secret|token|password|access[_-]?key)[^=:\s]*)[=:]\s*\S+
    # 5) 超长 base64/hex（>= 40 字符且高熵）→ "***"
```

统一执行点：`ctx.log`、`PluginDiagnostic.detail`（落盘前）、`sync_map.toml` 导出前断言（清单只有 `key/dest/sync/sha256`，命中即说明插件把 secret 写进了 key/dest）。日志、诊断、导出都不允许出现 secret（`distribution.feature` 的“密钥不回显”）。

## 10. 插件 i18n

- 插件文本走**同一个** `Translator`，没有独立的 `PluginI18n` 层、没有第二套键空间：`ctx.i18n.tr(key, default, **params)` 等价于宿主的 `Translator.tr`，加载时把相对键 `page.title` 拼成 `plugin.<id>.page.title`。
- 语言包路径 `<plugin_dir>/locales/<lang>.json`（内置插件随 exe 用 `--collect-data` 收集）；文件内用**相对键**，加载器自动加前缀；格式 JSON UTF-8、扁平点分键、值仅 `str`、`{name}` 占位。
- 合并顺序（先者胜，被遮蔽记 `plugin.warn.i18n_shadowed`）：主程序 zh-CN 基底 → 主程序当前 lang → 插件 zh-CN → 插件当前 lang。插件**不能覆盖**主程序键。
- **查找链与主程序完全一致**（R-05）：当前语言 → zh-CN → 调用方给的 `default` 文本 → “—”；**永不显示键名**。插件作者必须为每个键给 `default`，缺键计入宿主 `missing_keys()`（`plugin.<id>.` 命名空间单独统计）。
- 切换语言：宿主 `retranslateUi` 重建页面/动作标题，并通过 `EventKind.LocaleChanged` 通知插件；**不调用 `on_locale_changed`**（该钩子已删除）。
- 不用 Qt `.qm` 做业务文案：插件运行时加载，不该要求 `pyside6-lrelease` 流程；`.qm` 只给 Qt 内建控件。

## 11. UI 扩展的消费方式

```text
manifest.capabilities ─► PluginRegistry ─► ui/plugin_host.py ─► QStackedWidget / QMenu
                                               │
                                page_descriptor()  ← T-main，< 1 ms，纯数据
                                create_page(host)  ← T-main，异常/None/非 QWidget = 降级
                                               │
                           settings_section ─► 宿主渲染表单（插件不建控件）
```

- 插件只交**描述符 + 工厂**，控件由 `ui/plugin_host.py` 在 `T-main` 构建、挂载、销毁；插件拿不到主窗口。
- `UiPluginHost`（`plugin_api.py` 里的 Protocol）由 `ui/plugin_host.py: PluginUiHost` **唯一实现**（不建两份，也不叫 `PluginUiContext`）。成员与 [UI-LAYER.md](UI-LAYER.md) §11 逐项一致：`tokens`（主题 token）、`themeChanged` 信号、`tr(key, default, **params)`、`current_locale`、`snapshot() -> UiSnapshot` + `stateChanged`、`selection() -> SelectionSnapshot`、`run_background(fn, *, on_success, on_error, name) -> CancelToken`、`notify(level, key, **params)`、`open_workspace_dir()`、`diagnostic(code, **fields)`、`style_namespace`（`plugin_<id 的 . 和 - 换 _>`）。`snapshot()`/`stateChanged`/`notify()` 是插件页拿数据与提示的**唯一**通道，缺了它们插件页只能做静态面板。
- 降级：`page_descriptor()` 抛异常 → 页面不出现；`create_page()` 抛异常 / 返回 `None` / 返回非 `QWidget` → 该页替换为内置错误占位（标题 + 诊断码 + 重试按钮）并禁用，**不弹崩溃对话框**；`invoke()` 抛异常 → `toast` 本地化错误 + 诊断。
- 禁止：`app.setStyleSheet`、改 `QApplication` 全局、`findChild` 主窗口控件、设顶层 `Qt.WindowType`、注册全局快捷键、直接连宿主模型。理由：主题 token、无障碍名、i18n 的可验证性依赖单一 QSS 与单一窗口树（`prototype/README.md` §5）。

## 12. 打包影响

| 形态 | 位置 | 加载 | 冻结 | 关键约束 |
|---|---|---|---|---|
| 内置插件 | 源码 `plugins/builtin/<name>/` | `BUILTIN_PLUGINS` 静态元组 + 显式 import | 是，随 exe | 必须 `--collect-submodules bucket_publisher.plugins.builtin`；`hiddenimports` 与元组**逐项一致**（契约测试断言） |
| 外部插件（发布态） | `<exe_dir>/plugins/<id>/`（`paths.py` 单点） | `plugin.toml` → `plugin.sha256` → `spec_from_file_location` 逐模块 import | 否，按 `.py` 目录 | 不打包进 onefile；不做字节码冻结；不改 `sys.path` |
| 外部插件（开发态） | `pip install -e` 的发行版 | entry points | 否 | 无 manifest/摘要，插件页标 `dev`，不进发布包 |
| 插件状态与设置（**宿主写**） | `data_dir/plugins/state.toml` + `data_dir/plugins/<id>/config.toml` | 宿主 `state_store.py` / `PluginSettings`，原子替换 | 否 | **与代码目录分离**：删代码目录 ≠ 丢状态；删 `data_dir/plugins/` ≠ 丢实体；两者都不进 onefile、不进 `_MEIPASS` |

- **两个 `plugins` 目录别混**：`<exe_dir>/plugins/<id>/` 是代码（作者交付，含 `plugin.toml` + `plugin.sha256`，用户可整目录替换，宿主永不写）；`<data_dir>/plugins/` 是宿主状态与设置（`state.toml` + `<id>/config.toml`）。同一 `id` 在两处对应同一个插件，但生命周期不同：卸载插件 = 删代码目录，禁用插件 = 写 `state.toml` 的 `enabled=false`。

- 内置插件**不得**用 `pkgutil.iter_modules`/`Path.glob` 动态扫描：onefile 下只有 `FrozenImporter`，源码目录不存在，扫描结果恒为空。
- 外部插件目录**不能**放进 `_MEIPASS`：onefile 每次启动解压到临时目录、退出即删，写在那里等于“装上就没了”。`_MEIPASS` 只承载随 exe 发布的资源（`.qm`、图标）；用户插件在 `<exe_dir>/plugins/<id>/`。
- 用 `.py` 目录而非 `.pyc`/zip：冻结的解释器与用户机器 CPython 版本可能不同，magic number 不匹配的 `.pyc` 会被拒载且几乎无法诊断。加载时先建 `bsp_plugin_<id>` 包对象（`__path__=[plugin_dir]`、写入 `sys.modules`），再用 `spec_from_file_location(f"bsp_plugin_<id>.{entry_mod}", path)` 载 entry，**不改 `sys.path`**；同名模块按 `bsp_plugin_<id>.` 前缀天然隔离。多文件插件**只能用相对导入**（`from . import helpers`），绝对导入 `import helpers` 不支持；模块内非法/失败的 import 记 `plugin.error.import_failed`，不进入 `loaded`。
- 插件自带依赖策略：插件**不得** import 自己版本的 `boto3`/`botocore`（与宿主版本冲突会让异常类型与客户端行为分裂）；需要 SDK 的插件用宿主经 `ctx` 注入的端口能力，或声明依赖由宿主提供。AST 扫描命中 `import boto3` → 拒绝激活。
- **import 期硬规则**（§2.1）：模块顶层不建 `QWidget`/`QApplication`/`QPixmap`、不起线程/进程；违反即 `quarantined`，CI AST 扫描兜底。

## 13. 诊断与可观测性

| 字段 | 类型 | 说明 |
|---|---|---|
| `plugin_id` | `str` | 或 `"host"` |
| `severity` | `Literal["ok","info","warning","error"]` | `ok` 只用于状态恢复 |
| `code` | `str` | i18n 键，形如 `plugin.error.manifest.bad_id`（稳定英文，可 grep） |
| `message` / `detail` | `str` / `str \| None` | 已本地化摘要（`code` + 参数渲染）/ 脱敏后的原文或异常摘要 |
| `scope` | `str` | `activate` / `event:EntryChanged` / `exporter.render` / `ui.create_page` |
| `timestamp` / `counted` / `traceback` | `str` / `int` / `str \| None` | ISO-8601 UTC；相同 `plugin_id+code` 累计次数；traceback 仅 `BSP_DEV=1` |

插件页（“设置 → 插件”）每行：`id`、`name`、`version`、来源（`builtin` / `disk` + 路径 / `entry-point`）、状态（§5 七态）、`capabilities`、`failure_count`、最近错误码与时间、最近超时 ms、`[禁用]` `[打开目录]` `[复制诊断]`。`failure_count`/最近错误码来自 `data_dir/plugins/state.toml`（§4），不是 SQL 查询。禁用按钮文案必须含“重启后生效”。

落盘：`data_dir/plugins/state.toml`（启用状态，宿主独占，原子替换）+ `data_dir/plugin-diagnostics.jsonl`（512 KiB × 2 轮转），二者都**不进数据库**；写前 `redact`；`traceback` 一律不落盘。日志用稳定英文事件键 + 本地化摘要（`i18n.feature` 允许的形式），主日志仍只写 `data_dir/logs/publisher.log`。

## 14. 参考实现清单（三个内置插件）

三者必须**只用** §2 的接口实现，作为“接口自洽”的证明；任何一个需要额外参数或绕过 `ctx`，都说明接口有洞，先改契约再写代码。

- **`s3-storage` → `storage_backend`**：`backend_id="s3"`；`capabilities()` 返回 `StorageCapabilities(probe_version=1, probed_at=..., s3_standard=True, sha256_single_put=True, sha256_multipart_part=True, multipart=True, path_style=True, degraded_reasons=())`（字段与 [UPLOAD-PIPELINE.md](UPLOAD-PIPELINE.md) §1 强 schema 逐字一致），探测缺失 `ChecksumAlgorithm=SHA256` 时 `degraded_reasons += ("checksum_multipart_unsupported",)`，缺 ListParts 时 `degraded_reasons += ("probe_list_parts_missing",)`（**不硬拒**）。boto3 细节全在插件内：`probe()` 做 Tier 1（`CreateMultipartUpload` → `ListParts`（空）→ `Abort`；`PutObject(0 B, ChecksumSHA256)` → `DeleteObject`），传输路径用 `put_object(key, src, length=..., sha256=..., content_type=...)`、`create_multipart(key, content_type=..., checksum=True)`、`upload_part(key, upload_id, part_number, src, length=..., sha256=...)`、`list_parts(key, upload_id, marker=None)`、`complete(key, upload_id, parts)`、`abort(key, upload_id)`、`head_or_none(key)`（签名见 §2.2，与 UPLOAD §1 同一份）。阈值与分片不写进插件（§2.2）。自洽证明：对象存储的第三方细节能被 `ObjectStorage` + `StorageCapabilities` 完整表达，`domain`/`application` 不知道 boto3 存在。
- **`local-files-source` → `source_provider`**：`source_id="local-files"`；`describe()` 返回 `SourceDescriptor(accepts=(".vpk",".bsp",".vmt",".vtf"), multi=True, remote=False)`；`scan()` 只 `stat`（size、mtime_ns），不哈希、不开内容；`fetch()` 返回 `FetchedFile(path, size, mtime_ns, cleanup=False)`。自洽证明：`source_provider` 只回答“从哪拿文件”，哈希与条目创建留在 `application`，插件无法绕过校验把未校验文件写进清单。
- **`toml-exporter` → `exporter`**：`exporter_id="toml"`、`format_id="sync_map.toml"`、`mode="replace"`、`priority=-1000`（永远垫底，作为回退链终点）；`render()` 用 `tomlkit` 生成 `[[files]]`，字段 `key/dest/sync/sha256`，条目按 `(dest, key)` 排序保证可复现，注释头沿用 `configs/sync_map.toml`；`parse()` 用 `tomllib`，语法错误转带行列的 `ParseOutcome`。原子写在 `ExportService`，插件只返回 `ExportArtifact(text, sha256, warnings)`。自洽证明：一个文件、一个摘要、若干告警、可定位的解析错误都能被这两个返回类型表达，插件不碰文件系统。

**验收条件**：三者互不 import；都只通过 `activate(ctx)` 拿上下文；关掉任意一个应用仍能启动（`s3-storage` 缺失 → 发布按钮禁用 + 诊断，不是崩溃）；`plugins/builtin` 之外没有任何代码 import 这三个包。

## 15. 测试策略

### 15.1 fixture 插件（`tests/fixtures/plugins/`）

| fixture | 构造 | 期望 |
|---|---|---|
| `ok_plugin` | 注册 `validator` + `ui_action` + `settings_section` | `activated`；动作出现在菜单；issue 生效 |
| `raising_activate` | `activate()` 抛 `RuntimeError` | `quarantined`；主窗口正常；诊断 `activate_failed` |
| `bad_api_version` | `api_version = 2` | `validated` 失败；**import 计数为 0**（先校验后 import） |
| `duplicate_id` | id 与 `ok_plugin` 相同 | 后加载者 `quarantined`；先者保持 `activated`；诊断含两路径 |
| `empty_ui_page` | 描述符正常，`create_page()` 返回 `None` | 该页错误占位并禁用；其它页正常；无 `QMessageBox` |
| `slow_handler` | 事件处理器 `sleep(0.3)` ×3 | 第 3 次后 `quarantined`；`handler_budget` 计数 3 |
| `secret_writer` | `settings_descriptor()` 声明 `api_secret` | 声明阶段即拒绝；插件 `quarantined` |
| `tampered_integrity` | 安装后改一个 `.py`（或删一行 `plugin.sha256`、或多放一个未登记 `.py`、或删掉 `plugin.sha256` 整个文件） | 四种情况都 `plugin.error.integrity` + `quarantined`；**import 计数为 0**；不存在“首次发现先记录”的放行路径 |
| `multi_file_plugin` | entry 模块 `from . import helpers` / `from .helpers import x`（`helpers.py` 在同目录） | import 成功、`activated`；改成 `import helpers` 绝对导入则 `plugin.error.import_failed` + `quarantined`（`sys.path` 未改） |
| `concurrent_calls` | `probe()` 内 sleep 制造窗口，同时触发一个 `EntryChanged` handler；插件内部对共享计数器加锁/不加锁两版 | 两版都**不崩**；宿主不串行化（时间线交叠）；不加锁版暴露 `plugin.error.handler_raised` 或断言失败（作为反面样例，不进入 `activated`） |
| `import_time_widget` | 模块顶层 `QWidget()`（或起一个线程） | `quarantined`；诊断 `plugin.error.import_side_effect`；AST 扫描同时命中 |
| `state_isolation` | 插件尝试 `import sqlite3` / 请求宿主“帮我建张表存状态”；另有一版只写 `ctx.settings` | 前者拒绝激活（`plugin.error.contract_mismatch`）+ AST 命中；后者设置值只出现在 `data_dir/plugins/<id>/config.toml`，DB 与 `config.toml`/`ui.toml` 均无痕迹；删掉工作区库后插件启用状态不变 |

### 15.2 契约测试清单

1. manifest 表驱动校验：缺字段 / 坏 id / 坏版本 / `api_version=0` / `=2` / 未知 capability / 未知 permission / 空 capabilities。
2. 发现优先级：builtin > `BSP_PLUGIN_PATH` > `exe_dir/plugins` > entry point（同 id 时谁胜、谁 quarantined）。
3. `BSP_PLUGIN_PATH` 增删目录、空段、不存在目录（info 而非 error）。
4. 禁用列表持久化与隔离：写 `data_dir/plugins/state.toml` → 重启不加载；**删掉或损坏 workspace DB 后禁用状态仍生效**（文件不依赖库，无需 JSON 降级快照）；`state.toml` 语法坏 → 全部按 `enabled=false` 保守启动 + `plugin.error.state_corrupt`；诊断页手动启用后 `failure_count` 归零且不重启；`state.toml` 的写入走原子替换（monkeypatch `os.replace` 抛错 → 旧字节不变）。
5. 生命周期顺序 `loaded → registered → activated`，且 `deactivate` 恰好一次；`loaded` 阶段入口对象尚未构造、`activate` 只在 `T-main` 执行。
6. 注册表关闭后 `register_*` 抛 `RegistrationClosedError`。
7. 异常熔断：连续 5 次异常 → `quarantined` 且 `reason="crash"`；加载期失败不走手动启用路径。
8. 重入丢弃（**同线程**）：在 `EntryChanged` handler 内再改条目/再发同一事件 → 只投递一次 + `event_reentry`，不阻塞、不排队。
9. 超时：3 次 → 熔断；单次 200–1000 ms → 只 warning。
10. `redact()` 幂等 + 8 类样例（Authorization、`X-Amz-Signature`、`BUCKET_SECRET_KEY=...`、已知 secret、长 base64、URL query、bytes、空串）。
11. 路径分离：monkeypatch `sys.executable`/`sys._MEIPASS`，断言候选目录 = `<exe_dir>/plugins` 且不含 `_MEIPASS`。
12. `BUILTIN_PLUGINS` 与 PyInstaller `hiddenimports` 逐项一致。
13. i18n：`Translator.tr` 链（当前语言 → zh-CN → default → “—”）缺键不空白、不显示键名、不覆盖主程序键；`missing_keys()` 在插件命名空间为空集。
14. UI 降级：页面/动作异常不弹框（`pytest-qt` 断言无 `QMessageBox`）、不崩溃、有诊断；`snapshot()`/`notify()` 可用。
15. 导入黑名单 AST 扫描（`ui.*` / `application.*` / `infrastructure.*` / `os.environ["BUCKET_*"]` / `import boto3`）。
16. **签名快照**：`inspect.signature(ObjectStorage)` 与 UPLOAD §1 逐方法比对；`Translator.tr` 为 `(key, default, **params)`；`UiPluginHost` 成员集合与 UI §11 一致。
17. **载荷快照**：`dataclasses.fields(JobProgress)` / `fields(JobFinished)` 与 DOMAIN §9 完全一致。
18. import 期 AST 扫描：模块层 `QWidget(`/`QApplication(`/`QPixmap(`/`threading.Thread(`/`subprocess.` 命中即拒绝。
19. **多文件插件导入**（R2-03）：加载后 `sys.modules["bsp_plugin_<id>"]` 存在且 `__path__ == [plugin_dir]`；entry 用 `from . import helpers` 成功；快照比对断言 `sys.path` 未被修改；`import helpers` 绝对导入返回 `None` + `plugin.error.import_failed`。
20. **并发回调**（R2-02）：同一插件对象的 `probe()` 与 `EntryChanged` handler 在时间线上交叠（`threading.Event` 编排，不 sleep）；断言宿主没有按 `plugin_id` 串行化，且 `max_parts_in_flight` 路并发 `upload_part` 下插件侧共享状态一致。
21. **插件与 DB 隔离**（ADR-020）：AST 扫描断言插件包内出现 `sqlite3`/`sqlite3.connect`/`CatalogStore` 即拒绝激活；宿主侧断言表集合恰好 8 张实体表（无插件表）；插件设置值只出现在 `data_dir/plugins/<id>/config.toml`，`config.toml`/`ui.toml`/DB 全单元格都不含该值；删掉工作区库后插件仍按 `state.toml` 正常启用/禁用。
22. **设置落点**：`ctx.settings.set` 写入后读 `data_dir/plugins/<id>/config.toml` 可见，改 `data_dir` 之外的任何文件数为 0；未声明字段被拒；未知键在降级/升级往返后保留；坏 `config.toml` 回退声明默认值 + `plugin.error.settings.corrupt`。

## 16. 已裁决记录（P1–P5 / ADR-006/011/017/018，只记录理由，不再讨论）

1. **外部插件能否用同 id 覆盖内置**：不能，内置永远赢（P1）。若允许覆盖，`upload.feature` 的行为会被用户目录里的同名插件改变且不可复现；灰度需要单独 dev-only 开关，v1 不做。
2. **`ui_page` 是否在 v1 开放**：开放但标 `experimental`（P2/ADR-006）。完全不开会让扩展面只剩 Model 侧，M3 后 UI 插件被迫大改；experimental 意味着 API 可随 minor 变动，插件页必须标注。
3. **插件指纹**：用旁车 `plugin.sha256`，覆盖 `<plugin_dir>/**/*.py`，**由插件作者随包提供**、每次加载比对（P3/ADR-018，R2-01）。宿主**不做**安装期记录、没有首次信任（TOFU），缺文件同样 quarantined；生成与校验用 `python -m bucket_publisher.plugins.hash_plugin <dir> [--check]`。v1 不做签名；它防误改与半更新，不防恶意替换，不能声称“可信”。entry-point 插件无 manifest，仅开发态、UI 标 `dev`。
4. **`network`**：从 capability 移到独立 `permissions = ["network"]`（P4）。它没有对应扩展点，留在 capabilities 会让声明它的插件必然触发 `contract_mismatch`；现在只用于插件页提示与审计，不拦截、不参与注册校验。
5. **熔断阈值**：50 ms 目标 / 200 ms 警告 / 连续 3 次超时或 5 次异常即 quarantined（P5/ADR-011）。运行时熔断可由诊断页手动启用并清零计数；加载期失败必须重启。默认静默禁用（有诊断、无弹窗）比每次弹框更不打扰。
6. **插件元数据与 workspace DB 隔离**（ADR-020）：启用状态与设置只在 `data_dir/plugins/`（`state.toml` + `<id>/config.toml`），宿主**不**建插件表，插件**永远不能** `import sqlite3`、也不能要求宿主代存元数据（加文件，不加表）。理由：插件目录可整块删除/替换，把它的状态放进权威实体库会让“插件坏了”升级成“库坏了”，库迁移与修复对话框还得为插件让路；文件独立后 `catalog` 打不开也能正确决定加载哪些插件。代价：插件状态不再是事务性的（一份文件一个插件），并发写要靠 `state_store.py` 单写者 + `os.replace`。
7. **配置走 TOML**（ADR-019，与插件侧的衔接）：插件**不**出现在 `data_dir/config.toml`/`ui.toml` 里，宿主业务配置也不出现在 `plugins/<id>/config.toml` 里；`plugin.<id>.` 前缀只是 UI 分组与 i18n 键空间。任何“把插件设置并进 config.toml”或“把宿主配置塞进插件目录”的提议都不采纳——合并会让两份文件的原子写、坏文件回退与诊断包边界同时失效。
