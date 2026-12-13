# language: zh-CN
# 发布客户端：上传策略、分片续传、完整性校验。
# 当前只支持 S3 兼容对象存储；暂不支持 WebDAV。
@upload
功能: 对象上传策略与分片续传
  作为发布者
  我希望小文件尽量一次 PUT、减少 Class A 请求
  并且 大文件仍可并发分片和断点续传

  背景:
    给定 客户端通过统一上传接口访问 S3 兼容对象存储
    并且 默认单次 PutObject 阈值为 48 MiB
    并且 超过阈值后默认分片为 48 MiB
    并且 分片大小允许配置为 16 MiB 至 5 GiB
    并且 默认并发为 4，允许配置
    并且 每次上传前计算并缓存整文件 SHA-256
    并且 每次上传前估算 Class A 请求数，但成本不是主要优化目标

  场景: 拒绝非对象存储后端
    假设 用户配置的存储类型不是 S3 兼容对象存储
    当 用户保存桶配置
    那么 客户端拒绝保存并说明当前只支持完整 S3 语义的对象存储
    并且 不发起上传

  场景: 阈值内文件只发一次 PutObject
    假设 文件大小为 32 MiB，未超过 48 MiB 阈值
    当 用户发布
    那么 客户端使用单次 PutObject
    并且 不创建 multipart upload
    并且 预计 Class A 请求数为 1
    并且 上传失败后从头重试整个对象

  场景: 中位数地图按两片上传
    假设 文件大小为 91 MiB，接近 L4D2 三方图中位数
    并且 分片大小为 48 MiB
    当 用户发布
    那么 客户端把对象拆成 2 个分片
    并且 预计 Class A 请求数为 4：Create + 2 个 UploadPart + Complete
    并且 任一分片失败只需重传该分片

  场景: 超过阈值才使用 multipart
    假设 文件大小为 300 MiB，超过单次 PutObject 阈值
    并且 分片大小为 48 MiB
    当 用户发布
    那么 客户端把对象拆成 7 个分片
    并且 预计 Class A 请求数为 9：Create + 7 个 UploadPart + Complete
    并且 每个分片使用独立编号上传
    并且 每个分片完成后记录 part number 与 ETag
    并且 全部完成后调用 CompleteMultipartUpload
    并且 只有完成后才把对象标记为已发布

  场景: 发布前显示请求数预估
    假设 用户准备发布多个资源
    当 用户查看发布计划
    那么 客户端显示每个对象的预计 Class A 请求数
    并且 显示本批次的总请求数
    并且 只作为信息展示，不因请求数阻止发布
    并且 不因为预估而发起真实上传

  场景: 分片并发受控
    假设 用户配置并发数为 N
    当 多个分片同时上传
    那么 任意时刻最多 N 个分片请求在途
    并且 分片顺序不影响最终对象内容
    并且 UI 可以暂停和继续，已完成分片不丢失

  场景: 进程中断后继续
    假设 一个大文件上传到第 2/7 个分片时进程退出
    当 客户端重新启动并继续发布同一文件
    那么 读取本地 upload_id 与分片记录
    并且 只补传缺失或校验失败的分片
    并且 复用原来的 upload_id
    并且 不重传已完成且 ETag 匹配的分片
    并且 续传时额外执行 ListParts 会多一个 Class A 请求

  场景: upload_id 已失效
    假设 继续发布时远端已不存在该 upload_id
    当 客户端收到 NoSuchUpload 或等价错误
    那么 清除该对象的分片记录
    并且 重新创建 multipart upload
    并且 保留本地文件摘要，避免重复整文件哈希

  场景: 分片重试
    假设 某个分片连续失败
    当 达到该分片的重试上限
    那么 保留 upload_id 和已完成分片
    并且 把对象标记为 upload-failed 并记录最后错误
    并且 该对象不写入 sync_map.toml
    并且 下一次重试只补失败分片

  场景: 用户取消上传
    当 用户在上传过程中取消
    那么 客户端停止发起新分片请求
    并且 保留已确认分片与 upload_id 作为断点
    并且 UI 提供“清理断点”操作
    并且 AbortMultipartUpload 不计费，但需要显式调用
    并且 未完成对象不写入 sync_map.toml

  场景: 分片大小边界
    假设 用户把分片大小设为小于 16 MiB
    当 保存上传配置
    那么 客户端拒绝该值并说明成本下限
    并且 最后一个分片可以小于最小分片
    并且 分片大小变化不影响已有断点的识别；无法识别时重新开始
    并且 S3 的硬下限仍是 5 MiB，但客户端默认不低于 16 MiB

  场景: 超过 10,000 分片
    假设 文件大小 / 分片大小超过 10,000
    当 客户端生成上传计划
    那么 自动增大分片大小到满足上限
    并且 不发起超过 10,000 个 part 的 upload
    并且 在 UI 中显示调整后的分片大小

  场景: 单次 PUT 的整对象 SHA-256
    假设 文件未超过单次 PutObject 阈值
    当 客户端上传
    那么 PutObject 携带整文件 SHA-256 的 ChecksumSHA256
    并且 S3 在服务端计算并比对
    并且 不匹配时请求被拒收
    并且 记录服务端返回的 checksum 元数据

  场景: multipart 的分片 SHA-256
    假设 文件超过单次 PutObject 阈值
    当 客户端创建 multipart upload
    那么 CreateMultipartUpload 指定 ChecksumAlgorithm=SHA256
    并且 每个 UploadPart 携带该分片的 SHA-256
    并且 CompleteMultipartUpload 提交每个 part 的 checksum
    并且 S3 逐片校验，失败返回 BadDigest
    并且 最终对象 checksum 是 composite，不是整文件 SHA-256
    并且 不把 multipart ETag 当作 SHA-256

  场景: 本地完整 SHA-256 写入清单
    假设 任意大小的文件上传成功
    当 客户端生成 sync_map.toml
    那么 sha256 字段始终是整文件 SHA-256
    并且 服务端下载完成后用它做最终校验
    并且 multipart 的 composite checksum 只作为传输校验记录

  场景: S3 兼容后端未实现标准 checksum
    假设 后端是 S3 兼容实现，但没有实现 CreateMultipartUpload/UploadPart 的 SHA-256 checksum
    当 客户端探测能力
    那么 标记该后端为 degraded
    并且 不声称已做服务端内容校验
    并且 仍计算并写入本地整文件 SHA-256
    并且 在对象详情中显示校验级别

  场景: 校验失败
    假设 上传完成后服务端校验与本地 SHA-256 不一致
    当 客户端收到校验失败
    那么 对象标记为 corrupt
    并且 不写入 sync_map.toml
    并且 提示用户刷新或重传
    并且 不自动删除桶内对象
