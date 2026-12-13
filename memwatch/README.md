# srcds-memwatch

独立于 SourceMod/游戏进程的 **srcds 内存采样与崩溃归因** 组件。

当前状态：**只有 Gherkin**。先定行为，暂不实现；后续可独立成仓库/镜像，
不放进 bucket-sync 扩展或游戏插件里。

## 为什么另立门户

- OOM kill 和 segfault 之后，游戏进程已经没有机会写日志；
- 进程内采样只能看到最后一条快照，拿不到 `wait` 退出状态；
- cgroup 统计、`dmesg`、容器退出原因都在游戏进程外部；
- 采样不能占游戏地址空间，也不能碰游戏线程。

## Features

- [features/sampling.feature](features/sampling.feature): `/proc` + cgroup v1/v2 采样、
  环形缓冲、降级、开销。
- [features/crash-attribution.feature](features/crash-attribution.feature): parent
  wrapper、OOM/segfault/abort/外部 kill 判定、crash report。
- [features/balloon.feature](features/balloon.feature): cgroup balloon、32 位 VA
  balloon、测试夹具的安全边界。
- [features/deployment.feature](features/deployment.feature): systemd、容器 sidecar、
  配置、日志、权限、重启。

## 非目标

- 不做游戏内插件、不接管 SourceMod 异常处理；
- 不读 RCON、不改引擎 heap/datacache 配置；
- 不把“推断”写成确定结论；
- 第一版不做 Web UI，只做 JSON/日志和 CLI report。
