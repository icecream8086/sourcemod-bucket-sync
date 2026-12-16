# 事件队列、哈希表与幂等性

## 事件队列

`WorkerPool` 是一个 **单队列 + 条件变量**：

- 游戏线程只做 `TrySubmit`（非阻塞入队）；
- worker 用 `wait_for` 等待，队列空时睡眠，不占用 CPU；
- `Start/Cancel/Clean/Prune` 都是事件，由 `RunState` 串行化。

之前是 `ConcurrentQueue + counting_semaphore` 双同步原语，semaphore 初值错误会让空闲 worker 自旋。现在只保留一个 mutex/condition_variable，结构上消除“permit 漂移”。

## 哈希表（幂等清单）

`data/bucket_sync_state.json`：

```json
{"version":2,
 "files":{"<dest>":{"key":"...","size":123,"sha256":"..."}},
 "archives":{"<target>":{"<key>":{"key":"...","size":123,"identity":"...",
   "managed_files":true,"files":{"relative":{"size":1,"sha256":"..."}}}}}}
```

- 文件 key 是 `dest`；archive key 是 `(target, source key)`；
- 下载成功且通过 SHA/VPK 校验后更新；
- 下次 `sync` 如果目标存在、大小/key 匹配，并且**目标重新哈希**与清单一致，直接跳过；
- 同一 target 的多个归档按组事务发布，每个 key 保留自己的文件所有权；
- v1 的 `target -> 单条 archive` 仍可加载，下一次保存迁移为 v2；
- 清单缺失/损坏只会导致重新下载，不会被当成“文件有效”；
- 写入用临时文件 + fsync + rename + 父目录 fsync，worker 执行。

## 为什么不是“配置里有就永远下载”

- 重复 enabled source key 报错；重复 dest 只允许**目录目标**共享（多个归档目录、
  未解析的 URL 目录，或两者混用），具体文件目标仍拒绝；URL 解析出的实际
  `(target, key)` 冲突由 JobBuilder 在下载前拒绝；
- disabled 历史条目不再阻塞整份配置；
- 没有 `sha256` 的条目也能靠 state 清单幂等跳过；
- URL 条目的 state key 是**稳定源身份**（Steam publishedfileid / gamemaps id），
  不是页面 URL，也不是会轮换的签名 CDN `file_url`；同一个必须 VPK 被不同
  父项/合集引用时，已下载的目标仍能跳过，不会因为 page URL 或签名 URL 变化
  重复下载；解析本身仍然每次执行，以便发现 Workshop 更新；
  内容更新由大小/摘要/VPK 校验识别；
- 配置被拒时不会进入下载，也不会留下“半套状态”。

## 运行状态、延迟线与 forced（2026-12-07）

- 扩展只有一个 `RunState`：`Idle → Running → Cancelling → Idle`，
  `Clean/Prune/ResetConf` 走 `Maintenance`；进入 `Running` 时记录 `forced`
  标记，`FinishRun()` 清掉 token 与标记。
- 插件维护延迟线：真实玩家（排除 bot/SourceTV/Replay）离开后开始计时；
  `sync`/`sync start -- <selector>` 在 `idle_seconds` 未走完时只创建 `pending` 计时器，
  期间有真人连接或 `sync cancel` 就放弃，计时结束仍无人则自动调用
  `BucketSync_Start`/`StartKey`。
- `sync start --force` 只能由服务器控制台触发；它跳过延迟线与玩家门禁，进入后
  `forced` 运行不响应玩家连接（不取消），只有显式 `sync cancel` 或
  不可恢复错误结束。
- forced 运行的可重试错误使用无次数上限的重试（退避仍封顶），
  `retries`/`retry_budget_seconds`/`consecutive_failures` 不终止 forced；
  不可恢复错误（404/NotFound/Forbidden 等）立即终止。
