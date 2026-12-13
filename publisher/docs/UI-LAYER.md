# Publisher UI 层设计（PySide6 View/Controller）

把 `prototype/`（FIELD LEDGER / 等高线台账）落成 PySide6 代码的架构约定。只写设计，不含实现；所有类名、方法名、信号名、路径即为实现时的落点。

- 上游：`prototype/README.md`（§3 主题、§3.5 字号、§3.6 外壳、§4 交互、§5 Qt 映射、§6 i18n 键）、`features/*.feature`、`docs/STACK-ANALYSIS.md`（§1 GUI、§6 i18n、§8 并发）。
- 同批文档：`PLUGIN-CONTRACT.md`、`DOMAIN-MODEL.md`、`UPLOAD-PIPELINE.md`。重叠处以对方为准；本文件只定义 UI 如何消费它们的契约。
- 与 STACK-ANALYSIS §6 的**有意偏离**：i18n 不用 `.ts/.qm` 做业务文案（运行时切语言、缺失键回退、插件语言包合并都要可控），改用 JSON 语言包 + `Translator` 门面；`.qm` 只给 Qt 内建对话框。见 §7。

## 0. 分层与命名

```
ui/ ──只依赖──> application/（控制器 + 用例/services 门面）
                 └─> domain/（实体、校验、dest 解析结果）
ui/ 禁止 import：PySide6 之外的 boto3/sqlite3/tomlkit/dotenv、infrastructure/（app.py 注入的实例除外）、任何 QThread 里的网络代码
domain/、application/ 禁止 import PySide6（import-linter 契约，见 ARCHITECTURE.md）
```

固定词汇（不得重命名）：包 `bucket_publisher`；UI 目录 `ui/`；控制器 `EntriesController, UploadController, SettingsController, SourcesController, OverviewController`；服务 `CatalogService, EntryService, PublishService, ConnectionProbeService, ExportService`；端口 `EventBus`；事件 `EntryChanged, JobProgress, JobFinished, PluginDiagnostic`（`LocaleChanged`/`ProfileChanged` 走 `EventKind`）。插件 UI 只有一个 Protocol `UiPluginHost` 与一个实现 `PluginUiHost`，没有第三个名字。

文件布局（`src/bucket_publisher/ui/`）：

| 路径 | 内容 |
|---|---|
| `main_window.py` | `MainWindow(QMainWindow)`：窗口、关闭流程、Toast 宿主、快捷键注册 |
| `shell.py` | `ChromeBar`、`SheetHead`、`ShellBody`（横向三栏 + 断点重排） |
| `rail.py` | `RailNav(QFrame)`、`RailItem(QToolButton)`、`NavBadge(QLabel)` |
| `margin.py` | `MarginPanel(QScrollArea)`、`PlateWidget`、`MarginBlock` |
| `router.py` | `Router`：页面注册、`navigate(page_id)`、`Ctrl+1..5` |
| `theme/tokens.py` `theme/manager.py` `theme/qss.py` `theme/style.qss.tmpl` `theme/fonts.py` `theme/icons.py` | 主题 token、QSS 渲染、字体回退、图标缓存 |
| `i18n/translator.py` `i18n/locale_format.py` `i18n/guards.py` `i18n/locales/*.json` | 翻译门面、数字/日期/字节格式化、不翻译字段守卫 |
| `controllers/{entries,upload,settings,sources,overview,base}.py` | 5 个控制器 + `BaseController` |
| `models/entries_table.py` `models/recent_table.py` | `EntriesTableModel`、`EntryFilterProxyModel`、`RecentPublishModel` |
| `views/{overview,entries,upload,sources,settings,page_base}.py` | 5 个页面，均继承 `PageBase` |
| `widgets/*.py` | `GaugeCard`、`SourceCard`、`TaskCard`、`PartStrip`、`TomlPreview`、`ProbePanel`、`ConflictBanner`、`EmptyState`、`ToastHost`、`HardShadowButton`、`StampLabel`、`ElidedLabel` |
| `delegates/entry_delegate.py` | `EntryCellDelegate`、`StatusPillDelegate`、`DestDelegate` |
| `dialogs/{entry,delete,export,confirm,import,details}_dialog.py` `dialogs/first_run.py` | 弹窗、导入 `sync_map.toml`、任务/对象详情、首启引导 |
| `plugin_host.py` | `PluginUiHost`（实现 `UiPluginHost` Protocol） |
| `event_pump.py` `tasks.py` `shortcuts.py` `a11y.py` | 事件泵（T-main，QTimer 50ms + 跨 job 合并）、线程池封装、快捷键表、无障碍助手 |

UI 偏好**不在这个目录**：`UiSettings`（`ui.toml` 适配器）实现在 `infrastructure/config/ui_settings.py`，由 `app.py` 注入（`ui/` 不自己开文件、不 import `infrastructure` 内部）。

## 1. 窗口骨架与组件树

`QMainWindow` 的 central widget 就是全部外壳，**顶层窗口不滚动**；滚动只发生在下面标了 `scroll` 的容器里。

```
QMainWindow (设计 1440×900, minimumSize 1280×800)
└─ ShellBody(QWidget)                         QHBoxLayout(margin=0, spacing=0)
   ├─ ChromeBar(QFrame#chrome)  h=56, 跨满宽度（放在 ShellBody 外侧的 QVBoxLayout 第 0 行）
   ├─ RailNav(QFrame#rail)      w=244，<1400 折叠为 84（scroll: 纵向）
   ├─ SheetColumn(QWidget)      stretch=1
   │   ├─ SheetHead(QWidget#sheetHead) h=112 固定，不随内容滚动
   │   └─ QStackedWidget#pages  stretch=1
   │        ├─ OverviewView(QScrollArea)  ├─ EntriesView(QScrollArea)
   │        ├─ UploadView(QScrollArea)    ├─ SourcesView(QScrollArea)
   │        └─ SettingsView(QScrollArea)
   └─ MarginPanel(QScrollArea#margin)  w=300（≥1400 在右栏；<1400 移入 SheetColumn 底部，max h=320）
```

实际布局：

```
+----------------------------------------------------------------------+
| ChromeBar  BRAND · bucket chip        [theme ▾] [中文|EN]              |
+--------+-----------------------------------------------+-------------+
| SHEET  | SHEET 02 / ENTRIES / REV 12        [新增条目] | PLATE 01    |
| INDEX  | 条目                                          |  [+][-][=]  |
| 01 ... +-----------------------------------------------+  KEY MAP    |
| 02 ... | scroll: 页面内容                              |             |
| 03 ... |   搜索 / 状态 chips / 冲突横幅                | scroll      |
| 04 ... |   [ 表体：QTableView scroll，表头固定 ]       |             |
| 05 ... |   脚注 / 图例                                 | 缓存 / 备注 |
| scroll |                                               |             |
+--------+-----------------------------------------------+-------------+
```

| 区块 | Qt 类 | 关键属性 |
|---|---|---|
| chrome | `ChromeBar(QFrame)` + `QLabel#brand` / `BucketChip(QToolButton)` / `ThemeMenuButton(QToolButton+QMenu)` / `LanguageSwitch(QButtonGroup)` | `setFixedHeight(56)`；bucket chip 点击跳 Settings |
| rail | `RailNav(QFrame)` 内含 `QListWidget#railList`（`setUniformItemSizes`, `IconMode=False`）+ `RailFooter` | `setFixedWidth(244/84)`；`QListWidget` 用 `currentRow` 驱动 `Router`，不用 5 个 checkable 按钮（避免 Tab 穿越 5 个焦点） |
| 页面栈 | `QStackedWidget#pages` | `sizePolicy(Ignored, Ignored)`，`setMinimumSize(0,0)` |
| sheet 头 | `SheetHead(QWidget)` | 固定 112：`kicker`（SHEET 编号/REV）、`h1`、`sub`、`lede`、右侧 `QHBoxLayout#viewActions`（按页面注入动作） |
| sheet 体 | 每页一个 `QScrollArea`（`widgetResizable(True)`, `frameShape(NoFrame)`） | 页面内容 widget 不设最小宽度，靠布局与省略号收缩 |
| margin | `MarginPanel(QScrollArea)`：`PlateWidget`（`paintEvent` 画等高线）+ `MarginBlock`×2 | 宽度固定 300；`setHorizontalScrollBarPolicy(AlwaysOff)` |
| toast | `ToastHost(QWidget)`：`MainWindow` 的子控件，`resizeEvent` 里定位右下并 `raise_()` | 不进布局，浮层 |

