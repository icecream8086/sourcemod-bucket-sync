# 从对象存储（桶）下载文件：OpenDAL + SourceMod C++ 落地研究

状态：调研 + 架构选型；**未开始编码**。目标：扩展在服务端后台从 S3/OSS/MinIO 等桶拉文件，
落到游戏目录，并让客户端能下载（downloadables / FastDL）。

## 1. 端到端流程

```mermaid
flowchart LR
    CFG[config: bucket/endpoint/prefix/threads] --> W[worker thread]
    W -->|OpenDAL / libcurl GetObject| TMP[.part]
    TMP -->|SHA-256 + VPK validation| RENAME[atomic rename]
    RENAME --> GT[game thread]
    GT -->|downloadables / FastDL| CLIENT[client download]
```

## 2. OpenDAL 现状（2026-11-30 查证）

| 项 | 结论 |
|---|---|
| C 绑定 | **存在**，Apache OpenDAL C Binding（WIP）：阻塞 API，统一 S3/GCS/Azure/本地等 50+ 后端；CMake + Rust 工具链构建，头文件 `include/opendal.h` |
| C++ 绑定 | **实验性、无发布包**，仅 Clang/AppleClang，源码构建；不建议生产 |
| 构建依赖 | Rust 工具链、CMake、cbindgen；服务需按需开 `opendal/services-s3` 等 feature |
| 32 位 | 需 `i686-unknown-linux-gnu` Rust target；Rust 静态库进 32 位 `.so` 要验证 glibc/符号/体积 |
| 体积/运行时 | 含 Tokio（阻塞封装会起运行时线程）、TLS（rustls/openssl）、若干编解码；扩展体积会明显增大 |
| 优点 | 一份 API 支持多后端、重试/超时/并发原语较全、S3 签名由库处理 |
| 风险 | WIP API 可能变；32 位/静态链接未验证；与 SourceMod 扩展的线程/内存边界要自己兜 |

### 最小 C 调用形态（示意）

```c
opendal_operator_ptr op = opendal_operator_new("s3", &config); // 阻塞
opendal_buffer buf = opendal_operator_read(op, key);           // 内存
// 或按块读：operator_reader / reader_read
opendal_operator_free(op);
```

> 真实 API 以 `include/opendal.h` 为准；C 绑定是 blocking 的，适合放在扩展的 worker 线程里，
> **绝不能在游戏线程调用**。

## 3. SourceMod C++ 侧的接入点

### 3.1 文件落盘

- 扩展内直接用 `std::ofstream`（`/home/container/left4dead2/...` 可写）最简单；
- 需要走引擎虚拟文件系统时用 `IFileSystem`（`filesystem.h`，`g_pFullFileSystem`），
  但下载缓存文件通常不需要进 VPK/SearchPath；
- 原子写：`tmp` → `fsync` → `rename`，失败清理，避免半文件被客户端下载。

### 3.2 让客户端下载

两条路：

1. **downloadables 字符串表**（等价 Pawn `AddFileToDownloadsTable`）：
   - 引擎侧对象是 `INetworkStringTableContainer` / `INetworkStringTable`；
   - 需要拿到 container（`FindTable("downloadables")` 后 `AddString(true, path)`）；
   - **待验证**：C++ 扩展里 container 的获取方式（引擎接口导出/`CreateInterface`/SM 内部符号）；
     拿不到就退回 2 或做一个小 `.smx` 桥。
2. **FastDL / `sv_downloadurl`**：扩展只负责把文件同步到 FastDL 根目录或对象存储本身；
   客户端由 HTTP 直连桶/CDN。适合"文件已在桶里"的场景，扩展甚至可以不参与。

### 3.3 线程与生命周期

- 下载线程：固定 worker（1–4），不调用任何 SM/引擎 API；
- 完成队列：SPSC，游戏线程 `OnGameFrame` 取出结果，再注册字符串表/发通知；
- 配置：`sm exts` 加载时读 `configs/bucket_sync.cfg`（KeyValues），密钥优先环境变量/只读文件；
- 失败：超时、重试（指数退避）、校验失败隔离、磁盘空间检查、日志限速。

## 4. 方案对比

