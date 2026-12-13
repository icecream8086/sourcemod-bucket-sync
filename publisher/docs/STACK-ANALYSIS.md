# Publisher 技术选型分析

对象：`publisher/features/*.feature` 定义的发布客户端。

范围修正：

- 上传只面向 **S3 标准语义**（AWS S3 或完整实现 S3 API 的兼容后端）；
- 不是所有“S3 兼容”都完整；缺少标准能力时标记 degraded，而不是降低契约；
- 暂不支持 WebDAV；
- 主要分发目标是 **Windows 单文件 exe**；
- Linux 用户自己从源码运行即可，不要求官方 Linux 安装包；
- Linux 镜像用于测试/构建辅助，不在镜像里运行 GUI，也不负责产出 Windows exe。

## 0. 结论摘要

| 层 | 选择 | 原因 |
|---|---|---|
| GUI | **PySide6** | 表格 CRUD、拖放、进度、i18n、无障碍成熟 |
| exe | **Linux 容器 + Wine + Windows CPython + PyInstaller** | 不依赖 Windows runner；不是原生交叉编译 |
| 对象存储 | **boto3 手动 multipart** | 能持久化 upload_id/part ETag，满足跨重启续传 |
| TOML | **tomllib 读 + tomlkit 写** | 标准库读取，写文件可保留注释/稳定格式 |
| 本地目录 | **sqlite3 + WAL** | 单文件、事务、无 ORM 负担 |
| i18n | **Qt Linguist `.ts/.qm`** | 与 PySide6 的 `tr()`/`QTranslator` 配套 |
| `.env` | **python-dotenv** | 明确路径解析，环境变量优先 |
| 测试 | pytest / pytest-qt / moto / MinIO | GUI、S3 multipart、S3 兼容后端 |

两个前置约束：

1. **PySide6 会让单文件 exe 达到约 80–150 MB**。如果“exe 必须小于 50 MB”是硬指标，
   GUI 层应先改成 Tkinter/ttk，而不是等 UI 写完再换。
2. **原生 PyInstaller/Nuitka 都不做跨平台交叉编译**。选定的构建路径是
   **Linux 容器 + Wine + Windows CPython + PyInstaller**：在容器里运行的是
   Windows Python，所以产出的是 Windows exe，但这不是工具链级 cross-compile，
   而是 Windows 运行时模拟。PySide6/Qt 插件在 Wine 下能否完整打包，必须先做 PoC；
   失败时退回 Windows 构建机，不把 Wine 构建当成无条件可行。

成本默认值：**≤48 MiB 单次 PutObject，超过才用 48 MiB 分片**。这是按 L4D2 三方图
样本中位数 91 MiB 的一半（45.5 MiB）取整得到的；典型中位数地图正好 2 个分片。
上传带宽是瓶颈，Class A 请求数不是主要优化目标。

## 1. GUI 框架

| 框架 | 优点 | 代价 | 适配度 |
|---|---|---|---|
| **PySide6** | `QTableView` + model/view、拖放、进度、Qt Linguist、无障碍 | exe 大；LGPL；Qt 插件打包 | **最高**，适合条目表和上传队列 |
| PyQt6 | 与 PySide6 接近 | GPL/商业许可；无 LGPL | 不如 PySide6 |
| Tkinter + ttk | 标准库、体积小、MIT/PSF | 表格/编辑/无障碍弱；拖放要额外库 | 体积优先时可用 |
| wxPython | 原生控件、grid、i18n | 生态较小；打包和现代 UI 不如 Qt | 中间选项 |
| Flet | Flutter UI、开发快 | 运行时大、桌面集成弱 | 不推荐 |
| Dear PyGui | 高性能 GPU UI | 表格编辑、原生对话框、无障碍弱 | 不推荐做 CRUD |
| Kivy | 跨平台/触控 | 桌面观感、打包、无障碍一般 | 不推荐 |

**建议**：默认 PySide6。`QAbstractTableModel` 对应“条目 CRUD + 状态列”，
`QThreadPool`/信号槽对应上传进度，`QTranslator` 对应运行时切语言。