两处与原型不同的**决策**：

1. `SheetHead` 固定、不随页面滚动（原型里它在 `.sheet__scroll` 内）。理由：头里有当前页动作按钮，滚动时消失会造成“动作找不到”；也避免每页复制一份头部。代价：800px 高度下正文少 112px，由页面内滚动吸收。
2. 断点 1400（不是原型的 1280）：最小窗口就是 1280，用 1280 做断点则折叠态永远不会出现。`<1400` 时 rail 折叠为 84、margin 移入 `SheetColumn` 底部。

断点实现：`ShellBody.apply_breakpoint(width)` 在 `MainWindow.resizeEvent` 里调用；margin 重排用 `layout.removeWidget(margin)` + `target_layout.addWidget(margin)`（Qt 会重设 parent），重排后恢复 `margin.verticalScrollBar().value()`。只在跨越 1400 时触发，接受一次滚动位置重置。

## 2. 五个视图

所有页面继承 `PageBase(QWidget)`：`page_id: str`、`title_key`、`setup_ui()`、`bind(controllers)`、`retranslateUi(tr)`、`on_enter()` / `on_leave()`（暂停/恢复定时器与刷新）。

| 视图 | 文件/类 | 控制器 | 可滚动区域 | 空态 | 加载态 | 错误态 |
|---|---|---|---|---|---|---|
| Overview | `views/overview.py: OverviewView` | `OverviewController` | 页面滚动；最近的表体不进滚动，最多 4 行固定高 | 无桶配置：4 个 `GaugeCard` 显示 `—` + “去设置桶” CTA | 卡片内 `ShimmerRect` 占位（reduced-motion 时静态灰块） | 连接失败：L-02 卡片橙色 `LedDot` + **在线/离线状态由 `ConnectivityState` 推导**（来源是 `profile_capabilities.probed_at` + 各 flag + `profile_capability_degraded` 降级码，以及本次运行的探测结果；启动零网络；最近成功时间 + 内联“重试”按钮；**最近失败原因不在库里，来自事件/日志**），其余卡片照常显示缓存数据 |
| Entries | `views/entries.py: EntriesView` | `EntriesController` | 页面滚动；`QTableView` 自身纵向滚动；TOML 不在本页 | 表格区换成 `EmptyState`（“还没有条目”+ 新增条目 + **导入 `sync_map.toml`**） | 表格区 `EmptyState(loading)`；搜索/筛选不阻塞 | 目录读取失败：`ConflictBanner` 位置换成 `InlineError`（错误原文 + 重试 + 打开工作区路径） |
| Upload | `views/upload.py: UploadView` | `UploadController` | 页面滚动；`QScrollArea#queueScroll` 放 `TaskCard` 列表 | “队列为空”+ “从条目页开始发布”按钮 | 任务卡骨架条 | 单卡错误（`JobFinished.outcome=failed` 时卡内保留 `error_code` 与 S3 原文 `error_detail`，卡片转 fail 配色）；整体失败走 toast；`open_details(job_id)` 打开详情面板（显示 checksum level） |
| Sources | `views/sources.py: SourcesView` | `SourcesController` | 页面滚动；roadmap 小表最多 4 行不滚 | 不适用（Local files 恒存在） | 不适用（纯静态描述符） | 无网络调用，无错误态；若来源注册表为空则显示 `EmptyState` |
| Settings/Export | `views/settings.py: SettingsView` | `SettingsController` | 页面滚动；`TomlPreview` 自身滚动（max 260）；`ProbePanel` 不滚 | 首次未配置：桶字段空 + “测试连接”禁用 | 探针三步进度；导出预览生成中 `QProgressBar(indeterminate)` | 保存失败/探测失败：字段级 `state="invalid"` + 块内 banner；导出被冲突阻止：按钮禁用 + tooltip 原因；**清空工作区**走 `clear_workspace()` + 二次确认 |

组件要点：

- **Overview**：`GaugeCard(QFrame)` ×4（桶 / S3 连接 / catalog 缓存 / 待上传），`QuickActions(QWidget)` 3 个 `HardShadowButton`，`SourceStrip` 复用 `SourceCard`，`RecentTable(QTableView)` + `RecentPublishModel`，`QueueMini(QWidget)` 显示前 3 个任务。数据一次 `OverviewController.load()` 拉快照，`JobProgress` 只更新 Pending 卡与 `QueueMini`。在线/离线由 `ConnectivityState` 推导（`profile_capabilities` 的上次探测结果 + 本次运行结果；最近成功时间、手动重试），启动不探网也能显示上次结果（R2-14）；**失败原因不落库**——本次运行期间来自 `JobFinished`/探测结果，重启后只在日志里（卡片给“打开日志”入口）。
- **Entries**：工具栏（`QLineEdit#entrySearch` + `QButtonGroup` 状态 chips，chips 文本带数量）、`ConflictBanner`、`QTableView#entriesTable`、脚注/图例。**导入按钮是可用入口**（M1 交付）：`ImportDialog` → `EntriesController.import_map(path)`；导入只建本地条目、不写 `objects`、不触发上传，语法错误报行列且一条不应用。**导入条目没有本地路径**：表格 `SIZE`/`PLAN` 显示 `—`，`EntryDialog` 的 `local_path` 行显示“未绑定”，点“选择本地文件…”经 `attach_local_file` 绑定后才能发布（发布前置的 `ENTRY_LOCAL_FILE_MISSING` 随绑定清除）。**清空工作区**放在设置页，不在本页。表格细节见 §3。
- **Upload**：`QueueStatsBar(QWidget)`（5 个数字 + `QComboBox#concurrency` + **实际 part size** 文案）、`queueScroll`、`TaskCard`。`TaskCard` 用**常驻 widget 更新**（按 `job_id` 建一次，`JobProgress` 只改属性）而不是 `QListView`：卡内有暂停/继续/取消/重试/清理多个按钮、分片条带和变高文案，委托命中测试不值得。任务卡 ≥ 40 张时才考虑换视图（写进 §14 已裁决）。`open_details(job_id)` 打开 `ObjectDetailsDialog`：显示 checksum level（`full_object`/`composite`/`local_only`）、分片摘要、class A 估算、最近错误。
- **Sources**：`SourceCard(active=True)`（Local files：打开条目 / 新增条目）+ 3 张 `SourceCard(soon=True)`（Folder upload / tar.zst / Workshop-CDN）+ `RoadmapTable`（PLANNED / EXPLORING）。
  “只有提示、不写队列”的实现防线：
  1. 占位卡由常量 `sources_registry.PLACEHOLDER_SOURCES = (SourceSpec(id, name_key, desc_key, note_key, status="planned"), ...)` 渲染，`SourceSpec` **没有** `enqueue`/`entry_factory` 字段；
  2. 点击只走 `SourcesController.notify_unavailable(source_id)` → `ToastHost.notify("warn", "sources.soon.toast", name=...)`；
  3. `SourcesController` 的公开方法只有 `describe_sources() / notify_unavailable() / open_local_files() / request_new_entry()`，**没有**任何 `start/enqueue/publish` 方法——越界是类型错误；
  4. 测试断言：点击占位卡后 `FakePublishService.start_calls == []` 且 `FakeEntryService.create_calls == []`（见 §13）。
- **Settings/Export**：两列 `QHBoxLayout`（左 5 : 右 4），列内 `SettingsBlock(QFrame)` 纵排；块 = 桶配置 / 凭据来源 / 上传策略 + 探针 / 外观（主题、语言、动效）/ 导出清单（TOML 预览 + WinSCP 指引）。导出放在本页、由 `SettingsController` 承载（固定词汇里没有 ExportController）。TOML 预览用 `QPlainTextEdit`（只读、`NoWrap`、等宽字体、`TomlHighlighter(QSyntaxHighlighter)` 取 `toml_bg`/`lime`/`ink3` token）；下载按钮 `setEnabled(False)` 并写明“未启用”，不做假成功。**字段来源**：桶参数经 `CatalogService`（`profiles` + `profile_capabilities` 实体），上传策略从 `config.toml [upload]` 读、写回 `config.toml`（`ConfigStore` 端口），外观/语言写 `ui.toml`（`UiSettings`）；**没有 settings 表、也没有 `%APPDATA%` INI**。

## 3. 表格

**列定义**（`EntriesTableModel(QAbstractTableModel)`，`Column` 枚举）：

