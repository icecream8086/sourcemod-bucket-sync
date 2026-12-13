# verify/ 可复用部分

`verify/z3_contract.py` 是共享的检查壳；每个 `verify_*.py` 仍保留自己的模型和
契约。两者边界很清楚：

| 可复用 | 不可复用 |
|---|---|
| `Checker.prove()`：证明公式恒真 | `impl_action()` 的分支顺序 |
| `Checker.prove_implies()`：证明前置条件蕴含结论 | `SPEC` 命令表 |
| `Checker.reachable()` / `unreachable()`：找反例/证明死分支 | `arg`/`arg2` 的分词规则 |
| `[PASS]/[FAIL]/[INFO]` 输出与退出码 | `.part/.sha256` 这类项目副作用集合 |

## 新项目接入

1. 复制 `z3_contract.py`（只依赖 `z3-solver`）；
2. 写一个 `verify_xxx.py`：
   - 把实现的控制流编码成 Z3 表达式；
   - 把文档/标准写成 `SPEC` 表；
   - 用 `Checker` 检查；
3. 运行：

```bash
python3 -m pip install z3-solver
python3 verify/verify_xxx.py
```

## 检查模式

```python
from z3_contract import Checker

c = Checker()
c.prove("output is sorted", And(a <= b, b <= c))
c.prove_implies("force implies scalar",
                [force], chosen == 0)
c.reachable("stop is reachable", [arg2 == "stop"])
c.unreachable("status stop needs quoting", [arg2 == "status stop",
                                            Not(Contains(arg2, " "))])
sys.exit(c.finish("my contract"))
```

`prove_implies` 的 assumptions 可以是表达式或 list；`reachable` 成功表示存在
模型，`unreachable` 成功表示不存在模型。

## 边界

- 这是**契约检查壳**，不是通用程序验证器；
- 模型是手写镜像，代码改分支时必须同步改模型；
- 不执行 SourcePawn/C++，不替代 sanitizer、ctest 或 srcds 冒烟；
- 字符串模型不展开 SourceMod 的真实分词；需要时把 token 约束显式写进
  assumptions，`verify_sync_cli.py` 就是这么做的。

## 回归清单（TLA+ / Lean / Sage / Z3）

一条命令跑全部（本地 Z3 + 远程 TLA+/Lean/Sage）：

```bash
python3 verify/run_formal.py --all          # 需要 ssh dev-pluscal / dev-lean + mathctl
cmake --build build --target formal         # 同上；ctest -R formal 需 -DBUCKET_FORMAL_REMOTE=ON
```

期望表冻结在 `verify/run_formal.py`：故意 Defect 的 cfg 必须违反**指定**不变量，意外
FAIL/BROKEN/超时都会让 gate 返回非 0；远程不可用报 BLOCKED（非 PASS）。证明与代码/测试/
场景的对应关系见 [`TRACEABILITY.md`](TRACEABILITY.md)。

本目录的四个工具链都要求**实际运行**，不接受“只写模型”。运行位置与命令：

| 工具 | 运行位置 | 命令 |
|---|---|---|
| TLA+ (PlusCal) | 远程 `dev-pluscal`（TLC 2.19 / tla2tools 1.7.4，pcal 1.11） | `pcal -label X.tla` 然后 `tlc -cleanup -deadlock -config X.cfg X.tla` |
| Lean 4 | 远程 `dev-lean`（Lean 4.37.0-rc1 + 预置 Mathlib `/workspace/mathlib4`） | `lake build` |
| Sage | `mathlab` 账户容器（`sudo mathctl sage`，SageMath 10.10） | `mathctl sage /work/<script>.sage` |
| Z3 | 本机 `python3` + `z3-solver` | `python3 verify/verify_*.py` |

`lean`/`sage`/`tla` MCP 只能用来查语法或生成草稿；**PASS/FAIL 以远程账户的
实际输出为准**（日志留在远程工作目录）。

> `dev-pluscal` 的 `java` 不在登录 PATH 里：`tlc`/`pcal` 是 `/usr/local/bin` 下的
> wrapper，内部 `exec /opt/java/openjdk/bin/java -cp /opt/tla/tla2tools.jar ...`。
> `verify/run_formal.py` 先走 wrapper，再退回 `/opt/java/openjdk/bin/java` + jar，
> 不依赖手工 export。

### transport=direct 的新模型

