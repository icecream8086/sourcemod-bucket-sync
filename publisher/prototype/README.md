# Bucket Sync Publisher — HTML/CSS/JS 交互原型

面向后续 PySide6 实现的**静态交互原型**：不接网络、不读写文件系统，所有桶、凭据、条目与上传进度均为内存 mock。用于对齐信息架构、视觉语言、状态文案与交互流程。

- 入口：`index.html`（直接双击打开即可）
- 也可以：`cd publisher/prototype && python3 -m http.server 8000`，然后访问 `http://127.0.0.1:8000/`
- 无构建步骤，无 npm / 打包器 / 前端框架。**未使用 Vue 3 + Element Plus**；基础组件由 Bulma 提供，图标由 Lucide 提供。

---

## 1. 依赖（固定版本）

| 依赖 | 版本 | 用途 | 来源 |
|---|---|---|---|
| [Bulma](https://bulma.io/) | **1.0.4** | 布局、按钮、表单、表格、标签、modal、dropdown、menu、notification、message、progress | CDN：`https://cdn.jsdelivr.net/npm/bulma@1.0.4/css/bulma.min.css` |
| [Lucide](https://lucide.dev/) | **1.86.0**（UMD） | 全部图标（`<i data-lucide="...">` 自动替换） | CDN：`https://cdn.jsdelivr.net/npm/lucide@1.86.0/dist/umd/lucide.min.js` |

两套依赖同时放在 `vendor/` 中（与 CDN 同版本、未修改），用于无网络时演示：

- `vendor/bulma.min.css`（CDN 构建原文件）
- `vendor/lucide.min.js`（CDN UMD 原文件）

加载策略：优先 CDN；`<link>` 的 `onerror` 回退到本地 `vendor/bulma.min.css`，Lucide 在 CDN 缺失时用 `document.write` 注入 `vendor/lucide.min.js`。已用 Chromium 阻断 CDN 请求验证离线可用。

字体使用系统字体，不额外下载：显示/正文 `Bahnschrift` → 中文回退 `Microsoft YaHei UI`；数据标签 `Cascadia Mono` → `Consolas`。正式打包 exe 前需确认 Bahnschrift / Cascadia 的再分发许可，或替换为可打包的开源字体。

---

## 2. 设计方向：FIELD LEDGER / 等高线台账

把产品当成**野外测绘作业台 + 编辑部数据表**，而不是通用 SaaS：

- **纸面与墨色**：暖纸底（eye-care）、细网格、纸张噪点、等高线图版；数据区使用墨黑硬边线、贴纸式「硬投影」，像印刷校样。
- **字形分工**：Bahnschrift 做标题、按钮与界面；Cascadia Mono 做所有数据标签（key、sha256、MiB、Class A、请求数、状态码）；中文回退雅黑 UI。标题用压缩字宽与负字距，数据用等宽，形成“测绘图纸 + 清单”的对比。字号由一套模块化比例 token 驱动（1.125 / 1.2 / 1.25 三档可切，默认 1.2）。
- **不对称强网格**：顶部工具带、左侧 Sheet Index 深色导航、中央 sheet、右侧「图版/缓存/作业备注」margin；sheet 头部用编号、图码、REV 印章。桌面 1280/1440 两档布局，窄屏收起 rail 文字并把 margin 移到内容下方。
- **编辑器细节**：双线分隔（粗实线 + 细线）、表格首列序号、双语表头（TOML 字段名固定英文 + 小号解释）、数据截断带 tooltip、裁剪角标（modal）、QC 图章、比例尺/指北针。
- **克制动效**：视图切换 stagger（45ms 步进）、进度 shimmer、抽屉/modal 上浮、toast 滑入；全部在 `prefers-reduced-motion` 下关闭。没有 landing page 式的大动画。
- **诚实占位**：Folder/tar.zst/Workshop-CDN 与 Local files 同级展示，明确 `COMING SOON / 未迭代`，按钮 `aria-disabled`，点击只提示未启用，不产生假进度或假成功。

主要文件：

| 文件 | 内容 |
|---|---|
| `index.html` | 应用骨架、5 个视图、margin、modal 宿主、toast 区域 |
| `styles.css` | 主题 token、Bulma 覆盖、app chrome/rail/sheet/margin、签名视觉（gauge、part map、图版、印章） |
| `app.js` | mock 状态、i18n、渲染、主题/语言/字号比例持久化、上传模拟、对话框、toast |
| `vendor/` | Bulma / Lucide 离线副本 |

---

## 3. 主题：4 个选项，默认跟随系统

主题按钮在右上角（Lucide `sun-moon`），菜单 4 项：

| 选项 | 实际 `data-theme` | 说明 |
|---|---|---|
| **System / 跟随系统**（默认） | `default` 或 `dark` | 由 `prefers-color-scheme` 决定，监听系统切换实时更新 |
| **Default** | `default` | VS Code 浅灰，`#f3f3f3` 底 / `#1e1e1e` 前景 |
| **Dark** | `dark` | VS Code 深灰，`#1e1e1e` 底 / `#d4d4d4` 前景（“白色”指暗色下的浅色前景） |
| **Eye-care** | `eye-care` | 延续本原型的暖纸色，不是通用米黄 |

持久化：`localStorage['bsp-theme']`，取值 `system | default | dark | eye-care`；首屏在 `<head>` 内联脚本里解析，避免 FOUC。语言持久化：`localStorage['bsp-lang']`（`zh-CN | en-US`）。

### 语义 token 与 hex

token 全部在 `styles.css` 顶部按 `[data-theme]` 定义；组件不直接写死颜色。

| Token | Eye-care | Default | Dark |
|---|---|---|---|
| `--paper` | `#F1EBDD` | `#F3F3F3` | `#1E1E1E` |
| `--paper-raised` | `#F7F2E6` | `#FAFAFA` | `#252526` |
| `--paper-sunk` | `#E9E1CF` | `#E9E9E9` | `#2D2D2D` |
| `--paper-deep` | `#DED3BB` | `#DCDCDC` | `#383838` |
| `--ink` | `#171610` | `#1E1E1E` | `#D4D4D4` |
| `--ink-2` | `#3A382D` | `#383838` | `#C2C2C2` |
| `--ink-3` | `#6B6757` | `#666666` | `#9A9A9A` |
| `--ink-4` | `#75705E` | `#6E6E6E` | `#8C8C8C` |
| `--rule` / `--rule-strong` | ink @ 17% / 36% | ink @ 16% / 34% | ink @ 16% / 32% |
| `--signal`（安全橙） | `#E0532B` | `#E0532B` | `#E0532B` |
| `--signal-dark`（暗底可读） | `#B43D1B` | `#A83A16` | `#FF9166` |
| `--lime`（酸性黄绿） | `#C7E32E` | `#C7E32E` | `#C7E32E` |
| `--ok-text` | `#47520F` | `#4A530B` | `#D6ED66` |
| `--rail-bg` / `--rail-fg` | `#14140F` / `#F1EBDD` | `#E7E7E7` / `#1E1E1E` | `#181818` / `#D4D4D4` |
| `--chrome-bg` | `#F6F1E5` | `#F3F3F3` | `#252526` |
| `--status-bg` | `#14140F` | `#1E1E1E` | `#111111` |
| `--toml-bg` | `#16150F` | `#1E1E1E` | `#141414` |
| `--paper-glow`（径向高光） | `#F8EEE2` @ 90% | 白 75% | 白 5% |
| `--grain-opacity` / `blend` | `0.42` / multiply | `0.22` / multiply | `0.16` / overlay |

> 说明：Eye-care 的页面底 = `#F1EBDD`，叠加 `#F8EEE2` 方向的暖色径向光；纸面 = `#F7F2E6` / `#FBF7EC`；正文墨 = `#171610` / `#241006`；强调 = `#E0532B` / `#FF9166`；酸性高亮 = `#C7E32E` / `#E6F59C`。这三组与当前原型一致，未换成通用 `#f4ecd8`。

切换主题不改变布局，只换 token；`color-scheme` 随主题切换，保证原生 `checkbox`/`select` 的对比度。

---

## 3.5 字号比例：3 档，默认 Standard（仅原型可切）

类型系统用 `--type-scale` 统一驱动 `font-size: calc(<基准 px> * var(--type-scale))`；小号文字用 `max(var(--type-min), …)` 设硬下限，避免 8.5–10px 那批在 compact 下变得不可读。装饰性印章/编号使用 `--type-min-deco: 9.5px`。

3 档只在 **Settings → 原型工具 → 字号比例（仅原型）** 出现，是演示用的密度开关，正式 exe 不应暴露。主题与字号相互独立（4 主题 × 3 档均可组合），切换只改 CSS 变量，不改布局结构。

| 档位 | 比例 | body | 可读下限 | h1 | 正文字高 | 推荐场景 |
|---|---|---|---|---|---|---|
| **Compact** | 1.125 | 15px | 10.5px | 33–45px | 1.55 | 1280 窗口、信息密度优先 |
| **Standard（默认）** | 1.2 | 15.5px | 10.75px | 35–49px | 1.575 | 1440 下的稳定档：表头 12px、状态 10.8px、行值 12.6px，兼顾可读与密度 |
| **Comfortable** | 1.25 | 16px | 11px | 38–53px | 1.6 | 长时间阅读 / 高 DPI / 演示 |

- 默认选 **Standard**：在 1440 的 rail + 内容 + margin 三栏下，数据表仍能一行放下关键信息；compact 适合更窄窗口，comfortable 的 1.25 会让表格更早截断，但 1280 仍不横向溢出。
- `localStorage['bsp-type-scale']` 持久化（`compact | standard | comfortable`），首屏在 `<head>` 内联脚本解析，避免 FOUC；与 System 主题的解析互不影响。
- 字号 token：`--type-ratio`（文档用比例）、`--type-scale`（实际倍率）、`--type-min`（可读下限）、`--fs-body / --fs-micro / --fs-h1 / --fs-h2 / --lh-body`（每档覆盖）。具体值以 `styles.css` 的 `[data-type-scale]` 块为准。
- 图版（Plate）里的等高线高程数字是装饰插画的一部分，保持固定光学尺寸；UI 中的 REV、编号、印章 No. 均 ≥ 9.5px。
- PySide6 没有 CSS `calc/max`：实现时把 3 档解析成 3 组 px token（见第 5 节），而不是在 QSS 里做公式。

---

## 3.6 固定外壳与内部滚动

外壳按 **1440×900** 设计、**1280×800** 为最小窗口，**文档本身不滚动**：

- `html, body { height:100%; overflow:hidden; overscroll-behavior:none; }`
- `.workbench { height:100dvh; max-height:100dvh; overflow:hidden; }`
- `.shell / .sheet / .sheet__scroll / .sheet__body / .views` 全部补 `min-height:0`，避免 flex/grid 子项被内容撑开。

滚动只发生在下列内部区域（原生 overflow，无 scroll-jacking）：

| 区域 | 实现 | 键盘/触控板 |
|---|---|---|
| rail 导航 | `.rail` `overflow-y:auto; min-height:0` | 焦点在导航内可滚动；轨道宽度 244 / 1280 以下 84 |
| 中央 sheet 内容 | `.sheet__scroll` `overflow-y:auto` + `tabindex="0"` + `aria-label` | PageDown / 触控板 / 滚轮，`overscroll-behavior:contain` 防止链到 body |
| 右侧 margin | ≥1440 时 `position:sticky; top:0; max-height:calc(100dvh - …); overflow-y:auto`；<1440 时随中央内容滚动 | `tabindex="0"`，可单独滚 |
| Entries 表体 | `.table-card .table-wrap` `max-height:clamp(240px, calc(100dvh - 510px), 540px); overflow:auto`，`thead th` 保持 `position:sticky; top:0` | 表体 `tabindex="0"`；滚动时表头固定 |
| Upload 队列 | `.queue` `max-height:clamp(280px, calc(100dvh - 430px), 720px); overflow-y:auto` | `tabindex="0"` |
| TOML 预览 | `.toml` `max-height:260px; overflow:auto` | 已有 `tabindex="0"` |
| modal body | `.modal-card-body` `min-height:0; overflow-y:auto`（头部/底部固定） | 焦点陷阱内可滚动 |

- 滚动条：全局 `scrollbar-width:thin` + 自绘 `::-webkit-scrollbar`（10px、墨色 thumb、纸色 border），rail 使用 rail-muted；`scrollbar-gutter:stable` 防止内容跳动。
- `overscroll-behavior:contain` 用在 sheet / margin / table / queue / modal body，滚到底不会带动外壳。
- 四主题 × 三档字号下，`documentElement` 的可滚动尺寸始终等于视口（1440×900 / 1280×800 无 body 横/纵向滚动），只由上述区域承担滚动。
- Qt 侧对应：`QMainWindow` 中央用 `QScrollArea`（sheet）+ 右侧 `QScrollArea`（margin）+ `QTableView`（表体自带滚动/固定 `QHeaderView`）+ `QPlainTextEdit`（TOML）；不要给顶层窗口加整体滚动。

---

## 4. 已实现的交互

**全局**

- 左侧 rail 5 个视图切换（`QStackedWidget` 等价物），视图切换 stagger；`/#entries` 之类的 hash 可直接打开。
- 语言切换（zh-CN / en-US）：导航、页面标题/副标题/导语、表头、按钮、状态、提示、错误、探针步骤、toast 全部即时切换；TOML 字段名、key/dest/sha256 不翻译；刷新后保持。
- 主题切换 + System 跟随 + 持久化；字号比例 3 档切换 + 持久化（仅原型 Settings 暴露）；`prefers-reduced-motion` 下关闭所有动效。
- 固定外壳：文档不滚动，仅 rail / sheet / margin / 表体 / 队列 / TOML / modal body 内部滚动；表头 sticky（详见 3.6）。
- Toast（`role=status`，可手动关闭，4.7s 自动消失，最多 4 条）；toast 不阻塞上传。
- 焦点可见（`:focus-visible`）、skip link、语义 landmark、表格 caption、modal 焦点陷阱与 `Esc` 关闭、`/` 快捷键聚焦条目搜索。

**Overview**

- 桶 / S3 连接 / catalog cache / 待上传 4 个仪表；缓存命中率、刷新时间。
- 3 个快捷动作（新增条目 / 发布待上传 / 导出清单）。
- 来源条：Local files = ACTIVE；Folder / tar.zst / Workshop-CDN = COMING SOON 占位（同级）。
- 最近发布表、队列快照（实时进度）、margin 图版、缓存与备注。

**Entries**

- 搜索 key / dest / sha256；状态筛选（全部/草稿/已上传/失败/已停用）带数量。
- 行内展示 key、解析后 dest + 规则标签（默认目标/目录/覆盖/重命名）、大小 + `PUT ×1`/`MP ×N · N REQ`、sha256、sync checkbox、状态、编辑/删除。
- 新增/编辑 modal：示例文件（mock）、dest 实时解析预览、字段级校验（空 key、URL key、dest 逃逸、非法 sha256）、重复 dest 警告、sync 开关。
- 删除确认：可选择“同时删除桶内对象”，需要**二次确认**（第二步红色危险区）。
- 重复 dest 冲突：冲突行左侧橙条 + 表头横幅 + “查看冲突” 自动筛选；存在冲突时导出被阻止。
- 启用/停用即时更新状态与计数；修改已上传条目的 key/dest 会提示需重新导出。
- 导出按钮/预览：只包含已上传且启用的条目 + 显式 `sync = false` 的条目。

**Upload**

- 5 个 mock 任务：2 个上传中（2 / 5 分片）、1 个单 PUT 暂停、1 个 multipart 失败（5/7 分片，`SlowDown`）、1 个完成。
- 每个任务显示单 PUT 或 N 分片、Class A 请求数、分片条带（完成/在传/排队/失败/暂停）、真实推进的模拟进度、速度/剩余时间/已传字节；单 PUT 不显示分片条带。
- 暂停 / 继续 / 取消 / 失败重试 / 清理断点；重试只补缺失分片（文案明确）；任务完成自动把对应条目标为 uploaded 并加入最近发布。
- 并发选择、全部暂停/继续；分片大小改动只影响后续计划，运行中任务保持原计划。
- 明确标注“进度为模拟数据，不发起真实请求”。

**Sources**

- Local files 激活卡（打开条目 / 新增条目）。
- Folder upload、tar.zst、Steam Workshop/CDN 三张同级占位卡（COMING SOON / 未迭代），按钮 `aria-disabled`，点击 toast 说明，不会写队列。
- 能力路线表（PLANNED / EXPLORING）。

**Settings / Export**

- 桶配置：endpoint / bucket / region / path-style；分片阈值只读 48 MiB，分片大小 16/32/48/64 MiB，并发 2/4/6/8。
- 凭据来源：environment / .env 切换；`BUCKET_ACCESS_KEY`、`BUCKET_SECRET_KEY`、`BUCKET_SESSION_TOKEN` 只显示掩码与来源，不渲染 secret；“显示”按钮只会解释脱敏策略。
- 测试连接：3 步探针（连接 / 签名 / 能力），结束后显示 endpoint、bucket、region、延迟与 S3/SHA-256/multipart 能力。
- `sync_map.toml` 预览（`[[files]]`，字段 `key/dest/sync/sha256`，与仓内 `configs/sync_map.toml` 对齐）、条目数/大小/文件 SHA、复制（真实剪贴板，带降级）、下载（mock 提示）、导出确认 modal。
- WinSCP 指引：只有一个文件、目标路径 `left4dead2/addons/sync_map.toml`、可复制；说明不需要 SSH/SFTP 凭据。
- 重置演示数据（二次确认）。

**Future placeholder 边界**：占位卡/按钮都不进入上传队列、不生成条目、不返回假成功；路线表只陈述计划。

---

## 5. PySide6 映射建议

| 原型（Bulma/原生） | PySide6 对应 | 备注 |
|---|---|---|
| `.chrome` 顶栏 | `QToolBar` + 自定义 `QWidget`（或 `QMainWindow.menuBar` 区域） | 左侧 brand、中间 bucket chip、右侧主题/语言 |
| `.rail` + Bulma `menu` | 自定义 `QFrame` + `QListWidget`/`QToolButton`（`setCheckable`）+ `QButtonGroup` | 保留编号、badge（`QLabel` + objectName） |
| `.sheet` + `.views` | `QStackedWidget` + 每页 `QScrollArea` | 页面标题/导语集中管理，供 retranslate |
| sheet 右侧 `.margin` | 固定宽 `QFrame` + 垂直布局；窄窗口下移到底部 | 图版用 `QSvgWidget` 或 `QPainter` 绘制 |
| `table.table` | `QTableView` + `QAbstractTableModel` + `QSortFilterProxyModel` | 搜索/筛选走 proxy；status/dest 委托用 `QStyledItemDelegate` 绘制 tag |
| `.button` / `.is-primary` | `QPushButton` + `objectName="primary"` / QSS property | 硬投影用 `QGraphicsDropShadowEffect` 或 `paintEvent` |
| `.field` / `.input` / `.select` | `QLineEdit` / `QComboBox` + `QLabel` + `QLabel#help` | 校验态用 dynamic property `state="invalid"` 触发 QSS |
| `.modal` + `.modal-card` | `QDialog`（`setModal(true)` / `exec()`） | 焦点陷阱、Esc、二次确认用 `QMessageBox` 或自定义 `QDialog` |
| `.progress` | `QProgressBar` + `setTextVisible(False)`；分片条带自绘 | 分片条带用一个小 `QWidget` 的 `paintEvent`（对应 `.partmap`） |
| `.tag`（状态） | `QLabel` + `objectName="tag status-uploaded"` 等 | 颜色从主题 token 生成 QSS |
| `.dropdown` 主题菜单 | `QToolButton` + `QMenu` + `QActionGroup` | 4 个 checkable action；System 用 `QStyleHints.colorScheme()` |
| `.notification` / toast | 自绘 frameless `QWidget`，右下角，`QTimer` 关闭 | 对应 `.toast`/`.toast--warn`；支持 reduced motion 时直接显示 |
| `.toml` 预览 | `QPlainTextEdit`（只读，等宽字体）或 `QTextBrowser` 高亮 | 字段名保持英文；语法配色取 TOML token |
| `.content` 等高线图版 | `QSvgWidget`（静态装饰）或 `QPainter` | 装饰图，不是地图控件 |
| CSS variables | Python `ThemeTokens` 数据类 / dict → QSS 模板 `.format(**tokens)` | 建议 `theme.py` 只放 token，`style.qss.tmpl` 引用占位符；3 档字号解析成 3 组 px 值 |
| 字号比例（3 档） | `TypeScale` token 组（body/micro/h1/h2/line-height） | QSS 不支持 `calc()`，按 compact/standard/comfortable 预先算出 px |
| 固定外壳 / 滚动 | `QMainWindow` + `QScrollArea`（sheet）+ `QScrollArea`（margin）+ `QTableView` + `QPlainTextEdit` | 顶层窗口不滚动；表格用 `QHeaderView` 固定表头，队列用 `QScrollArea` |

**主题切换实现建议**：把上表 token 定义成 Python dict（3 套 + system 解析），切换时重新 `app.setStyleSheet(render(tokens))` 并刷新自绘控件；`QStyleHints.colorSchemeChanged` 监听 System。避免在 QSS 中散落 hex。

**i18n 实现建议**：保留本原型的扁平键（见下节），用 JSON/TOML 语言包 + `QTranslator` 或自建 dict；缺失键回退 zh-CN 并在开发日志报警；TOML 字段名不进入翻译表。

---

## 6. i18n 键约定

- 扁平点分键：`<域>.<元素>[.<状态>][.<变体>]`，例如 `nav.entries`、`entries.th.status`、`upload.state.uploading`、`probe.step.auth`、`theme.short.eye`。
- 状态统一：`status.draft|uploaded|failed|disabled|uploading|paused|completed|cancelled`。
- 规则统一：`entries.rule.default|dir|same|rename`。
- 动态计数/名称用 `{name}` 占位：`t('entries.foot', { shown, total, pending })`。
- 当前实现：`zh-CN` 为默认与回退语言；`en-US` 缺键时回退 zh；两边都缺时显示键名（不显示空白/异常）。
- 语言包以 JS 对象内嵌在 `app.js`（便于原型演示）；正式实现应拆为 JSON/TOML 语言包随 exe 分发。
- **永远不翻译**：`key`、`dest`、`sync`、`sha256` 字段名；对象 key / dest 内容；S3 错误原文（保留在详情里）。
- 语言按钮、主题菜单、表格筛选用 `aria-pressed` / `aria-checked` 表达状态；切换后标签同步更新。
- 滚动区域的无障碍名：`a11y.sheet.region`、`entries.table.aria`、`upload.queue.aria`；字号开关：`settings.typescale.label` / `.aria` / `.note`。

---

## 7. 已知限制 / 未完成项

1. **纯 mock**：不发起任何 S3 请求，不读写本地文件/目录，不上传 `sync_map.toml`；下载按钮只提示“原型模拟”。
2. **模拟上传**：由 `setInterval` 推进；刷新页面即回到种子数据。真实实现需接 PySide6 worker + 分片断点记录。
3. **复制**：优先 `navigator.clipboard`，失败时用 `execCommand` 降级；部分 `file://` 环境仍可能被浏览器策略拒绝，此时 toast 会提示手动选择。
4. **表格截断**：1440 三栏下 key 显示 basename、dest 显示文件名（目录 + 规则标签在第二行）、sha256 单行省略，均带 `title`；完整值在编辑弹窗。1280 无横向溢出；<960 隐藏 dest/sha 两列（未做移动端）。
5. **字号比例是原型开关**：3 档只用于对比密度，正式 PySide6 客户端应固定一档（建议 Standard）或放到高级设置；图版插画内部的等高线数字不参与 UI 字号缩放。
6. **固定外壳下的双滚动**：1440 时 margin 有独立滚动；<1440 时 margin 移到内容下方、随中央 sheet 滚动。表体/队列本身也有滚动，因此在窄窗口可能出现“中央内容 + 表体”两个滚动条——这是按本次规格实现的；PySide6 中可让表格填满剩余高度，只保留一个。
7. **滚动条渲染**：使用 `scrollbar-width: thin` + `::-webkit-scrollbar`（10px，thumb 有常驻颜色，gutter 已预留）。Chromium 的 overlay 模式 / 无头截图中，滚动条可能只在滚动瞬间显示；真实桌面 Chromium/Edge 在滚动或悬停时可看到。
8. **主题覆盖范围**：已覆盖原型中的所有可见组件；原生 `<select>` 下拉浮层、滚动条等由 Chromium/OS 绘制，Qt 下需单独调。
9. **字体**：Bahnschrift / Cascadia Mono 是 Windows 系统字体；PyInstaller 打包前确认许可，或改用可再分发的开源等宽/显示字体。
10. **CDN**：联网时走 jsDelivr；离线时自动回退到 `vendor/`（已测试）。如果企业网络同时阻断 CDN 和本地文件（少见），图标会缺失但布局可用。
11. **未做**：表格排序、按行刷新远端、导入已有 `sync_map.toml`、真实文件选择/大小/哈希计算、原子写盘、上传断点持久化、多桶切换。
12. **未使用** Vue 3 / Element Plus；只使用 Bulma 1.0.4 + Lucide 1.86.0 + 原生 JS，符合“不重写框架”的收尾决定。
13. **无障碍**：语义标签、焦点、`aria-*`、对比度已按 AA 调整；但 `<select>` 与原生 checkbox 的对比度最终受浏览器/OS 控制，Qt 下需重新检查。

---

## 8. 建议验收路径

1. 打开 `index.html`，确认默认主题 = 跟随系统（浅色系统为 default，深色系统为 dark）。
2. 右上角主题菜单依次切换 4 项，确认布局不变、`localStorage` 保持；刷新后仍生效。
3. Settings → 原型工具 → 字号比例，依次切 Compact / Standard / Comfortable：看正文、表头、状态标签变化；确认默认 Standard、刷新后保持、1440/1280 无横向滚动。
4. 切 en-US 再切回中文，确认表头/按钮/状态/提示切换，`key/dest/sync/sha256` 与路径不翻译。
5. Entries：搜索、筛选、新增（先空 key 保存看错误，再选示例文件保存）、编辑、启停、删除（勾选远端删除看二次确认）。
6. 确认已有 `safe_room_plus` 冲突：横幅 + 冲突行；直接导出应被阻止；停用其中一条后可导出成功。
7. Upload：暂停/继续、取消、失败重试、清理断点；观察单 PUT 无分片条带、multipart 的 2/5/7 分片与请求数。
8. Sources：三张占位卡点击只出现“未启用”toast，不产生队列/进度。
9. Settings：测试连接 3 步探针；切换 environment/.env；复制/下载/导出确认；确认 TOML 字段与 `[[files]]` 结构。
10. 键盘：Tab 走完 chrome → rail → 内容；`/` 聚焦搜索；`Esc` 关闭 modal/dropdown。
11. 窗口拖到 1280 与 1279 宽：1280 保留完整 rail；1279 以下收窄为图标模式；两者均无横向滚动。
12. 滚动：1440/1280 下滚轮/触控板只移动内部区域；body 不发生横/纵向滚动；Entries 表体滚动时表头保持 sticky；rail / sheet / margin / 队列 / TOML / modal body 均可滚动（键盘 PageDown 可用）。
