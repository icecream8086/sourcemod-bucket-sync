# language: zh-CN
# 外部采样：只读 /proc 和 cgroup，不进入游戏进程。
@sampling
功能: srcds 外部内存采样
  作为服务器运维
  我希望在游戏进程之外周期记录虚拟地址和实际内存
  以便进程崩溃后仍能知道它死前发生了什么

  背景:
    给定 目标是 Linux 上的 32 位 srcds 进程
    并且 采样器是独立进程，不加载 SourceMod
    并且 采样默认为只读，不修改目标进程
    并且 采样周期默认为 2 秒

  场景: attach 到运行中的 srcds
    假设 srcds 已经在运行
    当 采样器 attach 到该 PID
    那么 每个周期记录 VmPeak、VmSize、VmRSS、VmData、VmStk、Threads
    并且 记录 /proc/<pid>/maps 的映射数量
    并且 记录 /proc/<pid>/smaps_rollup 的 Pss/Anonymous/Private（如果存在）
    并且 记录 getrusage 的 maxrss 和 CPU 时间
    并且 不向目标进程发送信号或注入代码

  场景: 读取 cgroup v2
    假设 目标进程位于 cgroup v2
    当 采样器解析 /proc/<pid>/cgroup
    那么 记录 memory.max、memory.current、memory.peak、memory.events、memory.stat
    并且 记录 anon、file、kernel、slab、shmem 等分项
    并且 记录 cgroup 路径供报告引用

  场景: 读取 cgroup v1
    假设 目标进程位于 cgroup v1
    当 采样器解析 memory controller 路径
    那么 记录 memory.limit_in_bytes、memory.usage_in_bytes、memory.max_usage_in_bytes
    并且 记录 memory.oom_control、memory.stat、memory.failcnt
    并且 统一成与 v2 相同的样本字段

  场景: cgroup 不可读时降级
    假设 采样器没有权限读取 cgroup，或目标不在 cgroup 中
    当 采样器启动
    那么 仍然采样 /proc 的 VmSize 与 VmRSS
    并且 把 cgroup 字段标记为 unavailable
    并且 在报告中明确说明归因能力下降
    并且 不因为 cgroup 缺失而退出

  场景: 环形缓冲
    假设 采样周期为 2 秒
    当 采样器持续运行
    那么 内存中保留最近 10 分钟的样本
    并且 样本按时间单调递增
    并且 缓冲满时丢弃最旧样本
    并且 不写入目标进程的目录

  场景: 采样开销受限
    假设 采样器每 2 秒读取一次状态
    当 服务器正常运行
    那么 采样器自身 CPU 占用应保持低水平
    并且 不读取超过必要的 /proc 文件
    并且 不执行全量 smaps（只在需要时读 smaps_rollup）

  场景: 采样器退出与重启
    假设 采样器被停止
    当 再次启动
    那么 可以 attach 到同一个仍在运行的 srcds
    并且 新样本不伪造上一段采样
    并且 报告中保留采样空档

  场景: 目标进程消失
    假设 采样器正在 attach
    当 srcds 进程从 /proc 消失
    那么 采样器记录最后一条样本的时间
    并且 标记 target-exited
    并且 不把缺失样本当成 0 内存
