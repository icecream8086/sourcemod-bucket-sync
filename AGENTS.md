# AGENTS.md

本仓是 **SourceMod C++ 扩展模板**，供后续扩展复用（32/64 位、L4D2 与其他 SM 游戏）。修改前先读 `docs/ISA.md`、`docs/ABI.md` 与 `README.md`；接引擎/SDKHooks 前读 `docs/ADAPTER.md`。

## 快速命令

```bash
cmake -S . -B build -DTEMPLATE_BUILD_EXTENSION=OFF
cmake --build build -j
ctest --test-dir build --output-on-failure
ctest --test-dir build -L smoke --output-on-failure

cmake -S . -B build32 -DTEMPLATE_BUILD_EXTENSION=OFF -DTEMPLATE_ARCH=32
cmake --build build32 -j && ctest --test-dir build32 --output-on-failure

cmake -S . -B build-san -DTEMPLATE_BUILD_EXTENSION=OFF -DTEMPLATE_SANITIZE=address,undefined
cmake --build build-san -j && ctest --test-dir build-san --output-on-failure

python3 -m pip install z3-solver
cmake --build build --target verify

# L4D2 强制 strict profile（clang++-strict + lifetime 注解）
cmake -S . -B build-strict \
  -DCMAKE_TOOLCHAIN_FILE=cmake/toolchains/clang-strict.cmake \
  -DTEMPLATE_BUILD_EXTENSION=OFF
cmake --build build-strict -j && ctest --test-dir build-strict --output-on-failure
```

扩展目标（需要 SM/HL2 SDK；只有定义 SMEXT_CONF_METAMOD 的扩展才需要 MM SDK）：

```bash
cmake -S . -B build32 -DSM_SDK_DIR=... -DHL2SDK_DIR=... -DTEMPLATE_ARCH=32
# 若扩展定义 SMEXT_CONF_METAMOD，再加 -DMMSOURCE_DIR=... -DTEMPLATE_EXT_NEEDS_METAMOD=ON
cmake --build build32 --target template_ext
cmake --build build32 --target check_glibc
cmake --build build32 --target check_abi
```

L4D2 服务器是 SM 1.12：用 1.12 头文件并设 `-DTEMPLATE_SM_API_MAX=8`；
C++ 标准用 `-DTEMPLATE_CXX_STANDARD=17|20`（20 需 clang；GCC12 + HL2SDK 有已知 ill-formed 构造）；
master 头文件会生成 extension API 11，服务器直接拒载。

## 不允许做的事

1. **不要**加全局 `-mavx2` / `-march=native`（CMake 拦截显式 flag；发行版默认可能仍是 x86-64-v3，发布构建请用目标基线工具链）；
2. **不要**在业务代码直接调用 `DistanceBatchAVX2` 等 ISA 函数——只能通过 `SelectDistanceBatchFn`；
3. **不要**删除标量实现或让它与 ISA 版本不一致；
4. **不要**写"假定输入一定合法"的 API：新原语必须返回 `bool` 并用 `Valid*` 守卫空指针/乘法溢出；
5. **不要**跳过 smoke / sanitizer / verify 就提交；
6. **不要**在热路径里反复 `cpuid`/`__builtin_cpu_supports`；
7. **不要**假定 32 位或 64 位——用 `TEMPLATE_ARCH` + `size_t`/`uintptr_t`，native 与 32 位构建都跑；
8. **L4D2 扩展必须过 `docs/COVENANT-L4D2.md`**：`clang++-strict`、`STRICT_LIFETIMEBOUND`、EntRef、BuildID 校验、交付带数字；
9. **不要**在游戏线程直接使用同步日志（`spdlog::info`、直接文件 `fopen/fprintf`）；需要文件日志用 `template_ext::AsyncLog`，worker 不调 SM/引擎 API，见 `docs/ASYNC-LOGGING.md`；

## 新增原语 / ISA 变体

1. 在 `include/<ext>/` 写契约（SoA 优先）+ 编译期 `static_assert`（float 宽度、指针宽度）；
2. 定义 `Valid<Primitive>`（空指针、`count * stride` 溢出）并让实现返回 `bool`；
3. `src/base/` 写标量参考实现；
4. `src/isa/<isa>/` 写变体，函数加 `__attribute__((target("<isa>")))`；
5. `src/dispatch.cpp` 增加检测与选择（force scalar 最高优先级）；
6. `verify/verify_dispatch.py`（L3）与 `verify_completeness.py`（L4）同步；
7. `verify/verify_<primitive>.py` 增加 L2 证明；
8. `tests/smoke_*.cpp` 增加边界/不支持路径/null/溢出用例；
9. 更新 `docs/ISA.md` 特性表与 `third_party/README.md`。

## 完成定义（DoD）

- [ ] 标量 + ISA 两个实现，结果一致（count=0/奇数/批量边界/非对齐/NaN/Inf）
- [ ] 非法输入返回 `false`，不崩（null、超大 count）
- [ ] `ctest -L smoke` 通过
- [ ] `ctest`（sanitizer 构建）通过
- [ ] `async_log` test 通过，且 worker 只做 sink、不调 SM/引擎 API
- [ ] `cmake --build build --target verify` 通过（L1–L4）
- [ ] `TEMPLATE_ARCH=32` 与 native 构建都通过
- [ ] L4D2 扩展通过 `docs/COVENANT-L4D2.md` 的 strict profile（`clang++-strict` + `ctest`）
- [ ] `TEMPLATE_DISABLE_AVX2=ON` 构建通过
- [ ] 扩展目标 `check_glibc`、`check_abi` 通过（如构建）
- [ ] `TEMPLATE_ABI_UND_SYMBOL_PATTERN` 已填本项目命名空间，且无项目内部 UND 符号
- [ ] 扩展不引用全局 `engine`；需要时用 `CreateInterface(INTERFACEVERSION_VENGINESERVER)`
- [ ] 发布前做过一次真实 srcds 加载（`sm exts list` 无 `<FAILED>`）
- [ ] 日志能看出探测结果与实际选择
- [ ] 文档/AGENTS 同步

## 常见坑

- 用 `-march=native` 编整个扩展 → 老 CPU `SIGILL`；
- 只测自己的 AVX2 机器 → unsupported 分支没走到；
- 把 AVX2 函数放进公共头文件 → 用户会直接调用；
- 改了选择规则但没改 Z3 模型 → 证明与代码脱节；
- 32 位下用 `size_t` 以外的宽度算 `count * 3` → 溢出；
- 引入非 header-only 轮子 → 新增 `.so`/GLIBC 符号。

## 现代 C++ 规则（2026-12-01）

1. 新接口返回 `bucket_sync::Result<T>`（`tl::expected`），不要新增 `bool + out string`；
2. 文件句柄等资源用 RAII（`UniqueFd`）；禁止裸 `open/close` 配对；
3. worker 线程只写 AsyncLog/队列，不直接调用 SourceMod/引擎 API；
4. 线程共享状态必须有 mutex/atomic 所有权注释；
5. 重复轮子先评估 header-only 库，符合 32 位/GLIBC/许可证再 vendor。

审计清单见 `docs/MODERN-CPP-AUDIT.md`。

## Native 字符串参数

`char[]` native 参数是 SourcePawn 本地地址，**禁止** `reinterpret_cast<char *>(params[N])`；
统一用 `bucket_sync::NativeString(context, params[N])`（内部 `LocalToPhysAddr`）。
`scripts/check_native_abi.sh` 会在打包前扫描并拒绝直接强转。
