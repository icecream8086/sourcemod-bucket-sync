# Vendored wheels

Copied for convenience; update manually and keep the origin URL in this file.
Only header-only libraries are allowed (no new shared objects / GLIBC symbols).

| 目录 | 上游 | License | 用途 | 当前是否使用 |
|---|---|---|---|---|
| `radix-heap/` | https://github.com/iwiwi/radix-heap | MIT（Copyright 2015 Takuya Akiba） | 单调优先队列（Dijkstra） | 未接入，待 `anne_spawn_accel` 优化 |
| `ska_sort/` | https://github.com/skarupke/ska_sort | Boost Software License 1.0 | 通用 radix 排序参考 | 仅参考，未接入 |
| `robin_hood/` | https://github.com/martinus/robin-hood-hashing | MIT | 哈希表 | 未接入 |
| `nanobench/` | https://github.com/martinus/nanobench | MIT | 基准测试 | **已使用**：`bench/bench_distance.cpp` |
| `readerwriterqueue/` | https://github.com/cameron314/readerwriterqueue | Simplified BSD | 主线程↔后台线程无锁队列 | 已编译 smoke，未接入业务 |
| `spscqueue/` | https://github.com/rigtorp/SPSCQueue | MIT | SPSC 队列备选 | 已编译 smoke，未接入业务 |
| `concurrentqueue/` | https://github.com/cameron314/concurrentqueue | Simplified BSD | MPMC 任务队列（worker 池） | **已接入** `bucket_sync_async` |
| `tinyfsm/` | https://github.com/digint/tinyfsm | MIT | 轻量状态机 | 已编译 smoke，未接入业务 |
| `spdlog/` | https://github.com/gabime/spdlog | MIT | 异步/多 sink 日志 | **已接入** `template_ext::AsyncLog`（worker 线程写文件，队列满丢弃） |
| `tomlplusplus/` | https://github.com/marzer/tomlplusplus | MIT | TOML 配置/清单解析 | **已接入** `bucket_sync_core`（`TOML_EXCEPTIONS=0`） |
| `nlohmann_json/` | https://github.com/nlohmann/json | MIT | 队列/状态持久化（JSON） | 已接入 3.11.3：remote Steam JSON、state、archive manifest（薄适配在 `src/remote/json_support.h`） |
| `tomlplusplus/` | https://github.com/marzer/tomlplusplus | MIT | TOML 配置解析 | 本地 hardening 补丁：`parse_key()` 对非法 table header 返回错误，避免 `[[[Gfilesfiles]][]` 触发断言/assumption（fuzz 回归见 `fuzz/corpus/toml/malformed_array.toml`） |
| `tl_expected/` | https://github.com/TartanLlama/expected | CC0 | `Result<T>` 错误传播 | **已接入** `bucket_sync/result.h` |
| `googletest/` | https://github.com/google/googletest (Debian 1.12.1 source) | BSD-3-Clause | 文件系统/破坏性操作安全测试 | **仅测试**：`bucket_sync_fs_safety_gtest`，不进扩展 |

## 为什么是这几个

- **radix-heap**：Dijkstra 的单调优先队列，官方称常比 `std::priority_queue` 快约 2×；对应我们测到的 reachability 热点。
- **ska_sort**：通用 radix 混合排序，用来和自写 radix 做 A/B；只作为参考实现。
- **robin_hood**：构建期 `idToIndex` 哈希，非热路径，收益小但替换成本低。
- **nanobench**：header-only 基准，模板自带 benchmark 直接用。

AVX2/SSE 相关的 `highway`、`xsimd` **没有 vendor**：它们的运行时分发和模板自己的 dispatcher 有重叠，等算法层榨干后再评估。

## 引入规则

1. 只放 header（`.h`/`.hpp`）+ LICENSE/README；
   GoogleTest 是唯一例外：仅用于 host-side safety tests，不链接进扩展；
2. 在 `third_party/README.md` 登记来源、License、用途、是否接入；
3. 不在业务代码里直接 `#include` 整库入口除非确实使用；
4. 升级时单独提交，跑一遍 `ctest`、`check_isa` 与 `verify`。