| 方案 | 依赖 | 多后端 | 32 位风险 | 工作量 | 建议 |
|---|---|---|---|---|---|
| **A. OpenDAL C 静态库** | Rust 工具链 + 静态库 | ✅ 50+ | 中（需验证 i686 + glibc） | 中 | 目标方案；先做 32 位构建验证 |
| **B. libcurl + 预签名 URL** | 32 位静态 curl/openssl | ❌ 仅 HTTP | 低（成熟） | 低 | 先做 MVP；桶侧生成预签名 URL |
| **C. SteamWorks ISteamHTTP** | 服务器已有 SteamWorks | ❌ 仅 HTTP | 低 | 中（回调/接口） | 不想引入 curl 时的备选 |
| **D. 外部同步进程** | systemd/cron/aws-cli | ✅ | 无 | 最低 | 只同步到 FastDL，扩展不参与 |

**推荐路径**：先用 **B** 打通"下载→落盘→downloadables/FastDL"链路（1 天内可验证），
同时并行验证 **A 的 32 位构建**；接口抽象成 `BucketClient`，后续换成 OpenDAL 不改上层。

## 5. 构建验证清单（OpenDAL C，32 位）

1. Rust 工具链 + `rustup target add i686-unknown-linux-gnu`；
2. 按 C binding 文档构建，`-DFEATURES="opendal/services-s3"`；
3. `file libopendal_c.a` / `readelf -h` 确认 i386；
4. 写一个 32 位 C 程序：`opendal_operator_new("s3")` + 读取一个对象，跑通；
5. 链接进 SourceMod 扩展模板，`readelf --version-info` 检查 GLIBC/CXXABI，`ldd` 确认无动态 Rust 依赖；
6. 静态库体积、线程数、TLS 后端（rustls vs openssl）记录；
7. 失败则退回 B，不阻塞主链路。

## 6. 待确认

- C++ 扩展获取 `downloadables` 字符串表 container 的可行路径；
- 目标服 glibc/架构（dxnya 是 Debian 12、GLIBC 2.36；Anne 2.38）；
- 桶类型与鉴权（S3 兼容/OSS/MinIO；静态 key/STS/预签名）；
- 是否需要断点续传、并发分片、CDN 回源；
- 客户端下载走 downloadables 还是 FastDL（影响扩展职责边界）。


## 7. 路线结论（2026-11-30 追加）

用户前提：**本地持有一对 SigV4（AK/SK），按配置文件下载 VPK；能用的独立编程接口几乎只有这一套。**

在这个前提下，路线选择不是"OpenDAL vs curl"，而是"要不要为了一个 HTTP+SigV4 接口引入 Rust 运行时"。

### 结论：主路线 = libcurl + 自实现 SigV4（S3 API）

| 理由 | 说明 |
|---|---|
| 依赖最小 | 32 位静态 libcurl + OpenSSL/zlib，不引入 Rust/Tokio/50+ 后端 |
| 接口就是 S3 HTTP | SigV4 只是给 GET 加 `Authorization`/`x-amz-*` 头；CANONICAL REQUEST 固定，~150 行 C++ |
| 体积/ABI 可控 | 静态链接后仍可按模板的 GLIBC/CXXABI 门禁检查 |
| VPK 是大文件 | 流式写盘（`CURLOPT_WRITEFUNCTION`）+ 断点续传 + sha256，不需要整块读入内存 |
| 失败可解释 | 403/时钟偏移/签名错都能直接从响应体定位，不依赖 WIP 的 Rust 绑定 |

OpenDAL 保留为**多后端备选**（未来要 GCS/OSS 统一 API 时再评估），不作为 MVP。

### VPK 下载的工程要求

1. 配置清单：`bucket/endpoint/region/prefix` + 每个 VPK 的 `key -> 本地路径` + 期望 sha256；
2. 流式下载到 `*.part`，校验后 `rename`；空间不足提前拒绝；
3. SigV4 细节：
   - `x-amz-date` + `x-amz-content-sha256`（GET 可用空 payload 的 SHA256 或 `UNSIGNED-PAYLOAD`，取决于桶兼容性）；
   - host 头必须与 endpoint 一致（含端口）；
   - 本地时钟必须准（偏差 >15 min 会 403；部署时检查 NTP）；
   - path-style vs virtual-hosted-style 由配置决定（MinIO 通常 path-style）；
