# language: zh-CN
# 发布客户端：sync_map.toml 的本地 CRUD 与导出。
# 用户不手工编辑 TOML；客户端生成服务器可直接读取的清单。
@map-entries
功能: 本地映射条目管理与 sync_map.toml 导出
  作为发布者
  我希望在 GUI 中增删改查映射条目
  以便只把最终生成的 sync_map.toml 上传到服务器

  背景:
    给定 本地条目的字段与服务器 sync_map.toml 完全一致
    并且 字段为 key、dest、sync、sha256
    并且 所有修改先写本地工作区，不直接改服务器文件
    并且 未完成上传的条目只是草稿

  场景: 新增本地条目
    假设 用户选择一个本地 VPK 或任意资源文件
    当 用户点击新增映射条目
    那么 客户端生成 key
    并且 按规则生成默认 dest
    并且 默认 sync 为 true
    并且 自动填入文件大小和整文件 SHA-256
    并且 该条目在发布前是本地草稿

  场景大纲: 默认 dest 规则
    假设 条目 key 为 <key>
    当 用户把 dest 填为 <dest>
    那么 最终 dest 为 <result>

    例子:
      | key                  | dest                          | result                              |
      | maps/a.vpk           | 留空                          | left4dead2/addons/a.vpk             |
      | maps/a.vpk           | left4dead2/addons/            | left4dead2/addons/a.vpk             |
      | maps/a.vpk           | left4dead2/addons/renamed.vpk | left4dead2/addons/renamed.vpk       |
      | materials/x/y.vmt    | left4dead2/materials/          | left4dead2/materials/y.vmt           |

  场景: 修改 key 或 dest
    假设 条目已经上传并写入过清单
    当 用户修改 key 或 dest
    那么 客户端把该条目标记为需要重新导出
    并且 明确提示旧远端对象和旧本地文件不会被自动删除
    并且 导出时只出现新条目，不保留旧条目

  场景: 启用或停用条目
    假设 条目已上传或只是草稿
    当 用户把 sync 切换为 false
    那么 该条目不再是发布候选
    并且 导出时保留条目并写入 sync = false
    并且 不要求该对象存在

  场景: 删除条目
    当 用户删除条目
    那么 条目从本地工作区移除
    并且 默认不删除桶内对象
    并且 如果用户选择同时删除远端对象，必须二次确认
    并且 导出文件不再包含该条目

  场景: 重复 dest 校验
    假设 两个启用条目的 dest 相同
    当 用户执行导出
    那么 客户端拒绝导出
    并且 在列表中标记冲突的两个条目
    并且 一个启用条目和一个 sync = false 条目可以共存

  场景: 字段校验
    假设 用户输入的 key 或 dest 不合法
    当 保存条目
    那么 客户端拒绝保存并给出字段级错误
    并且 key 不能为空，也不能是 http:// 或 s3:// URL
    并且 dest 不能逃逸出服务器根目录
    并且 sha256 必须为 64 位十六进制或留空

  场景: 导入已有 sync_map.toml
    假设 用户选择服务器上已有的 sync_map.toml
    当 客户端导入
    那么 解析 key、dest、sync、sha256
    并且 只建立本地条目，不自动上传
    并且 语法错误时报告行列位置，且不应用任何条目

  场景: 导出服务器兼容的清单
    假设 所有待导出条目已通过校验
    当 用户点击导出
    那么 生成服务器可直接读取的 sync_map.toml
    并且 只包含已确认上传的启用条目和显式 sync = false 的条目
    并且 不包含上传失败或未上传的启用草稿
    并且 条目顺序稳定，重复导出结果可复现
    并且 原子写入；失败时不破坏上一版文件
    并且 显示文件路径、大小和 SHA-256

  场景: 用户只用 WinSCP 上传一个文件
    假设 导出成功
    当 用户打开导出目录
    那么 目录中只需要上传 sync_map.toml
    并且 客户端不要求服务器 SSH/SFTP 凭据
    并且 客户端不修改服务器上的 bucket_sync.toml
    并且 客户端在界面中提示目标位置为服务器的 left4dead2/addons/

  场景: 清空工作区
    假设 用户选择清空本地工作区
    当 确认清空
    那么 客户端删除本地条目、草稿和上传断点
    并且 不删除桶内对象
    并且 不删除已导出的 sync_map.toml，除非用户单独确认