| # | 列 | DisplayRole | EditRole | ToolTipRole | delegate |
|---|---|---|---|---|---|
| 0 | `INDEX` | 1 起序号 | — | — | 默认（右对齐 mono） |
| 1 | `KEY` | 完整 key（mono，中间省略） | 完整 key | 完整 key | `EntryCellDelegate`（mono + 省略号） |
| 2 | `DEST` | 解析后 dest（mono）+ 规则标签 | 原始 dest 输入 | `解析结果 + "\n原始: " + raw` | `DestDelegate`（两行：路径 + 规则 chip） |
| 3 | `SIZE` | `12.4 MiB`（本地化数字，单位不译）；**`size=NULL`（导入未绑定）显示 `—`** | — | 精确字节数 + mtime；NULL 时 tooltip 写“未绑定本地文件” | 默认右对齐 |
| 4 | `PLAN` | `PUT ×1` / `MP ×7 · 9 REQ`；**`size=NULL` 时显示 `—`**（无大小无法计划） | — | `entries.plan.aria` 完整句子 + **实际 part size**（超过 10000 片被自动调大后的值） | `EntryCellDelegate`（chip） |
| 5 | `SHA256` | 前 8 + `…` + 后 4 | — | 完整 64 位 | `EntryCellDelegate`（mono） |
| 6 | `SYNC` | `Qt.CheckStateRole`：`Checked/Unchecked` | bool | `entries.th.sync` 说明 | 默认（居中复选框） |
| 7 | `STATUS` | 本地化状态词（`status.draft` …） | — | 失败时附错误详情 | `StatusPillDelegate`（胶囊 + 圆点） |
| 8 | `ACTIONS` | 空 | — | — | `EntryCellDelegate` 画“编辑/删除”两个命中区 |

`data()` 角色契约（自定义角色集中定义在 `models/entries_table.py`）：

```python
EntryIdRole      = Qt.ItemDataRole.UserRole       # int，行身份，所有列都返回
RawValueRole     = Qt.ItemDataRole.UserRole + 1   # 未格式化字段值（delegate 用）
ResolvedDestRole = Qt.ItemDataRole.UserRole + 2   # str，域层 resolve_dest 的结果
DestRuleRole     = Qt.ItemDataRole.UserRole + 3   # "default" | "dir" | "same" | "rename"
StatusRole       = Qt.ItemDataRole.UserRole + 4   # EntryStatus
PlanRole         = Qt.ItemDataRole.UserRole + 5   # (mode, parts, requests)
ConflictRole     = Qt.ItemDataRole.UserRole + 6   # bool
SortRole         = Qt.ItemDataRole.UserRole + 7   # 排序键：size→int, status→序号, key/dest→str.lower()
```

- `DisplayRole` 只给“人看的字符串”（已本地化、已格式化）；`RawValueRole` 给绘制与复制用的原值。跨线程只在 UI 线程读模型，因此模型持有 domain `MapEntry` 的**只读投影** `EntryRow`（frozen dataclass：`MapEntry` + `resolve_dest` 结果 + `EntryStatus` + `UploadJob` 摘要），不持有可变实体。
- `EditRole` 仅 `KEY`/`DEST`/`SYNC` 有值；`flags()` 只有这三列带 `ItemIsEditable`/`ItemIsUserCheckable`，其余列 `ItemIsEnabled|ItemIsSelectable`。
- `DecorationRole`：**本表不用**。装了 `QStyledItemDelegate` 的单元格由委托全权绘制，`DecorationRole` 不参与；颜色又随主题变，缓存 `QIcon` 只会变脏。状态圆点由 `StatusPillDelegate` 从 `ThemeTokens` 直接画。`DecorationRole` 保留给 `RecentPublishModel`（无委托）显示“成功/失败”小图标，图标由 `ThemeIconCache.icon(name, theme, dpr)` 生成并在 `ThemeManager.themeChanged` 时清空。
- `ToolTipRole`：长路径/sha 的完整值、失败原因、`sync=false` 的导出语义说明。
- **NULL 大小**（R2-15）：`size=NULL`（导入未绑定）时 `SIZE`/`PLAN` 一律显示 `—`，**不显示 `0 B`**；`SortRole` 的 size 用 `-1` 排在末尾；`PublishPlan.totals` 不把 NULL 计入 `total_bytes`，单列 `unknown_size_count`（DOMAIN §2）；`PLAN` 列 tooltip 对 NULL 写“未绑定本地文件，无法预估分片”。

**Proxy**：`EntryFilterProxyModel(QSortFilterProxyModel)`

- `setSortRole(SortRole)`；`sort(0, Ascending)` 默认按序号（稳定），点表头可改；导出顺序与 UI 排序无关（导出由 `ExportService` 保证稳定）。
- `set_search_text(str)`：大小写不敏感，子串匹配 `key / resolved dest / sha256 / 原始 dest`；用域层预计算的小写串，避免每行 `lower()`。
- `set_status_filter(frozenset[EntryStatus])`：空集 = 全部；`disabled` 与 `sync=false` 是两个概念，筛选按 `EntryStatus` 而非 `sync`。
- `set_conflict_only(bool)`：只放行 `ConflictRole=True` 的行（“查看冲突”按钮）。
- `filterAcceptsRow` 组合上述条件；chips 上的数量**不来自 proxy**，来自 `EntriesTableModel.status_counts()`（全量计数），`EntryChanged` 后重算。

**行内编辑 vs modal：一律 modal**（`EntryDialog`）。理由：dest 合法性依赖 key、重复 dest 需要全表、`size/sha256` 由文件探测填充、字段级错误与二次确认都要跨字段状态；行内编辑器还要自己解决主题绘制、IME、无障碍。唯一例外：`SYNC` 列的 `CheckStateRole` 直接提交（`setData` → `EntriesController.set_sync([id], value)`），可再次点击撤销，失败则回滚并 toast。

**选择与批量**：`setSelectionBehavior(SelectRows)`、`setSelectionMode(ExtendedSelection)`、`setEditTriggers(NoEditTriggers)`（`SYNC` 走 checkbox 命中，不靠编辑触发器）。代理选择映射：`proxy.mapSelectionToSource()` → `EntryIdRole` 集合。选中 ≥1 行时表格上方出现 `SelectionActionsBar`（启用 / 停用 / 开始上传 / 删除 / 取消选择），批量动作逐条走控制器方法，不拼一条 SQL。`Delete` 键删除选中（走确认弹窗），`Ctrl+A` 全选。

## 4. 控制器契约

共性：`BaseController(QObject)` 在 UI 线程创建、parent 为 `MainWindow`；**只在 UI 线程被调用**（`ui/debug.py: assert_ui_thread()` 在调试构建里断言）；构造函数注入 application 层服务门面与 `Translator`；不 import boto3/sqlite3/tomlkit；不持有 QWidget（页面由视图持有，控制器只发信号）。阻塞操作全部经 `TaskRunner`（§5）或 `PublishService` 作业。