4. 安全：AK/SK 放 `configs/bucket_sync.cfg`（0600）或环境变量；日志只打印 key 和状态码，绝不打印签名/AK；
5. 并发：VPK 通常 1–2 个并发即可；下载线程不碰引擎 API，完成后由游戏线程注册 downloadables/FastDL。

### 最小配置形态（草案）

```text
"BucketSync"
{
    "endpoint"  "https://s3.example.com"
    "region"    "us-east-1"
    "bucket"    "l4d2-assets"
    "access_key" "..."    // 或环境变量 BUCKET_AK
    "secret_key" "..."    // 或环境变量 BUCKET_SK
    "path_style" "1"

    "file"
    {
        "key"  "vpk/anne_assets.vpk"
        "dest" "addons/anne_assets.vpk"
        "sha256" "..."
    }
}
```

### 下一步

1. 写 `SigV4Signer`（纯 C++，无第三方依赖）+ 单测（AWS 官方测试向量）；
2. libcurl worker：流式下载、重试、断点、sha256；
3. 扩展侧配置解析 + 游戏线程完成队列；
4. 最后再决定 downloadables 字符串表 vs FastDL。

## 8. 自动地图下载器：需求与设计（2026-11-30）

真实目标不是"通用桶客户端"，而是：**服务器没人时，自动从外部存储把地图拉下来，减少人工上传。**

### 8.1 触发条件（硬性）

```text
players_connected == 0
且持续 grace_period（默认 120s）
且没有正在进行的下载 / 换图
且磁盘余量 >= 预计大小 * 1.2
```

- 有人在服：**一律不下载**（不占 CPU/带宽，不影响 tick）；
- 人走了：开始/继续队列；玩家在下载中途进来 → 立即暂停（可配置"下完当前分片再停"）。

### 8.2 队列与清单

- 清单条目：`src`（桶 key / WebDAV 路径）、`dest`（本地路径）、`size`、`sha256`、`kind`（map/addon）;
- 队列持久化到 `data/bucket_sync/queue.json`（或 KeyValues），重启后续传；
- 完成后写 `completed` 标记，避免重复下载；失败按指数退避重试并记录原因。

### 8.3 分片下载（必须）

VPK/BSP 动辄几十到几百 MB，必须支持：

1. `stat` 拿大小（或 manifest 给），按 `chunk_size`（默认 8–16 MB）切分；
2. `threads`（默认 2，可配 1–4）个 worker 并行 `Range: bytes=start-end`；
3. `posix_fallocate`/`ftruncate` 预分配；每片 `pwrite` 到偏移；
4. 每片完成写位图；全部完成后整文件 sha256 校验 → `rename`；
5. 断点：`.part` + 位图存在则只补缺失片；
6. 限速可选（`max_bytes_per_sec`），避免占满机房带宽。

### 8.4 线程模型

```text
游戏线程：判定空闲/有人、入队、收完成事件
下载线程：N 个 worker（只做网络 + 文件 IO，不碰 SM/引擎 API）
完成队列：SPSC，游戏线程消费（刷新 mapcycle / 日志 / 通知）
```

线程数由配置 `threads` 指定；分片数可以大于线程数，worker 从队列取片。

### 8.5 后端抽象（OpenDAL 的真正价值）

不同客户可能用 S3/OSS/MinIO，也可能只有 WebDAV；所以接口要抽象：

```cpp
class StorageBackend {
public:
    virtual bool Stat(const std::string &key, uint64_t &size) = 0;
    virtual bool ReadRange(const std::string &key, uint64_t off,
                           uint64_t len, std::vector<uint8_t> &out) = 0;
    virtual ~StorageBackend() = default;
};
```

两种实现：

- `HttpBackend`：libcurl；S3 用 SigV4，WebDAV 用 Basic/Digest（curl 原生支持 Range/PROPFIND）；
- `OpenDalBackend`：等 32 位静态构建验证通过后接入，获得 50+ 后端统一 API。

这样 **OpenDAL 是"以后端插件"存在**，不是第一天就必须背上 Rust 运行时。

### 8.6 下载完成后