如果最终选择 Tkinter：

- 表格用 `ttk.Treeview`，编辑用模态表单；
- 拖放用 `tkinterdnd2`（tkdnd 原生库要一起打包）；
- i18n 改用 gettext + Babel；
- 接受无障碍能力弱于 Qt。

## 2. Windows 单文件 exe

目标改为：**在自有 Linux 容器里产出 Windows exe**，不依赖 GitHub Actions 或
Windows runner。

| 方案 | 是否满足 Linux 容器构建 | 评价 |
|---|---|---|
| **Linux + Wine + Windows CPython + PyInstaller** | ✅ | 推荐；容器内运行的是 Windows Python，产出 Windows exe |
| Nuitka `--standalone --onefile` | ❌ | Nuitka 官方不做跨平台交叉编译；只能在 Windows 上构建 |
| PyInstaller 原生 Linux | ❌ | 只能产出 Linux 二进制；必须放进 Wine |
| cx_Freeze 原生 Linux | ❌ | 同上；Wine 下可用但生态更弱 |

严格说这不是“交叉编译”，而是**在 Linux 容器里模拟 Windows 运行时**：

```text
Linux container
  └─ Wine
      └─ Windows CPython
          └─ pip install PySide6 boto3 ...
              └─ PyInstaller --onefile -> dist/*.exe
```

需要明确：**PyInstaller onefile 也不是严格静态链接的 PE**，它会在运行时解压
Qt/Python 运行库到临时目录。它能满足“用户不需要安装 Python/pip”的单文件分发，
但不是零 DLL。PySide6 做不到真正的全静态单文件。

构建注意：

- 容器内安装 Wine64、Windows Python、pip 依赖和 PyInstaller；
- `--windowed --onefile`，`--collect-all PySide6`，显式收集 Qt platform/imageformats 插件；
- 语言包用 `--add-data locales;locales`（Windows 分隔符是 `;`）；
- PyInstaller 分析阶段可能加载 Qt；用 `QT_QPA_PLATFORM=offscreen` 或 xvfb 兜底；
- 先在容器里跑一个空 PySide6 窗口的打包 PoC，确认 Qt DLL/插件完整，再写业务；
- 如果 Wine + PySide6 打包失败，退回 Windows 构建机；不把 Wine 路径当成无条件可行；
- Linux 单元测试可以在同一镜像的非 Wine 阶段运行。

Linux 源码运行：

```bash
python -m pip install -e publisher
python -m bucket_publisher
```

Linux 只保证“源码能跑”，不承诺单文件分发、系统集成或桌面安装包。

Linux 源码运行：

```bash
python -m pip install -e publisher
python -m bucket_publisher
```

Linux 只保证“源码能跑”，不承诺单文件分发、系统集成或桌面安装包。

## 3. 存储层

### 3.1 先纠正一个错误判断

之前写“OpenDAL 不支持分片”是错的。OpenDAL 的公开 capability 里有：

```text
write_can_multi
write_multi_min_size      # S3 通常 5 MiB
write_multi_max_size      # S3 通常 5 GiB
```

Python 侧也直接支持：

```python
op.write("big.bin", data, chunk=8 * 1024 * 1024, concurrent=8)
```

以及流式写入：

```python
with op.open("big.bin", "wb") as f:
    f.write(first_chunk)
    f.write(second_chunk)
```

S3 这类对象存储会走底层 multipart；WebDAV 不走，是因为 **WebDAV 服务本身没有
multipart 语义**，不是 OpenDAL 不支持分片。之前把“公开 API 没有 multipart 控制”
误写成“没有分片”，这个结论要撤回。

参考：