| 控制器 | 公开方法 | 信号 | 订阅的应用事件 | 调用的用例 |
|---|---|---|---|---|
| `EntriesController` | `load()`, `refresh_remote(ids)`, `new_entry()`, `edit_entry(id)`, `probe_file(path)`, `import_map(path)`, `attach_local_file(id, path)`, `save_entry(draft)`, `delete_entries(ids, delete_remote)`, `set_sync(ids, enabled)`, `start_upload(ids)`, `show_conflicts()` | `entriesLoaded(list[EntryRow])`, `entrySaved(int)`, `importFinished(object)`, `validationFailed(object)`, `conflictsChanged(list[str])`, `busyChanged(bool)`, `errorRaised(UiError)`, `languageChanged()` | `EntryChanged`, `JobFinished` | `EntryService.create/update/delete/set_sync`, `EntryService.attach_local_file`（导入条目绑定本地文件）, `CatalogService.list_entries`, `EntryService.probe_file`, `ImportService.parse_and_import` |
| `UploadController` | `start(ids)`, `pause(job_id)`, `resume(job_id)`, `cancel(job_id)`, `retry(job_id)`, `cleanup_breakpoint(job_id)`, `pause_all()`, `resume_all()`, `set_concurrency(n)`, `open_details(job_id)` | `jobAdded(object)`, `jobProgress(object)`, `jobFinished(object)`, `queueStatsChanged(object)`, `detailsReady(object)`, `errorRaised(UiError)` | `JobProgress`, `JobFinished`, `EntryChanged` | `PublishService.start/pause/resume/cancel/retry/abort_breakpoint`, `CatalogService.job_snapshot` |
| `SettingsController` | `load()`, `save_bucket(dto)`, `set_credential_source(src)`, `save_upload_policy(dto)`, `test_connection()`, `cancel_probe()`, `clear_workspace()`, `preview_export()`, `export_now()`, `copy_toml()`, `open_export_dir()`, `set_theme(mode)`, `set_language(lang)`, `set_motion(flag)` | `bucketLoaded(object)`, `bucketSaved()`, `credentialsChanged(object)`, `probeStarted()`, `probeStep(int, str, str)`, `probeFinished(object)`, `workspaceCleared()`, `exportPreviewed(object)`, `exportFinished(object)`, `themeApplied(str)`, `errorRaised(UiError)` | `EntryChanged`（清导出预览缓存） | `ConnectionProbeService.probe/last_result`, `ExportService.preview/export`, `CatalogService.get_profile/save_profile`, `ConfigStore`（`config.toml`：上传策略、导出默认目录）、`UiSettings`（`ui.toml`：主题/语言/动效）、`CatalogService.clear_workspace`（二次确认后） |
| `SourcesController` | `describe_sources()`, `notify_unavailable(source_id)`, `open_local_files()`, `request_new_entry()` | `sourcesLoaded(list[SourceVm])`, `unavailableRequested(str)`, `newEntryRequested()` | 无（静态描述符） | 无写用例；`notify_unavailable` 只发 toast |
| `OverviewController` | `load()`, `refresh_catalog()`, `test_connection()`, `retry_connection()`, `navigate(page_id)` | `overviewLoaded(object)`, `queueSnapshot(object)`, `connectivityChanged(object)`, `navigateRequested(str)`, `errorRaised(UiError)` | `EntryChanged`, `JobProgress`（节流后）, `JobFinished` | `CatalogService.stats`, `PublishService.snapshot`, `ConnectionProbeService.last_result`, `ConnectivityState.read()` |

通信两条腿：**命令**用方法调用（同步返回轻量结果，重活返回 `TaskHandle`）；**状态**用信号（视图不轮询）。

### 4.1 “新增条目”时序

```
用户            EntriesView        EntriesController      TaskRunner(worker)     EntryService/Catalog    模型
 | 点"新增条目" ->|                    |                        |                       |                     |
 |               |--new_entry()------>|                        |                       |                     |
 |               |<-open dialog-------| (EntryDialog 无网络)    |                       |                     |
 | 选文件 ------->|--file_selected---->|--probe_file(path)----->| 计算 size/sha256       | 命中 (path,size,mtime)|
 |               |                    |                        |<--(size, sha, cached)--|                     |
 |               |<-probeFinished-----|                        |                       |                     |
 | 填 key/dest ->| dest 预览 = Domain.resolve_dest(key, raw)（纯函数，UI 线程，无 IO）  |                     |
 | 点保存 ------>|--save_entry(draft)->|--validate (域层)-->字段级错误回 dialog            |                     |
 |               |                    |--create(draft)---------------------------------->| 事务写 sqlite        |
 |               |                    |                        |                       |--EntryChanged------>|
 |               |                    |<--------------------- EventPump（queued）-------------------------|
 |               |<-entrySaved(id)----|--apply_entry---------->|                       |      beginInsertRows|
 |               | 高亮新行 / 计数刷新 / toast                  |                       |                     |
```

### 4.2 “开始上传”时序

```
用户        EntriesView/UploadView   UploadController    PublishService(worker pool)   EventBus    EventPump    模型/卡片
 | 点"开始上传" ->|                        |                        |                     |            |             |
 |            |--start([ids])----------->|--start(request)------->| 建 job，返回 handle |            |             |
 |            |                         |<-job_id 列表-----------|                     |            |             |
 |            |<-jobAdded(job)----------|                        |                     |            |             |
 |            |                         |                        |--JobProgress(5-10Hz)->|            |             |
 |            |                         |<----------------------- queued signal ----------------------------------|
 |            |                         |--EventPump 跨 job 合并(50 ms 泵 / 每 job 100 ms)-->|            |  TaskCard 局部重绘
 |            |                         |                        |--JobFinished-------->|            |             |
 |            |<-jobFinished------------|  更新条目状态（EntryChanged 另行到达）        |            |             |
```

## 5. 线程与信号

- **池**：`TaskRunner` 把“一次用例调用 + 两个回调”包成 `_Task(QRunnable)`（`setAutoDelete(True)`）：`run()` 只执行 `fn()` 与异常装箱，结果经 `TaskHandle` 的 Qt 信号送回（接收槽在 UI 线程，自动排队）；`TaskHandle.cancel()` 置位 `threading.Event`，由用例在分块/分片边界自行检查。`TaskRunner` 用两个 `QThreadPool`——`io_pool`（网络、SHA-256、文件探测，`maxThreadCount = max(4, concurrency)`）与 `aux_pool`（导出写盘、目录重建，2 线程）。不要用 `QThreadPool.globalInstance()`（它被 Qt 内部复用，容易和 `QtConcurrent` 抢）。sqlite 写不来自 UI 线程：`infrastructure/catalog` 内部单写线程，`application/` 负责排队（见 DOMAIN-MODEL.md）。
- **worker → UI**：worker 只调 `EventBus.publish(EntryChanged/JobProgress/JobFinished)`，**不碰 QWidget/QMessageBox/QPixmap**。`ui/event_pump.py: EventPump(QObject)` 住在 `T-main`，`QTimer(50ms)` 从线程安全队列取事件；插件 handler 逐个经 `host.guarded()` 在 `T-main` 执行（异常被吞、计入熔断），控制器侧由 `EventPump` 发 Qt 信号。**没有 `qt_bridge`、没有第二条总线**：`ProgressSink` 只是引擎回调签名。所有 payload 是 frozen dataclass 快照（字段以 DOMAIN §9 为准），禁止传 live 的 service 对象或可变 dict。
- **进度节流**：boto3/分片回调可能 100+ 次/秒；引擎侧已节流到 5–10 Hz，`EventPump` 只做**跨 job 合并**：按 `job_id` 保存最新 `JobProgress`（`uploaded_bytes`/`part_states`/`bytes_per_sec`），每 job 100ms 统一 flush，`JobFinished` 到达时先 flush 该 job 再发 finished（终值不丢）。上传队列里 50 个任务也只产生 ≤10 次/秒的批量刷新。
- **UI 卡顿预算**：单个槽 < 8ms；10Hz × 50 job 的一次 flush < 5ms（只改变化行的属性，不发 `dataChanged` 全表）；`TaskCard.repaint` 严格在自身 `update()` 内；表体重绘 < 2ms/行；`entries` 页 `EntryChanged` 追加只 `beginInsertRows` + 追加，不做 `beginResetModel`（会丢选择/滚动）。
- **退出**：`MainWindow.closeEvent` → `ShutdownCoordinator`：① 停 `EventPump` 节流与探针定时器；② `PublishService.request_stop()`（`threading.Event`，worker 在分片边界检查）；③ `job_done.wait(3.0)`；④ `io_pool.waitForDone(3000)`、`aux_pool.waitForDone(2000)`（预算以 ARCH §6 为唯一定义，最坏 8 s）；⑤ 仍有任务 → 弹 `QMessageBox`“断点已保存，下次继续 / 等待 / 取消退出”；⑥ 保存窗口与 UI 偏好。断点由服务层在每个 part 完成后落库，UI 不等上传结束才安全退出。**禁止** `QThread.terminate()`。
- **禁止在 UI 线程**：SHA-256、任何网络、业务 TOML 写盘（`sync_map.toml` 导出）/实测大小、目录遍历、`sqlite3` 查询；拖放只取 `QMimeData` 路径，之后交 `probe_file`。唯一例外是 `ui.toml`/`config.toml` 的**小写入**（< 4 KiB、单次 `os.replace`）：它们由 `UiSettings`/`ConfigStore` 适配器在关窗或显式点“保存”时完成，不做遍历、不做批量渲染。

## 6. 主题与 QSS

`theme/tokens.py`：

```python
class ThemeMode(StrEnum): SYSTEM="system"; DEFAULT="default"; DARK="dark"; EYE_CARE="eye-care"

@dataclass(frozen=True)
class ThemeTokens:
    key: str; mode: ThemeMode; color_scheme: str      # "light" | "dark"，用于 QPalette
    paper; paper_raised; paper_sunk; paper_deep; ink; ink2; ink3; ink4
    rule; rule_strong; signal; signal_dark; lime; ok_text
    rail_bg; rail_fg; chrome_bg; status_bg; toml_bg; focus_ring
    selection_bg; shadow_color: str; shadow_offset: int; radius: int; border_width: int
    grain_opacity: float
    font_ui: str; font_mono: str
    fs_h1; fs_h2; fs_body; fs_data; fs_small; fs_micro; fs_stamp: int   # 固定 Standard 预算的 px
    line_height: int; row_height: int; header_height: int; chrome_height: int
    rail_width: int; rail_width_collapsed: int; margin_width: int; scrollbar_w: int
    reduced_motion: bool
```