- `kind=map`：放到 `left4dead2/maps/`，并在下一张图前刷新 mapcycle/`sm_map` 列表；
- `kind=addon`：放到 `addons/`，由 FastDL/downloadables 决定客户端分发；
- 记录 `downloaded_at/bytes/耗时/重试次数`，便于运维核对。

### 8.7 与 OpenDAL 路线的关系

- 需求（S3 + WebDAV + 分片 + 线程数）**libcurl 都能做**（WebDAV 是 HTTP 方法，S3 是 SigV4）；
- OpenDAL 的价值是"后端兼容 + 重试/超时/并发原语"，但 C 绑定 WIP、32 位未验证；
- 推荐：先 `HttpBackend`（SigV4 + WebDAV）打通"空服自动下载"，OpenDAL 作为后续可插拔实现。

### 8.8 待确认

- 地图是 `.bsp` 还是 `.vpk`（决定下载后是否需要挂载/刷新）；
- 下载目标服：dxnya / Anne；是否有 FastDL 回源；
- 需要的最小后端集合（S3 兼容？WebDAV？两者都要）；
- 分片大小/线程数上限与机房带宽策略。

## 9. OpenDAL C 实测（2026-11-30）

源码：`apache-opendal-bindings-c-0.47.8-src.tar.gz`（dlcdn，1.5 MB）。

### 构建

- 工具链：`rust:1.91-bookworm` + `cmake` + `gcc-multilib g++-multilib`（**Rust 1.91 是硬要求**，
  1.83/1.88 都因依赖要求 `rustc 1.91` / edition2024 失败）；
- 64 位：`cmake .. -DFEATURES="opendal/services-s3,opendal/services-webdav"` + `make`，通过；
  `bindings/c/tests` 11 个用例全过；
- 32 位：`cargo build --release --target i686-unknown-linux-gnu --features "..."`，通过。

### 产物（32 位）

| 文件 | 大小 | 说明 |
|---|---:|---|
| `libopendal_c.so` | 13 MB | ELF 32-bit i386；NEEDED: `libgcc_s.so.1`, `libm.so.6`, `libc.so.6`, `ld-linux.so.2` |
| `libopendal_c.a` | 52 MB | 静态库；链进扩展会显著增大体积 |
| `include/opendal.h` | — | C11，阻塞 API |

- GLIBC 符号最高 **2.34**，低于 Debian 12（2.36）/ Fedora（2.38）上限；
- 32 位 memory operator 的 C 程序实测可运行；
- 无 OpenSSL 依赖（reqwest + rustls 路径），只有 `libgcc_s` 需要服务器具备 32 位运行库。

### 对路线的影响

1. **OpenDAL 32 位可行**，不再是"未验证风险"；S3 + WebDAV feature 都能编进来；
2. 体积是主要代价：`.so` 13 MB（可 strip），静态 52 MB；建议**作为独立 `libopendal_c.so`
   放在扩展同目录，由扩展 `dlopen`**，避免静态链把扩展撑大；
3. 仍需 `HttpBackend` 作为回退（不想带 13 MB/不想依赖 Rust 运行时的情况）；
4. `StorageBackend` 抽象保持不变：`HttpBackend` 与 `OpenDalBackend` 二选一，配置切换。

### 复现命令（摘要）

```bash
podman build --network host -t opendal-c-builder:1.91-multilib -f Containerfile.multilib .
podman run --rm --network host -v $PWD:/work -w /work opendal-c-builder:1.91-multilib \
  bash -c 'export PATH=/usr/local/cargo/bin:$PATH; cd src/bindings/c && \
    cargo build --release --target i686-unknown-linux-gnu \
      --features "opendal/services-s3,opendal/services-webdav"'
```

## 10. 清单、配置与命令（2026-11-30 追加）

### 10.1 `sync_map.toml`（TOML KV，不是 AST）

- 默认位置：`left4dead2/addons/sync_map.toml`（由配置项 `map` 指定；也可放任意路径）；
- 结构就是 TOML 的 KV/表，不需要自定义 AST 解析器：
  - 用成熟 header-only 库（`toml++`）解析；
  - `#` 注释由 TOML 原生支持；
  - 首次运行生成一份**带字段注释**的模板（自文档化），后续保留用户注释；