- [OpenDAL Python tasks: concurrent upload](https://opendal.cn/docs/bindings/python/tasks/)
- [RFC 0438 Multipart](https://opendal.apache.org/docs/rust/opendal_core/docs/rfcs/rfc_0438_multipart/index.html)
- [issue #4627: Python SDK 缺少 create/complete multipart API](https://github.com/apache/opendal/issues/4627)

正确的区分是：

- **进程内并发分片**：OpenDAL 支持；
- **跨进程/跨重启续传**：OpenDAL Python 公开 API 不够。

### 3.2 OpenDAL 缺的是什么

OpenDAL 的 Rust core 有 multipart 概念，RFC 0438 里定义了
`create_multipart` / `write(part_number)` / `complete` / `abort`。但 Python binding
当前只暴露 `write()` 和 `open("wb")`，没有：

```text
create_multipart_upload
upload_part
list_parts
complete_multipart_upload
abort_multipart_upload
upload_id / part ETag
```

因此：

- 一次运行内，OpenDAL 可以并发分片、自动重试、完成上传；
- 进程退出后，无法用原 upload_id 继续只补失败分片；
- 也无法在客户端显式 abort 一个已知 upload_id。

社区 issue 也确认了这一点：S3 用户需要的 `create_multipart_upload` /
`complete_multipart_upload` 在 Python SDK 里没有对应公开 API。

### 3.3 选择矩阵

| 需求 | OpenDAL | boto3 手动 multipart |
|---|---|---|
| 单次运行内并发分片 | ✅ `write(concurrent=...)` | ✅ |
| 进程内重试 | ✅ 内置/RetryLayer | ✅ 自己控制 |
| 跨进程断点续传 | ❌ 公开 API 不暴露 upload_id | ✅ 可持久化 |
| 只补失败 part | ❌ | ✅ |
| 显式 abort/list parts | ❌ | ✅ |
| S3 标准语义 | ✅ | ✅ |
| 代码复杂度 | 低 | 中 |
| exe 依赖 | Rust wheel，约 19 MB | boto3/botocore |
| 后端扩展性 | 强（S3 以外也可） | 当前只做 S3 标准语义 |

### 3.4 决定

**选 boto3。** 当前 Gherkin 要求跨进程中断后继续原 upload_id、只补失败分片；
OpenDAL 的公开 Python API 没有持久化 upload_id/part 的能力，所以不作为主路径。

OpenDAL 仍然是一个正确的通用轮子，只是它适合“进程内并发分片 + 重试”，不适合
“客户端重启后续传”的契约。如果以后把续传降级为整对象重传，可以再切回 OpenDAL。

不建议 OpenDAL + boto3 同时引入：两个 SDK 都进 exe，且上传路径会分裂。

### 3.5 地图大小、默认分片与账单

先取一个样本：橙子游戏 L4D2 三方图列表（2026-12-02 抓取，去重后 666 个有大小的条目）：

| 指标 | 大小 |
|---|---:|
| p25 | 44 MiB |
| **中位数** | **91 MiB** |
| p75 | 180 MiB |
| p90 | 400 MiB |
| 最大 | 2,130 MiB |
| 平均 | 164 MiB |

中位数 91 MiB 的一半是 **45.5 MiB**，取整到 **48 MiB** 作为默认
`single_put_threshold` 和 `part_size`。这样中位数地图刚好 2 个分片，既不会像
8 MiB 那样碎，也不会像 256 MiB 那样一次丢太多进度。

注意：这是社区地图下载站样本（如 [橙子游戏地图列表](http://www.orangetage.com/map/2.html)），
不是全量普查；数值用于定默认值，不用于计费承诺。

以 Cloudflare R2 的 Class A 计费为例（S3 兼容服务商价格不同，量级判断一致）：

```text
PutObject
CreateMultipartUpload
UploadPart
CompleteMultipartUpload
ListParts
```

`AbortMultipartUpload` 免费，`HeadObject` 属于 Class B。

> **计费口径注记（R-27）**：下表把 `ListParts` 计入 Class A 请求数，仅为统一“请求数”口径；`ListParts` 实际按 **Class B** 计费，界面里的“预计 Class A 请求数”是按 Class A 口径的估算，不是账单明细。

因此：

| 上传方式 | Class A 请求数 |
|---|---:|
| 单次 PutObject | **1** |
| multipart，N 个 part | **N + 2**（Create + N×UploadPart + Complete） |
| 断点续传时 ListParts | N + 3 |

以 300 MiB 文件为例：

| 策略 | part 数 | Class A |
|---|---:|---:|
| 单次 PutObject | 0 | **1** |
| 48 MiB 分片 | 7 | 9 |
| 64 MiB 分片 | 5 | 7 |
| 256 MiB 分片 | 2 | 4 |
| 8 MiB 分片 | 38 | 40 |

以 1 GiB 文件为例：

| 策略 | part 数 | Class A |
|---|---:|---:|
| 单次 PutObject | 0 | 1 |
| 48 MiB 分片 | 22 | 24 |
| 64 MiB 分片 | 16 | 18 |
| 256 MiB 分片 | 4 | 6 |
| 8 MiB 分片 | 128 | 130 |

即使按 1 万次 300 MiB 上传估算：

```text
单次 PutObject:   10,000 A  ≈ $0.045
48 MiB 分片:      90,000 A  ≈ $0.405
64 MiB 分片:      70,000 A  ≈ $0.315
8 MiB 分片:      400,000 A  ≈ $1.80
```

差异是真的，但量级很小。普通用户上传带宽通常是不对称的（例如 100/20 Mbps），
300 MiB 文件本身要传约 2 分钟；9 个 Class A 请求的账单是 $0.00004，
和等待时间、失败重传相比可以忽略。**成本和带宽不是一个量级的因素。**

所以这里的结论应该是：

- 请求数只在大规模批量发布、或者大量小文件时才值得专门优化；
- 对普通地图发布，**可恢复性优先**：分片太小会增加请求和重传管理成本，分片太大
  一次失败丢的进度太多；
- 8 MiB 偏碎，256 MiB 又太粗；**48 MiB（地图中位数的一半）是更合理的默认值**；
- 单次 PUT 只在文件很小时使用，避免为了省几个请求牺牲断点续传。

**建议默认值**：

```text
single_put_threshold = 48 MiB    # 阈值内一次 PutObject
part_size            = 48 MiB    # 超过阈值才分片
max_parts            = 10,000
```

中位数 91 MiB 文件 → 2 个 part → 4 个 Class A；300 MiB → 7 个 part → 9 个
Class A；1 GiB → 22 个 part → 24 个 Class A。对普通发布规模，这个账单差异远小于
一次失败重传的时间成本。

注意：

- 单次 PutObject 上限是 **5 GiB**，超过必须 multipart；
- 对象存储普遍建议约 100 MB 以下用单次 PUT；48 MiB 阈值落在建议范围内；
- `HeadObject` 是 Class B，`AbortMultipartUpload` 免费；目录缓存应避免无意义的
  Head/List；
- 上传带宽通常低于下载带宽，单连接可能已经打满上行；分片主要为了续传和少量
  并发，不是为了追求无限并行。

UI 可以在发布计划里显示：

```text
预计 Class A 请求数
本批次总请求数
当前策略的单 PUT 阈值 / part 大小
```

显示即可，不建议因为请求数弹警告。

### 3.6 S3 checksum 与 boto3 细节

按 **S3 标准语义**，SHA-256 的校验规则是：

| 场景 | 行为 |
|---|---|
| `PutObject` | 整对象 SHA-256；`ChecksumSHA256` 为 full-object |
| `CreateMultipartUpload` | 指定 `ChecksumAlgorithm=SHA256` |
| `UploadPart` | 每个 part 携带自己的 `ChecksumSHA256` |
| `CompleteMultipartUpload` | 提交每个 part 的 checksum |
| multipart 的 SHA-256 full-object | **不支持** |
| multipart 的 SHA-256 composite | **支持** |

也就是说：

- 单次 PUT 可以做整对象服务端 SHA-256 校验；
- multipart 只能做**分片级校验 + composite 总校验**，不能拿 composite 当整文件
  SHA-256；
- `sync_map.toml` 里的 `sha256` 始终是客户端计算的整文件 SHA-256，由服务器下载
  完成后校验；
- 分片编号必须从 1 连续，否则 composite checksum 的 Complete 会失败。

因此客户端做两层：

```text
传输层：S3 part checksum / single-PUT full checksum
落盘层：本地整文件 SHA-256 → sync_map.toml → 服务器下载后校验
```

S3 兼容实现如果缺少这些标准 checksum 行为，标记为 degraded；不把 ETag 冒充
SHA-256，也不声称已经做了服务端整文件校验。

参考：

- [AWS S3: Checking object integrity for uploads](https://docs.aws.amazon.com/AmazonS3/latest/userguide/checking-object-integrity-upload.html)
- [AWS S3: Checking object integrity](https://docs.aws.amazon.com/AmazonS3/latest/userguide/checking-object-integrity.html)

boto3 API：

| 能力 | boto3 API |
|---|---|
| 创建上传 | `create_multipart_upload(ChecksumAlgorithm="SHA256")` |
| 上传分片 | `upload_part(..., ChecksumSHA256=...)` |
| 查询分片 | `list_parts` |
| 完成 | `complete_multipart_upload`，Parts 带 `ChecksumSHA256` |
| 取消 | `abort_multipart_upload` |
| 显式刷新 | `head_object`（Class B） |
| 小文件 | `put_object(..., ChecksumSHA256=...)` |

配置注意：

- 使用 S3 path-style + SigV4；region 以服务商要求为准；
- 不要依赖 botocore 的隐式默认 checksum；显式传 `ChecksumAlgorithm="SHA256"`，
  避免默认 CRC32 行为改变请求；
- **multipart ETag 不是 SHA-256**，只能当不透明版本标识；
- 默认 `single_put_threshold=48 MiB`，超过才 multipart；
- 默认 part size 48 MiB，S3 硬下限 5 MiB（最后一片除外）；
- 10,000 part 上限：`part_size = max(48 MiB, ceil(size / 9000))`，再向上取整；
- 每个 worker 使用独立 client 或确认 botocore client 的线程安全边界，
  不要把 boto3 `Resource` 跨线程共享。

### 3.7 不推荐作为主路径

| 方案 | 问题 |
|---|---|
| `s3fs`/`fsspec` | multipart 在内部完成，不能持久化 part 状态；失败续传不可控 |
| `minio` SDK | 高层 `fput_object` 不暴露 part/upload_id |
| `libcloud` | 抽象层不提供细粒度 multipart 控制 |
| 自己实现 SigV4 | 只应在极端体积/依赖约束下考虑，正确性成本高 |

## 4. TOML

- 读：`tomllib`（Python 3.11+ 标准库）负责语法校验；
- 写：`tomlkit`，能生成带注释、顺序稳定的 `sync_map.toml`；
- `tomli-w` 更小，但不能保留注释/格式；
- 不引入 `pydantic` 只为 4 个字段；用 dataclass + 显式校验更轻；
- 导出用 `tempfile` + `os.replace`，失败不破坏上一版；
- 导入现有 `sync_map.toml` 时保留错误行列信息。

## 5. 本地目录与状态

推荐 stdlib `sqlite3`：

- WAL 模式，单写多读；
- `PRAGMA user_version` 做 schema migration；
- 表：`profiles`、`entries`、`objects`、`upload_parts`；
- 密钥不入库；只存 `credential_source`（env/.env/missing）；
- 每个 profile 用独立命名空间，避免切桶串缓存；
- 大文件 SHA-256 缓存键：`(path, size, mtime_ns)`，变化才重算。

不建议 SQLAlchemy：数据模型小，GUI 线程外使用 sqlite3 连接更直接。
不建议 JSON 当目录：并发写、事务和部分更新都更麻烦。

## 6. i18n

- 源码用 `self.tr()` / `QCoreApplication.translate()`；
- `pyside6-lupdate` 生成 `.ts`，`pyside6-lrelease` 生成 `.qm`；
- `QTranslator` 运行时安装/移除，窗口实现 `retranslateUi()`；
- 数值/日期/字节用 `QLocale`；
- `.qm` 随 exe 打包，无网络也能切换；
- 缺失键回退到默认语言，并记录开发日志。

如果改走 Tkinter 路线，则使用 gettext `.po/.mo` + Babel；不建议自研 JSON
翻译层，复数、格式化、缺失回退都要自己维护。

## 7. 凭据与 `.env`

- 进程环境变量优先；
- 缺失时读取 **exe 同目录**的 `.env`；
- 用 `python-dotenv` 的 `dotenv_values(path)`，不要依赖默认 CWD 搜索；
- 先读 env，再补 `.env`，不覆盖已有环境变量；
- `.env` 是明文，UI 显示来源和文件权限警告；
- 日志、目录、导出 TOML 不得出现 secret；
- 发布包只带 `.env.example`；
- Linux 源码运行同样支持 env/项目根 `.env`，但这是开发者路径，不作为正式分发承诺。

## 8. 并发模型（两种存储方案共用）

- GUI 主线程只做界面；
- `QThreadPool` 或专用 `QThread` 跑发布任务；
- 网络调用放在 worker；每个对象内部由 SDK 或 `ThreadPoolExecutor` 上传 part；
- 全局 `Semaphore` 限制总在途 part 数；
- `threading.Event` 做取消；
- 进度信号节流到 5–10 Hz，避免信号风暴；
- 不使用 asyncio + qasync，除非团队明确要维护异步栈。

如果选 OpenDAL：并发由 `write(concurrent=...)` / writer 控制，客户端只做对象级并发。
如果选 boto3：客户端显式调度 part，才能持久化进度。

## 9. 建议目录

```text
publisher/
  pyproject.toml
  src/bucket_publisher/
    app.py
    ui/
      main_window.py
      entries_model.py
      upload_view.py
      settings_view.py
    domain/
      models.py
      validation.py
    services/
      publish.py
      upload_manager.py
      catalog.py
      map_export.py
    storage/
      base.py          # probe / upload / stat
      s3_boto3.py      # boto3 multipart（跨重启续传）
      opendal_s3.py    # OpenDAL（进程内并发分片）
    i18n/
    resources/
      locales/
  tests/
  features/
```

`storage/base.py` 只定义对象存储需要的 `probe`、`upload`、`stat`；如果选 boto3，
再增加 `create_multipart` / `upload_part` / `complete` / `abort`。UI 和服务层不直接
import boto3 或 opendal。

## 10. 测试与 CI

- `pytest` + `pytest-qt`：模型、校验、窗口状态；
- `moto` server mode：S3 multipart、abort、list_parts；
- MinIO 容器：真实 S3 兼容集成；
- `hypothesis`：key/dest/part size/TOML 边界；
- Windows exe：Linux 容器内 Wine + Windows Python + PyInstaller 构建；
- 同一 Linux 镜像跑单元测试和 headless GUI（`QT_QPA_PLATFORM=offscreen`）；
- Linux 源码运行由开发者自行 `pip install -e .`，不纳入发布门禁。

## 11. 主要风险

| 风险 | 处理 |
|---|---|
| PySide6 exe 过大 | 先做体积 PoC；不能接受则 Tkinter |
| LGPL 合规 | 动态 Qt 库、附 license、保留可替换性；必要时商业授权 |
| Wine/PySide6 打包失败 | 先做空窗口 PoC；失败退回 Windows 构建机 |
| S3 兼容后端缺标准 checksum | 能力探测；标记 degraded；ETag 不冒充 SHA |
| `.env` 明文 | 权限提示、脱敏、`.gitignore`、发布包不带真实 `.env` |
| 10k part 上限 | 动态 part size；超过上限先拒绝并提示 |
| onefile 启动慢/杀软 | splash、签名、必要时改用 `--standalone` 目录分发 |

## 12. 需要先拍板的取舍

1. **exe 体积上限**：决定 PySide6 vs Tkinter；
2. **Wine 构建 PoC**：Linux 容器 + Wine + Windows Python + PyInstaller 能否完整打包 PySide6/Qt；失败则退回 Windows 构建机；
3. **成本 / 续传策略**：
   - 默认 `single_put_threshold=48 MiB`、`part_size=48 MiB`（中位数 91 MiB 的一半）；
   - 请求成本在普通规模下可忽略，优先保证断点续传；
   - 批量小文件/大规模发布时再单独评估请求量。