- 4 个 `ThemeMode` 解析成 3 套 `ThemeTokens`（`THEMES: dict[str, ThemeTokens]`，hex 取 prototype §3 表）；`SYSTEM` 用 `QGuiApplication.styleHints().colorScheme()` 映射到 `DEFAULT`/`DARK`（`Unknown` → `DEFAULT`），监听 `colorSchemeChanged` 重新解析。
- **字号固定 Standard**：直接把 prototype 的 `calc(基准 × 1.2)` 预算成 px，QSS 里只出现整数 px（不做 `calc`）：`fs_body 16 / fs_data 13 / fs_small 12 / fs_micro 11 / fs_stamp 10 / fs_h2 24 / fs_h1 46 / line_height 25`；行高 34，表头 36，chrome 56，rail 244/84，margin 300，滚动条 10。三档只留 `TypeScale` 枚举做测试对照，发布构建只读 Standard。
- QSS 用 `string.Template` + `$token`（`style.qss.tmpl` 里 `QFrame#rail { background: $rail_bg; }`）。**不用 `str.format`**：QSS 的 `{}` 会和占位符打架。`render_qss(tokens)` = `Template(path.read_text()).safe_substitute(asdict(tokens))`；`safe_substitute` 保证漏写占位符时不会抛异常，测试里断言残留 `$` 为 0。
- 应用：`ThemeManager.apply(mode)` → 解析 token → `QApplication.setStyleSheet(render_qss(t))` → `QApplication.setPalette(t.palette())`（原生菜单/滚动条/QMessageBox 跟色）→ `emit themeChanged(tokens)`。自绘控件（`HardShadowButton`：偏移 `shadow_offset` 的实心矩形，无模糊；`StampLabel`：2px `signal_dark` 边框 + `-8°` 旋转；`PartStrip`：done=`ok_text`、active=`signal`、queued=`rule`、failed=`signal_dark`、paused=`ink3`；`ShimmerBar`：`QPropertyAnimation` 位移渐变，`reduced_motion` 时停）都在 `themeChanged` 里 `update()`，`ThemeIconCache` 清空。
- 高 DPI：Qt6 默认缩放，`QGuiApplication.setHighDpiScaleFactorRoundingPolicy(PassThrough)`；装饰图（`PlateWidget`、等高线）用 `QPainter` 矢量画，或在 `devicePixelRatio` 变化时重建缓存 `QPixmap`；不用 1x 位图。
- 字体：`font_ui` = `Bahnschrift → Segoe UI → Microsoft YaHei UI`，`font_mono` = `Cascadia Mono → Consolas → DejaVu Sans Mono`。**许可**：Bahnschrift 是 Windows 系统字体，不可随 exe 再分发——只按族名引用，`QFont.exactMatch()` 失败就回退；Cascadia Mono 为 SIL OFL 1.1，可打包。因此 `theme/fonts.py` 在启动时 `QFontDatabase.addApplicationFont("resources/fonts/CascadiaMono*.ttf")`（只打包 OFL 字体），Bahnschrift 缺失时整站退到 `Segoe UI`，中文退到 `Microsoft YaHei UI`。`QApplication.setFont(QFont(font_ui, fs_body))`。
- reduced motion：Qt 没有跨平台的“减少动效”查询，用设置项 `appearance/motion = auto|reduced`（默认 auto，Windows 下可选读 `SystemParametersInfo(SPI_GETCLIENTAREAANIMATION)`），结果落到 `tokens.reduced_motion`：关闭 stagger 45ms、shimmer、toast 滑入与 modal 上浮（直接显示）。

## 7. i18n 落地

`Translator(QObject)`（`ui/i18n/translator.py`）是全 UI 唯一的取词入口：

```python
class Translator(QObject):
    languageChanged = Signal(str)
    def tr(self, key: str, default: str, /, **params: object) -> str
    def set_language(self, lang: str) -> None          # 热切换，不重启
    def language(self) -> str                          # "zh-CN" | "en-US"
    def available(self) -> list[LanguageInfo]
    def register_fallback(self, namespace: str,
                          resolve: Callable[[str], str | None]) -> None   # 插件包（同一 Translator）
    def unregister_fallback(self, namespace: str) -> None
    def missing_keys(self) -> set[str]                 # 开发诊断；CI 断言为空集
```

- **包结构**：`ui/i18n/locales/zh-CN.json` / `en-US.json`，扁平点分键（`nav.entries`, `entries.th.key`, `upload.state.uploading`, `probe.step.auth`, `theme.short.eye`），与 prototype §6 完全同键，便于对照。`_meta` 开头的键（版本、复数规则）加载时跳过。包随 exe 走 `resources/locales/`（PyInstaller `datas`）。
- **查找链**（ADR-015，唯一口径）：当前语言 → `zh-CN` → **调用方传入的 `default` 文本** → `"—"`。**永不显示键名**：即使语言包损坏、键完全缺失，用户看到的是 `default` 或 `—`，不是 `entries.th.key`。第二级是 i18n.feature 要求的回退；第三级保证“不显示键名”，第四级保证“不显示空白”。缺键同时写 `WARNING` 到开发日志并计入 `missing_keys()`；`default` 会掩盖缺键，所以 CI 必须断言 `missing_keys() == set()`（允许兜底，不允许缺键）。
- **占位符与复数**：`{name}` 单花括号，`value.format_map(_SafeDict(params))`（缺参数保留原样、不抛 `KeyError`）；`{{`/`}}` 转义。复数走 `key.one` / `key.other`，`tr("upload.parts", "{n} 个分片", n=n)` 时自动按 `n` 选形并注入 `n`；zh-CN 恒用 `other`。不引 Babel/ICU（只有 zh/en 两语），将来加 ru/ar 再换。
- **数值与单位**：`i18n/locale_format.py: LocaleFormatter(QLocale(lang))` 提供 `int(n) / num(n, digits) / bytes(n) / dt(ts) / ago(ts) / eta(sec)`；字节单位 `B/KiB/MiB/GiB` 两种语言一致（只本地化数字分隔符）；进度条与无障碍文本共用同一格式化结果，避免“说的和看的不一致”。
- **retranslateUi() 约定**：
  1. `Translator.languageChanged` → `MainWindow._on_language_changed`：先 `qApp.removeTranslator(qt_translator)` + 装新 `qtbase_<lang>.qm`（只影响 Qt 内建按钮/菜单），再对注册过的 `Retranslatable`（页面、`ToastHost`、`ProbePanel`、`EntryDialog` 若开着）调用 `retranslateUi(tr)`；
  2. 页面只改 `setText/setPlaceholderText/setAccessibleName/setToolTip`，**不重建控件**——因此选择、焦点、滚动位置、上传断点天然不丢（i18n.feature 明确要求）；
  3. 控制器收到 translator 变化后刷新派生文案并 `emit languageChanged()`：`EntriesTableModel.retranslate()` 发 `dataChanged(topLeft, bottomRight, [DisplayRole, ToolTipRole])` + `headerDataChanged`，`EntryFilterProxyModel` 重新过滤（匹配用原文，不受影响），chips 计数文案重算。两条路径不重叠：页面文案由 `retranslateUi` 负责，数据区文案由控制器 + 模型负责。
- **热切换**：只换 dict 与 QSS 无关；不重启、不写盘（除 `ui.toml` 的 `[i18n] language`）。语言包损坏：`Translator` 捕获解析异常 → 回退 zh-CN + toast 提示路径，不阻塞进入主界面（i18n.feature）。
- **插件语言包**：插件文本走**同一个** `Translator`（没有独立 `PluginI18n` 层），激活时用 `register_fallback("plugin.<id>.", resolve)` 挂到核心查找链上，键空间固定 `plugin.<id>.`；核心键永远优先，插件查不到自己命名空间就落到调用方给的 `default`，不会污染或覆盖内置键。插件停用/启动期被禁用时 `unregister_fallback` 并触发一次 retranslate（页面已不存在，只清派生文案）。
- **`.qm` 只用于 Qt 内建**：路径 `QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)` 下的 `qtbase_zh_CN.qm` / `qtbase_en.qm`；不生成业务 `.ts`。这样偏离 STACK-ANALYSIS §6 的原因：业务文案要运行时热切、缺失键诊断、插件合并，`QTranslator` 三者都别扭；`tr()` 是唯一入口，替换实现只需改一个文件。
- **永不翻译**：`key/dest/sync/sha256` 字段名、对象 key、dest 内容、S3 原始错误。落地为王：`i18n/guards.py: PROTOCOL_FIELD_NAMES = frozenset({"key","dest","sync","sha256"})`，`Translator.tr()` 命中该集合直接返回原串；TOML 预览与错误详情拼接都走原值。