- 语法错误由解析器给出行号与列号，整份清单不生效；
- 目标路径为相对路径，相对 **V社游戏根目录**（srcds 所在目录，不可配置）；
- 根目录由 SourceMod `Path_Game` 的父目录推出；
- 目标路径必须规范化后仍在根目录内（拒绝 `..` 逃逸）；
- 每个条目可选 `sync = false`（默认 true），无需注释整段即可跳过。

示例：

```toml
# sync_map.toml —— 首次运行自动生成，可自由增删条目
# 根目录固定为 V社游戏根目录；下面 dest 都相对于它。

[[files]]
key = "maps/c1m1_hotel.vpk"
dest = "left4dead2/addons/c1m1_hotel.vpk"
sha256 = "..."          # 可选；不填则只做大小/ETag 校验

[[files]]
key = "maps/stu_campus_08.bsp"
dest = "left4dead2/maps/stu_campus_08.bsp"
```

同名文件语义：**更新覆盖**——先下载到临时文件，校验通过后原子替换；
失败保留旧文件。

### 10.2 配置来源与优先级

```text
显式配置值（配置文件里写死）
  > 环境变量（支持 ${VAR} 展开）
  > 默认值
```

- 配置文件路径可由环境变量（如 `SYNC_CONFIG`）或命令行参数指定；
- 支持从指定路径读取配置文件（TOML 建议，`toml++` header-only）；
- 密钥类字段允许只出现在环境变量中，配置文件里写 `${BUCKET_SECRET}` 即可；
- 配置内容：后端类型/endpoint/region/bucket/path-style、AK/SK 引用、线程数、分片大小、
  空闲等待、重试/超时、日志级别、校验策略。

### 10.3 命令

> 2026-12-06 起以 `docs/BUCKET-SYNC.feature` 为准：新增延迟线（`idle_seconds`）、
> forced 运行与控制台专属约束。下表保留为研究初稿，不再代表现行契约。

| 命令 | 行为 |
|---|---|
| `sync` | 仅当无玩家且空闲超过阈值时开始同步 |
| `sync force` | 忽略"无玩家"和"已是最新"判断，强制同步 |
| `sync help` | 打印用法、配置位置、清单格式；不触发下载 |

> SourceMod 服务端命令若注册为 `sync` 需要 `RegServerCmd`；若走 `sm_` 前缀则对应
> `sm_sync`。具体前缀在实现时定，Gherkin 只描述用户语义。

### 10.4 `libopendal_c.so` 的放置

- 与扩展 `.so` 同目录（`addons/sourcemod/extensions/`）；
- 扩展启动时按自身路径定位并 `dlopen("libopendal_c.so")`，解析 C API 符号；
- 找不到时回退 `HttpBackend`（libcurl/SigV4），并记录明确的日志；
- 发布包需同时带扩展、`libopendal_c.so`、`opendal.h`（仅构建期）、配置样例与 `sync_map.txt` 样例。

## 11. 配置/环境变量：可用的 C++ 轮子

模板的约束是"尽量 header-only，避免新增 `.so`/GLIBC 符号"，按这个筛：

| 需求 | 推荐 | 说明 |
|---|---|---|
| TOML 配置/清单 | **toml++**（`tomlplusplus`） | header-only，C++17，无 RTTI 也可用，支持 x86/32 位；TOML 1.0 |
| `.env` 文件 | **SermetPekin/dotenv** 或 `dotenv-cpp` | 极小 header-only，`KEY=VALUE`；不引入依赖 |
| 环境变量读取 | POSIX `getenv`/`secure_getenv` + 自己的 `${VAR}` 展开 | 展开逻辑就几十行，**不建议** `wordexp`（会做 shell 展开，密钥场景不安全） |
| 命令行参数 | **cxxopts** 或 **CLI11** | header-only；用于 `--config`、`--sync-map` |
| 队列/状态 | **nlohmann/json**（single header） | 持久化 JSON；也可用 KeyValues 省依赖 |
| 日志 | 模板已有 `AsyncLog`/spdlog | worker 只写 sink，不碰引擎 API |

优先级：配置显式值 > 环境变量（含 `.env` 加载后的值）> 默认值；
`${VAR}` 只做单层展开，缺失时按"未设置"处理并报错，不做 shell 求值。

