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
{"version":1,"files":{"<dest>":{"key":"...","size":123,"sha256":"..."}}}
```

- key 是 `dest`，天然去重；
- 下载成功且通过 SHA/VPK 校验后更新；
- 下次 `sync` 如果目标存在、大小/key 匹配，并且**目标重新哈希**与清单一致，直接跳过；
- 清单缺失/损坏只会导致重新下载，不会被当成“文件有效”；
- 写入用临时文件 + rename，worker 执行。

## 为什么不是“配置里有就永远下载”

- 重复 `dest` 只在两个 **enabled** 条目间报错；disabled 历史条目不再阻塞整份配置；
- 没有 `sha256` 的条目也能靠 state 清单幂等跳过；
- 配置被拒时不会进入下载，也不会留下“半套状态”。