## 8. 固定外壳与滚动

| 容器 | 最小高/宽 | 最大 | 策略 |
|---|---|---|---|
| 窗口 | 1280×800 | 无上限（全屏） | `setMinimumSize(1280,800)`；`restoreGeometry` 后 clamp 到可见屏幕 |
| chrome | 56 | 56 | `setFixedHeight` |
| rail | 宽 244/84，高 0 | 高随窗口 | `setFixedWidth`；内部 `QListWidget` 纵向滚动，`setMinimumHeight(0)` |
| sheet 页滚动区 | 0 | 无 | `QScrollArea.widgetResizable(True)`、`setMinimumSize(0,0)`、`frameShape(NoFrame)` |
| 表体 | 240 | 无（拉伸吸收剩余） | 优先 `stretch` 而不是 clamp：内容布局里表格 `stretch=1` + `setMinimumHeight(240)`，窗口越高表越高；只有最小高度之和超过视口才出现页面滚动条 |
| 队列 | 280 | 无 | 同表体：`queueScroll` 用 `stretch=1` + 最小 280 |
| TOML | 160 | 260 | `setMaximumHeight(260)`，超出自身滚动 |
| margin | 宽 300 | 高随窗口（窄模式 320） | 独立 `QScrollArea`；横向滚动条永远关 |
| modal body | 0 | 视口 60% | `QDialog` 内 `QScrollArea`，头/脚固定 |

`QTableView` 的表头天然固定在 `viewport` 之外（`horizontalHeader()`），无需 sticky 技巧：`verticalHeader().setVisible(False)`、`horizontalHeader().setSectionResizeMode(...)`、`setVerticalScrollMode(ScrollPerPixel)`、`setWordWrap(False)` + `verticalHeader().setDefaultSectionSize(row_height)` 保证行高恒定；表头文本由 `headerData` 提供，切语言时 `headerDataChanged`。

**不让内容把窗口撑大**的清单（每条都是踩过的坑）：

- 所有页面与页面内布局容器 `setMinimumSize(0,0)`，`QSizePolicy(Expanding, Expanding)`；`QStackedWidget` 用 `QSizePolicy(Ignored, Ignored)`，否则它的 `sizeHint` 取所有页最大值，最宽的页会把窗口顶大。
- 长路径/长 key 用 `ElidedLabel(QWidget)`（自绘 `QFontMetrics.elidedText`），**不要**给 `QLabel` 设 `setMinimumWidth`；`QLabel.setWordWrap(True)` 的说明文字要 `setMinimumWidth(0)`。
- 表格 `setMinimumWidth(0)` + `setHorizontalScrollBarPolicy(AsNeeded)`；`QHeaderView` 用 `Interactive` 让用户调列宽，切换语言后不自动撑宽（只 `resizeSection` 一次首帧）。
- 不用 `QScrollArea` 包整个窗口；`QMainWindow` 不加 `QDockWidget`。
- 断点 1400 只改 rail 宽度与 margin 归属，不改任何尺寸 token（主题与密度无关）。

## 9. 弹窗 / toast / 确认

- **EntryDialog**（720 宽）：字段 `key`（选中文件后自动填）、`dest`（空 = 默认规则）、`sync` 开关、只读 `size` 与 `sha256`；**`local_path` 行带“选择本地文件…”按钮**（R2-04）：新建条目走 `probe_file` 回填 size/sha；已入库的导入条目（`origin=import`）该行默认显示“未绑定”（`—`），选择文件后调 `EntriesController.attach_local_file(id, path)` 立即回填 `size`/`sha256`（`status` 不变，发布前置的 `ENTRY_LOCAL_FILE_MISSING` 随之清除）；`size` 为 `NULL` 时对话框与表格都显示 `—`，**不显示 `0`**。下方 `DestPreview(QWidget)` 实时显示解析结果与规则（`default/dir/same/rename`），进入时即计算（纯函数，UI 线程，不 IO）；重复 dest 时显示警告（不阻止保存，阻止导出）。保存时统一校验，错误以 `state="invalid"` dynamic property 落在字段上并在字段下显示文案，焦点跳到首个错误字段；`Esc` = 取消（有未保存改动时二次确认）。
- **DeleteDialog** 两步：第 1 步确认“从本地移除”；勾选“同时删除桶内对象”后展开红色危险区，必须再勾“我确认删除远端对象”才启用主按钮（文案 `删除条目并删除远端对象`），默认焦点在“取消”。远端删除由 `EntryService.delete(..., delete_remote=True)` 入队执行，UI 不直连存储。
- **ImportDialog**（M1）：选择 `sync_map.toml` → 预览解析结果（条数、跳过项、语法错误行列）→ 确认后 `EntriesController.import_map(path)`；语法错误时禁用“导入”并定位行列，不写库。
- **ObjectDetailsDialog**：`UploadController.open_details(job_id)` 打开，只读显示 checksum level（`full_object`/`composite`/`local_only`）、`part_states`、实际 part size、`class_a_estimate`、最近错误；数据来自 `CatalogService.job_snapshot`，不在 UI 线程查库。
- **ConfirmDialog**：清空工作区等破坏性操作专用，固定“取消”为默认焦点，正文写明影响面（删本地不删桶）。
- **冲突横幅** `ConflictBanner(QFrame)`：`ConflictRole` 有任何 true 时显示（文案含路径与条目数），“查看冲突” → `proxy.set_conflict_only(True)`；导出按钮 `setEnabled(False)` + tooltip 写明原因；冲突解除自动隐藏。
- **ToastHost**：最多 4 条，FIFO 丢最旧（不排队缓冲，避免过期信息）；每条 `QTimer(4700ms)` 自动消失，可点击关闭；`QWidget` 浮层 `raise_()` 于右下，`setFocusPolicy(NoFocus)`，不抢焦点、不 modal、不阻塞上传；类型 `info/ok/warn`（图标取 `ThemeTokens`）。连续相同 `(kind, key, params)` 合并为“×N”。reduced-motion 直接出现。
- **焦点陷阱**：`QDialog` + `a11y.FocusTrapFilter(QObject)`（`eventFilter` 装在所有子控件上，`Tab` 到末个回首个、`Shift+Tab` 反向），`Esc` 走 `QDialog.reject()`；`QDialog.exec()` 保证应用级模态，遮罩 `QWidget` 半透明取 `paper` 的 alpha。

## 10. 无障碍与键盘

- 焦点顺序：`chrome → rail → sheet 头动作 → 页面内容 → margin`，用 `QWidget.setTabOrder` 显式串起来（不依赖创建顺序）；`QListWidget#railList` `setTabKeyNavigation(False)`，Tab 进列表后上下键切页、Tab 离开，避免 5 个按钮逐个占焦点。
- `/` 聚焦条目搜索：`QShortcut(QKeySequence("/"), window)`，`WindowShortcut` 上下文；handler 先判断 `QApplication.focusWidget()` 是否为 `QLineEdit/QPlainTextEdit`，是则把 `/` 转发给输入框（否则用户在搜索框里打不出 `/`）。`Esc`：有 modal 关 modal；无 modal 时清空搜索并回到表体。
- Tab 循环只在 modal 内成立（§9）；主窗口内 Tab 线性遍历，不循环。
- `accessibleName / accessibleDescription` 设置点：`entriesTable`（`entries.table.aria`）、`entrySearch`（`entries.search.aria`）、每个状态 chip（名称含数量：`entries.filter.draft` + `(3)`）、`PartStrip`（`upload.parts.aria` 描述“7 分片，完成 5，在传 1，失败 1”）、`TomlPreview`（`export.preview.aria`）、`railList`（`nav.aria`）、`margin`（`a11y.sheet.region`）。切语言时这些同步重设（`retranslateUi`）。
- 对比度：正文 `ink` on `paper` ≥ 4.5:1，大字号与图标 ≥ 3:1，焦点环 `focus_ring` 对相邻底色 ≥ 3:1；由 `tests/ui/test_theme_contrast.py` 对 3 套 token 逐对断言（WCAG 相对亮度公式，纯 Python，无依赖）。
- 颜色不作唯一信息：状态同时有文字，冲突行有左侧橙条 + 横幅 + 文字；失败有错误码。
- 键盘全家桶：`Enter` 编辑选中行、`Delete` 删除（确认）、`Space` 切 `sync`、`Ctrl+A` 全选、`Shift+F10` 上下文菜单、`F5` 刷新（远端状态/目录）、`Ctrl+1..5` 切页、`Ctrl+F` 等价 `/`。快捷键集中在 `ui/shortcuts.py: SHORTCUTS`（唯一来源）；插件 v1 不注册快捷键，若将来放开也走这张表（§11）。
- toast 的屏幕阅读器播报：`QAccessibleAnnouncementEvent`（Qt ≥ 6.8，`hasattr` 保护）；低版本降级为 `QAccessible.updateAccessibility(QAccessibleEvent(widget, Alert))`，不阻塞交互。

