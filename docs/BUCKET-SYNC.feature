# language: zh-CN
# 需求描述（Gherkin，不含实现）。对应 docs/BUCKET-DOWNLOAD-RESEARCH.md §8/§10。
# 2026-12-06 语义更新：延迟线（idle_seconds）与 forced 运行（控制台专属、不受紧急拉闸约束、跑完整队列）。
# 2026-12-07 新增：归档解压（zstd 流式、gz 下载后；zip 不解压；extract=auto/stream/after/none 可配）。
# 2026-12-07 新增：远程来源（gamemaps / Steam 创意工坊），账号只在配置，CLI 插件不管理账号与 SigV4。
# 2026-12-16 新增：CDN 端点线路优选为 @draft 待做能力（默认关闭，不改变现有下载流程）。
功能: 空服自动同步地图
  作为服务器运维
  我希望在没有玩家时按 TOML 清单自动从外部存储同步文件
  以减少人工上传和停机时间

  背景:
    给定 下载根目录固定为 V社游戏根目录（srcds 所在目录）
    并且 清单文件为 TOML 的 KV 结构，默认位于 addons 目录下
    并且 服务器可以从环境变量、配置路径或配置文件显式值读取同步配置
    并且 配置中包含对象存储服务器信息与下载参数
    并且 玩家只统计真实玩家，不包含 bot、SourceTV 与 Replay
    并且 空闲时间从最后一名真实玩家离开的时刻开始计算
    并且 从未有真实玩家连接过时，视为已过延迟线
    并且 延迟线窗口由 [sync].idle_seconds 配置
    并且 forced 运行会跑完整队列，只能由服务器控制台触发
    并且 压缩包默认按后缀选择解压方式，可由 [sync].extract 与条目 extract 覆盖
    并且 远程来源仅支持 gamemaps.com 与 steamcommunity.com 的详情/工坊 URL
    并且 远程解析默认先匿名；gamemaps 匿名失败后才使用配置账号，Steam 只使用公开 Web API 或可选 API key
    并且 账号信息只存在于配置，CLI 插件不管理账号、密码与 SigV4 凭据

  场景: 生成并解析 sync_map.toml
    假设 sync_map.toml 不存在
    当 服务器首次加载同步功能
    那么 生成一份带字段注释的 TOML 模板
    并且 后续解析时注释和空行被忽略
    并且 语法错误时报告行号与列号，且不应用任何条目

  场景: 下载到配置的根目录
    假设 配置中的根目录为任意绝对路径
    并且 清单条目的目标路径为相对路径
    当 文件同步完成
    那么 文件落在根目录加目标路径的位置
    并且 addons 只是根目录下的一个可选子目录
    并且 目标路径不允许逃逸出配置的根目录

  场景: 从配置读取服务器信息
    假设 配置可以通过环境变量提供
    并且 配置也可以从指定路径的配置文件读取
    当 同一个键同时出现在环境变量和配置文件中
    那么 配置文件的显式值优先
    并且 密钥类字段允许由环境变量注入，不要求明文写入文件

  场景: 无玩家且已过延迟线时立即开始
    假设 当前服务器没有真实玩家
    并且 距最后一名真实玩家离开已超过 idle_seconds
    当 输入 sync 命令
    那么 立即按清单开始同步
    并且 不阻塞游戏主线程

  场景: 延迟线未结束时进入等待
    假设 当前服务器没有真实玩家
    并且 距最后一名真实玩家离开不足 idle_seconds
    当 输入 sync 命令
    那么 不发起任何 Stat 或 Range 请求
    并且 进入等待状态，剩余时间等于 idle_seconds 减去已空闲时间
    并且 回复当前处于等待及原因
    并且 等待期间不占用下载线程与下载缓冲区
    并且 等待期间再次输入 sync 只回复剩余时间，不重置计时

  场景: 等待期间查看状态
    假设 已因延迟线进入等待
    当 输入 sync status
    那么 显示 waiting 状态
    并且 显示剩余等待时间与原因（玩家最近离开过）
    并且 不显示 running 或 cancelling

  场景: 等待结束且仍无人时自动开始
    假设 已因延迟线进入等待
    当 等待时间结束，且等待期间没有真实玩家连接
    那么 自动开始同步
    并且 不需要再次输入 sync

  场景: 等待期间玩家连接则放弃本次同步
    假设 已因延迟线进入等待
    当 有真实玩家连接
    那么 立即放弃等待并回到空闲
    并且 不发起任何下载
    并且 日志记录放弃原因
    并且 该玩家离开后必须重新输入 sync 才会再次进入延迟线

  场景: 等待期间取消
    假设 已因延迟线进入等待
    当 输入 sync cancel
    那么 立即放弃等待并回到空闲
    并且 不发起任何下载

  @actor_player @actor_rcon_player @action_sync
  @smt_scenario_vocab
  场景: 有玩家时 sync 拒绝
    假设 服务器上有至少一名真实玩家
    当 输入 sync 命令
    那么 服务器不发起任何下载，也不进入等待
    并且 不占用带宽和下载线程

  场景: sync map 与 sync 同样受玩家门禁
    假设 服务器上有至少一名真实玩家
    当 输入 sync map <key>
    那么 拒绝，不发起任何下载，也不进入等待

  场景: sync map 同样等待延迟线
    假设 当前服务器没有真实玩家
    并且 距最后一名真实玩家离开不足 idle_seconds
    当 输入 sync map <key>
    那么 进入等待，等待结束后只同步选中的条目
    并且 等待期间玩家连接则放弃本次同步，不下载任何条目

  @actor_game_console @actor_player @action_force
  @smt_scenario_vocab
  场景: 强制同步忽略延迟线与玩家门禁
    假设 服务器上有真实玩家，或距最后一名玩家离开不足 idle_seconds
    当 在服务器控制台输入 sync force
    那么 立即开始同步整个队列
    并且 忽略 idle_seconds 与玩家门禁
    并且 取消尚未开始的延迟线等待
    并且 仍按配置的线程数和分片大小执行

  场景: 帮助
    当 输入 sync help
    那么 服务器显示 sync、sync force、sync help 的用途与配置位置
    并且 说明 sync 受延迟线约束
    并且 说明 sync force 只能由服务器控制台触发且会忽略延迟线与玩家门禁
    并且 不触发任何下载

  场景: 同名文件更新覆盖
    假设 根目录中已存在同名文件
    当 清单中的同名条目同步成功并通过校验
    那么 新文件原子替换旧文件
    并且 替换前旧文件始终可用
    并且 下载或校验失败时保留旧文件并记录失败原因

  场景: 同步逐文件提交
    假设 同步正在运行（普通或 forced）
    当 某个条目下载并通过校验
    那么 立即原子替换该条目的正式文件
    并且 其他条目的失败不回滚已提交的条目

  场景: 解析失败不触发自动回退
    假设 某个 URL 条目已经有一份通过校验的本地文件
    当 本次运行解析该 URL 失败、超时或被限流
    那么 规划阶段失败，整轮不开始任何下载
    并且 已有本地文件不被读取、覆盖或删除
    并且 不自动使用缓存代替本次解析结果
    并且 日志明确记录失败阶段与原因，由操作者决定重试或改配置

  场景: 对象存储与远程 URL 共用传输语义
    假设 清单中同时有对象存储 key 条目与 URL 条目
    当 分片请求失败、超过重试预算或进入 forced 运行
    那么 两类条目使用相同的 range 读取、分类重试、退避与 forced 规则
    并且 URL 解析失败不得绕过条目级大小/校验检查
    并且 任何条目只有下载与校验全部成功后才发布正式文件或目录

  场景: CLI 只是操作台
    假设 远程来源只由 sync_map.toml 的 url 条目声明
    当 管理员使用 sync、sync map 或 sync force
    那么 CLI 不接受任意 URL 参数、不解析 URL、不管理账号
    并且 CLI 只负责选择条目、触发运行、取消与查看状态

  场景: 已解压归档按源身份幂等跳过
    假设 归档条目上次成功解压并记录了目标文件清单
    并且 源对象的大小与身份（etag/mtime）没有变化
    当 再次执行同步
    那么 逐个核对清单中文件的大小与 sha256
    并且 全部匹配时不下载压缩包、不重新解压
    并且 任一文件缺失、变化或源身份变化时重新下载并整树发布
    并且 sync prune 删除目标目录时同时删除该归档清单

  场景: 分片并行下载
    假设 一个文件大于配置的分片大小
    并且 传输策略为 ranged（或普通文件下载）
    当 服务器开始同步这个文件
    那么 文件被切分为多个分片
    并且 最多同时使用配置的线程数下载分片
    并且 每个分片写入文件的正确偏移

  @smt_scenario_vocab
  场景: 断点续传
    假设 传输策略为 ranged
    并且 下载被中断且磁盘上保留了临时文件和分片进度
    当 同步再次启动
    那么 只下载尚未完成的分片
    并且 不重复下载已完成的分片
    并且 direct 真流式不承诺断点续传，失败从 0 重来（见下）

  场景: 完整性校验
    假设 文件下载完成
    当 服务器计算文件的校验值
    那么 校验值与清单一致时文件才被放入正式目录
    并且 校验失败的文件被隔离并记录原因
    并且 正式目录中不出现半成品文件

  @smt_scenario_vocab
  场景: 多个归档共享目录按组事务发布
    假设 两个 extract=stream 的归档条目 dest 相同，且 key 不同
    当 执行 sync
    那么 两个归档都先完成 staging 和校验
    并且 只有全部成功后 target 才一次 rename/RENAME_EXCHANGE 可见
    并且 state 按 target -> key 记录每个归档的文件清单
    并且 任一归档失败或文件所有权冲突时旧 target 不变
    并且 相同组重复 sync 按每个 key 的清单校验并跳过，不重新下载
    并且 sync prune 只删除该 key 拥有的文件，保留无关文件

  场景: zstd 归档默认流式递归解压
    假设 清单条目的 key 以 .tar.zst 结尾
    并且 该条目的 dest 以 / 结尾并被视为目标文件夹
    当 同步该条目
    那么 默认边下载边解压（stream）
    并且 按 tar 结构递归创建目录并解出全部条目
    并且 模板/生产配置默认 transport = direct；显式 ranged 仍按 range 分片读取
    并且 解压结果先写入目标目录旁的暂存目录
    并且 只有下载、解压和校验全部成功后才把暂存内容发布到 dest
    并且 解出的 .vpk 与直接下载的 VPK 一样做结构校验，失败则整树不发布
    并且 发布是整树原子交换：缺失的 dest 单次 rename，已有 dest 先构造合并树再 renameat2 交换
    并且 正式目录中原有的其他文件保留
    并且 失败或取消时正式目录保持不变

  @smt_scenario_vocab
  场景: 真流式归档不分片（transport=direct）
    假设 [sync].transport = "direct"
    并且 条目 extract = "stream"，dest 是目录
    当 同步该条目
    那么 对象存储归档通过 OpenDAL BlockingReader 顺序读取
    并且 应用层不把对象切成 ReadRange 分片
    并且 不在下载器里并行组装分片，也不维护分片 digest/durable 状态
    并且 压缩字节直接交给 ArchiveSink，再喂给 libarchive
    并且 不创建 .part/.bitmap/.sha256/.durable 或压缩字节临时文件
    并且 读取字节数必须等于源对象 Size()，短流不得发布
    并且 verify_sha256=true 时按期望 sha256 校验，关闭时不因摘要拒绝
    并且 只有下载、解压和校验全部成功后才把 staging 整树发布
    并且 该模式不会静默退回 ranged

  场景: 真流式失败、取消与重试边界
    假设 [sync].transport = "direct" 且正在顺序流式解压
    当 读取失败、libarchive 失败、校验失败或收到取消
    那么 丢弃 staging，正式目录保持不变
    并且 不保留压缩字节，下一次从头读取
    并且 direct 失败按 retries/retry_budget 重试，重试也从 0 开始
    并且 forced/unlimited 运行对可重试错误继续重试，direct streaming unavailable 不重试
    并且 不切换到分片模式，也不保留可续传的 .part
    并且 日志记录 direct streaming 失败阶段

  场景: direct 不可用时必须显式失败
    假设 [sync].transport = "direct"
    并且 当前 backend 不支持 OpenDAL reader，或 libopendal 缺少 reader 符号
    当 同步归档
    那么 报错 direct streaming unavailable（包含底层原因）
    并且 不自动回退到 range 分片
    并且 不发布任何 staging 内容

  场景: 流式传输策略与解压方式正交
    假设 [sync].transport 可为 ranged 或 direct
    并且 extract 可为 stream 或 after
    当 选择不同组合
    那么 ranged + stream：按分片读取并边下边解，保留 range 重试
    并且 direct + stream：OpenDAL 顺序流，应用层不分片，不保留 resume
    并且 after：下载压缩字节后再解压，仍使用 ranged/.part 断点
    并且 普通文件（extract=none）仍走并行分片路径
    并且 direct 只影响对象存储的 stream 归档，不改变 gamemaps/Steam 的解析

  场景: 裸 zst 流式解压为单文件
    假设 key 以 .zst 结尾且不是 .tar.zst
    并且 该条目的 dest 以 / 结尾
    当 同步该条目
    那么 边下载边解压为单个文件
    并且 文件名取 key 去掉 .zst 后的 basename
    并且 文件先写入暂存目录，成功后发布到 dest
    并且 不尝试作为 tar 递归展开

  场景: zip 默认不解压
    假设 key 以 .zip 结尾
    当 使用默认 extract = auto
    那么 按普通文件同步，不尝试解压
    并且 dest 按普通文件规则解释（可以是文件或目录结尾）
    并且 若显式设置 extract = stream 或 after，配置报错（不支持 zip）

  场景: gzip 归档下载完成后解压
    假设 key 以 .gz 或 .tar.gz 结尾
    并且 该条目的 dest 以 / 结尾
    当 同步该条目
    那么 先下载完整归档并校验
    并且 .tar.gz 按 tar 递归解压，裸 .gz 解出单文件
    并且 解压成功后发布到 dest

  场景: 解压方式可由配置覆盖
    假设 [sync].extract 默认 auto，条目可用 extract 覆盖
    当 条目后缀与 extract 取值为 auto、stream、after 或 none
    那么 auto 对 .tar.zst 与 .zst 使用 stream（前者递归 tar，后者单文件），对 .gz/.tar.gz 使用 after
    并且 auto 对 .zip 不解压，按普通文件同步
    并且 stream 只允许顺序流后缀（zstd、gzip）；zip 不支持解压
    并且 after 对 zstd 与 gzip 均可用；zip 配置 after 报错
    并且 none 不解压，按普通文件同步
    并且 条目级 extract 优先于 [sync].extract

  场景: 解压必须写入目录
    假设 条目后缀是受支持的归档，且 extract 不是 none
    当 dest 不以 / 结尾或指向已有文件
    那么 配置被拒绝并报告错误
    并且 不发起任何下载

  场景: 解压路径安全
    假设 归档包含绝对路径、.. 逃逸、符号链接或硬链接
    当 解压该归档
    那么 整份归档解压失败并记录原因
    并且 暂存目录之外不产生任何文件
    并且 正式目录保持不变

  场景: 解压到以归档命名的子目录
    假设 [sync].extract_into_subdir 为 true
    并且 条目是归档 packs/bayani.tar.zst，dest 为 left4dead2/addons/
    当 解压并发布该归档
    那么 目标目录是 left4dead2/addons/bayani/
    并且 目录名去掉 .tar.zst / .tar.gz / .zst / .gz / .tgz 后缀
    并且 默认 extract_into_subdir = false 时仍直接发布到 dest/
    并且 子目录布局与整树原子发布、幂等跳过、sync clean、sync prune 使用同一个 target
    并且 切换开关后旧布局文件不会被自动删除，需要操作者显式 prune/迁移

  @actor_admin @object_archive @object_directory @action_prune @delete-folder @delete-contract
  @smt_scenario_vocab
  场景: 归档 prune 不清理共享目录
    假设 归档直接解压到 left4dead2/addons/ 或 left4dead2/cfg/ 这类共享目录
    并且 目标中已有不属于该归档的文件
    当 执行 sync prune
    那么 只删除归档 manifest 中记录的、来自解压暂存目录的文件
    并且 无关文件和仍有内容的目录保持不变
    并且 manifest 不是由暂存目录生成（旧记录/缺失）时，拒绝删除整个共享目标并报告原因
    并且 不得用 remove_all(dest) 清理共享 addons/cfg

  @actor_admin @object_file @object_directory @action_clean @action_prune @delete-file
  @smt_scenario_vocab
  场景: sync clean 与 sync prune 的删除边界
    假设 同步已完成
    当 执行 sync clean
    那么 只清理 .part/.bitmap/.sha256/.durable、解压 staging 和 merge 残留
    并且 不删除已发布的正式文件或正式目录
    当 执行 sync prune
    那么 才删除目标文件/归档树，并按上一条限制共享目录

  场景: 解压暂存与清理
    假设 解压过程可能被取消或失败
    当 流式解压被取消或失败，或下载后解压失败
    那么 正式目录保持不变
    并且 暂存目录被丢弃，不把半成品当结果
    并且 sync clean 会清理残留的暂存目录
    并且 stream 模式不保留压缩字节，下次从头下载
    并且 after 模式保留 .part 与 .part.meta（label、size、etag/mtime）；identity 不匹配时从 0 重下

  场景: 解压进度与日志
    假设 正在解压归档
    当 输入 sync status
    那么 显示当前条目、解压方式、已下载与已解压字节、已解出文件数
    并且 日志记录归档模式、条目数和失败原因

  场景: gamemaps 详情页下载
    假设 sync_map 条目的 url 为 https://www.gamemaps.com/details/<id>
    并且 dest 是目标文件或目录
    当 同步该条目
    那么 扩展解析详情页并定位下载地址
    并且 下载到 .part，成功后原子替换正式文件
    并且 下载结果是 zip 时按普通文件保存，不自动解压
    并且 日志记录详情页、解析出的下载地址和结果

  场景: Steam 创意工坊单件下载
    假设 条目的 url 为 steamcommunity.com/sharedfiles/filedetails/?id=<id>
    当 同步该条目
    那么 优先通过公开 OpenAPI 解析该 id
    并且 解析出文件地址后下载，并记录来源 id
    并且 不保证解析成功，失败时记录阶段与原因

  场景: Steam API 代理只参与解析
    假设 [remote.steam] 配置了 api_base 与一个或多个 Steam Web API 兼容代理
    当 解析 Steam 单件或合集
    那么 代理只接收 GetCollectionDetails / GetPublishedFileDetails 这类解析请求
    并且 解析结果中的 file_url 仍由本机直接做 range 下载
    并且 下载流量不经过解析代理，代理不接管 CDN 下载
    并且 代理失败时不会把解析请求伪装成下载请求

  场景: Steam API 代理按失败次数回退
    假设 [remote.steam].api_fallbacks 非空，且 failover_after = N
    当 当前上游连续 N 次可重试失败（超时、连接重置、429、5xx）
    那么 切换到下一个 Steam Web API 兼容代理，并记录一条明确的 warning
    并且 切换后继续解析，不读取本地缓存、不跳过条目
    并且 Steam API key 只发给 api_base，不转发给备用解析代理
    并且 404/401/403、结果 result=9、非法 JSON 与显式取消不触发代理切换
    并且 所有代理都失败时整轮在规划阶段失败，已有目标保持不变
    并且 配置 failover_after = 0 时禁用代理回退，只使用 api_base
    并且 failover_after 只统计解析请求的可重试失败，不占用分片下载的重试预算
    并且 切换到备用代理后本次运行保持该代理，不反复探测主代理

  场景: Steam API 代理透传合集与关联子项
    假设 合集 URL 通过主 api_base 或备用代理解析
    当 代理返回 collectiondetails.children
    那么 按 sortorder 排序、去重，并逐项调用 GetPublishedFileDetails
    并且 每个子项得到独立 file_url，由本机分别下载与提交
    并且 代理不接收任何子项的 range/下载请求
    并且 代理返回的 children 缺项或被截断时按实际响应处理并记录原因

  场景: Steam API 代理不合成 required items
    假设 Steam 客户端中存在 required items / 依赖包，但公开 Web API 不返回依赖图
    当 解析该物品
    那么 不猜测、不自动下载响应中不存在的依赖
    并且 依赖必须显式写成 TOML 条目，或先镜像到对象存储
    并且 代理不得因缺少依赖而伪造 children、file_url 或下载请求

  场景: Steam API 代理不改变下载与校验语义
    假设 解析通过主 api_base 或备用代理成功
    当 下载解析出的 file_url
    那么 仍使用与对象存储相同的 range、重试、forced、取消与 VPK 校验规则
    并且 代理不可用不影响已经开始的 CDN 下载
    并且 下载失败不会回退到解析代理去“代下”

  场景: Steam 集合展开为多个下载
    假设 条目的 url 指向 Steam 创意工坊集合
    并且 dest 以 / 结尾
    当 同步该条目
    那么 通过公开 OpenAPI 枚举集合中的全部子项
    并且 每个子项解析为一个下载 URL（Steam Web API 每个 item 一个 file_url）
    并且 按子项分别下载到 dest 目录，互不覆盖
    并且 单个子项失败不影响已完成的子项
    并且 集合被 API 截断或限流时记录原因，按尽力而为处理

  场景: 合集里已删除或不可见子项
    假设 GetCollectionDetails 返回了 child，但 GetPublishedFileDetails 对该 child 返回 result=9 或直接省略
    当 解析合集
    那么 跳过该 child，记录 warning，继续解析其他 child
    并且 不把该 child 当作下载失败，也不因此切换解析代理
    并且 只有全部 child 都不可用时才判定合集解析失败

  场景: Steam 必须物品递归优先
    假设 物品或合集成员声明了必须物品（required items）
    当 解析该来源
    那么 先探测并递归解析必须物品，再解析依赖它的父项
    并且 必须物品按 sortorder 稳定排序
    并且 下载计划中必须物品排在父项之前
    并且 同一必须物品在本次计划中只出现一次
    并且 必须物品自身还有必须物品时继续递归
    并且 依赖图出现对称/环边时剪枝并记录一次 warning，不无限递归、不重复下载

  场景: 必须物品与合集成员区分
    假设 详情响应同时可能包含 file_type、num_children 与 children
    当 file_type 表示合集
    那么 children 是合集成员，按合集展开规则处理
    当 file_type 表示普通物品
    那么 children 是必须物品，按必须物品优先规则处理
    并且 不得把合集成员当成必须物品，也不得把必须物品当成合集成员
    并且 缺少 file_type/children 时不得猜测依赖关系

  场景: 必须物品不可用
    假设 某个必须物品返回 result=9、被删除或不在详情响应中
    当 解析依赖它的父项
    那么 父项解析失败并列出缺失的必须物品 id
    并且 不发布父项，不把父项当作“尽力而为”继续
    并且 已有本地文件保持不变

  场景: 旧详情接口无法探测必须物品
    假设 只配置了不返回 children 的旧 GetPublishedFileDetails
    当 解析带必须物品的来源
    那么 明确报告“详情接口不支持必须物品探测”
    并且 不猜测依赖、不自动改用其他来源
    并且 操作者必须配置支持 includechildren 的详情接口或解析代理

  场景: Steam 详情降级到 steamworkshopdownloader
    假设 details_api = "publishedfileservice"
    并且 degraded_fallback = "steamworkshopdownloader"
    当 官方 api_base 与所有兼容代理都失败
    那么 仅详情解析切换到 steamworkshopdownloader 的批量详情接口
    并且 请求适配为 POST JSON 数组，响应按 publishedfileid/file_type/children/file_url 映射
    并且 不把 API key 发给该第三方通道
    并且 下载仍使用返回的 file_url 直连 CDN，不经过该通道
    并且 记录明确的 degraded warning，不读缓存、不跳过父项
    并且 该通道也失败时整轮失败，不伪造 children/file_url

  场景: 直接使用 steamworkshopdownloader 详情 provider
    假设 details_api = "steamworkshopdownloader"
    当 解析单件、合集或必须物品
    那么 不调用官方 Steam Web API，也不需要 api_key
    并且 合集与必须物品顺序语义与官方 publishedfileservice 相同
    并且 明确记录这是第三方、无 SLA 的降级通道

  场景: 已下载的 VPK 按目标与稳定源身份跳过
    假设 目标 .vpk 已存在，且上次下载已校验并记录在 state 清单
    并且 本次解析出的稳定源身份（Steam publishedfileid / gamemaps id）与大小和清单一致
    当 再次同步该单件、合集成员或必须物品
    那么 仍重新解析 URL/必须物品（不跳过解析）
    并且 不再为该目标发起 range 下载
    并且 进度把该文件计为已完成，不重复写入目标
    并且 目标缺失、大小不符、重新哈希不符或稳定源身份变化时重新下载
    并且 没有 state 记录且未配置 sha256 时不盲目相信现有文件

  场景: Steam 签名 CDN URL 不参与状态身份
    假设 同一个 Steam 创意工坊 item 两次解析得到带不同签名/查询参数的 file_url
    当 再次同步该 item
    那么 状态身份仍取 publishedfileid，而不是 file_url
    并且 不因 URL 变化重新下载已经校验完成的文件
    并且 内容更新仍由大小、摘要或 VPK 校验识别并触发重新下载
    并且 未完成的 .part 仍按大小与分片摘要续传

  # 待做：CDN 端点线路优选（@draft，尚未实现）。
  @actor_admin @action_sync @network @draft
  场景: CDN 端点线路优选默认关闭并本地选择
    假设 CDN 端点线路优选是可选的待实现能力
    当 未显式启用线路优选
    那么 不额外发起候选探测，仍按现有 URL 与系统 DNS 下载
    当 显式启用线路优选
    那么 只从同一 hostname 的 DNS 候选或解析器明确提供的候选中选择
    并且 不上报 CellID 或下载地区，不伪造客户端位置
    并且 不直接改写签名 URL 的 hostname、path 或查询参数
    并且 仅在文件或新连接边界切换端点，失败时回退原端点

  @actor_admin @action_sync @network @draft
  场景: CDN 候选探测必须验证内容并优先真实吞吐
    假设 线路优选已显式启用且存在多个候选端点
    当 对候选端点发送小流量探测请求
    那么 使用实际 Range 请求而不是只测 ping 或 TCP 握手
    并且 要求返回 206、范围长度正确且内容前缀与原始响应一致
    当 候选内容不一致、Range 不支持、超时或校验失败
    那么 放弃该候选且不得污染已下载内容
    当 候选通过验证
    那么 按真实下载字节数与实际耗时评分并有限探测
    并且 失败候选冷却，原端点始终可回退
    并且 不改变文件哈希、VPK 校验、断点续传、重试与 forced/cancel 语义

  场景: 共享的必须物品只下载一次
    假设 多个父项或合集成员引用同一个必须 VPK
    当 展开必须物品与合集计划
    那么 计划中同一必须物品只出现一次
    并且 已下载的必须 VPK 直接跳过，不因父项 page URL 不同而重复下载
    并且 跳过的必须物品仍保持“父项依赖满足”的顺序语义

  场景: 跳过不降低 VPK 完整性
    假设 目标 .vpk 因 state/摘要匹配被跳过
    那么 该文件宁可保留也不重新覆盖
    并且 扩展名是 .vpk 本身不构成可信证明
    并且 被改动、截断或大小不符的文件必须重新下载并重新做 VPK 结构校验

  场景: 必须物品解析同样遵守代理语义
    假设 必须物品通过主 api_base 或备用解析代理解析
    当 探测必须物品或父项详情
    那么 代理仍只接收解析请求，不接收必须物品或父项的下载流量
    并且 必须物品的失败计数与下载重试预算分开统计
    并且 代理不合成缺失的必须物品或 file_url

  场景: 远程解析优先匿名
    假设 [sync].remote_anonymous 为 true，且 [remote.gamemaps] 配置了账号
    当 解析或下载远程条目
    那么 gamemaps 先尝试不登录的公开页面，匿名失败后才使用配置账号
    并且 Steam 只使用公开 Web API 或可选的 [remote.steam].api_key，不使用登录账号
    并且 两种方式都失败时整轮在规划阶段失败并记录阶段与原因
    并且 不自动回退到本地缓存，也不承诺成功率

  场景: URL 条目同样受门禁约束
    假设 清单中同时有 key 条目和 url 条目
    当 有真实玩家、延迟线未结束或运行中
    那么 url 条目与 key 条目一样被拒绝、进入等待或返回 busy
    并且 forced 运行对 url 条目同样不被玩家连接打断

  场景: 账号信息只由扩展读取
    假设 [remote.gamemaps] / [remote.steam] 配置了账号
    当 执行 sync、sync force 或 sync status
    那么 插件不接受、不打印、不缓存账号密码
    并且 账号只由扩展读取并用于 HTTP 解析/下载
    并且 日志对凭据脱敏
    并且 sync_map.toml 中不出现账号密码

  场景: CLI 插件不管理 SigV4
    假设 [storage] 配置了 S3/R2 凭据
    当 管理员执行任何 sync 命令
    那么 插件不读取、不修改、不输出 SigV4 凭据
    并且 对象存储认证只发生在扩展内部
    并且 插件命令不提供登录/凭据参数

  场景: 人工解压下载的 zip（未来手动命令）
    假设 已下载 gamemaps 的 zip 到正式文件
    当 管理员输入 sync unzip <dest|key>
    那么 解压到同名目录，先写暂存目录再发布
    并且 不自动解压，必须人工触发
    并且 路径安全规则与归档解压一致

  场景: 多后端兼容
    假设 清单中的 key分别指向 S3 兼容存储和 WebDAV 存储
    当 服务器同步这些文件
    那么 两种后端都能完成下载
    并且 上层队列和分片逻辑不感知后端差异

  场景: 队列持久化与重试
    假设 同步失败或服务器重启
    当 服务恢复
    那么 队列状态从持久化文件恢复
    并且 失败项按退避策略重试
    并且 日志记录失败原因、重试次数和最终状态

  场景: 游戏主线程零阻塞
    假设 同步任务正在下载和校验
    当 游戏主线程运行每一帧
    那么 主线程不做网络读写、磁盘读写或哈希计算
    并且 主线程只做入队、出队和状态切换
    并且 下载线程数与队列容量都有上限

  场景: 普通同步在玩家连接时紧急拉闸
    假设 非 forced 的同步正在运行
    当 服务器监听到真实玩家连接事件
    那么 在限定时间内停止发起新分片
    并且 取消进行中的网络请求
    并且 关闭文件句柄并释放下载缓冲区
    并且 保留临时文件和分片进度
    并且 已存在的正式文件不被破坏
    并且 只通过 SourceMod 的玩家事件监听，不绑定具体游戏

  场景: 拉闸后恢复
    假设 普通同步因玩家连接被拉闸，且服务器再次无人
    并且 距最后一名真实玩家离开超过 idle_seconds
    当 输入 sync 命令
    那么 从保留的分片进度继续
    并且 不重复下载已完成分片
    并且 如果空闲时间未超过 idle_seconds，则先进入延迟线等待，不立即下载

  场景: forced 运行不被玩家连接打断
    假设 forced 同步正在运行
    当 有真实玩家连接或离开
    那么 不取消下载，继续执行队列
    并且 不把玩家事件当作运行失败
    并且 日志记录玩家事件与 forced 运行继续

  场景: forced 运行跑完整队列
    假设 已进入 forced 运行
    当 队列中仍有未完成条目
    那么 不会因为服务器非空或玩家进出而停在半路
    并且 每个条目下载并通过校验后立即原子替换该条目的正式文件
    并且 只有显式 sync cancel 或不可恢复错误可以终止本次运行
    并且 队列跑完或被终止前，状态报告为 running

  场景: forced 遇到可重试错误持续重试
    假设 forced 运行中某个分片发生可重试错误
    当 服务器上仍有真实玩家
    那么 仍按退避策略重试，不因玩家在场而放弃
    并且 持续重试直到成功或显式 cancel
    并且 重试退避有上限，避免忙轮询

  场景: forced 遇到不可恢复错误则终止运行
    假设 forced 运行中某个条目返回不可恢复错误（例如对象不存在）
    那么 该条目判失败并终止本次运行
    并且 已完成条目保留，它们各自已通过校验
    并且 未完成条目保留 .part 与断点
    并且 下次 sync 或 sync force 可以从断点继续

  场景: forced 运行被显式取消
    假设 forced 运行中
    当 输入 sync cancel
    那么 在限定时间内停止发起新分片并取消进行中的请求
    并且 已完成条目保留，它们各自已通过校验
    并且 未完成条目保留 .part 与断点
    并且 运行状态报告 cancelled

  @actor_rcon_admin @actor_game_console @action_force @requires_console_only
  @smt_scenario_vocab
  场景: forced 只能由服务器控制台触发
    假设 管理员在客户端输入 sm_sync force
    那么 命令被拒绝
    并且 回复 forced 只能由服务器控制台触发
    并且 不改变当前运行状态

  场景: forced 不与运行中的同步重叠
    假设 已有同步在运行、正在取消或处于维护状态
    当 输入 sync force
    那么 返回 busy
    并且 不排队、不抢占，当前运行不受影响

  场景: 内存预算与分配
    假设 扩展运行在 32 位地址空间
    当 同步启动
    那么 下载缓冲区来自启动时确定的固定预算
    并且 单个任务的内存占用有上限
    并且 内存不足时拒绝新任务而不是崩溃
    并且 取消或失败后缓冲区归还池中

  场景: 仅依赖 SourceMod 与无游戏绑定
    假设 扩展加载在任意 SourceMod 服务器
    当 同步功能初始化
    那么 玩家事件来自 SourceMod 的客户端监听接口
    并且 不注册任何游戏专属事件或实体 hook
    并且 扩展卸载时能停止线程并释放所有资源

  场景: 默认没有任何动作
    假设 扩展刚加载，配置和清单都已就绪
    并且 服务器没有玩家
    当 没有输入 sync 命令
    那么 不发生任何网络请求
    并且 不分配下载缓冲区
    并且 不创建下载线程
    并且 不会在开机时自动进入延迟线或自动下载

  场景: sync 显示进度
    假设 同步正在运行
    当 输入 sync
    那么 显示整体进度（已完成字节/总字节、百分比）
    并且 显示当前文件和已完成文件数
    并且 显示运行状态
    并且 进度读取不阻塞游戏主线程

  场景: sync cancel 取消
    假设 同步正在运行（普通或 forced）
    当 输入 sync cancel
    那么 在限定时间内停止发起新分片并取消进行中的请求
    并且 释放线程和缓冲区
    并且 保留临时文件和分片进度
    并且 下次 sync 从断点继续

  场景: 内存安全
    假设 同步被取消、失败或扩展被卸载
    当 所有 worker 结束
    那么 所有下载缓冲区归还缓冲池
    并且 不残留线程、文件句柄或堆分配
    并且 内存占用不超过配置的固定预算
    并且 在 AddressSanitizer/UBSan 构建下测试通过

  场景: 统一 TOML 配置
    假设 对象 key、分片大小、线程数、空闲阈值等都在同一个 TOML 配置中
    当 服务器读取配置
    那么 不需要其他格式的配置文件
    并且 带宽限制不在插件内实现（由服务器/网络层负责）

  @smt_scenario_vocab
  场景: 清理中断下载
    假设 存在上次中断留下的 .part、.part.sha256、.bitmap、.part.durable 或解压暂存目录
    并且 同步当前没有运行
    当 输入 sync clean
    那么 删除配置文件中各条目的 .part、.part.sha256、.bitmap、.part.durable 和解压暂存目录
    并且 被 sync = false 的条目也一起清理
    并且 不删除已完成的正式文件或正式目录
    并且 输出删除的文件数量
    并且 同步运行中拒绝清理

  场景: 按条目跳过同步
    假设 sync_map.toml 中某个条目设置了 sync = false
    当 同步运行
    那么 跳过该条目，不发起 Stat/下载
    并且 其他 sync = true 的条目正常同步
    并且 不需要把条目注释掉

  场景: 查看单个地图与整体状态
    假设 sync_map.toml 中有多个条目
    当 输入 sync status
    那么 显示整体状态、进度条、已完成字节/总字节
    并且 逐条显示 key、dest、sync 开关、本地文件是否存在、大小
    并且 显示中断残留的 .part 是否存在及大小

  @actor_admin @object_archive @object_file @action_prune @delete-folder @delete-file
  @smt_scenario_vocab
  场景: 清理已下载的地图
    假设 sync 当前没有运行
    当 输入 sync prune
    那么 删除 sync_map.toml 中启用（sync = true）条目的正式目标文件，或解压条目的正式目标目录
    并且 不删除 .part/.bitmap 断点文件或解压暂存目录
    并且 输出删除数量到服务器日志

  @actor_admin @object_archive @object_file @action_prune @delete-folder @delete-file
  场景: prune 跳过 sync = false 的条目
    假设 sync_map.toml 中某个条目设置了 sync = false
    并且 该条目对应的正式目标文件或归档目录已经存在
    当 输入 sync prune 或 sync prune <该条目 dest>
    那么 不删除该条目的正式目标文件或归档目录
    并且 不修改该条目的状态记录或归档删除清单
    并且 其他 sync = true 的条目仍按 prune 语义处理
    并且 sync clean 仍按现有规则清理该条目的残留


  @object_archive @object_directory @action_prune @delete-folder @draft
  场景: 解压成功生成对象删除清单
    假设 归档解压并成功发布到 target
    那么 为本次归档写入删除清单
    并且 清单记录本次创建的文件和目录，并区分 file 与 dir
    并且 文件记录相对路径、大小和 sha256
    并且 清单只包含 target 内的对象，不包含 target 外的路径
    并且 清单与源归档身份绑定：key、大小、etag 或 mtime
    并且 归档没有逐对象 KV 时，该清单就是 prune 的唯一所有权依据

  @object_archive @object_directory @action_prune @delete-folder @draft
  场景: prune 只消费删除清单
    假设 归档直接解压到共享 addons/cfg，或解压到显式 dedicated 子目录
    当 执行 sync prune
    那么 只删除该归档删除清单中记录的对象
    并且 删除文件前重新校验路径仍在 target 内
    并且 目录只有属于本清单且删除文件后为空时才删除
    并且 不清除 target 中任何未记录的文件或目录
    并且 不使用 remove_all(target) 清理共享根
    并且 清单缺失、身份不匹配或不可信时拒绝整树删除并报告原因

  @object_archive @object_directory @action_prune @delete-folder @draft
  场景: 共享根目录不做整树删除
    假设 归档直接解压到 left4dead2/addons/ 或 left4dead2/cfg/
    并且 target 内存在清单未记录的文件
    当 执行 sync prune
    那么 只删除清单记录的对象
    并且 未记录文件保持不变
    并且 target 根保持不变
    并且 即使目录名等于归档 stem，也不得推断整个目录属于该归档

  @object_archive @action_prune @draft
  场景: 对象清单是发布与回收的契约
    假设 解压发布成功并生成对象删除清单
    当 后续 prune 或 clean 读取该 target
    那么 以最近一次成功发布写入的清单为准
    并且 新清单完整写入前旧清单继续生效
    并且 崩溃后清单缺失或仍是旧清单时，不得推断整个 target 属于归档
    并且 清单写入失败不得发布新 target

  @object_archive @action_clean @draft
  场景: clean 回收孤儿归档状态
    假设 state 中存在归档记录，但其源 tar.zst 已不在 sync_map 或下载缓存
    当 执行 sync clean
    那么 删除该孤儿归档记录和关联的下载缓存、暂存与清单
    并且 不删除已发布的正式文件或正式目录
    并且 记录回收的归档记录数量
    并且 仍被当前 sync_map 引用的归档记录不得回收

  @object_archive @action_clean @draft
  场景: clean 保留有效归档与清单
    假设 归档记录仍匹配当前 tar.zst，且对象删除清单有效
    当 执行 sync clean
    那么 保留归档记录、对象删除清单和正式文件
    并且 只清理 .part、.bitmap、.sha256、.durable、staging 和 merge 残留

  场景: 定时轮询状态
    假设 sync 正在运行或空闲
    当 输入 sync watch status
    那么 每 2 秒打印整体状态行和当前文件行，不打印逐条清单
    并且 下载完成、失败或回到空闲时自动停止轮询
    并且 输入 sync watch off 可以停止
