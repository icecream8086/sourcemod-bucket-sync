# language: zh-CN
# 发布客户端：Windows 免安装单文件分发与凭据加载。
# Linux 用户从源码运行，不作为正式安装包分发。
@distribution
功能: Windows 单文件 exe 分发与凭据加载
  作为发布者
  我希望不安装 Python 或依赖就能运行客户端
  并且 可以用环境变量或同目录 .env 提供桶凭据

  背景:
    给定 主要分发目标是 Windows 单文件 exe
    并且 exe 内置 GUI、语言包和对象存储客户端
    并且 不要求 Windows 用户安装 Python、pip 或项目依赖
    并且 exe 同目录是 .env 的默认查找位置
    并且 Linux 用户可以从源码运行，但不要求官方安装包

  场景: 双击启动
    假设 用户只有一个 bucket-publisher.exe
    当 用户双击运行
    那么 客户端启动 GUI
    并且 不执行安装程序
    并且 不要求管理员权限
    并且 缺少工作区时引导用户选择目录

  场景: 从进程环境读取凭据
    假设 进程环境中存在 BUCKET_ACCESS_KEY 和 BUCKET_SECRET_KEY
    当 客户端加载桶配置
    那么 使用环境变量作为凭据
    并且 不要求存在 .env
    并且 不把密钥写入工作区或对象目录

  场景: 从 exe 同目录的 .env 读取凭据
    假设 进程环境没有凭据
    并且 exe 同目录存在 .env
    并且 .env 包含合法的 BUCKET_ACCESS_KEY 和 BUCKET_SECRET_KEY
    当 客户端启动或连接桶
    那么 客户端自己解析 .env，不需要启动脚本
    并且 以 exe 所在目录定位 .env，而不是当前工作目录
    并且 使用 .env 中的凭据

  场景: 环境变量优先于 .env
    假设 环境变量与 .env 同时提供凭据
    并且 两者的值不同
    当 客户端加载凭据
    那么 环境变量优先
    并且 设置界面显示来源为 environment
    并且 不把两个值混用

  场景: 凭据缺失
    假设 环境变量和 .env 都没有完整凭据
    当 用户连接桶或开始发布
    那么 客户端提示缺少哪个键
    并且 不发起任何上传
    并且 提供“打开 .env 所在目录”的操作

  场景: .env 格式错误
    假设 .env 某一行不是合法的 KEY=VALUE
    当 客户端解析
    那么 报告行号和错误类型
    并且 不加载该行
    并且 其余合法键仍可使用
    并且 错误信息不回显密钥值

  场景: 密钥不回显
    假设 凭据来自环境变量或 .env
    当 用户打开设置、日志或对象详情
    那么 只显示“已配置”和来源
    并且 不显示 access key 或 secret 的完整值
    并且 对象目录、日志和导出的 sync_map.toml 不包含密钥

  场景: Linux 用户从源码运行
    假设 Linux 用户有 Python 和项目依赖
    当 用户运行 python -m bucket_publisher
    那么 使用同一套环境变量/.env 凭据逻辑
    并且 .env 从源码运行目录读取
    并且 不要求官方 Linux 安装包
    并且 不阻塞 Windows 发布路径

  场景: Linux 容器内的 Windows 构建
    假设 构建机运行 Linux 容器
    并且 容器内安装 Wine 和 Windows CPython
    当 执行发布构建
    那么 容器内用 Windows Python 运行 PyInstaller
    并且 产出 Windows exe
    并且 明确记录这不是原生交叉编译，而是 Windows 运行时模拟
    并且 同一镜像的另一阶段可以运行 Linux 单元测试
    并且 PySide6/Qt 插件打包失败时构建失败，不产出可疑 exe
    并且 发布包附带 .env.example，不附带真实 .env
