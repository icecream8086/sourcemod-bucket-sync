# 并发约束与锁顺序

本项目的并发正确性依赖不变量 + 关闭顺序 + TSan 核心门禁。当前 libstdc++ 的
`std::mutex` 没有 Clang thread-safety `capability` 注解，`guarded_by` 探测会
对合法的 `lock_guard` 使用也报错，因此暂不引入伪注解；以下约束是代码审查
必须核对的规则。

## 锁顺序

1. 不在持有 `WorkerPool::mutex_`、`ChunkPool::mutex_`、`AsyncLog` 内部锁时
   调用用户回调、事件 sink、日志 sink 或任何可能阻塞的 I/O。
2. 不在持有上述锁时等待另一个线程的 `join()` 或条件变量；先释放锁，再等待。
3. 获取多个锁时按“所有权/状态锁 -> 队列/池锁 -> 日志内部锁”的方向；禁止反向。
4. 条件变量等待统一使用带谓词的 `wait`/`wait_for`，退出时必须重新检查停止条件。

## 所有权与关闭

- `WorkerPool`：`queue_`/`capacity_` 仅由 `mutex_` 保护；`TrySubmit` 不执行任务；
  任务体在锁外运行。`RequestStop` 置停止标志、取消 token，`Join` 等待所有
  worker；`ExtensionRuntime::Shutdown` 先 `RequestStop` + `Join` + reset pool，
  再销毁依赖它们的服务与 diagnostics。
- `ChunkPool`：`all_`/`free_` 由 `mutex_` 保护；`ChunkBuffer` 的 `span` 仅在
  池对象存活且未重置期间有效，所有 worker 必须先 join 再销毁池。
- `AsyncLog`：生产者只入队，后台消费者独占 sink；析构/`Stop` 必须先排空并
  join 后台线程。worker 不调用 SourceMod 引擎 API，只调用 sink。
- `FileDownloader`：worker、persister、monitor 均为局部 `std::jthread`，
  退出作用域时 join；`failed`/`finished` 使用原子，错误文本由 `error_mutex`
  保护，并在 join 后读取。
- `ArchiveExtractor`：feed 与解压线程通过有界队列/条件变量交接所有权；
  `Feed` 返回后调用方不得再触碰被移交缓冲区；销毁前 cancel 并 join。
- `ProgressTracker`：标量进度使用原子操作；`current_file` 在写入
  `current_key` 之后 release 发布，读取 `current_file` 后 acquire 读取 key。

## 验证边界

- 已接入 CI 的 TSan job 覆盖 64 位核心线程路径（`WorkerPool`、`AsyncLog`、
  `RunController`、下载/进度/fault injection/关闭顺序），并启用 64 位宿主
  archive/HTTP 共享库覆盖 `ArchiveExtractor` 与 HTTP adapter，共 28 个测试。
- 32 位 i386 不支持 Clang TSan；第三方共享库未插桩，因此无报告只证明项目
  代码与参与运行的同步原语。
- 修改任何共享成员时，必须说明保护它的原子/锁/所有权，并运行 TSan host job；
  若引入跨线程共享，请在 PR 中附上失败前的 TSan 结果或为何不可复现。
