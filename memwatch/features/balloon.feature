# language: zh-CN
# 测试夹具：用“吃空饷”的内存气球验证采样器与 OOM 归因。
# 仅限测试环境，绝不在生产默认加载。
@balloon
功能: 内存气球测试夹具
  作为开发者
  我希望可控地制造 cgroup 压力和 32 位 VA 压力
  以便验证采样器、告警和崩溃归因

  背景:
    给定 balloon 是采样器的测试子命令
    并且 默认不随生产服务启动
    并且 每次运行必须显式声明测试 cgroup 或 --test-only
    并且 不向游戏进程注入代码

  场景: 拒绝在生产环境误启动
    假设 用户没有提供 --test-only
    并且 目标 cgroup 不是隔离的测试 cgroup
    当 用户运行 balloon
    那么 客户端拒绝启动
    并且 提示必须在隔离 cgroup 中运行
    并且 不分配任何内存

  场景: cgroup 压力气球
    假设 测试 cgroup 的 memory.max 为 256 MiB
    当 运行 `memwatch balloon --rate 8MiB/s --max 240MiB --touch`
    那么 它按步长 mmap 匿名内存并 touch 每一页
    并且 memory.current 持续上涨
    并且 记录 allocated_mb、rss_mb、vm_size_mb、cg_current
    并且 到 max 后停止分配或按配置退出
    并且 不执行任何业务逻辑

  场景: 优先杀 balloon 而不是游戏
    假设 balloon 与 srcds 在同一 cgroup
    当 balloon 设置 oom_score_adj=1000
    那么 内核应优先选择 balloon
    并且 采样器同时记录 srcds 与 balloon 的 PID
    并且 报告区分两者

  场景: 32 位 VA 气球
    假设 测试夹具是 i386 进程
    当 运行 `memwatch balloon32 --rate 8MiB/s --max 2800MiB`
    那么 只分配匿名内存并 touch
    并且 记录 VmSize、VmRSS、maps 数量
    并且 在 mmap 失败时记录 errno 与已分配量
    并且 不把 64 位 balloon 的结果冒充 32 位 VA

  场景: 分配失败可解释
    假设 32 位 balloon 在接近地址空间上限时 mmap 失败
    当 进程处理失败
    那么 记录 ENOMEM 与当时的 VmSize/VmRSS
    并且 不把失败伪装成“游戏崩溃”
    并且 退出码与失败原因写入测试报告

  场景: 释放与清理
    当 balloon 收到 SIGTERM 或达到 max
    那么 释放已分配映射
    并且 记录释放后的 memory.current
    并且 不残留测试文件
    并且 不影响目标 cgroup 之外的进程

  场景: 验证采样器能看见压力
    假设 采样器正在监控测试 cgroup
    当 balloon 把 memory.current 推到 80% 以上
    那么 采样器产生内存压力样本
    并且 在超过阈值时发出告警
    并且 不把 balloon 的内存算到 srcds 的 VmRSS