## 11. 插件 UI 扩展点

`ui/plugin_host.py: PluginUiHost(QObject)` 在 **T-main**（UI 线程）消费 `PLUGIN-CONTRACT.md` §11 的描述符并构建界面；描述符类型定义在 `bucket_publisher/plugin_api.py`（不 import PySide6），本文件不重复定义字段，只规定 UI 侧如何消费与降级。

| 描述符 | 字段（以契约文档为准） | UI 侧消费 |
|---|---|---|
| `UiPageDescriptor` | `page_id, title_key, icon, order, requires_profile` | rail 第 6 项起追加（内置 5 页序号固定，插件 `order` 从 100 起）；`requires_profile=True` 且无 profile 时禁用并给 tooltip；页面标题、kicker 由 `SheetHead` 复用内置渲染 |
| `UiActionDescriptor` | `action_id, title_key, menu ∈ {entries,upload,sources,settings,tools}, order, requires_selection` | 按 `menu` 注入对应页 `SheetHead` 的动作区；`tools` 进 chrome 的溢出菜单；`requires_selection=True` 时 enabled 跟 `SelectionSnapshot` 走，点击前重取一次快照 |
| `SettingsSectionDescriptor` + `SettingField` | `order, section_id, fields[]`（`name/type/default/min/max/choices/label_key/help_key/advanced`） | 设置页末尾追加声明式块，表单由 `SettingsFormRenderer` 按 `SettingField.type` 生成（bool→`QCheckBox`、enum→`QComboBox`、int/float→`QSpinBox/QDoubleSpinBox` + 范围校验、duration_s→秒输入），**插件不建控件**；键落 `data_dir/plugins/<id>/config.toml` 的 `[settings]`（与契约 §2.5/§6 一致），**不写 workspace DB** |

`PluginUiHost`（`ui/plugin_host.py`，实现契约里的 `UiPluginHost` Protocol，**同一实例**，不建两份、不叫 `PluginUiContext`）提供：

| 成员 | 说明 |
|---|---|
| `tr(key, default, **params)` / `current_locale` | 与核心同一条查找链（当前语言 → zh-CN → `default` → “—”）；核心键优先，插件自己的键按 `plugin.<id>.` 命名空间解析；参数格式化与复数规则同核心 |
| `tokens: ThemeTokens` + `themeChanged` 信号 | 只读快照；自绘控件连此信号重绘，不缓存 hex |
| `snapshot() -> UiSnapshot` + `stateChanged` | 条目计数、选中、上传队列的**只读快照**（与控制器收到的节流数据同源）；插件页因此不需要 I/O，符合契约“`ui_page` 是纯视图” |
| `selection() -> SelectionSnapshot` | `entry_ids` / `job_ids` 冻结快照，不是控件引用 |
| `run_background(fn, *, on_success, on_error, name) -> CancelToken` | 包 `TaskRunner`（§5），回调保证在 UI 线程；页面/动作销毁时由宿主统一 cancel |
| `notify(level, key, **params)` | 转 `ToastHost`；替代“插件自己弹窗” |
| `open_workspace_dir()` / `diagnostic(code, **fields)` | 打开工作区；诊断进 `PluginDiagnostic` 通道 |
| `style_namespace` | `plugin_<id 中 . 和 - 换 _>`；插件根 `QWidget.setObjectName(f"plugin_page_{page_id}")`，QSS 选择器写成 `QWidget#plugin_page_x QPushButton { ... }` |

不提供：主窗口引用、`Translator` 实例、控制器对象、`EventBus.publish`、`QApplication`、`UiSettings`/`ui.toml` 全局键、`config.toml` 全局键。任务书里的“父窗口”按契约收窄为“不建顶层窗口、提示走 `notify`”，避免插件用自己的窗口绕过主题与无障碍。

失败处理（与契约 §11 对齐）：

1. `page_descriptor()` 抛异常 → 该页**不出现**在 rail，记诊断。
2. `create_page(host)` 抛异常 / 返回 `None` / 返回非 `QWidget` → 该页以 `PluginErrorPage(QWidget)` 顶替：插件标题 + 诊断码 + “重试构建”按钮，rail 项保留但标记不可用；不弹崩溃对话框，其它页与内置功能不受影响。
3. `invoke()` 抛异常 → toast（`plugin.error.invoke`）+ 诊断，动作保持可用（可重试）；同一动作 60s 内 ≥3 次失败 → 只禁用该动作。
4. 所有插件回调经 `host.guarded(plugin_id, action_id)`：捕获 `Exception`（不吞 `KeyboardInterrupt/SystemExit`），记 `PluginDiagnostic`，绝不把异常 re-raise 回 Qt 事件循环（Qt 槽里漏出的异常会走 `qFatal`，等于关窗）。

快捷键：v1 契约**禁止**插件注册快捷键（`PLUGIN-CONTRACT.md` §11 禁止列表含“注册全局快捷键”），插件只能通过菜单动作触发。若后续放开，规则固定为：只能由宿主在 `shortcuts.py: SHORTCUTS` 统一注册（插件不得建 `QShortcut`）；必须含 `Ctrl`/`Alt` 且非单字符；与内置键或先注册者冲突时**丢弃插件的**并记诊断（后到者不覆盖、不静默换键）；`menu` 内动作的 `Alt+<字母>` 助记符由宿主按动作顺序分配，冲突即降级为无快捷键。

## 12. 状态与持久化

UI 只碰**两个应用级 TOML 文件**（都在 `data_dir`），没有一个 UI 偏好进 sqlite；两个适配器都在 `infrastructure/config/`，由 `app.py` 注入（`ui/` 不 import `infrastructure`、不开文件）。

| 文件 | 适配器 | 内容 |
|---|---|---|
| `data_dir/ui.toml` | `infrastructure/config/ui_settings.py: UiSettings`（实现 `UiSettings` 端口；`mkstemp → fsync → os.replace` 原子替换） | 本机 UI 偏好（下表 `[window]`/`[appearance]`/`[i18n]`/`[entries]`/`[shell]`/`[onboarding]`） |
| `data_dir/config.toml` | `infrastructure/config/toml_config.py`（实现 `ConfigStore` 端口） | 业务配置：`[workspace] active_profile_id`、`[upload]` 阈值/并发/`session_ttl`/重试超时、`[probe]` 缓存 TTL、`[export]` 默认目录与 `last_path`/`last_sha256`/`last_at` |

```toml
# data_dir/ui.toml —— 只存本机 UI 偏好，与业务配置/实体/凭据互不重叠
[window]
geometry = "..."        # QMainWindow.saveGeometry() 的 base64
state = "..."           # saveState()：dock/工具栏/分栏
[appearance]
theme = "system"        # system | default | dark | eye-care
motion = "auto"         # auto | reduced
[i18n]
language = "zh-CN"      # zh-CN | en-US；只影响本机界面，不进 sync_map.toml
[entries]
column_widths = [220, 260, 90, 120]
[shell]
rail_collapsed = false  # 显式折叠优先于 <1400 断点默认
[onboarding]
done = false            # 首启引导只跑一次
```

边界（与 [ARCHITECTURE.md](ARCHITECTURE.md) §7 同文，存储互不重叠、不双写）：