| 文件 | 覆盖 |
|---|---|
| `tla/BucketSyncDirectStream.tla` + `BucketSyncDirectStream.{ok,retry,digest,digestbad,short,prefixshort,nostream,fallback,readerr,sinkfail,cancel,cancelafter,cancelfinish,publishfail,skipdigest,prefixflag,part,rangeprobe,ranged,rangednosidecar}.cfg` | direct 单顺序流（OpenDAL BlockingReader，无 ReadRange 分片）、无 `.part`/无断点、失败从 0 重试、OpenStream 不可用必须显式失败、`verify_sha256` 语义、digest、sink Consume/Finish 失败、EOF/short-stream、FinishArchive 后发布、取消的三个观察点、ranged 仍保留分片+resume |
| `lean/BucketSync/DirectStream.lean` | 上述语义的机器检查证明：发布只在 Finish 后、失败/取消不动 target、Direct 无 `.part`、摘要不通过不发布；并用 `StepPrefix` 给出“修复前可发布短流”的存在性反例 |
| `model/direct_stream.sage` | 背压（有界队列，实际高水位 = `archive_queue_bytes + chunk_size`）、短流、取消、摘要覆盖、修复前后发布判定的数值仿真 |
| `tla/BucketSyncRunController.tla` + `BucketSyncRunController.{ok,forced,submitfail,submitbad,joinforced,maintstart,joinignored}.cfg` | Idle/Running/Cancelling/Maintenance、玩家门禁先于 busy、forced 豁免、玩家加入取消、submit 失败回滚、maintenance 阻塞 Start |
| `tla/BucketSyncDirFsync.tla` + `BucketSyncDirFsync.{ok,crash-before-dirfsync,crash-after-dirfsync,state-crash-before-dirfsync,state-after,exchange-before,exchange-after,defect-no-dirfsync,defect-no-tree-fsync,defect-nonatomic-merge,defect-state-no-filefsync}.cfg` | 目录 fsync：new-target rename + 父目录 fsync、exchange + 父目录 fsync、state（写 temp/fsync/rename/fsync 目录）；崩溃点任意；覆盖“可见 target ⇒ 目录项已 fsync”“state ⇒ target durable”“exchange 只旧或新”“缺 fsync 的反例”，并给出“新树内部目录项从未 fsync”的当前实现反例 |
| `lean/BucketSync/DirFsync.lean` | 目录 fsync 的机器检查证明（D-1…D-5）+ 3 个缺陷反例（无父目录 fsync / 无新树内部 fsync / state 抢跑） |
| `tla/BucketSyncTargetGroup.tla` + `BucketSyncTargetGroup.{ok,crash-before-publish,crash-after-publish,duplicate-key-rejected,prune-ok,bounded-pipeline,retry-converges,publish-partial,state-before-publish,duplicate-owner,non-idempotent-append,stale-state-skip,defect-buffer-unbounded}.cfg` | Target 组事务：全部 key stage 后一次发布（原子可见）、幂等 apply、state 不领先 target、skip 需 target 匹配、所有权不重叠、prune 只删自己的文件、有界流水线 + 弱公平活性；含 6 个预期缺陷反例 |
| `lean/BucketSync/TargetGroup.lean` | 组事务的机器检查证明：`apply_idem`/`apply_crash_retry`/`apply_publish_atomic`/`invalid_group_unchanged`/`apply_ownership_disjoint`/`no_false_skip` + 4 个缺陷反例（append、stale skip、overlap、partial publish） |
| `TARGET-GROUP.md` | Target 组事务的设计/研究对照（group commit、2PC、原子交换、幂等安装）与“能证明/不能证明”边界 |
| `verify_run_controller.py` | 同一套门禁/返回码顺序的 Z3 契约（`StartFiltered` 的玩家门禁在 busy 判定之前） |

### Defect 开关的含义

`BucketSyncDirectStream.tla` 的 `Defects` 是集合，`Defects = {}` 是**修复后**语义
（`consumed == Size()` 校验、摘要受 `verify_sha256` 约束、失败从 0 重试）；
`Defect 1` / `Defect 4` 复现**修复前**的 direct 函数体，用来给出反例与灵敏度。
因此 `prefixshort` / `prefixflag` 两个 cfg 的 FAIL 是“修复前 bug 仍然可复现”的
证据，`ok` / `retry` / `short` / `digestbad` 等的 PASS 才是修复后的契约。

### 已清理的陈旧 cfg

`BucketSyncPersist2.{flagfirst,selfw,skip}.cfg` 引用的是旧版模型的常量
（`SCAN` / `BACKPRESSURE` / `QCAP` / `FLAG_FIRST`）与不变量 `FlagImpliesDigest`，
当前 `BucketSyncPersist2.tla` 已没有这些概念（TLC 直接报
“constant parameter FAIL is not assigned a value”），因此删除。`docs/PERSIST-LOCKFREE.md`
里对应的表格是旧版模型的记录，不在本目录维护范围内。

