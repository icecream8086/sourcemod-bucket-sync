# 安全门禁与覆盖矩阵

本文记录实际运行的动态分析、生产 hardening 与静态门禁，以及没有覆盖的
边界。这里的“通过”只对表中写明的配置成立，不把工具配置当作语言级保证。

## 当前 CI 门禁

| 门禁 | 配置 | 覆盖范围 | 结果 |
|---|---|---|---|
| host Release | 32 位，archive + HTTP ON | 28 个 host 测试 | 28/28 |
| ASan + UBSan | 32 位 Debug，archive + HTTP ON，`-fno-sanitize-recover=all`，`-lgcc` | 所有项目翻译单元与 28 个测试 | 28/28 |
| TSan | 64 位 RelWithDebInfo，archive + HTTP ON（宿主 64 位共享库），系统 64 位 libuv | 所有项目翻译单元与 28 个测试（含 ArchiveExtractor/fault injection） | 28/28 |
| 扩展 bundle | 32 位 Clang strict、Release、`-D_FORTIFY_SOURCE=3` | extension + GLIBC/ABI + hardening 符号 | OK |
| Fuzz smoke | ASan + libFuzzer，32 位、JSON/URL/VPK/TOML 目标 | `fuzz_json`、`fuzz_url_codec`、`fuzz_vpk`、`fuzz_toml` 种子语料本地 smoke，CI 各 2000 次 | 无崩溃 |
| Host coverage | GCC gcov，32 位 Debug，archive/HTTP OFF，`scripts/coverage-report.sh` | 28 个 host 测试，39 个 `src/` `.cpp` 去重行覆盖 | 4102/5897（69.56%） |
| clang-tidy（基础） | archive/HTTP OFF、无测试、`--warnings-as-errors='*'` | base 库源码 | 无诊断 |
| clang-tidy（适配器） | 32 位，extension ON、archive + HTTP ON、无测试、`--warnings-as-errors='*'` | `src/` 库与 extension 源码，含 `http_curl` 与 `libarchive` 适配 | 无诊断 |
| 模块边界 | Python 脚本 + 自测 | target/include/ownership/allowlist 规则 | 通过 |
| CLI Z3 | canonical + 兼容语法、分支覆盖矩阵 | `HandleSync` 抽象语法/分派 | 50 + 52 项通过 |

## 动态分析的边界

### ASan + UBSan

- 32 位 host 使用项目镜像中的预编译第三方静态库（libarchive/zstd/zlib、
  libuv、libcurl/OpenSSL）和 OpenDAL `.so`。这些第三方库**没有用 ASan 重新
  插桩**，所以本 job 只能证明项目自身翻译单元在 archive/HTTP 路径上的内存
  与未定义行为检查通过，不能声称第三方库内部已被 ASan 覆盖。
- UBSan 以 `-fno-sanitize-recover=all` 编译，任何诊断都会让测试失败。
- 32 位 clang 链接静态 libuv 需要 `-DCMAKE_EXE_LINKER_FLAGS=-lgcc`。

### TSan

- Clang 不支持 i386 的 TSan，所以门禁是 64 位 host 构建；通过
  `-DBUCKET_ALLOW_HOST_ARCH_ARCHIVE=ON` / `-DBUCKET_ALLOW_HOST_ARCH_HTTP=ON`
  使用系统 64 位共享 libarchive/zstd/zlib/libcurl/OpenSSL（镜像提供头文件），
  从而覆盖 archive 与 HTTP 路径以及 28 个测试（含 `ArchiveExtractor`/fault
  injection）。
- 第三方共享库同样未插桩；TSan 的无报告只对项目代码与参与运行的同步原语
  成立。
- rootless 容器需要 `--security-opt seccomp=unconfined` 和
  `setarch x86_64 -R`，否则 TSan 会因 ASLR/shadow memory 布局失败。
- **未覆盖**：32 位目标运行期；32 位预编译静态栈不是 TSan 插桩构建。

### MSan

当前**没有启用**。32 位 L4D2 工具链与预编译第三方依赖没有 MSan 插桩，
64 位也无法覆盖完整 archive/HTTP 栈。不能把普通测试或 ASan 当成未初始化读
覆盖。若以后做，最小有意义范围是 64 位、依赖全部重插桩的纯 C++ 解析子集，
并在通过前把该 job 保持为“未覆盖”。

## 生产 hardening

`scripts/clang-strict.sh` 提供：

- `_GLIBCXX_ASSERTIONS`（libstdc++ 容器前置条件，不是裸指针保护）
- `-fstack-protector-strong`
- `-fstrict-flex-arrays=3`
- `-fstack-clash-protection`、`-fcf-protection=full`
- Clang 支持时的 `-Wlifetime-safety`（实验性诊断，不是语义证明）

优化 Linux 构建额外定义 `_FORTIFY_SOURCE=3`；`build-linux-bundle.sh` 调用
`scripts/check_hardening.sh`，检查最终 `.so` 中存在 `__stack_chk_fail`
和 `__*_chk` FORTIFY 包装符号。

