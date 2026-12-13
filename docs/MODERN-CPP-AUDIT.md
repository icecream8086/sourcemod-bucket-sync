# 现代 C++ 重构审计（2026-12-01）

前提：32 位、静态、header-only 优先、SourceMod 扩展不引入新 `.so`/GLIBC 符号。
目标不是“全部换库”，而是把**重复造轮子/易漏异常**的地方换成成熟实现，并把必须手写的
薄层收敛成 RAII + Result。

## 1. 手写清单与“轮子”判断

| 组件 | 现状 | 可替代轮子 | 决定 |
|---|---|---|---|
| TOML 解析 | 已用 `toml++` | — | ✅ 保留 |
| S3/WebDAV | 已用 OpenDAL C | — | ✅ 保留 |
| MPMC 队列 | 已用 `moodycamel::ConcurrentQueue` | — | ✅ 保留 |
| 异步日志 | 已用 `template_ext::AsyncLog`（spdlog） | spdlog | ✅ 已接入 worker 诊断 |
| 格式化 | 手写 `std::to_string` 拼接 | `fmt`（spdlog 已带） | 🟡 新代码用 fmt，旧代码渐进 |
| 错误传播 | `bool` + `std::string&` | `tl::expected`（已 vendor） | ✅ 新增 `Result<T>`，旧接口渐进迁移 |
| 环境变量展开 | 手写 `${VAR}` ~40 行 | `dotenv` 只解析文件，不展开 | ✅ 保留（很小且需错误行号） |
| SHA-256 标量 | 手写 FIPS 实现 | OpenSSL/crypto++ 体积大 | ✅ 保留（已有 NIST 向量测试） |
| SHA-NI | vendor 公共领域参考 | — | ✅ 保留 |
| WorkerPool | 手写 ~100 行（jthread + 队列 + semaphore） | taskflow/asio 过重 | ✅ 保留 |
| 文件 fd/写入 | 手写 POSIX | 标准库无 `pwrite` | ✅ 改为 RAII `UniqueFd` + 完整写循环 |
| 进度条 | 手写 30 行 | `indicators` 写 ANSI，不适配 SourceMod | ✅ 保留 |
| 插件命令 | SourcePawn/RegServerCmd | — | ✅ 保留 |

## 2. 本轮已修的真实洞

- 扩展缺 `smsdk_ext.cpp` → SDK 虚函数未定义；
- 可选接口宏只在 `extension.cpp` 定义 → `playerhelpers` 未定义；
- 无 `.autoload` → 插件先加载；
- `sync status` 未初始化 buffer → 崩服；
- `Path_Game` 尾斜杠导致 root 多一层 `left4dead2`；
- 连续 `sync` 竞态 → 单状态机；
- 下载 fd 泄漏路径、短写未处理；
- 32 位固定缓冲池无上限；
- sync map 重复 key 未拒绝；重复 dest 曾一律拒绝（现在仅文件目标拒绝，归档可共享目录）；
- worker 直接调用 SourceMod 日志 API → 改为 AsyncLog 文件诊断。

## 3. 仍待处理（按优先级）

| 优先级 | 问题 | 方案 |
|---|---|---|
| P0 | `FileStatus` 在游戏线程做 `exists/file_size` | 改成异步快照或缓存；命令只读内存 |
| P0 | `SDK_OnUnload` join 可能等 60–120s 网络超时 | 取消 token + 缩短卸载等待；必要时 detach 并泄漏到进程结束 |
| P1 | 旧接口仍是 `bool + string&` | 已迁移 `ChunkedDownloader::Run` 与 `ArchiveExtractor::Finish` 到 `Result<void>`；config/backend/state_store 继续渐进 |
| P1 | `SyncEntry` 只有 object key | 已改为 `Source = variant<ObjectKey, RemoteUrl>` + `Destination`；见 [REFACTOR-SOURCE-MODEL.md](REFACTOR-SOURCE-MODEL.md) |
| P1 | 诊断日志只写文件，不进 SourceMod 日志 | 增加 game-thread drain native + 插件 timer |
| P2 | `WorkerPool` 公共头暴露 moodycamel | pimpl 隐藏实现 |
| P2 | 多处 `std::to_string` 拼接 | 统一 `fmt::format` |
| P2 | `Prune` 默认删所有条目（含 `sync=false`） | 增加参数或明确文档 |

## 4. 规则（写进 AGENTS）

1. 新模块返回 `Result<T>`，不新增 `bool + out string`；
2. 资源用 RAII，禁止裸 `open/close` 配对；
3. worker 不直接调用 SourceMod/引擎 API，只写 AsyncLog/队列；
4. 线程共享状态必须 mutex/atomic 且注释所有权；
5. 能用 header-only 轮子就不手写；引入前先评估 32 位/GLIBC/许可证。


## Ada（URL 编解码）

`third_party/ada` 用于 `[sync].filename_encoding = "url"`（默认）：`dest` 文件名先做
百分号解码，再落到本地路径；对象 key 保持 raw，由 OpenDAL 负责 HTTP 转义。
`key_encoding`/`filename_encoding` 都可设为 `"raw"` 保留字面 `%XX`。
