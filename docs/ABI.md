# 扩展 ABI 门禁

模板保证“编得过”不够；SourceMod 扩展还必须在目标服务器上**装得上**。
本文记录发布前必须过的门禁与故障签名。

## 发布前检查

```bash
cmake --build build32 --target template_ext
cmake --build build32 --target check_glibc
cmake --build build32 --target check_abi
```

`check_abi` 检查：

| 项 | 要求 |
|---|---|
| ELF class | 32 位 L4D2 → `ELF 32-bit` |
| libstdc++ | **不允许** `libstdc++.so.6`；必须静态链接 |
| CXXABI | 不允许出现 `CXXABI_*` 版本符号 |
| NEEDED | 必须含 `libtier0_srv.so`、`libvstdlib_srv.so` |
| GLIBC | 不超过 `TEMPLATE_GLIBC_MAX` |

## 三个真实故障签名

| 日志 | 原因 | 修法 |
|---|---|---|
| `CXXABI_1.3.15 not found` | 动态链接构建机的 libstdc++ | 装 `libstdc++-static`（32 位包）并 `TEMPLATE_STATIC_LIBSTDCXX=ON` |
| `Extension version is too new (11, max is 8)` | 用了 SourceMod master 头文件 | 用目标服务器同版本头文件；L4D2 设 `TEMPLATE_SM_API_MAX=8` |
| `undefined symbol: ConColorMsg` | 静态链接后漏了 tier0/vstdlib | 显式链 `libtier0_srv.so`、`libvstdlib_srv.so` |

## 加载冒烟

编译/ABI 都过，仍要在 srcds 里实际加载：

```bash
# 1) 拷贝到 extensions/
# 2) 重启服务器（late load 会被扩展拒绝）
# 3) 控制台
sm exts list
```

必须看到扩展名称，而不是 `<FAILED>`；日志无 `Unable to load extension`。

## 版本对齐

- `TEMPLATE_SM_API_MAX=0` 关闭检查；
- L4D2 / SourceMod 1.12 用 `8`；
- 头文件版本高于目标服务器时，CMake 配置阶段直接 `FATAL_ERROR`，而不是等服务器拒载。

## 项目内部未解析符号（2026-11-30）

`check_abi` 额外支持一个可选正则：

```bash
cmake ... -DTEMPLATE_ABI_UND_SYMBOL_PATTERN='MyProject|MyCore'
cmake --build build32 --target check_abi
```

它检查 `readelf -Ws` 里是否还有 `UND` 且匹配该正则的符号。共享库链接阶段不会报错，
只有 `sm exts load` 时才会 `undefined symbol`；下游已因此发布过两次坏包（`engine`、
core 静态库的 vtable），建议每个项目都填自己的命名空间。