- **`ui.toml` 只存本机 UI 偏好**：窗口几何/状态、主题、动效、语言、列宽、rail 折叠、引导标记。恢复几何后 clamp 到可见屏幕，不合法则居中 1440×900。**不用 `QSettings`、不写注册表、不写 `%APPDATA%`**——统一落 `data_dir`，便于排障、导出诊断包与企业策略审计。
- **当前 profile 指针不在 `ui.toml`**：`active_profile_id` 的唯一权威是 `config.toml [workspace] active_profile_id`（ARCH §7/§9），启动以它为准。
- **连接状态不进任何 TOML**：在线/离线由 `ConnectivityState` 从 `profile_capabilities`（`probed_at` + 各 flag + `profile_capability_degraded`）与本次运行的探测结果推导（R2-14，启动零网络）；**失败原因不落库也不落 TOML**，只进日志与诊断包——库里没有 `entries.last_error` 这样的列。
- **桶参数与上传断点是实体数据**，在目录（sqlite）里：桶参数经 `CatalogService`（`profiles` + `profile_capabilities`）读写，断点经 `UploadEngine`；UI 不直接 `UPDATE`，也不把桶参数抄进 `config.toml`。
- **上传策略是应用配置**：`single_put_threshold`/`part_size`/`max_parts_in_flight`/`max_concurrent_jobs`/`session_ttl` 只在 `config.toml [upload]`，由 `SettingsController.save_upload_policy` 写；**不写 sqlite、不写 `ui.toml`**。生效时机是下一个 job / 下一次 replan，进行中的 job 不改参数（续传一律以 `session.part_size` 为准）。
- **失败原因的展示**：`TaskCard` 与 `ObjectDetailsDialog` 的 `error_code`/`error_detail` 来自 `JobFinished` 事件；重启后历史失败只在 `data_dir/logs/publisher.log`，详情面板给“打开日志”入口，**不读数据库错误列**。
- **写坏保护**：两个文件都是原子替换；解析失败 → 回退代码默认值 + 设置页 banner 显示路径 + `WARNING config.invalid`，**不覆盖坏文件**。
- **工作区路径**不在两个 TOML 里：由 `app.py` 读写 `data_dir/workspace.json`（最近工作区指针），与业务配置分离。

首启引导 `dialogs/first_run.py: FirstRunWizard(QDialog)`：**第 0 步工作区选择**（新建/选择目录，拒绝 UNC/网络盘，WAL 依赖本地盘）→ 第 1 步语言（默认按系统语言命中 zh-CN/en-US，可改）→ 第 2 步桶配置（可跳过），完成后写 `ui.toml` 的 `[onboarding] done` 与 `[i18n] language`；若走了第 2 步桶配置，同时写 `config.toml [workspace] active_profile_id`。跳过则在 Overview 显示引导 CTA。设置页提供“清空工作区”入口：`SettingsController.clear_workspace()` → `ConfirmDialog` 二次确认（说明“删除本地条目/草稿/断点，不删桶内对象、不删已导出文件”）→ `CatalogService.clear_workspace`。

## 13. 测试

`pytest-qt`，`tests/conftest.py` 在导入 PySide6 前 `os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")`；`qapp` fixture 用 `["-platform", "offscreen"]`。CI 在 Linux 容器里跑同一套（STACK-ANALYSIS §10）。

| 层 | 测试点 | 文件 |
|---|---|---|
| 模型 | 行列数、每个角色返回值、`SYNC` 的 `setData` 只调一次 `set_sync`、`EntryChanged` 追加走 `rowsInserted`、`retranslate()` 发 `dataChanged` | `tests/ui/test_entries_model.py` |
| 代理 | 搜索命中 key/dest/sha 三处、大小写、状态筛选组合、冲突筛选、`SortRole` 让 size 按数值排（不是字符串） | `tests/ui/test_entries_proxy.py` |
| 控制器 | 注入 Fake 服务：每个方法只调一次对应用例、不 import boto3/sqlite3（`sys.modules` 断言）、`errorRaised` 走 `qtbot.waitSignal`、跨线程调用被调试断言拦下 | `tests/ui/test_controllers.py` |
| 主题 | 4 种 mode 都能渲染、QSS 里无残留 `$`、3 套 token 对比度断言、`colorSchemeChanged` 后 token 变 | `tests/ui/test_theme.py` |
| 翻译 | 两包键集一致、切语言发 `languageChanged`、缺键走 `default` 链（**不出现键名**）、`missing_keys()` 为空集、`register_fallback/unregister_fallback`、TOML 字段名不被翻译、`{name}` 缺失参数不抛 | `tests/ui/test_i18n.py` |
| 线程/节流 | 灌 200 条 `JobProgress`，断言模型更新 ≤ 12 次且终值精确；`JobFinished` 前必 flush | `tests/ui/test_progress_throttle.py` |
| 插件 | `create_page` 抛异常/返回非 `QWidget` 时 `MainWindow` 仍能 `show()`、内置 5 页可用、该页变 `PluginErrorPage`；动作异常只禁用它自己（≥3 次/60s）；`snapshot()`/`notify()` 可用 | `tests/ui/test_plugin_host.py` |
| 导入/绑定/清空/详情 | `ImportDialog` → `import_map` 只调一次、语法错误不写库；`EntryDialog` 的“选择本地文件…”对导入条目只调一次 `attach_local_file` 并回填 SIZE/SHA，未绑定时 SIZE/PLAN 显示 `—`；`clear_workspace` 必须经二次确认才调用用例；`open_details` 打开详情且显示 checksum level；PLAN 列 tooltip 与实际 part size 一致 | `tests/ui/test_dialogs.py` |
| 外壳 | 1280×800 / 1440×900 下 `window.size() == 设定值`、无横向滚动、rail 折叠、margin 归属正确、表头始终可见 | `tests/ui/test_shell.py` |
| 持久化（`ui.toml` / `config.toml`） | 主题/语言/动效/列宽/rail 折叠/onboarding 与几何只写 `ui.toml`；上传策略只写 `config.toml [upload]`；两文件键集不交集；原子写（monkeypatch `os.replace` 抛错 → 旧字节不变）；坏文件回退默认 + banner 指路径且不覆盖；`ui/` 里没有自建偏好封装、不出现 `QSettings`（AST 断言）；重启后几何与列宽还原并 clamp | `tests/ui/test_persistence.py` |
| 失败原因展示 | `JobFinished(outcome=failed)` 后卡片保留 `error_code`/`error_detail`；重启后详情面板给“打开日志”入口且**不读 DB 错误列**（断言无 `last_error` 查询） | `tests/ui/test_upload_view.py` |

**截图回归结论：不作为门禁。** 理由：字体回退（Bahnschrift 有无）、ClearType 与抗锯齿、DPI 缩放、Windows 版本都会改变像素；QSS 尺寸又随 token 调整，像素 diff 的维护成本高于收益。折中：`tests/ui/test_snapshots.py` 用 `widget.grab()` 生成 3 张基准图（1440 浅色 / 1440 深色 / 1280 折叠）供人工评审与文档用，CI 只断言“尺寸、可见性、控件数量”等结构化条件；真正需要像素级验收时按里程碑手工跑一次。

## 14. 已裁决记录（原“待定问题”，只记录理由）

1. **缺键的最终表现**：`Translator.tr(key, default, **params)` 链 = 当前语言 → zh-CN → `default` → “—”，
   **永不显示键名**（I1/ADR-015）。原型显示键名的做法作废；`missing_keys()` 进 CI 防 `default` 掩盖缺键。
2. **SheetHead 固定 vs 随页滚动**：固定（I2/ADR-010）。页头动作滚动时消失会造成“动作找不到”，接受 112px 内容损失。
3. **断点 1400**：采用 1400（I3/ADR-010）。最小窗口就是 1280，用 1280 做断点则折叠态永不出现。
4. **margin 重排方式**：跨断点 re-parent 并手动恢复滚动位置（I4/ADR-010）。代价是一次滚动位置重置，可接受。
5. **上传队列的视图形态**：v1 用 `QScrollArea + TaskCard`（I5）；任务数 ≥ 40 时才考虑 `QListView` + 简化卡，
   由性能测试决定，不预先切换。
6. **UI 偏好落点**：从 `QSettings` INI 改为 `data_dir/ui.toml`（ADR-019）。理由：偏好与业务配置共用一套 TOML、
   一套原子写、一套坏文件回退与诊断包边界；`%APPDATA%` 注册表/INI 与 `data_dir` 双写会让“导出诊断包”
   漏掉真正生效的偏好。代价：老 INI 不做自动导入（v1 未发版，无存量），`ui.toml` 语法坏时本次运行回落默认值。
