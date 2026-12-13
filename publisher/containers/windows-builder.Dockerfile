# syntax=docker/dockerfile:1.7
#
# Bucket Sync Publisher - Windows exe builder (design placeholder)
#
# 状态：只有思路，没有任何可执行 stage。先做 Wine + PySide6 + PyInstaller
# 空窗口 PoC，验证通过后再把下面注释变成真正的 Dockerfile。
#
# ---------------------------------------------------------------------------
# 目标
# ---------------------------------------------------------------------------
# - 在自有 Linux 容器里产出 Windows x64 单文件 exe；
# - 不依赖 GitHub Actions 或 Windows runner；
# - 同一镜像能跑 Linux 单元测试/headless 检查；
# - 构建产物：/out/bucket-publisher.exe，另附 .env.example，不附真实 .env。
#
# 这不是原生交叉编译：
#   Linux container -> Wine -> Windows CPython -> PyInstaller -> PE
# PyInstaller/Nuitka 本身不支持跨平台；Wine 里运行的是 Windows Python，
# 所以是在模拟 Windows 运行时，不是 Linux 工具链直接生成 PE。
#
# ---------------------------------------------------------------------------
# 计划 stage
# ---------------------------------------------------------------------------
# stage 1: linux-test
#   FROM debian:12（与项目其他构建镜像一致）
#   - 安装 Python、pytest、pytest-qt、ruff/mypy 等开发依赖；
#   - 跑纯逻辑/模型/TOML/SQLite 测试；
#   - GUI 测试用 offscreen，不在这里装 Wine；
#   - 不产出 exe。
#
# stage 2: wine-base
#   - 安装 wine64/wine32、xvfb、cabextract、winbind；
#   - 设置 WINEARCH=win64、WINEPREFIX=/wine；
#   - WINEDLLOVERRIDES=mscoree,mshtml= 避免 Gecko/Mono 弹窗；
#   - WINEDEBUG=-all，DISPLAY 由 xvfb-run 提供；
#   - 先跑 wineboot 初始化 prefix；
#   - 这里的 Wine 版本需要 PoC：Debian 自带的可能偏旧，
#     必要时换 WineHQ staging，不要先锁死。
#
# stage 3: windows-python
#   - 下载并校验官方 Windows Python 3.12 x64 安装包；
#   - 静默安装：
#       wine python-3.12.x-amd64.exe /quiet InstallAllUsers=1 \
#            PrependPath=1 Include_test=0 Include_launcher=0
#   - 用 wine python -m pip 安装：
#       PySide6、boto3、tomlkit、python-dotenv、PyInstaller
#   - 建立 /out 挂载点；
#   - 关键未知：PySide6 Windows wheel 在 Wine 下 import 是否正常，
#     这是 PoC 的第一验证点。
#
# stage 4: build
#   - 把 publisher/ 源码挂载或 COPY 进容器；
#   - xvfb-run -a wine python -m PyInstaller \
#       --onefile --windowed \
#       --collect-all PySide6 \
#       --add-data "locales;locales" \
#       -n bucket-publisher ...
#   - Windows 的 --add-data 分隔符是 ';'，不是 ':'；
#   - Qt platform/imageformats 插件必须被收集；
#   - 输出 /out/bucket-publisher.exe；
#   - 校验：file 识别 PE、wine 下 --version/--self-test 冒烟；
#   - 不在这里做代码签名（签名在发布机/HSM）。
#
# stage 5: artifact
#   - 只需要 /out 里的 exe 和 .env.example；
#   - 不把 Wine prefix、Windows Python、pip cache 带进最终产物；
#   - 最终用户不运行这个容器。
#
# ---------------------------------------------------------------------------
# 缓存与可复现
# ---------------------------------------------------------------------------
# - pip cache 可以用 BuildKit cache mount，但必须固定 PySide6/PyInstaller 版本；
# - Windows Python 安装包固定版本 + sha256，不跟随 latest；
# - Wine prefix 可以缓存，但 Python/Wine 版本变化时要允许失效；
# - 构建前后记录：Python 版本、PySide6 版本、PyInstaller 版本、exe sha256。
#
# ---------------------------------------------------------------------------
# 待验证 / 未定
# ---------------------------------------------------------------------------
# 1. Debian 12 的 Wine 是否足够跑 PySide6 6.x + PyInstaller；
# 2. Windows Python 3.12 + PySide6 在 Wine 下 import/打包是否稳定；
# 3. 是否需要 xvfb，还是 QT_QPA_PLATFORM=offscreen 就够；
# 4. PyInstaller hooks 是否完整收集 Qt platform/imageformats/translations；
# 5. exe 体积和启动时间；如果过大再讨论 Tkinter；
# 6. 是否需要 Wine staging/winetricks 补充 DLL；
# 7. 失败回退：Windows 构建机。Wine 路径不是无条件可行。
#
# ---------------------------------------------------------------------------
# 构建上下文约定（后续实现时）
# ---------------------------------------------------------------------------
# 上下文：仓库根目录
# Dockerfile：publisher/containers/windows-builder.Dockerfile
# 源码：publisher/src/
# 语言包：publisher/src/bucket_publisher/resources/locales/
# 输出：dist/windows/bucket-publisher.exe
#
# 预期调用：
#   podman build -f publisher/containers/windows-builder.Dockerfile \
#     -t bucket-publisher-win .
#   podman run --rm -v "$PWD/dist/windows:/out:z" bucket-publisher-win
#
# 注意：在 PoC 通过之前不要加 FROM；当前文件故意不可构建。
