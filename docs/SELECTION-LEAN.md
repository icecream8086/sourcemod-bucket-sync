# `sync map` 多 key 选择的 Lean 验证

**范围**：`src/extension.cpp` 的 `ParseKeyList` + `StartFiltered(force, filters)` + `StartKey` native。
**不改 C++**。文件：`verify/lean/BucketSync/Selection.lean`（18 定理，远程编译 **`rc=0`**）。

## 1. 模型

| 概念 | Lean | 说明 |
|---|---|---|
| 解析 | `parseKeys xs = xs.filter (· ≠ "")` | 去空项、保持顺序；trim 在调用前完成（见 §5） |
| 选择 | `select files keyOf keys = files.filter (keyOf f ∈ keys)` | `erase_if` 的语义版本 |
| 空 keys | `selectAll … [] = files` | 空 filters = 全量 |
| 启动 | `startKey s files keyOf raw : Option (S × List F)` | 空解析 ⇒ `none`；无匹配 ⇒ `none`；否则 `Running` |
| 门禁 | `gateOpen s = s.force || s.human == 0` | 与选择正交 |

## 2. 定理列表（18 条）

**ParseKeyList（6）**

| 定理 | 内容 |
|---|---|
| `parseKeys_nil` | 空输入 ⇒ 空列表 |
| `parseKeys_mem` | `k ∈ parseKeys xs ↔ k ∈ xs ∧ k ≠ ""` |
| `parseKeys_sublist` | 输出是输入的**子序列**（保持顺序） |
| `parseKeys_nodup` | 输入无重复 ⇒ 输出无重复 |
| `parseKeys_all_empty` | 全空项（全是逗号）⇒ 空列表 |
| `parseKeys_nonempty` | 输出元素**非空** |

**Selection（7）**

| 定理 | 内容 |
|---|---|
| `select_sublist` | `selected ⊆ files`（子序列） |
| `select_length_le` | `\|selected\| ≤ \|files\|` |
| `select_empty_iff` | `selected = ∅ ↔ ∀ f ∈ files, keyOf f ∉ keys`（`no map matched` 判据） |
| `select_nodup` | 文件无重复 ⇒ 结果无重复 |
| `select_keys_nodup` | key 唯一（`(files.map keyOf).Nodup`）⇒ 结果 key 无重复 |
| `selectAll_empty` / `selectAll_eq_all_of_nil` | 空 keys ⇒ **全量，不误删** |

**NoMatch / EmptyKeys / Gate（5）**

| 定理 | 内容 |
|---|---|
| `startKey_empty` | 解析为空 ⇒ `none`（native 返回 -1，**不改状态**） |
| `startKey_no_match` | keys 非空但无匹配 ⇒ `none`（不进 RunSync，不下载） |
| `startKey_running_gate` | 有匹配 ⇒ `st = Running ∧ human/force 不变 ∧ gateOpen 不变` |
| `startKey_selected_sublist` | 实际下载的集合 ⊆ 原文件 |
| `selection_keeps_single_runner` | 选择只产生 `Running`，不触碰其他运行状态 |

## 3. 验证命令与结果

```bash
cd sourcemod-bucket-sync/verify/lean
tar czf - BucketSync/Selection.lean | sudo -u client-lean env XDG_RUNTIME_DIR=/run/user/1504 \
  podman exec -i podmansh sh -c 'ssh -F /home/agent/.ssh/config dev-lean \
  "mkdir -p /tmp/bsv && tar xzf - -C /tmp/bsv && cd /workspace/mathlib4 && \
   export LEAN_PATH=\$(lake env printenv LEAN_PATH) && cd /tmp/bsv && lean BucketSync/Selection.lean"'
# → rc=0
```

**cslib：未使用。** 远程 `import Cslib` 可解析（早期探测确认模块存在），但本模型只需
Mathlib 的 `List.filter` 引理（`filter_sublist` / `length_filter_le` / `filter_eq_nil_iff`），
用 cslib 反而要多引一层依赖——按"不硬套"处理。

## 4. 语义观察

1. **"空 keys" 在两个入口语义不同**：native `StartKey` 解析为空 ⇒ 返回 -1（拒绝）；
   内部 `StartFiltered` 空 filters ⇒ **全量**。这不是 bug，但**两个入口的契约不同**，
   模型分别用 `startKey_empty` 与 `selectAll_empty` 固定下来。若将来把 native 改成"空 = 全量"，
   只需删 `startKey_empty` 分支。
2. **`no map matched` 的状态**：模型返回 `none`，由调用方决定置 `Failed` 还是 `Idle`；
   实现是 `Failed`（不下载）。两者一致，但**状态选择不在选择语义内**，故未证明。
3. **选择与门禁正交**：`startKey_running_gate` 证明 `force=0` 的玩家门禁不被选择逻辑影响
   （`human`/`force` 原样保留）。
