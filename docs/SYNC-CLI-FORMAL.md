# sync CLI 的 Z3 契约检查

> 2026-12-06 注：本模型覆盖 2026-12-02 的 CLI 契约。延迟线（`idle_seconds`）、
> forced 运行、`sm_sync force` 拒绝尚未进入 `impl_action()`；实现跟进时
> 必须同步更新本模型与 `verify/verify_sync_cli_matrix.py`。
>
> 2026-12-19 注：Round 3 已把 canonical 命令收敛为 `sync start [--force] [--] [selector]`、
> `sync status [--watch] [--] [selector]`、`sync watch [stop]`、`sync cancel`、
> `sync clean [--] [selector]`、`sync prune [--] [dest]`、`sync reload` 和
> `sync resetconf yes do as i say`；旧拼写仅作为兼容输入保留。
> `verify_sync_cli.py` 与 `verify_sync_cli_matrix.py` 已同步到新语法：覆盖
> canonical/兼容动作映射、`--force` 与 selector 的正交组合、`--` 终止符、
> `status --watch` 互斥、watch 兼容归一化、resetconf 精确门槛和无参命令尾参拒绝。
> 覆盖是抽象语法/分支模型，不替代 SourcePawn 编译器对插件本体的检查。

对象：`plugins/bucket_sync.sp` 的 `HandleSync` 分派，契约来源
`docs/COMMANDS.md`。模型：`verify/verify_sync_cli.py`，共享检查壳：
`verify/z3_contract.py`（见 `verify/README.md`）。

运行：

```bash
python3 -m pip install z3-solver
python3 verify/verify_sync_cli.py
python3 verify/verify_sync_cli_matrix.py
```

## 1. 为什么要模型

`sync` 不是纯函数：命令会进入 worker、改状态、删文件、调用 `BucketSync_*`
原生。Z3 不适合直接证明 SourcePawn 执行，但适合把**命令契约**写成可执行的
有限模型，检查：

- 文档里的每条命令是否落到预期分支；
- 空命令、未知命令、`resetconf` 的 token 门禁；
- `watch` 的 `arg2` 在普通分词下是否可达；
- `clean` 的 sidecar 集合是否覆盖文档；
- `clean` 是否错误跳过 `sync = false` 条目；
- 哪些命令只读缓存而不是重读 TOML。

## 2. 模型

`arg` / `arg2` 用 Z3 String，`args` 用 Int；`impl_action()` 按
`HandleSync` 的 `if` 顺序编码。`SPEC` 是 20 条文档命令的表，每条命令用
``arg == … ∧ arg2 == … ∧ args == …`` 固定后，问 Z3 是否存在
``action != expected`` 的反例。

额外检查：

| 检查 | 公式含义 |
|---|---|
| `sync` 空参数 | `arg="" ∧ args=0` 必须是 start |
| 未知命令 | 非空且非 `status` 必须不是 start |
| `resetconf` | 只有 `args=6 ∧ arg2="yes do as i say"` 才接受 |
| `watch stop` | 无空格 token 下 `stop/off` 可达；`status stop` 只可能来自引号参数 |
| `clean` sidecar | 文档集合 ⊆ 实现删除集合 |
| `clean` disabled | `entry.sync=false` 不能阻止清理 |

## 3. 结果

修复前 Z3 给出两个反例：

```text
[FAIL] clean misses: ".part.sha256"
[FAIL] clean skips disabled entry sidecar: ".part"
```

对应实现缺口：

- `CleanupPartialFiles` 的删除集合没有 `.part.sha256`，但帮助文本和
  `COMMANDS.md` 都承诺删除；
- 函数开头的 `if (!entry.sync) continue;` 让 `sync clean` 跳过禁用条目。

修复后：

```text
[PASS] clean covers every documented sidecar
[PASS] clean covers disabled entries
OK: documented sync CLI contract holds
```

`CleanupPartialFiles` 现在删除：

```text
.part
.part.bitmap
.part.sha256
.part.durable
```

并且不再按 `entry.sync` 过滤。`tests/test_downloader.cpp` 增加了
`.part.sha256`、`.part.durable` 和 `sync=false` 条目的断言，主机测试
14/14 通过。

## 3.1 粗略覆盖矩阵

`verify_sync_cli_matrix.py` 额外覆盖 39 项：

- `RunState`（Idle/Running/Cancelling/Maintenance）× 玩家门禁 × worker：
  - Running 先于玩家门禁拒绝；
  - Idle + 有玩家 + 非 force 拒绝；
  - force 绕过玩家门禁；
  - 玩家门禁先于 worker 失败。
- native 结果 1/2/0/-1 → 插件回复分支；
- `HandleSync` 的 20 个子分支全部可达：
  help、cancel、clean(all/key)、prune(all/key)、map(usage/start)、
  watch(stop/status/usage)、resetconf(ok/refused)、reload、force、
  status(all/single/no-match)、start、unknown；
- 典型守卫：`map` 缺 key 走 usage、`watch` 非法参数走 usage、
  `resetconf` token 不足拒绝、`status` 未匹配报 no-match。

第一次运行时矩阵用反例纠正了一个错误假设：

```text
[FAIL] no worker reports failure
counterexample: start_players = True
```

实际顺序是 **state → player gate → worker**，所以“有玩家 + 没 worker”先返回
refused，而不是 failed。模型已按这个优先级修正。


## 4. 模型边界

1. 不执行 SourcePawn，因此不能证明 `ReplyToCommand` 文案、native 返回值或
   `GetCmdArg` 的真实行为；
2. 不建模 worker 状态机、锁、文件 I/O 和并发，这些由 TLA+ 模型
   （`verify/tla/`）覆盖；
3. `impl_action()` 是手写的镜像，代码分支顺序改变时必须同步修改；
4. 它证明的是“模型 ↔ 文档契约”，不是“二进制 ↔ 模型”的等价性。

因此 Z3 在这里替代的是**命令矩阵测试**，不是整个 CLI 集成测试；真实
`srcds` 冒烟仍应保留。
