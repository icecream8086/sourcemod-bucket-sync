# language: zh-CN
# 崩溃归因：退出信号 + cgroup 事件 + 最后样本。
@crash-attribution
功能: srcds 崩溃归因
  作为服务器运维
  我希望区分 cgroup OOM、32 位地址空间段错误和外部 kill
  以便不再靠猜

  背景:
    给定 采样器可以以 parent wrapper 方式启动 srcds
    并且 parent wrapper 能拿到 wait status
    并且 attach 模式不保证拿到退出信号
    并且 归因结果必须带置信度，不把推断写成事实

  场景: parent wrapper 捕获退出状态
    当 采样器以 `memwatch run -- srcds_run ...` 启动服务器
    那么 它记录子进程的 exit code 与 term signal
    并且 记录退出时间与最后一条样本
    并且 生成 crash report
    并且 采样器本身继续运行，负责落盘报告

  场景: cgroup OOM
    假设 srcds 被 SIGKILL 结束
    并且 cgroup 的 memory.events 中 oom_kill 计数在退出前后增加
    并且 最后样本的 memory.current 接近 memory.max
    当 生成 report
    那么 verdict 为 cgroup-oom
    并且 置信度为 high
    并且 报告中包含 memory.peak、anon、file、oom_kill 增量

  场景: 仅有 SIGKILL 但没有 OOM 证据
    假设 srcds 被 SIGKILL 结束
    并且 cgroup 没有 oom_kill 增量
    当 生成 report
    那么 verdict 为 killed-external-or-runtime
    并且 置信度为 medium
    并且 不把 SIGKILL 直接写成 OOM

  场景: 32 位地址空间段错误
    假设 srcds 以 SIGSEGV 结束
    并且 最后样本的 VmSize 接近 3 GiB
    并且 memory.current 没有接近 cgroup max
    当 生成 report
    那么 verdict 为 va-or-segv
    并且 置信度为 high
    并且 报告中包含 VmPeak、VmSize、VmRSS、maps 数量
    并且 不声称已经证明是某一次分配失败

  场景: SIGABRT
    假设 srcds 以 SIGABRT 结束
    并且 没有 cgroup OOM 证据
    当 生成 report
    那么 verdict 为 abort
    并且 置信度为 medium
    并且 提示需要查看引擎/扩展 crash dump

  场景: attach 模式的归因上限
    假设 采样器不是 srcds 的父进程
    当 srcds 消失
    那么 采样器不能保证拿到 term signal
    并且 只能基于 pidfd 消失、cgroup 事件和 dmesg 推断
    并且 verdict 必须标为 inferred
    并且 明确写出缺失的证据

  场景: crash report 保留最后样本
    当 生成 crash report
    那么 包含最近 10 分钟的样本或最后 100 条
    并且 包含退出前后 cgroup 计数差值
    并且 包含采样器版本、目标 PID、cgroup 路径、kernel 版本
    并且 写入独立文件，不覆盖上一份
    并且 文件写入失败时保留内存缓冲并报错

  场景: 下次启动对比上次 OOM
    假设 上次 crash report 记录了 oom_kill 基线
    当 服务器重启并再次 attach
    那么 读取当前 oom_kill 并与基线比较
    并且 如果计数增加，在启动报告中标记上次疑似 OOM
    并且 如果计数不变，不重复报警
