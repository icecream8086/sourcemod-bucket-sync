# 安全门禁与覆盖矩阵

本文记录实际运行的动态分析、生产 hardening 与静态门禁，以及没有覆盖的
边界。这里的“通过”只对表中写明的配置成立，不把工具配置当作语言级保证。

## 当前 CI 门禁

| 门禁 | 配置 | 覆盖范围 | 结果 |
|---|---|---|---|
| host Release | 32 位，archive + HTTP ON | 28 个 host 测试 | 28/28 |
| ASan + UBSan | 32 位 Debug，archive + HTTP ON，`-fno-sanitize-recover=all`，`-lgcc` | 所有项目翻译单元与 28 个测试 | 28/28 |
| TSan | 64 位 RelWithDebInfo，archive + HTTP OFF，系统 64 位 libuv | 所有项目翻译单元与 27 个测试 | 27/27 |
| 扩展 bundle | 32 位 Clang strict、Release、`-D_FORTIFY_SOURCE=3` | extension + GLIBC/ABI + hardening 符号 | OK |
| Fuzz smoke | ASan + libFuzzer，32 位、JSON/URL/VPK/TOML 目标 | `fuzz_json`、`fuzz_url_codec`、`fuzz_vpk`、`fuzz_toml` 种子语料本地 smoke，CI 各 2000 次 | 无崩溃 |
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

- Clang 不支持 i386 的 TSan，所以门禁是 64 位 host 构建；该构建不链接
  32 位预编译 archive/curl 栈，关闭 archive 与 HTTP。覆盖
  `WorkerPool`、`AsyncLog`、`RunController`、下载/进度同步、fault injection
  与相关关闭顺序测试。
- 第三方库同样未插桩；TSan 的无报告只对项目代码与参与运行的同步原语成立。
- rootless 容器需要 `--security-opt seccomp=unconfined` 和
  `setarch x86_64 -R`，否则 TSan 会因 ASLR/shadow memory 布局失败。
- **未覆盖**：libarchive 解压线程路径、HTTP curl 适配器和 32 位目标运行期。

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
- Clang 支持时的 `-Wlifetime-safety`（实验性诊断，不是语义证明）

优化 Linux 构建额外定义 `_FORTIFY_SOURCE=3`；`build-linux-bundle.sh` 调用
`scripts/check_hardening.sh`，检查最终 `.so` 中存在 `__stack_chk_fail`
和 `__*_chk` FORTIFY 包装符号。

CFI 评估（2026-12-22）：32 位 extension 在
`-fvisibility=hidden -flto -fsanitize=cfi -fno-sanitize-trap=cfi` 下可以完成
链接（本地 probe 成功）。但默认仍未启用 CFI：它需要全量 LTO，第三方静态栈和
SDK 目标不是 CFI 编译的，默认 CFI 只覆盖部分虚调用/类型检查，且尚未在真实
srcds 上完成加载与运行时验证；在完成这些验证前不能把它当作生产保证。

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

## 未完成

- 线程安全注解：已评估 libstdc++ `std::mutex` 无 capability 属性，暂不引入
  会产生假阳性的注解；锁顺序/所有权约束见 [CONCURRENCY.md](CONCURRENCY.md)。
- 下载/解压 helper 进程隔离已完成 ADR 评估（见
  [THREAT-MODEL.md](THREAT-MODEL.md)），尚未实施；任意不可信 URL 仍在进程内处理。
- `StateStore::Load/Save` 已改为返回 `Result`（保留结构化错误）；manifest、
  resume/digest、publisher、maintenance plan 内部仍有 `bool + std::string&`
  helper；`ErrorKind::Other` 仍保留文本回退。