CFI 评估（2026-12-22）：新增 `-DTEMPLATE_ENABLE_CFI=ON`（默认 OFF），启用
`-fvisibility=hidden -flto -fsanitize=cfi -fno-sanitize-trap=cfi`；本地 32 位
扩展构建通过 `check_glibc`、`check_abi` 与 `check_hardening`。但默认仍未
启用：第三方静态栈和 SDK 目标不是 CFI 编译的，默认 CFI 只覆盖部分虚调用/
类型检查，且尚未在真实 srcds 上完成加载与运行时验证；CI 提供只做构建验证的
opt-in probe，不作为生产默认保证。

扩展链接增加 `-Wl,-z,relro,-z,now`，`check_hardening.sh` 额外检查
`GNU_RELRO` 与 `BIND_NOW`。

## `-Wunsafe-buffer-usage`

CMake 现在对 `src/**/*.cpp` 全量启用（Clang）；GCC 构建不传该选项。显式排除
的只有四个 C-ABI/第三方边界翻译单元：`base/async/async_log.cpp`（spdlog/fmt
头文件实现）、`extension/extension.cpp`（SourceMod native 参数数组）、
`extension/diagnostics.cpp`、`extension/status_view.cpp`（SourceMod 输出
缓冲/snprintf）。本地 Release host（含 archive/http）与 CFI 扩展构建均通过。

## Fuzz 进展

- 已落地并接入 `host-asan-ubsan` smoke 的目标：
  - `fuzz/fuzz_json.cpp`：`ParseJsonBody` + `JsonField`/`JsonString`/`JsonUint`
    的多层 Steam 字段形状，连同 vendored nlohmann/json 一起执行；
  - `fuzz/fuzz_url_codec.cpp`：`DecodeUrlKey` + `EncodeUrlPathSegment`。
  - `fuzz/fuzz_vpk.cpp`：`ValidateVpk` 二进制结构校验（经临时文件）。
  - `fuzz/fuzz_toml.cpp`：`ExpandEnvironment` 与 `LoadSyncMap`（toml++ 解析和
    目标路径校验）。调试 fuzz 首轮发现 `[[[Gfilesfiles]][]` 触发 vendored
    toml++ 的 `parse_key` 断言；已在 `third_party/tomlplusplus/include/toml.hpp`
    加本地 hardening 补丁，非法 key 返回解析错误而不是依赖 release 中消失的
    断言，并把输入保留为回归语料。复跑 1000 次无崩溃。
- 尚未落地：archive manifest、libarchive 实际解压路径，以及夜间长跑/
  持续语料库。当前只是解析边界的起点，不是完整覆盖。

## 常见畸形输入回归

- `tests/test_malformed_inputs.cpp`（CTest `bucket_sync_malformed_inputs`，
  60 秒超时）是普通 CTest 回归，不依赖 fuzz job：
  - TOML：空文件、截断、畸形 table header、错误字段类型/枚举、路径逃逸、
    非法 percent 转义、环境变量展开错误；保留最小合法 TOML 对照；
  - JSON helper：空/截断/非对象 body、错误标量类型、uint64 溢出、负数；
  - StateStore / ArchiveManifestStore：空/截断 JSON、错误 version/类型、
    短 sha 忽略、负数 size 不再被 `value<uint64_t>` 静默回绕；
  - VPK：空/过短/坏 magic/不支持版本、tree 越界、超大 tree、截断字符串/
    entry、preload/embedded 越界；保留最小合法 VPK 对照；
  - URL/文件名：坏 percent 转义、`%00` 不崩溃、`../`、绝对路径、分隔符、
    控制字符和空文件名经 `SanitizeRemoteFilename` 后保持单一路径组件。
- `tests/test_fault_injection.cpp` 的 `TestResolverMalformedShapes()` 扩展了
  `ScriptedHttp`/`MakeRemoteResolver` 的坏响应：空 body、`[]`/`null`、缺失
  response/collectiondetails、错误 publishedfileid/file_url 类型、非法
  details 数组等，断言返回错误且不触发下载。
- 修复了负 size 在 JSON 边界被 nlohmann `value<uint64_t>` 转成超大无符号值
  的问题：`StateStore` 与 `archive_manifest` 的 `JsonSize` 只接受非负整数，
  坏条目保守忽略；对应负数用例在 32 位 Release 与 ASan/UBSan host 均通过。
- 代表性畸形输入已加入 `fuzz/corpus/{toml,json,url_codec,vpk}`；本地
  fuzz JSON/URL/VPK/TOML 各 200 次 smoke 无崩溃。
- 明确不做：完整 TOML/JSON ABNF 兼容矩阵、任意深层嵌套/超大响应/压缩炸弹
  的资源上限专项。

## 未完成

- 线程安全注解：已评估 libstdc++ `std::mutex` 无 capability 属性，暂不引入
  会产生假阳性的注解；锁顺序/所有权约束见 [CONCURRENCY.md](CONCURRENCY.md)。
- 下载/解压 helper 进程隔离已完成 ADR 评估（见
  [THREAT-MODEL.md](THREAT-MODEL.md)），尚未实施；任意不可信 URL 仍在进程内处理。
- `StateStore::Load/Save` 已改为返回 `Result`（保留结构化错误）；manifest、
  resume/digest、publisher、maintenance plan 内部仍有 `bool + std::string&`
  helper；`ErrorKind::Other` 仍保留文本回退。