建议先 vendor `toml++` + `nlohmann/json` 两个单头；`.env` 若只用环境变量可先不引入。

## 12. 异步/内存/进度实现（2026-11-30）

- 线程：`std::jthread` worker 池；MPMC `moodycamel::ConcurrentQueue` + `counting_semaphore` 做有界队列；
  `TrySubmit` 非阻塞，游戏线程只入队；`RequestStop` 只置位不 join，`Join` 留给卸载线程。
- 取消：每次同步一个 `CancellationToken`，玩家连接/`sync cancel` 置位；worker 在分片边界检查；
  `ChunkPool` 的缓冲在任务结束时 RAII 归还。
- 内存：`ChunkPool` 启动时一次性分配 `chunk_size * buffer_chunks`，运行期不再分配下载缓冲；
  `buffer_chunks` 进 `[sync]` 配置，32 位下按预算上限校验。
- 进度：`ProgressTracker` 全原子计数，游戏线程只 `Snapshot()`，无锁、无分配。
- 默认：扩展加载后只解析配置，不创建线程/缓冲、不发请求；必须显式 `sync` 才开始。
- 玩家事件：`PlayerGate` + SourceMod `IPlayerHelpers::IClientListener`（`OnClientConnected` /
  `OnClientDisconnected`），不注册任何游戏事件或实体 hook。
- 配置：全部 TOML；`[sync]` 含 map/threads/chunk_size/buffer_chunks/idle_seconds/verify_sha256，
  `[storage]` 含 type/endpoint/region/bucket/path_style/access_key/secret_key；带宽限制不在插件内。

## 13. Cloudflare R2 实测（2026-11-30，APAC）

- endpoint：`https://<account>.r2.cloudflarestorage.com`（bucket 走 path-style，**不要**把 bucket 拼进 endpoint）
- region：`apac`（R2 的亚太区域值；`auto` 也可用）
- 认证：S3 Access Key / Secret（SigV4）
- 测试（2026-11-30，使用临时测试对象）：
  - 上传 `_bucket_sync_probe/hello.txt`（23 B）→ 32 位 `OpenDalBackend` `Stat` size=23；
  - 整文件 `ReadRange(0, 23)` 内容正确；
  - 偏移 `ReadRange(6, 6)` 读到 `bucket`，**分段 Range 正确**；
  - 测试后对象已删除（再 GET 返回 `NoSuchKey`）。
- 结论：对象存储层（签名、TLS、Stat、整段/分段 Range）已验证通过。


## 14. 本地 dev 桶端到端验证（2026-11-30）

- 端点：`http://10.96.0.1:9200`（WSL 本机 pod，RustFS），region `us-east-1`，path-style；
- 桶：`dev`（全权可控）；
- 测试对象：`maps/test.bin`，1 MiB；
- 32 位 `OpenDalBackend` + `ChunkedDownloader`：
  - 分片 64 KiB、4 worker、8 个缓冲；
  - 下载 1 MiB，sha256 `fbbab289…` 与源一致，状态 `completed`；
  - `.part`/位图清理，原子替换成功。
- SHA-256 走 SHA-NI（单产物、target attribute、无全局 ISA flag），标量回退保留。

## 15. 下载诊断日志（2026-11-30）

配置项（`[sync]`）：

```toml
retries = 3              # 分片失败重试次数
retry_backoff_ms = 1000  # 重试退避（按 attempt 线性）
slow_chunk_ms = 30000    # R2 慢速：只记录，不中断
stall_seconds = 120      # R2 可能长时间无进度但不失败
```

日志（SourceMod 日志，tag `[bucket-sync]`）：

```text
run start files=... bytes=... chunk=... threads=...
file start key=... size=... chunks=...
slow chunk key=... off=... len=... ms=...
chunk error key=... off=... attempt=1/3 ms=... err=...
stall key=... no_progress_ms=... next_chunk=.../...
file done key=... ms=... bytes=... MBps=...
backend init ms=...
```

用途：`slow chunk`/`stall` 判断链路慢或挂起；`chunk error` 的 `err` 文本区分超时/DNS/TLS/403/404；
`backend init ms` 判断 OpenDAL 初始化是否异常。
