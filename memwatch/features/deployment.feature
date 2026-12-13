# language: zh-CN
# 部署：systemd / 容器 sidecar，不进入游戏进程。
@deployment
功能: 采样器部署与运行边界
  作为运维
  我希望采样器独立于 srcds 生命周期运行
  以便游戏进程崩溃后被 OOM 杀死时仍能留下报告

  背景:
    给定 采样器是单个 Linux 可执行文件
    并且 默认只读 /proc 与 cgroup
    并且 不依赖 SourceMod 或 SourcePawn
    并且 默认不开放网络端口

  场景: systemd 以 parent wrapper 启动
    假设 使用 systemd 管理 srcds
    当 使用 `memwatch run -- srcds_run ...` 作为 ExecStart
    那么 srcds 是采样器的子进程
    并且 采样器在 srcds 退出后仍能写 crash report
    并且 采样器自身退出时返回 srcds 的退出状态

  场景: 容器 sidecar
    假设 srcds 运行在容器中
    当 采样器作为独立 sidecar 运行
    那么 它通过 `pid: host` 或共享 PID namespace 找到 srcds
    并且 只读挂载 cgroup 文件
    并且 不需要 CAP_SYS_PTRACE
    并且 不以 root 身份执行采样逻辑

  场景: cgroup v2 路径解析
    假设 容器内 cgroup namespace 与宿主不同
    当 采样器读取 `/proc/<pid>/cgroup`
    那么 优先使用容器内可见的 cgroup 根
    并且 记录实际解析出的 cgroup 路径
    并且 解析失败时标记 unavailable，而不是猜路径

  场景: 权限不足
    假设 采样器无法读取某个 cgroup 文件
    当 采样器启动
    那么 记录缺失的字段与原因
    并且 继续提供 /proc 采样
    并且 在 report 中标注证据不完整

  场景: 配置
    假设 用户提供配置文件
    当 采样器启动
    那么 支持 sample_interval_seconds、ring_seconds、report_dir、target
    并且 不把 secret、token 或游戏账号写入配置
    并且 配置错误时 fail-fast，不进入半初始化状态

  场景: 日志与报告
    当 采样器运行
    那么 常规日志写入独立日志文件
    并且 crash report 写入 report_dir
    并且 日志轮转不删除未导出的 crash report
    并且 CLI 提供 `memwatch report --last` 查看最近一次崩溃摘要

  场景: 采样器独立重启
    假设 srcds 仍在运行
    当 采样器被重启
    那么 重新 attach 到同一个 PID
    并且 不清空历史 crash report
    并且 不把采样空档报告成“内存归零”

  场景: 后续镜像
    假设 项目后续构建容器镜像
    当 构建镜像
    那么 镜像只包含静态二进制、默认配置和语言无关的报告模板
    并且 不包含游戏文件、SourceMod 或真实凭据
    并且 镜像默认以 sidecar 形式运行