4. **并发歧义**：`erase_if` 发生在 worker 内、作用于**本次 run 的副本**，不与其他 run 共享；
   因此选择语义不需要额外的 TLA 模型（并发安全已由 `BucketSyncLocks.tla` 覆盖）。

## 5. 未覆盖边界

1. **真实 trim**：只建模"去空项"，不建模空白字符集（`" \t"` 去掉后为空的情形）；
   若要覆盖，需 `String.trim` 的形式化（Mathlib 有 `String.trim`，但字符集语义另有细节）。
2. **`ParseKeyList` 的分隔符处理**：连续逗号、末尾逗号的切分行为由 `List.splitOn` 决定，
   本模型从"已切分的 `List String`"开始。
3. **配置层 key 唯一性**：作为**假设**（`(files.map keyOf).Nodup`），未证明其来源。
4. **`erase_if` 的原地性**：模型是函数式的 `filter`；原地版本的副作用/迭代器失效未建模。
5. **大小写/规范化**：若将来支持大小写不敏感，需要额外的规范化引理。

## 6. TLA+ 侧：选择逻辑 × RunState（`verify/tla/BucketSyncSelection.tla`）

**分工**：Lean 证"列表/集合语义"（解析、过滤、子序列、key 唯一）；TLA 证"状态机交互"
（谁被下载、何时进 Failed、门禁与单 runner）——不重复 Lean 的引理。

### 6.1 模型

| 元素 | 内容 |
|---|---|
| 输入 | `FILES`（文件集）、`KEYS`（请求的 key 集）、`MODE ∈ {EMPTY,FILTER}`、`DEFECT` |
| key 编码 | `KeyOf(f) = if f = 3 then 22 else f`（文件 3 的 key 是 `22`，用于前缀场景） |
| 选择 | `Exact = {f : KeyOf(f) ∈ KEYS}`；`UserRequested = if MODE=EMPTY then FILES else Exact` |
| 缺陷注入 | `IGNORE_FILTER`（选 FILES）、`PREFIX_MATCH`（`StartsWith(KeyOf(f), k)`） |
| 状态 | `Idle → Running`（`sel ≠ ∅`）/ `Idle → Failed`（`sel = ∅`）→ `FinishRun` 回 `Idle` |
| 下载 | `Download(f)` 仅在 `state="Running" ∧ f ∈ sel` 时允许 |
| 进度 | `progress = |downloaded|`（只累计选中项） |

### 6.2 结果

| 配置 | MODE / KEYS / DEFECT | 检查 | 状态数 | 结果 |
|---|---|---|---|---|
| `BucketSyncSelection.ok` | FILTER / {2} / NONE | 6 条不变量 | **7 gen / 5 distinct** | ✅ 通过 |
| `BucketSyncSelection.empty` | EMPTY / {} / NONE | `EmptyKeysAll` 等 | **30 / 17** | ✅ 通过 |
| `BucketSyncSelection.nomatch` | FILTER / {9} / NONE | `NoMatchNoDownload` | **3 / 2** | ✅ 通过 |
| `BucketSyncSelection.ignore` | FILTER / {2} / IGNORE_FILTER | `SelectedSubset` | 3 / 3 | ❌ **违规（灵敏度）** |
| `BucketSyncSelection.prefix` | FILTER / {2} / PREFIX_MATCH | `MultiKeyExact` | 4 / 4 | ❌ **违规（灵敏度）** |

不变量：`SelectedSubset`（下载 ⊆ 用户请求）、`NoMatchNoDownload`（无匹配 ⇒ 无下载且不进
Running）、`EmptyKeysAll`（空 keys ⇒ `sel = FILES`）、`MultiKeyExact`（不误选前缀）、
`GateUnaffected`（`human/force` 不变）、`SingleRunner`、`ProgressSelected`、
`SelMatchesRequested`。

### 6.3 回归

`BucketSyncState.{safety,f2,leak,starve,live}`、`BucketSyncLocks.none`、`BucketSyncCrash.all`
全部重跑 **rc=0，无回归**。

### 6.4 两处建模修正（模型 bug，非代码 bug）

1. `SelectedSubset` 最初写成 `downloaded ⊆ Requested`——而 `Requested` 含缺陷分支，
   导致 `IGNORE_FILTER` **假通过**；改为与 `UserRequested`（不含缺陷）比较后正确违规定位。
2. `MultiKeyExact` 在 `MODE=EMPTY` 下假违规（全量会选中 key=22 的文件 3）；
   改为 `downloaded ⊆ UserRequested` 后，`empty` 通过、`prefix` 仍违规。

**教训**：不变量必须定义在"用户的请求"上，而不是"实现算出来的选择"上，否则缺陷注入会被
自身定义吸收（这是灵敏度自检最容易失效的地方）。
