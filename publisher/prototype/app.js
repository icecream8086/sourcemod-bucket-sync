/* =========================================================================
   Bucket Sync Publisher — prototype application (vanilla JS)
   UI library: Bulma 1.0.4 (CDN) · Icons: Lucide 1.86.0 (CDN)
   Everything here is mock state; no network, no filesystem.
   ========================================================================= */
'use strict';

/* ------------------------------------------------------------------ utils */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const MIB = 1024 * 1024;
const KIB = 1024;
const SINGLE_PUT_LIMIT = 48 * MIB;
const STORAGE = { theme: 'bsp-theme', lang: 'bsp-lang', typeScale: 'bsp-type-scale' };
const THEME_CHOICES = ['system', 'default', 'dark', 'eye-care'];
const TYPE_SCALES = ['compact', 'standard', 'comfortable'];
const TYPE_SCALE_INFO = {
  compact: { ratio: '1.125', body: '15px', micro: '10.5px', lineHeight: '1.55' },
  standard: { ratio: '1.2', body: '15.5px', micro: '10.75px', lineHeight: '1.575' },
  comfortable: { ratio: '1.25', body: '16px', micro: '11px', lineHeight: '1.6' }
};

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function escapeHtml(value) {
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function pseudoSha(seed) {
  let h1 = 0x811c9dc5;
  let h2 = 0x01000193;
  const s = String(seed);
  for (let i = 0; i < s.length; i++) {
    h1 ^= s.charCodeAt(i);
    h1 = Math.imul(h1, 16777619) >>> 0;
    h2 = Math.imul(h2 ^ (h1 >>> 7), 2246822519) >>> 0;
  }
  let x = (h1 ^ h2) >>> 0;
  let out = '';
  while (out.length < 64) {
    x = Math.imul(x ^ (x >>> 13), 1274126177) >>> 0;
    out += x.toString(16).padStart(8, '0');
  }
  return out.slice(0, 64);
}

/* --------------------------------------------------------------------- i18n */

const I18N = {
  'zh-CN': {
    'a11y.skip': '跳到主内容',
    'a11y.sheet.region': '中央内容，可滚动',
    'nav.overview': '总览',
    'nav.entries': '条目',
    'nav.upload': '上传队列',
    'nav.sources': '来源',
    'nav.settings': '设置与导出',
    'theme.aria': '界面主题',
    'theme.system': '跟随系统',
    'theme.default': '浅灰',
    'theme.dark': '深灰',
    'theme.eye': '护眼米黄',
    'theme.short.system': '系统',
    'theme.short.default': '浅灰',
    'theme.short.dark': '深灰',
    'theme.short.eye': '护眼',
    'theme.toast.title': '主题已切换',
    'theme.toast.body': '{name} · 布局与数据保持不变',
    'conn.connected': '已连接',
    'conn.checking': '连接中…',
    'conn.ready': '就绪',
    'rail.pipeline': '发布管线',
    'rail.pipeline.note': '只处理草稿与失败条目；已上传且缓存未变化的条目不会重传。',
    'rail.cache': '对象目录',
    'rail.cache.hit': '命中',
    'rail.cache.note': '缓存优先：不自动 List/HEAD 整个桶。',
    'rail.foot': '离线可读 · 语言包随 exe 内置 · 不上传服务器凭据',
    'view.overview.title': '总览',
    'view.overview.sub': 'OVERVIEW · FIELD OPS',
    'view.overview.lede': '桶、连接、缓存与队列的作业简报。',
    'view.overview.primary': '发布待上传 ({n})',
    'view.overview.secondary': '查看条目',
    'view.entries.title': '映射条目',
    'view.entries.sub': 'ENTRIES · LOCAL MANIFEST',
    'view.entries.lede': '本地 CRUD，字段与 sync_map.toml 完全一致；未完成上传的条目只是草稿。',
    'view.entries.primary': '新增条目',
    'view.entries.secondary': '导出 sync_map.toml',
    'view.upload.title': '上传队列',
    'view.upload.sub': 'UPLOAD · S3 SEMANTICS',
    'view.upload.lede': '单 PUT 与 multipart 的请求数只是信息展示；暂停后已完成分片不丢失。',
    'view.upload.primary': '继续全部',
    'view.upload.secondary': '清理断点',
    'view.upload.pause': '暂停全部',
    'view.sources.title': '发布来源',
    'view.sources.sub': 'SOURCES · LOCAL FIRST',
    'view.sources.lede': '普通文件上传已可用；Folder、tar.zst 与 Workshop/CDN 为同级占位。',
    'view.sources.primary': '从本地文件新增',
    'view.sources.secondary': '',
    'view.settings.title': '设置与导出',
    'view.settings.sub': 'SETTINGS · MANIFEST EXPORT',
    'view.settings.lede': '桶配置、凭据来源、连接探测，以及只上传一个文件的交付方式。',
    'view.settings.primary': '测试连接',
    'view.settings.secondary': '预览导出',
    'overview.gauge.bucket': '当前桶',
    'overview.gauge.bucket.note': 'path-style',
    'overview.gauge.bucket.action': '桶配置',
    'overview.gauge.link': 'S3 连接',
    'overview.gauge.link.note': 'S3 标准 · SHA-256',
    'overview.gauge.link.action': '测试连接',
    'overview.gauge.cache': 'Catalog 缓存',
    'overview.gauge.cache.objects': '个对象',
    'overview.gauge.cache.refreshed': '刷新于',
    'overview.gauge.pending': '待上传',
    'overview.gauge.pending.unit': '条',
    'overview.gauge.pending.drafts': '草稿 {n}',
    'overview.gauge.pending.failed': '失败 {n}',
    'overview.gauge.pending.mode': '单 PUT {single} · 分片 {multi}',
    'overview.gauge.pending.action': '打开队列',
    'overview.quick': '快捷动作',
    'overview.sources': '发布来源',
    'overview.sources.note': 'Local files 为当前可用来源；其余能力同级占位，未启用、不会产生上传或成功提示。',
    'overview.recent': '最近发布',
    'overview.queue': '队列快照',
    'overview.queue.open': '查看上传队列',
    'overview.queue.running': '{n} 个上传中',
    'common.manage': '管理来源',
    'common.close': '关闭',
    'common.cancel': '取消',
    'common.save': '保存',
    'common.edit': '编辑',
    'common.delete': '删除',
    'common.copy': '复制',
    'common.details': '详情',
    'common.hide': '收起',
    'quick.new.title': '新增条目',
    'quick.new.desc': '录入 key/dest，按规则解析默认目标。',
    'quick.publish.title': '发布待上传',
    'quick.publish.desc': '只处理草稿与失败条目；已上传且缓存未变化的跳过。',
    'quick.export.title': '导出 sync_map.toml',
    'quick.export.desc': '生成服务器清单；WinSCP 只需要传这一个文件。',
    'entries.search': '搜索 key、dest 或 sha256',
    'entries.search.aria': '搜索条目',
    'entries.filter.all': '全部',
    'entries.caption': '本地映射条目，字段与 sync_map.toml 一致',
    'entries.th.key': '对象键',
    'entries.th.dest': '服务器路径',
    'entries.th.size': '大小',
    'entries.th.sha': '整文件摘要',
    'entries.th.sync': '启用',
    'entries.th.status': '状态',
    'entries.th.actions': '操作',
    'entries.export': '导出 sync_map.toml',
    'entries.new': '新增条目',
    'entries.note': '修改 key 或 dest 只会标记需要重新导出；旧远端对象与旧本地文件不会被自动删除。',
    'entries.foot': '{shown} / {total} 条 · 待上传 {pending}',
    'entries.table.aria': '映射条目表格，可滚动',
    'entries.count': '结果 {shown}/{total}',
    'entries.empty.title': '没有匹配的条目',
    'entries.empty.body': '调整筛选或搜索，或新增一条本地条目。',
    'entries.empty.reset': '清除筛选',
    'entries.rule.default': '默认目标',
    'entries.rule.dir': '目录',
    'entries.rule.same': '覆盖',
    'entries.rule.rename': '重命名',
    'entries.sub.uploaded': 'catalog hit · 已确认',
    'entries.sub.draft': '未上传',
    'entries.sub.failed': '上次上传失败',
    'entries.sub.disabled': 'sync = false',
    'entries.conflict.title': '{n} 组 dest 冲突',
    'entries.conflict.body': '启用条目指向同一 dest：{dest}。导出被阻止；停用其中一条即可。',
    'entries.conflict.action': '查看冲突',
    'entries.edit.aria': '编辑 {key}',
    'entries.delete.aria': '删除 {key}',
    'entries.copySha.aria': '复制 {key} 的 sha256',
    'entries.sync.aria': '启用或停用 {key}',
    'entries.plan.aria': '{mode}，{parts} 个分片，{req} 次 Class A 请求',
    'form.newTitle': '新增条目',
    'form.editTitle': '编辑条目',
    'form.kicker': 'ENTRY / key · dest',
    'form.key': 'key',
    'form.keyHint': '桶内对象路径；不要写 http:// 或 s3://。',
    'form.dest': 'dest',
    'form.destHint': '省略 -> left4dead2/addons/<basename>；末尾 / 表示目录；否则按文件名重命名。',
    'form.size': '文件大小',
    'form.sha': 'sha256',
    'form.shaHint': '64 位十六进制，可留空；上传前计算并缓存。',
    'form.shaPending': '未计算',
    'form.sync': 'sync',
    'form.syncHint': '停用后保留条目，导出为 sync = false。',
    'form.samples': '示例文件（mock）',
    'form.destPreview': '解析后的 dest',
    'form.rule': '规则',
    'form.duplicate': 'dest 与其他启用条目重复：{dest}。仍可保存，但导出会被阻止。',
    'form.editDirty': '已上传的条目修改 key/dest 后，请重新导出清单；旧对象不会自动删除。',
    'entry.err.keyEmpty': 'key 不能为空。',
    'entry.err.keyUrl': 'key 不能是 URL；请写桶内路径。',
    'entry.err.destEscape': 'dest 不能以 / 开头，也不能包含 .. 或盘符。',
    'entry.err.sha': 'sha256 必须是 64 位十六进制，或留空。',
    'entry.saved': '条目已保存',
    'entry.savedBody': '{key}',
    'delete.title': '删除条目',
    'delete.kicker': 'ENTRY / DELETE',
    'delete.body': '从本地工作区移除该条目。默认不删除桶内对象。',
    'delete.remote': '同时删除桶内对象',
    'delete.remoteHint': '需要二次确认；只在对象存储侧删除，不影响服务器本地文件。',
    'delete.continue': '继续',
    'delete.step2.title': '再次确认',
    'delete.step2.body': '即将删除远端对象 {key}。此操作不可撤销。',
    'delete.step2.confirm': '确认删除远端对象',
    'delete.done': '条目已删除',
    'delete.doneBody': '{key}',
    'delete.doneRemote': '条目与远端对象已删除（mock）',
    'export.title': 'sync_map.toml',
    'export.path': '路径',
    'export.size': '大小',
    'export.entries': '条目',
    'export.sha': '文件 SHA-256',
    'export.readonly': '字段名不翻译',
    'export.open': '导出并复制路径',
    'export.copy': '复制',
    'export.download': '下载',
    'export.hint': '只写入本地工作区；导出为原子写入，失败不会破坏上一版清单。',
    'export.dialogKicker': 'MANIFEST / EXPORT',
    'export.confirm': '确认导出',
    'export.blocked': '导出被阻止',
    'export.blockedBody': '{n} 组启用条目 dest 重复：{dest}。停用其中一条后重试。',
    'export.find': '定位冲突',
    'export.skipNote': '{n} 条未上传条目不会写入清单。',
    'export.done': '已生成 sync_map.toml',
    'export.doneBody': '{n} 条 · {size}',
    'export.copyOk': '已复制 {n} 字节',
    'export.copyFail': '复制失败，请手动选择。',
    'export.mockDownload': '原型：下载已模拟，不写入磁盘。',
    'export.winscp.kicker': 'ONLY ONE FILE',
    'export.winscp.step1': '打开本地导出目录，只取 sync_map.toml。',
    'export.winscp.step2': '用 WinSCP 复制到服务器的 left4dead2/addons/。',
    'export.winscp.step3': '客户端不需要 SSH/SFTP 凭据，也不修改 bucket_sync.toml。',
    'export.winscp.copyAria': '复制目标路径',
    'upload.stat.running': '上传中',
    'upload.stat.paused': '已暂停',
    'upload.stat.failed': '失败',
    'upload.stat.done': '已完成',
    'upload.stat.requests': 'Class A 预估',
    'upload.concurrency': '并发',
    'upload.pauseAll': '全部暂停',
    'upload.resumeAll': '全部继续',
    'upload.note': '分片信息为请求数展示，仅作参考，不会阻止发布。原型进度为模拟数据，不发起真实请求。',
    'upload.mode.single': '单次 PUT',
    'upload.mode.multi': '{n} 分片',
    'upload.req': '{n} 次 Class A',
    'upload.pause': '暂停',
    'upload.resume': '继续',
    'upload.cancel': '取消',
    'upload.retry': '重试',
    'upload.cleanup': '清理断点',
    'upload.remove': '移除记录',
    'upload.retryNote': '只补传缺失分片',
    'upload.keepBreakpoint': '断点已保留',
    'upload.state.uploading': '发送中',
    'upload.state.paused': '已暂停',
    'upload.state.failed': '失败',
    'upload.state.completed': '已完成',
    'upload.state.cancelled': '已取消',
    'upload.state.queued': '排队',
    'upload.eta': '剩余 {v}',
    'upload.speedEta': '{speed} MiB/s · 剩余 {eta}',
    'upload.bytes': '{done} / {total}',
    'upload.pausedParts': '已完成 {done}/{parts} 片 · 断点保留',
    'upload.pausedSingle': '已暂停 · 恢复后重新发送整个对象',
    'upload.failedParts': '失败分片 #{n} · 只补 {m} 片',
    'upload.doneMeta': '已完成 · checksum OK',
    'upload.err.slowdown': '请求被限流；已完成分片保留，稍后重试。',
    'upload.err.detail': 'SlowDown · Reduce your request rate.',
    'upload.toast.paused': '已暂停',
    'upload.toast.pausedBody': '{name}',
    'upload.toast.resumed': '已继续',
    'upload.toast.cancelled': '已取消，断点保留',
    'upload.toast.cleanup': '断点已清理',
    'upload.noBreakpoints': '没有可清理的断点',
    'upload.toast.retried': '已开始重试，只补传缺失分片',
    'upload.toast.retriedBody': '{name}',
    'upload.toast.done': '上传完成',
    'upload.toast.doneBody': '{name} 已确认并通过校验。',
    'upload.empty': '队列为空',
    'upload.queue.aria': '上传队列，可滚动',
    'upload.emptyBody': '所有任务已完成，或尚未创建上传任务。',
    'upload.aria.progress': '{name} 的上传进度',
    'sources.active.title': '当前可用',
    'sources.soon.title': '规划中 · 同级占位',
    'sources.soon.meta': 'NOT ITERATED',
    'sources.soon.note': '占位卡只说明方向：按钮为 aria-disabled，点击只给出“未启用”提示，不写入队列、不产生假进度或假成功。',
    'sources.soon.chip': 'COMING SOON',
    'sources.soon.button': '未启用',
    'sources.soon.toast.title': '未启用',
    'sources.soon.toast.body': '{name} 尚未迭代；本次点击不会写入队列。',
    'sources.roadmap.title': '能力路线',
    'sources.roadmap.cap': '能力',
    'sources.roadmap.state': '状态',
    'sources.roadmap.detail': '设计约束',
    'source.local.name': 'Local files',
    'source.local.desc': '单个 VPK / smx / vmt 等资源文件；计算整文件 SHA-256 后上传。',
    'source.local.meta1': '单次 PUT ≤ 48 MiB',
    'source.local.meta2': 'S3 标准语义',
    'source.local.meta3': '条目写入本地目录',
    'source.local.open': '打开条目',
    'source.folder.name': 'Folder upload',
    'source.folder.desc': '保留相对路径，批量上传整个文件夹。',
    'source.folder.note': '目录扫描、排除规则与逐条确认尚未设计。',
    'source.tar.name': 'tar.zst upload',
    'source.tar.desc': '打包成单个对象，减少 Class A 请求。',
    'source.tar.note': '服务器侧解包与 dest 布局另行设计。',
    'source.steam.name': 'Steam Workshop / CDN',
    'source.steam.desc': '从 Workshop 或 CDN 同步资源。',
    'source.steam.note': '需要元数据、限流与许可策略。',
    'roadmap.state.planned': 'PLANNED',
    'roadmap.state.exploring': 'EXPLORING',
    'roadmap.folder.detail': '相对路径批量扫描；dest 冲突仍需逐条确认。',
    'roadmap.tar.detail': '单对象打包；服务器侧解包与校验另立项。',
    'roadmap.steam.detail': 'Workshop 元数据、CDN 限流与许可策略。',
    'settings.bucket.title': '桶配置',
    'settings.bucket.endpointHint': 'S3 兼容对象存储的 HTTPS endpoint。',
    'settings.bucket.pathOn': '使用 path-style 寻址（s3.host/bucket/key）',
    'settings.bucket.pathHint': 'MinIO / Ceph 等实现通常需要开启；关闭后走 virtual-hosted 风格。',
    'settings.bucket.invalid': 'endpoint 与 bucket 不能为空。',
    'settings.creds.title': '凭据来源',
    'settings.creds.env': '环境变量',
    'settings.creds.dotenv': '.env 文件',
    'settings.creds.dotenvHint': 'exe 同级',
    'settings.creds.maskTitle': '密钥不会进入界面',
    'settings.creds.maskBody': '只显示来源与掩码；secret 不写入 catalog、日志或 sync_map.toml。',
    'settings.creds.reveal': '显示',
    'settings.creds.revealToast': 'secret 永不渲染到界面；只显示来源与掩码。',
    'settings.creds.priority': '环境变量优先于 .env；.env 仅作回退，且为明文，请勿提交或打包。',
    'settings.creds.ak': '访问密钥',
    'settings.creds.sk': '私有密钥',
    'settings.creds.token': '会话令牌',
    'settings.creds.masked': '已掩码',
    'settings.creds.notSet': '未设置',
    'settings.creds.envFile': '文件路径',
    'settings.creds.source': '来源',
    'settings.strategy.title': '上传策略',
    'settings.strategy.threshold': '单 PUT 阈值',
    'settings.strategy.thresholdHint': '≤ 48 MiB 单次 PutObject；超过才创建 multipart。',
    'settings.strategy.part': '分片大小',
    'settings.strategy.partHint': '下限 16 MiB；超过 10,000 片会自动增大。',
    'settings.strategy.checksum': '完整性',
    'settings.strategy.checksumBody': '上传前计算整文件 SHA-256；multipart 逐片带 SHA-256，composite 仅作传输校验记录。',
    'settings.strategy.partToast': '后续上传使用 {n} MiB 分片；运行中的任务保持原计划。',
    'settings.concurrencyToast': '并发上限为 {n}。',
    'settings.tools.title': '原型工具',
    'settings.tools.body': '所有数据保存在内存中，刷新页面即复位；此按钮只重置演示状态，不触达磁盘或网络。',
    'settings.tools.reset': '重置演示数据',
    'settings.typescale.label': '字号比例（仅原型）',
    'settings.typescale.aria': '字号比例（原型）',
    'settings.typescale.note': '正文 {body} · 最小 {micro} · 行高 {lh} · Standard 为默认档。',
    'probe.running': '正在探测…',
    'probe.done': '探测完成',
    'probe.step.connect': '连接 endpoint',
    'probe.step.auth': '读取凭据并签名',
    'probe.step.features': '确认 S3 能力',
    'probe.endpoint': 'endpoint',
    'probe.bucket': 'bucket',
    'probe.region': 'region',
    'probe.latency': '延迟',
    'probe.caps': '能力',
    'probe.cap.s3': 'S3 standard',
    'probe.cap.checksum': 'SHA-256',
    'probe.cap.multipart': 'multipart',
    'probe.toast.title': '连接正常',
    'probe.toast.body': '{bucket} · {latency} ms',
    'probe.invalid.title': '配置不完整',
    'probe.invalid.body': 'endpoint 与 bucket 不能为空。',
    'probe.busy': '正在测试连接…',
    'margin.plate': 'KEY MAP',
    'margin.plate.caption': '示意图：条目 A–C 为占位坐标，不代表真实地理数据。',
    'margin.cache': 'Catalog 缓存',
    'margin.cache.hit': '命中率',
    'margin.cache.objects': '对象',
    'margin.cache.refreshed': '最近刷新',
    'margin.cache.lastRemote': '最近远端调用',
    'margin.cache.action': '刷新远端状态',
    'margin.cache.note': '只刷新选中对象或当前页；不会自动 List 整个桶。',
    'margin.cache.toast': '远端状态已刷新（mock）',
    'margin.notes': '作业备注',
    'margin.note1': 'dest 省略时落到 left4dead2/addons/<basename>；以 / 结尾表示目录，否则为重命名。',
    'margin.note2': '停用条目不参与发布，但导出时保留 sync = false。',
    'margin.note3': '同一 dest 的两个启用条目会阻止导出，先停用其中一条。',
    'statusbar.cache': 'catalog {n} 对象 · {hit}% 命中',
    'status.draft': '草稿',
    'status.uploaded': '已上传',
    'status.failed': '失败',
    'status.disabled': '已停用',
    'status.uploading': '上传中',
    'status.paused': '已暂停',
    'status.completed': '已完成',
    'status.cancelled': '已取消',
    'reset.title': '重置演示数据',
    'reset.kicker': 'PROTOTYPE / RESET',
    'reset.body': '将条目、队列和探测结果恢复为初始 mock 数据。主题与语言保持不变。',
    'reset.confirm': '重置',
    'reset.done': '演示数据已重置',
    'toast.close': '关闭通知'
  },

  'en-US': {
    'a11y.skip': 'Skip to content',
    'a11y.sheet.region': 'Sheet content, scrollable',
    'nav.overview': 'Overview',
    'nav.entries': 'Entries',
    'nav.upload': 'Upload queue',
    'nav.sources': 'Sources',
    'nav.settings': 'Settings & export',
    'theme.aria': 'Interface theme',
    'theme.system': 'Follow system',
    'theme.default': 'Light grey',
    'theme.dark': 'Dark grey',
    'theme.eye': 'Eye-care',
    'theme.short.system': 'System',
    'theme.short.default': 'Light',
    'theme.short.dark': 'Dark',
    'theme.short.eye': 'Eye-care',
    'theme.toast.title': 'Theme changed',
    'theme.toast.body': '{name} · layout and data unchanged',
    'conn.connected': 'CONNECTED',
    'conn.checking': 'CONNECTING…',
    'conn.ready': 'READY',
    'rail.pipeline': 'Release pipeline',
    'rail.pipeline.note': 'Drafts and failed entries only; uploaded entries with an unchanged cache are skipped.',
    'rail.cache': 'Object catalog',
    'rail.cache.hit': 'hit',
    'rail.cache.note': 'Cache first: never List/HEAD the whole bucket automatically.',
    'rail.foot': 'Readable offline · language pack ships in the exe · no server credentials.',
    'view.overview.title': 'Overview',
    'view.overview.sub': 'OVERVIEW · FIELD OPS',
    'view.overview.lede': 'A field brief on bucket, link, cache and queue.',
    'view.overview.primary': 'Publish pending ({n})',
    'view.overview.secondary': 'Open entries',
    'view.entries.title': 'Manifest entries',
    'view.entries.sub': 'ENTRIES · LOCAL MANIFEST',
    'view.entries.lede': 'Local CRUD whose fields match sync_map.toml exactly; unfinished uploads stay drafts.',
    'view.entries.primary': 'New entry',
    'view.entries.secondary': 'Export sync_map.toml',
    'view.upload.title': 'Upload queue',
    'view.upload.sub': 'UPLOAD · S3 SEMANTICS',
    'view.upload.lede': 'Part counts and request estimates are informational only; pausing never loses confirmed parts.',
    'view.upload.primary': 'Resume all',
    'view.upload.secondary': 'Clear breakpoints',
    'view.upload.pause': 'Pause all',
    'view.sources.title': 'Sources',
    'view.sources.sub': 'SOURCES · LOCAL FIRST',
    'view.sources.lede': 'Plain file upload is live; Folder, tar.zst and Workshop/CDN sit at the same level as placeholders.',
    'view.sources.primary': 'Add local file',
    'view.sources.secondary': '',
    'view.settings.title': 'Settings & export',
    'view.settings.sub': 'SETTINGS · MANIFEST EXPORT',
    'view.settings.lede': 'Bucket config, credential source, capability probe and a one-file hand-off.',
    'view.settings.primary': 'Test connection',
    'view.settings.secondary': 'Preview export',
    'overview.gauge.bucket': 'Bucket',
    'overview.gauge.bucket.note': 'path-style',
    'overview.gauge.bucket.action': 'Bucket settings',
    'overview.gauge.link': 'S3 link',
    'overview.gauge.link.note': 'S3 standard · SHA-256',
    'overview.gauge.link.action': 'Test connection',
    'overview.gauge.cache': 'Catalog cache',
    'overview.gauge.cache.objects': 'objects',
    'overview.gauge.cache.refreshed': 'refreshed',
    'overview.gauge.pending': 'Pending',
    'overview.gauge.pending.unit': 'entries',
    'overview.gauge.pending.drafts': '{n} drafts',
    'overview.gauge.pending.failed': '{n} failed',
    'overview.gauge.pending.mode': '{single} single PUT · {multi} multipart',
    'overview.gauge.pending.action': 'Open queue',
    'overview.quick': 'Quick actions',
    'overview.sources': 'Release sources',
    'overview.sources.note': 'Local files is the available source today; the others are placeholders and never fake an upload.',
    'overview.recent': 'Recent releases',
    'overview.queue': 'Queue snapshot',
    'overview.queue.open': 'Open upload queue',
    'overview.queue.running': '{n} running',
    'common.manage': 'Manage sources',
    'common.close': 'Close',
    'common.cancel': 'Cancel',
    'common.save': 'Save',
    'common.edit': 'Edit',
    'common.delete': 'Delete',
    'common.copy': 'Copy',
    'common.details': 'Details',
    'common.hide': 'Hide',
    'quick.new.title': 'New entry',
    'quick.new.desc': 'Type key/dest; the default target is resolved for you.',
    'quick.publish.title': 'Publish pending',
    'quick.publish.desc': 'Drafts and failed entries only; unchanged cache entries are skipped.',
    'quick.export.title': 'Export sync_map.toml',
    'quick.export.desc': 'Build the server manifest; WinSCP carries this one file.',
    'entries.search': 'Search key, dest or sha256',
    'entries.search.aria': 'Search entries',
    'entries.filter.all': 'All',
    'entries.caption': 'Local manifest entries; fields match sync_map.toml',
    'entries.th.key': 'object key',
    'entries.th.dest': 'server path',
    'entries.th.size': 'Size',
    'entries.th.sha': 'full-file digest',
    'entries.th.sync': 'on',
    'entries.th.status': 'Status',
    'entries.th.actions': 'Actions',
    'entries.export': 'Export sync_map.toml',
    'entries.new': 'New entry',
    'entries.note': 'Editing key or dest only flags a re-export; the old remote object and old local file are never deleted automatically.',
    'entries.foot': '{shown} / {total} entries · {pending} pending',
    'entries.table.aria': 'Manifest entries table, scrollable',
    'entries.count': 'Showing {shown}/{total}',
    'entries.empty.title': 'No matching entries',
    'entries.empty.body': 'Adjust the filters or search, or add a local entry.',
    'entries.empty.reset': 'Clear filters',
    'entries.rule.default': 'default',
    'entries.rule.dir': 'directory',
    'entries.rule.same': 'overwrite',
    'entries.rule.rename': 'rename',
    'entries.sub.uploaded': 'catalog hit · confirmed',
    'entries.sub.draft': 'not uploaded',
    'entries.sub.failed': 'last upload failed',
    'entries.sub.disabled': 'sync = false',
    'entries.conflict.title': '{n} dest conflict(s)',
    'entries.conflict.body': 'Enabled entries resolve to the same dest: {dest}. Export is blocked until one is disabled.',
    'entries.conflict.action': 'Show conflicts',
    'entries.edit.aria': 'Edit {key}',
    'entries.delete.aria': 'Delete {key}',
    'entries.copySha.aria': 'Copy sha256 of {key}',
    'entries.sync.aria': 'Enable or disable {key}',
    'entries.plan.aria': '{mode}, {parts} parts, {req} Class A requests',
    'form.newTitle': 'New entry',
    'form.editTitle': 'Edit entry',
    'form.kicker': 'ENTRY / key · dest',
    'form.key': 'key',
    'form.keyHint': 'Raw object key; never write http:// or s3:// here.',
    'form.dest': 'dest',
    'form.destHint': 'Omitted -> left4dead2/addons/<basename>; trailing / means directory; otherwise rename.',
    'form.size': 'File size',
    'form.sha': 'sha256',
    'form.shaHint': '64 hex chars, optional; computed and cached before upload.',
    'form.shaPending': 'not hashed',
    'form.sync': 'sync',
    'form.syncHint': 'Disabling keeps the entry and exports sync = false.',
    'form.samples': 'Sample files (mock)',
    'form.destPreview': 'Resolved dest',
    'form.rule': 'rule',
    'form.duplicate': 'dest duplicates another enabled entry: {dest}. Saving is allowed, export stays blocked.',
    'form.editDirty': 'Changing key/dest on an uploaded entry requires a re-export; old objects are not deleted.',
    'entry.err.keyEmpty': 'key must not be empty.',
    'entry.err.keyUrl': 'key must be a bucket path, not a URL.',
    'entry.err.destEscape': 'dest must not start with / or contain .. or a drive letter.',
    'entry.err.sha': 'sha256 must be 64 hex characters, or empty.',
    'entry.saved': 'Entry saved',
    'entry.savedBody': '{key}',
    'delete.title': 'Delete entry',
    'delete.kicker': 'ENTRY / DELETE',
    'delete.body': 'Remove the entry from the local workspace. Bucket objects are kept by default.',
    'delete.remote': 'Also delete the bucket object',
    'delete.remoteHint': 'Requires a second confirmation; only the object store is touched.',
    'delete.continue': 'Continue',
    'delete.step2.title': 'Confirm again',
    'delete.step2.body': 'The remote object {key} will be deleted. This cannot be undone.',
    'delete.step2.confirm': 'Delete remote object',
    'delete.done': 'Entry deleted',
    'delete.doneBody': '{key}',
    'delete.doneRemote': 'Entry and remote object deleted (mock)',
    'export.title': 'sync_map.toml',
    'export.path': 'Path',
    'export.size': 'Size',
    'export.entries': 'Entries',
    'export.sha': 'File SHA-256',
    'export.readonly': 'field names are not localised',
    'export.open': 'Export & copy path',
    'export.copy': 'Copy',
    'export.download': 'Download',
    'export.hint': 'Writes to the local workspace only; atomic write keeps the previous manifest intact.',
    'export.dialogKicker': 'MANIFEST / EXPORT',
    'export.confirm': 'Export',
    'export.blocked': 'Export blocked',
    'export.blockedBody': '{n} enabled entries share a dest: {dest}. Disable one and retry.',
    'export.find': 'Locate conflict',
    'export.skipNote': '{n} unuploaded entries stay out of the manifest.',
    'export.done': 'sync_map.toml written',
    'export.doneBody': '{n} entries · {size}',
    'export.copyOk': 'Copied {n} bytes',
    'export.copyFail': 'Copy failed; select manually.',
    'export.mockDownload': 'Prototype: download simulated, nothing written.',
    'export.winscp.kicker': 'ONLY ONE FILE',
    'export.winscp.step1': 'Open the local export folder and take only sync_map.toml.',
    'export.winscp.step2': 'Copy it to the server with WinSCP at left4dead2/addons/.',
    'export.winscp.step3': 'No SSH/SFTP credentials are needed, and bucket_sync.toml is untouched.',
    'export.winscp.copyAria': 'Copy target path',
    'upload.stat.running': 'Uploading',
    'upload.stat.paused': 'Paused',
    'upload.stat.failed': 'Failed',
    'upload.stat.done': 'Completed',
    'upload.stat.requests': 'Class A est.',
    'upload.concurrency': 'Concurrency',
    'upload.pauseAll': 'Pause all',
    'upload.resumeAll': 'Resume all',
    'upload.note': 'Part counts and request estimates are informational and never block a publish. Prototype progress is simulated; no real requests are made.',
    'upload.mode.single': 'Single PUT',
    'upload.mode.multi': '{n} parts',
    'upload.req': '{n} Class A',
    'upload.pause': 'Pause',
    'upload.resume': 'Resume',
    'upload.cancel': 'Cancel',
    'upload.retry': 'Retry',
    'upload.cleanup': 'Clear breakpoint',
    'upload.remove': 'Remove record',
    'upload.retryNote': 'only missing parts',
    'upload.keepBreakpoint': 'breakpoint kept',
    'upload.state.uploading': 'SENDING',
    'upload.state.paused': 'PAUSED',
    'upload.state.failed': 'FAILED',
    'upload.state.completed': 'VERIFIED',
    'upload.state.cancelled': 'CANCELLED',
    'upload.state.queued': 'QUEUED',
    'upload.eta': 'ETA {v}',
    'upload.speedEta': '{speed} MiB/s · ETA {eta}',
    'upload.bytes': '{done} / {total}',
    'upload.pausedParts': '{done}/{parts} parts confirmed · breakpoint kept',
    'upload.pausedSingle': 'Paused · resume resends the whole object',
    'upload.failedParts': 'Failed part #{n} · {m} parts missing',
    'upload.doneMeta': 'Completed · checksum OK',
    'upload.err.slowdown': 'Request rate limited. Confirmed parts are kept; retry later.',
    'upload.err.detail': 'SlowDown · Reduce your request rate.',
    'upload.toast.paused': 'Upload paused',
    'upload.toast.pausedBody': '{name}',
    'upload.toast.resumed': 'Upload resumed',
    'upload.toast.cancelled': 'Cancelled; breakpoint kept',
    'upload.toast.cleanup': 'Breakpoint cleared',
    'upload.noBreakpoints': 'No breakpoints to clear',
    'upload.toast.retried': 'Retry started; only missing parts are sent',
    'upload.toast.retriedBody': '{name}',
    'upload.toast.done': 'Upload complete',
    'upload.toast.doneBody': '{name} confirmed and verified.',
    'upload.empty': 'Queue is empty',
    'upload.queue.aria': 'Upload queue, scrollable',
    'upload.emptyBody': 'All tasks are finished, or no upload has been created.',
    'upload.aria.progress': 'Upload progress for {name}',
    'sources.active.title': 'Available now',
    'sources.soon.title': 'Planned · same level',
    'sources.soon.meta': 'NOT ITERATED',
    'sources.soon.note': 'Placeholder cards only show direction: buttons are aria-disabled, clicks explain “not enabled”, and nothing enters the queue or fakes progress.',
    'sources.soon.chip': 'COMING SOON',
    'sources.soon.button': 'Not enabled',
    'sources.soon.toast.title': 'Not enabled',
    'sources.soon.toast.body': '{name} is not iterated yet; this click wrote nothing to the queue.',
    'sources.roadmap.title': 'Capability roadmap',
    'sources.roadmap.cap': 'Capability',
    'sources.roadmap.state': 'State',
    'sources.roadmap.detail': 'Design constraint',
    'source.local.name': 'Local files',
    'source.local.desc': 'A single VPK / smx / vmt asset; whole-file SHA-256 before upload.',
    'source.local.meta1': 'single PUT ≤ 48 MiB',
    'source.local.meta2': 'S3 standard semantics',
    'source.local.meta3': 'entry stays local',
    'source.local.open': 'Open entries',
    'source.folder.name': 'Folder upload',
    'source.folder.desc': 'Keep relative paths and upload a whole directory.',
    'source.folder.note': 'Scanning, excludes and per-entry confirmation are not designed yet.',
    'source.tar.name': 'tar.zst upload',
    'source.tar.desc': 'Pack into one object to cut Class A requests.',
    'source.tar.note': 'Server-side unpacking and dest layout are still open.',
    'source.steam.name': 'Steam Workshop / CDN',
    'source.steam.desc': 'Sync assets from Workshop or a CDN.',
    'source.steam.note': 'Needs metadata, rate limits and licensing policy.',
    'roadmap.state.planned': 'PLANNED',
    'roadmap.state.exploring': 'EXPLORING',
    'roadmap.folder.detail': 'Bulk relative-path scan; dest conflicts stay per-entry.',
    'roadmap.tar.detail': 'Single-object packing; server unpacking is its own task.',
    'roadmap.steam.detail': 'Workshop metadata, CDN rate limits, licensing.',
    'settings.bucket.title': 'Bucket configuration',
    'settings.bucket.endpointHint': 'HTTPS endpoint of the S3-compatible object store.',
    'settings.bucket.pathOn': 'Use path-style addressing (s3.host/bucket/key)',
    'settings.bucket.pathHint': 'MinIO / Ceph usually need this; turning it off uses virtual-hosted style.',
    'settings.bucket.invalid': 'endpoint and bucket are required.',
    'settings.creds.title': 'Credential source',
    'settings.creds.env': 'Environment',
    'settings.creds.dotenv': '.env file',
    'settings.creds.dotenvHint': 'next to exe',
    'settings.creds.maskTitle': 'Secrets never enter the UI',
    'settings.creds.maskBody': 'Only the source and a mask are shown; secrets never reach the catalog, logs or sync_map.toml.',
    'settings.creds.reveal': 'Reveal',
    'settings.creds.revealToast': 'Secrets are never rendered; only source and mask are shown.',
    'settings.creds.priority': 'Environment wins over .env; .env is a plaintext fallback and is never committed or packaged.',
    'settings.creds.ak': 'access key',
    'settings.creds.sk': 'secret key',
    'settings.creds.token': 'session token',
    'settings.creds.masked': 'masked',
    'settings.creds.notSet': 'not set',
    'settings.creds.envFile': 'path',
    'settings.creds.source': 'source',
    'settings.strategy.title': 'Upload strategy',
    'settings.strategy.threshold': 'Single PUT threshold',
    'settings.strategy.thresholdHint': 'One PutObject up to 48 MiB; multipart only above that.',
    'settings.strategy.part': 'Part size',
    'settings.strategy.partHint': '16 MiB floor; grows automatically above 10,000 parts.',
    'settings.strategy.checksum': 'Integrity',
    'settings.strategy.checksumBody': 'Whole-file SHA-256 before upload; multipart sends SHA-256 per part and records the composite as transport-only.',
    'settings.strategy.partToast': 'Future uploads use {n} MiB parts; running tasks keep their plan.',
    'settings.concurrencyToast': 'Concurrency limit set to {n}.',
    'settings.tools.title': 'Prototype tools',
    'settings.tools.body': 'Everything lives in memory; a refresh resets it. This only resets the demo state — no disk or network access.',
    'settings.tools.reset': 'Reset demo data',
    'settings.typescale.label': 'Type scale (prototype)',
    'settings.typescale.aria': 'Type scale (prototype)',
    'settings.typescale.note': 'Body {body} · min {micro} · line-height {lh}. Standard is the default.',
    'probe.running': 'Probing…',
    'probe.done': 'Probe complete',
    'probe.step.connect': 'dial endpoint',
    'probe.step.auth': 'read credentials & sign',
    'probe.step.features': 'confirm S3 capabilities',
    'probe.endpoint': 'endpoint',
    'probe.bucket': 'bucket',
    'probe.region': 'region',
    'probe.latency': 'latency',
    'probe.caps': 'Caps',
    'probe.cap.s3': 'S3 standard',
    'probe.cap.checksum': 'SHA-256',
    'probe.cap.multipart': 'multipart',
    'probe.toast.title': 'Connection healthy',
    'probe.toast.body': '{bucket} · {latency} ms',
    'probe.invalid.title': 'Configuration incomplete',
    'probe.invalid.body': 'endpoint and bucket are required.',
    'probe.busy': 'Testing connection…',
    'margin.plate': 'KEY MAP',
    'margin.plate.caption': 'Schematic: pins A–C are placeholders, not real geography.',
    'margin.cache': 'Catalog cache',
    'margin.cache.hit': 'Hit rate',
    'margin.cache.objects': 'Objects',
    'margin.cache.refreshed': 'Last refresh',
    'margin.cache.lastRemote': 'Last remote call',
    'margin.cache.action': 'Refresh remote state',
    'margin.cache.note': 'Refreshes the selected object or page only; never Lists the whole bucket.',
    'margin.cache.toast': 'Remote state refreshed (mock)',
    'margin.notes': 'Field notes',
    'margin.note1': 'Omitted dest falls back to left4dead2/addons/<basename>; trailing / means directory, otherwise rename.',
    'margin.note2': 'Disabled entries never publish but are exported with sync = false.',
    'margin.note3': 'Two enabled entries with the same dest block export; disable one first.',
    'statusbar.cache': 'catalog {n} objects · {hit}% hit',
    'status.draft': 'Draft',
    'status.uploaded': 'Uploaded',
    'status.failed': 'Failed',
    'status.disabled': 'Disabled',
    'status.uploading': 'Uploading',
    'status.paused': 'Paused',
    'status.completed': 'Completed',
    'status.cancelled': 'Cancelled',
    'reset.title': 'Reset demo data',
    'reset.kicker': 'PROTOTYPE / RESET',
    'reset.body': 'Restore entries, queue and probe results to the initial mock data. Theme and language are kept.',
    'reset.confirm': 'Reset',
    'reset.done': 'Demo data reset',
    'toast.close': 'Dismiss notification'
  }
};

function dict() { return I18N[state.lang] || I18N['zh-CN']; }

function t(key, vars) {
  const d = dict();
  let value = Object.prototype.hasOwnProperty.call(d, key) ? d[key] : I18N['zh-CN'][key];
  if (value == null) value = key;
  if (vars) {
    Object.keys(vars).forEach((k) => {
      value = value.replace(new RegExp('\\{' + k + '\\}', 'g'), String(vars[k]));
    });
  }
  return value;
}

function locale() { return state.lang === 'en-US' ? 'en-US' : 'zh-CN'; }

function fmtInt(n) { return new Intl.NumberFormat(locale()).format(n); }

function fmtNum(n, digits = 1) {
  return new Intl.NumberFormat(locale(), {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits
  }).format(n);
}

function fmtBytes(bytes) {
  const b = Number(bytes) || 0;
  if (b <= 0) return '0 B';
  if (b < KIB) return fmtInt(b) + ' B';
  if (b < MIB) return fmtNum(b / KIB, 1) + ' KiB';
  return fmtNum(b / MIB, 1) + ' MiB';
}

function fmtKB(bytes) { return fmtNum(Math.max(bytes / 1024, 0.1), 1) + ' KB'; }

function fmtTime(ts) {
  try {
    return new Intl.DateTimeFormat(locale(), { hour: '2-digit', minute: '2-digit', hour12: false }).format(new Date(ts));
  } catch (e) { return '--:--'; }
}

function fmtAgo(ts) {
  const minutes = Math.max(0, Math.round((Date.now() - ts) / 60000));
  if (minutes < 1) return t('margin.cache.justNow') === 'margin.cache.justNow'
    ? (state.lang === 'en-US' ? 'just now' : '刚刚')
    : t('margin.cache.justNow');
  if (minutes < 60) return state.lang === 'en-US' ? minutes + ' min ago' : minutes + ' 分钟前';
  const hours = Math.round(minutes / 60);
  return state.lang === 'en-US' ? hours + ' h ago' : hours + ' 小时前';
}

function fmtEta(seconds) {
  if (!isFinite(seconds) || seconds <= 0) return '—';
  if (seconds < 90) return Math.ceil(seconds) + 's';
  const m = Math.floor(seconds / 60);
  const s = Math.round(seconds % 60);
  return m + 'm ' + s + 's';
}

function shortcut(key) {
  const name = String(key || '').split('/').pop() || key;
  return name;
}

function shortSha(sha, head = 8, tail = 4) {
  if (!sha) return '—';
  if (sha.length <= head + tail + 1) return sha;
  return sha.slice(0, head) + '…' + sha.slice(-tail);
}

/* -------------------------------------------------------------------- theme */

function readThemeChoice() {
  let choice = 'system';
  try { choice = localStorage.getItem(STORAGE.theme) || 'system'; } catch (e) {}
  return THEME_CHOICES.includes(choice) ? choice : 'system';
}

function systemPrefersDark() {
  try { return window.matchMedia('(prefers-color-scheme: dark)').matches; } catch (e) { return false; }
}

function resolveTheme(choice) {
  if (choice === 'system') return systemPrefersDark() ? 'dark' : 'default';
  return choice;
}

function themeName(choice, resolved) {
  const map = {
    system: 'theme.short.system',
    default: 'theme.short.default',
    dark: 'theme.short.dark',
    'eye-care': 'theme.short.eye'
  };
  if (choice === 'system') return t(map.system) + ' · ' + t(map[resolved] || 'theme.short.dark');
  return t(map[choice] || 'theme.short.system');
}

function applyTheme(choice, opts) {
  const options = opts || {};
  const normalized = THEME_CHOICES.includes(choice) ? choice : 'system';
  state.themeChoice = normalized;
  const resolved = resolveTheme(normalized);
  document.documentElement.setAttribute('data-theme', resolved);
  document.documentElement.setAttribute('data-theme-choice', normalized);
  try { localStorage.setItem(STORAGE.theme, normalized); } catch (e) {}
  syncThemeUI();
  if (options.notify) {
    showToast('info', t('theme.toast.title'), t('theme.toast.body', { name: themeName(normalized, resolved) }));
  }
  closeThemeMenu();
}

function syncThemeUI() {
  const choice = state.themeChoice || 'system';
  const resolved = resolveTheme(choice);
  $$('.theme-option').forEach((btn) => {
    btn.setAttribute('aria-checked', String(btn.dataset.themeChoice === choice));
  });
  const label = $('[data-bind="theme-label"]');
  if (label) label.textContent = themeName(choice, resolved);
  const trigger = $('#theme-btn');
  if (trigger) trigger.setAttribute('title', t('theme.aria') + ' · ' + themeName(choice, resolved));
}

function openThemeMenu() {
  const dd = $('#theme-dropdown');
  if (!dd) return;
  dd.classList.add('is-active');
  const btn = $('#theme-btn');
  if (btn) btn.setAttribute('aria-expanded', 'true');
  const checked = dd.querySelector('[aria-checked="true"]');
  if (checked) setTimeout(() => checked.focus(), 20);
}

function closeThemeMenu() {
  const dd = $('#theme-dropdown');
  if (!dd || !dd.classList.contains('is-active')) return;
  dd.classList.remove('is-active');
  const btn = $('#theme-btn');
  if (btn) btn.setAttribute('aria-expanded', 'false');
}

function toggleThemeMenu() {
  const dd = $('#theme-dropdown');
  if (!dd) return;
  if (dd.classList.contains('is-active')) {
    closeThemeMenu();
  } else {
    openThemeMenu();
  }
}

/* ------------------------------------------------------------ type scale */

function readTypeScale() {
  let value = 'standard';
  try { value = localStorage.getItem(STORAGE.typeScale) || 'standard'; } catch (e) {}
  return TYPE_SCALES.includes(value) ? value : 'standard';
}

function typeScaleName(choice) {
  const info = TYPE_SCALE_INFO[choice] || TYPE_SCALE_INFO.standard;
  const label = choice === 'compact' ? 'Compact' : choice === 'comfortable' ? 'Comfortable' : 'Standard';
  return label + ' · ' + info.ratio;
}

function applyTypeScale(choice) {
  const value = TYPE_SCALES.includes(choice) ? choice : 'standard';
  state.typeScale = value;
  document.documentElement.setAttribute('data-type-scale', value);
  try { localStorage.setItem(STORAGE.typeScale, value); } catch (e) {}
  syncTypeScaleUI();
}

function syncTypeScaleUI() {
  const choice = state.typeScale || 'standard';
  $$('button[data-type-scale]').forEach((btn) => {
    const on = btn.dataset.typeScale === choice;
    btn.classList.toggle('is-dark', on);
    btn.setAttribute('aria-pressed', String(on));
  });
  const readout = $('#type-scale-readout');
  if (readout) readout.textContent = typeScaleName(choice);
  const note = $('#type-scale-note');
  if (note) {
    const info = TYPE_SCALE_INFO[choice] || TYPE_SCALE_INFO.standard;
    note.textContent = t('settings.typescale.note', {
      body: info.body,
      micro: info.micro,
      lh: info.lineHeight
    });
  }
}


/* --------------------------------------------------------------------- mock */

const SAMPLES = [
  { key: 'maps/dead_air_mall_remake.vpk', size: 95_789_056 },
  { key: 'materials/fx/water_caustics.vmt', size: 1_310_720 },
  { key: 'maps/cold_stream_v2.vpk', size: 96_468_992 }
];

const SOURCES = [
  {
    id: 'local', icon: 'file', active: true,
    nameKey: 'source.local.name', descKey: 'source.local.desc',
    metaKeys: ['source.local.meta1', 'source.local.meta2', 'source.local.meta3'],
    noteKey: 'source.local.note'
  },
  {
    id: 'folder', icon: 'folder', soon: true,
    nameKey: 'source.folder.name', descKey: 'source.folder.desc',
    noteKey: 'source.folder.note'
  },
  {
    id: 'tar', icon: 'archive', soon: true,
    nameKey: 'source.tar.name', descKey: 'source.tar.desc',
    noteKey: 'source.tar.note'
  },
  {
    id: 'steam', icon: 'link-2', soon: true,
    nameKey: 'source.steam.name', descKey: 'source.steam.desc',
    noteKey: 'source.steam.note'
  }
];

const ROADMAP = [
  { id: 'folder', state: 'planned', detailKey: 'roadmap.folder.detail' },
  { id: 'tar', state: 'planned', detailKey: 'roadmap.tar.detail' },
  { id: 'steam', state: 'exploring', detailKey: 'roadmap.steam.detail' }
];

const VIEWS = {
  overview: {
    no: '01', code: 'OVERVIEW',
    titleKey: 'view.overview.title', subKey: 'view.overview.sub', ledeKey: 'view.overview.lede',
    actions() {
      return [
        {
          action: 'goto-upload', icon: 'upload', variant: 'primary',
          label: t('view.overview.primary', { n: pendingEntries().length })
        },
        { action: 'goto-entries', icon: 'rows-3', variant: 'ghost', label: t('view.overview.secondary') }
      ];
    }
  },
  entries: {
    no: '02', code: 'ENTRIES',
    titleKey: 'view.entries.title', subKey: 'view.entries.sub', ledeKey: 'view.entries.lede',
    actions() {
      return [
        { action: 'export', icon: 'download', variant: 'ghost', label: t('view.entries.secondary') },
        { action: 'entry-new', icon: 'plus', variant: 'primary', label: t('view.entries.primary') }
      ];
    }
  },
  upload: {
    no: '03', code: 'QUEUE',
    titleKey: 'view.upload.title', subKey: 'view.upload.sub', ledeKey: 'view.upload.lede',
    actions() {
      return [
        { action: 'clear-breakpoints', icon: 'trash-2', variant: 'ghost', label: t('view.upload.secondary') },
        { action: 'pause-all', icon: 'pause', variant: 'ghost', label: t('view.upload.pause') },
        { action: 'resume-all', icon: 'play', variant: 'primary', label: t('view.upload.primary') }
      ];
    }
  },
  sources: {
    no: '04', code: 'SOURCES',
    titleKey: 'view.sources.title', subKey: 'view.sources.sub', ledeKey: 'view.sources.lede',
    actions() {
      return [
        { action: 'entry-new', icon: 'plus', variant: 'primary', label: t('view.sources.primary') }
      ];
    }
  },
  settings: {
    no: '05', code: 'SETTINGS',
    titleKey: 'view.settings.title', subKey: 'view.settings.sub', ledeKey: 'view.settings.lede',
    actions() {
      return [
        { action: 'open-export', icon: 'download', variant: 'ghost', label: t('view.settings.secondary') },
        { action: 'test-connection', icon: 'shield-check', variant: 'primary', label: t('view.settings.primary') }
      ];
    }
  }
};

/* -------------------------------------------------------------------- state */

let state = null;
let themeMedia = null;
let lastFocus = null;
let uploadTimer = null;

function createState() {
  const now = Date.now();
  const entry = (id, key, dest, size, sha, sync, status, prevStatus) => ({
    id, key, dest, size,
    sha: sha == null ? pseudoSha(id + key + size) : sha,
    sync, status,
    prevStatus: prevStatus || (status === 'uploaded' ? 'uploaded' : 'draft')
  });

  const entries = [
    entry('e1', 'maps/dead_air_mall_remake.vpk', 'left4dead2/addons/', 91_357_184, null, true, 'uploaded'),
    entry('e2', 'maps/zombie_city_v3.vpk', '', 250_675_200, null, true, 'draft'),
    entry('e3', 'materials/fx/water_caustics.vmt', 'left4dead2/materials/', 1_258_291, null, true, 'uploaded'),
    entry('e4', 'maps/safe_room_plus.vpk', 'left4dead2/addons/safe_room_plus.vpk', 132_120_576, null, true, 'uploaded'),
    entry('e5', 'maps/safe_room_plus_v2.vpk', 'left4dead2/addons/safe_room_plus.vpk', 133_169_152, null, true, 'draft'),
    entry('e6', 'maps/legacy_campaign_beta.vpk', 'left4dead2/addons/legacy_beta.vpk', 78_643_200, '', false, 'disabled', 'draft'),
    entry('e7', 'addons/sourcemod/plugins/l4d2_autohelp.smx', 'left4dead2/addons/sourcemod/plugins/', 412_672, null, true, 'failed'),
    entry('e8', 'maps/cold_stream_v2.vpk', 'left4dead2/addons/renamed_coldstream.vpk', 96_468_992, null, true, 'draft'),
    entry('e9', 'maps/salt_marsh_remake.vpk', '', 314_572_800, null, true, 'failed')
  ];

  const tasks = [
    {
      id: 'u1', entryId: 'e2', size: 250_675_200, partMiB: 48,
      progress: 0.62, status: 'uploading', speedMiB: 11.4, startedAt: now - 6 * 60000
    },
    {
      id: 'u2', entryId: 'e8', size: 96_468_992, partMiB: 48,
      progress: 0.34, status: 'uploading', speedMiB: 6.8, startedAt: now - 2 * 60000
    },
    {
      id: 'u3', entryId: 'e3', size: 1_258_291, partMiB: 48,
      progress: 0.78, status: 'paused', speedMiB: 2.1, startedAt: now - 11 * 60000
    },
    {
      id: 'u4', entryId: 'e9', size: 314_572_800, partMiB: 48,
      progress: 0.715, status: 'failed', speedMiB: 9.2, startedAt: now - 18 * 60000,
      error: { code: 'SlowDown', detail: 'Request rate too high. Reduce the request rate and retry.', missing: 2, part: 6 }
    },
    {
      id: 'u5', entryId: 'e1', size: 91_357_184, partMiB: 48,
      progress: 1, status: 'completed', speedMiB: 12.2, startedAt: now - 40 * 60000, doneAt: now - 32 * 60000
    }
  ];

  return {
    lang: 'zh-CN',
    view: 'overview',
    themeChoice: readThemeChoice(),
    typeScale: readTypeScale(),
    entries,
    tasks,
    filter: 'all',
    query: '',
    conflictDismissed: false,
    errorOpen: {},
    credentials: 'environment',
    partMiB: 48,
    concurrency: 4,
    bucket: {
      endpoint: 'https://s3.example.net',
      host: 's3.example.net',
      bucket: 'l4d2-stage-mirror',
      region: 'ap-east-1',
      pathStyle: true,
      latency: 84,
      link: 'connected'
    },
    catalog: { hit: 96, refreshedAt: now - 4 * 60000 },
    recent: [
      { entryId: 'e1', at: now - 6 * 60000 },
      { entryId: 'e4', at: now - 21 * 60000 },
      { entryId: 'e3', at: now - 2 * 3600000 - 47 * 60000 },
      { entryId: 'e7', at: now - 3 * 3600000 - 5 * 60000 }
    ],
    probe: null,
    dialog: null,
    exportAt: now
  };
}

/* ---------------------------------------------------------------- selectors */

function entry(id) { return state.entries.find((e) => e.id === id); }

function resolveDest(key, dest) {
  const base = shortcut(key);
  const raw = (dest || '').trim();
  if (!raw) return { path: 'left4dead2/addons/' + base, rule: 'default' };
  if (raw.endsWith('/')) return { path: raw + base, rule: 'dir' };
  return { path: raw, rule: raw.split('/').pop() === base ? 'same' : 'rename' };
}

function planFor(size, partMiB) {
  const part = (partMiB || state.partMiB || 48) * MIB;
  const bytes = Number(size) || 0;
  if (bytes <= SINGLE_PUT_LIMIT) {
    return { mode: 'single', parts: 1, requests: 1, partSize: bytes, partMiB: partMiB || 48 };
  }
  const parts = Math.max(2, Math.ceil(bytes / part));
  return { mode: 'multi', parts, requests: parts + 2, partSize: part, partMiB: partMiB || 48 };
}

function pendingEntries() {
  return state.entries.filter((e) => e.sync && (e.status === 'draft' || e.status === 'failed'));
}

function enabledEntries() { return state.entries.filter((e) => e.sync); }

function findConflicts() {
  const groups = new Map();
  enabledEntries().forEach((e) => {
    const path = resolveDest(e.key, e.dest).path;
    if (!groups.has(path)) groups.set(path, []);
    groups.get(path).push(e);
  });
  return Array.from(groups.entries())
    .filter(([, list]) => list.length > 1)
    .map(([path, list]) => ({ path, entries: list }));
}

function entryCounts() {
  const out = { all: state.entries.length, draft: 0, uploaded: 0, failed: 0, disabled: 0 };
  state.entries.forEach((e) => { out[e.status] = (out[e.status] || 0) + 1; });
  out.pending = pendingEntries().length;
  return out;
}

function taskCounts() {
  const out = { uploading: 0, paused: 0, failed: 0, completed: 0, cancelled: 0 };
  state.tasks.forEach((task) => { out[task.status] = (out[task.status] || 0) + 1; });
  out.active = out.uploading + out.paused;
  out.open = state.tasks.filter((task) => task.status !== 'completed').length;
  return out;
}

function taskPlan(task) { return planFor(task.size, task.partMiB); }

/* ------------------------------------------------------------------ rendering */

function refreshIcons(root) {
  if (!window.lucide || typeof window.lucide.createIcons !== 'function') return;
  const scope = root || document;
  /* Lucide keeps data-lucide on the generated svg; drop it so repeated
     renders do not rebuild the whole icon set. */
  $$('svg[data-lucide]', scope).forEach((svg) => svg.removeAttribute('data-lucide'));
  try {
    window.lucide.createIcons({ icons: window.lucide.icons, root: scope });
  } catch (e) { /* icons are cosmetic */ }
}

function refreshI18n(root) {
  const scope = root || document;
  $$('[data-i18n]', scope).forEach((el) => { el.textContent = t(el.dataset.i18n); });
  $$('[data-i18n-placeholder]', scope).forEach((el) => { el.setAttribute('placeholder', t(el.dataset.i18nPlaceholder)); });
  $$('[data-i18n-aria]', scope).forEach((el) => { el.setAttribute('aria-label', t(el.dataset.i18nAria)); });
  $$('[data-i18n-title]', scope).forEach((el) => { el.setAttribute('title', t(el.dataset.i18nTitle)); });
}

function statusTag(status) {
  return '<span class="tag status status--' + status + '"><span class="dot"></span>' +
    escapeHtml(t('status.' + status)) + '</span>';
}

function modeChip(plan, extraClass) {
  const cls = plan.mode === 'single' ? 'modechip--single' : 'modechip--multi';
  const label = plan.mode === 'single'
    ? t('upload.mode.single')
    : t('upload.mode.multi', { n: plan.parts });
  return '<span class="tag modechip ' + cls + (extraClass ? ' ' + extraClass : '') + '">' + escapeHtml(label) + '</span>';
}

function modeBrief(plan) {
  return plan.mode === 'single' ? 'PUT ×1' : 'MP ×' + plan.parts;
}

function planAria(plan) {
  return t('entries.plan.aria', {
    mode: plan.mode === 'single' ? t('upload.mode.single') : t('upload.mode.multi', { n: plan.parts }),
    parts: plan.parts,
    req: plan.requests
  });
}

function renderChrome() {
  $$('.nav__item[data-nav]').forEach((link) => {
    const active = link.dataset.nav === state.view;
    link.classList.toggle('is-active', active);
    link.setAttribute('title', t('nav.' + link.dataset.nav));
    if (active) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  });

  const c = entryCounts();
  const tc = taskCounts();
  const counts = {
    all: c.all, draft: c.draft, uploaded: c.uploaded, failed: c.failed, disabled: c.disabled,
    pending: c.pending, queued: tc.open, active: tc.active,
    uploading: tc.uploading, paused: tc.paused, 'upload-failed': tc.failed, completed: tc.completed
  };
  $$('[data-count]').forEach((el) => {
    const key = el.dataset.count;
    if (Object.prototype.hasOwnProperty.call(counts, key)) el.textContent = String(counts[key]);
  });
  $$('[data-badge]').forEach((el) => {
    const key = el.dataset.badge;
    const map = { pending: c.pending, drafts: c.draft, active: tc.active };
    el.textContent = String(map[key] == null ? 0 : map[key]);
    el.hidden = !(map[key] > 0);
  });

  const pipelineMeter = $('[data-meter="pipeline"]');
  if (pipelineMeter) {
    const pct = c.all ? Math.round((c.pending / c.all) * 100) : 0;
    pipelineMeter.style.width = Math.max(6, pct) + '%';
  }
  const cacheFill = $('[data-meter="cache"]');
  if (cacheFill) cacheFill.style.setProperty('--w', state.catalog.hit + '%');

  const queueRequests = state.tasks
    .filter((task) => task.status !== 'completed')
    .reduce((sum, task) => sum + taskPlan(task).requests, 0);
  const reqEl = $('[data-bind="queue-requests"]');
  if (reqEl) reqEl.textContent = fmtInt(queueRequests);
}

function renderBindings() {
  const c = entryCounts();
  const tc = taskCounts();
  const plan = buildExport();
  const running = tc.uploading;
  const pending = pendingEntries();
  const pendingSingle = pending.filter((e) => planFor(e.size, state.partMiB).mode === 'single').length;
  const pendingMulti = pending.length - pendingSingle;

  const values = {
    'bucket-name': state.bucket.bucket,
    endpoint: state.bucket.host,
    region: state.bucket.region,
    'link-state': t('conn.connected'),
    'link-label': t('conn.connected'),
    latency: fmtInt(state.bucket.latency),
    'cache-hit': state.catalog.hit + '%',
    'cache-objects': String(c.all),
    'cache-age': fmtAgo(state.catalog.refreshedAt),
    'pending-count': String(c.pending),
    'pending-drafts': t('overview.gauge.pending.drafts', { n: c.draft }),
    'pending-failed': t('overview.gauge.pending.failed', { n: c.failed }),
    'pending-modes': t('overview.gauge.pending.mode', { single: pendingSingle, multi: pendingMulti }),
    'queue-active': t('overview.queue.running', { n: running }),
    'export-size': fmtKB(plan.size),
    'export-entries': String(plan.exported.length),
    'export-sha': shortSha(plan.sha, 4, 4),
    'theme-label': themeName(state.themeChoice, resolveTheme(state.themeChoice)),
    'status-key': t('conn.ready'),
    'status-cache': t('statusbar.cache', { n: c.all, hit: state.catalog.hit }),
    'status-lang': state.lang,
    'sheet-stamp': 'REV 12'
  };
  $$('[data-bind]').forEach((el) => {
    const key = el.dataset.bind;
    if (Object.prototype.hasOwnProperty.call(values, key)) el.textContent = values[key];
  });
  syncLanguageButtons();
  syncThemeUI();
  syncTypeScaleUI();
}

function syncLanguageButtons() {
  $$('[data-lang]').forEach((btn) => {
    const on = btn.dataset.lang === state.lang;
    btn.setAttribute('aria-pressed', String(on));
    btn.classList.toggle('is-dark', on);
  });
}

function renderHeader() {
  const view = VIEWS[state.view] || VIEWS.overview;
  const title = t(view.titleKey);
  const no = $('#view-no');
  const code = $('#view-code');
  const heading = $('#view-title');
  const sub = $('#view-sub');
  const lede = $('#view-lede');
  if (no) no.textContent = 'SHEET ' + view.no;
  if (code) code.textContent = view.code;
  if (heading) heading.textContent = title;
  if (sub) sub.textContent = t(view.subKey);
  if (lede) lede.textContent = t(view.ledeKey);
  document.title = 'Bucket Sync Publisher · ' + title;
}

function renderViewActions() {
  const host = $('#view-actions');
  if (!host) return;
  const view = VIEWS[state.view] || VIEWS.overview;
  const actions = view.actions();
  host.innerHTML = actions.map((action) => {
    const cls = action.variant === 'primary' ? 'button is-primary' : 'button is-ghost';
    return '<button class="' + cls + '" type="button" data-action="' + action.action + '">' +
      '<span class="icon is-small"><i data-lucide="' + action.icon + '"></i></span>' +
      '<span>' + escapeHtml(action.label) + '</span></button>';
  }).join('');
  refreshIcons(host);
}

function renderView() {
  renderHeader();
  renderViewActions();
  renderOverview();
  renderEntries();
  renderUpload();
  renderSources();
  renderSettingsDynamic();
  renderToml();
  refreshIcons(document);
}

function renderAll() {
  refreshChromeText();
  renderChrome();
  renderView();
  renderBindings();
  refreshIcons(document);
}

function refreshChromeText() {
  refreshI18n(document);
  $$('[data-i18n-placeholder]').forEach((el) => el.setAttribute('placeholder', t(el.dataset.i18nPlaceholder)));
}

/* ------------------------------------------------------------------ overview */

function renderOverview() {
  const quick = $('#quick-actions');
  if (quick) {
    const items = [
      { no: '01', icon: 'plus', action: 'entry-new', title: 'quick.new.title', desc: 'quick.new.desc' },
      { no: '02', icon: 'upload', action: 'goto-upload', title: 'quick.publish.title', desc: 'quick.publish.desc' },
      { no: '03', icon: 'download', action: 'open-export', title: 'quick.export.title', desc: 'quick.export.desc' }
    ];
    quick.innerHTML = items.map((item) =>
      '<button class="quick__btn" type="button" data-action="' + item.action + '">' +
        '<span class="quick__no">' + item.no + '</span>' +
        '<span class="quick__title">' + escapeHtml(t(item.title)) + '</span>' +
        '<span class="quick__desc">' + escapeHtml(t(item.desc)) + '</span>' +
        '<span class="quick__arrow"><i data-lucide="arrow-up-right"></i></span>' +
      '</button>'
    ).join('');
    refreshIcons(quick);
  }

  const strip = $('#overview-sources');
  if (strip) {
    strip.innerHTML = SOURCES.map((source) => {
      const soon = !!source.soon;
      return '<button class="source-tile' + (soon ? ' is-soon' : '') + '" type="button" ' +
        'data-action="' + (soon ? 'soon' : 'entry-new') + '" data-source-id="' + source.id + '"' +
        (soon ? ' aria-disabled="true"' : '') + '>' +
        '<span class="source-tile__top">' +
          '<span class="source-tile__icon"><i data-lucide="' + source.icon + '"></i></span>' +
          '<span class="tag ' + (soon ? 'tag--soon' : 'tag--live') + '">' +
            (soon ? '<span class="dot"></span>' : '') + escapeHtml(soon ? t('sources.soon.chip') : 'ACTIVE') +
          '</span>' +
        '</span>' +
        '<span class="source-tile__name">' + escapeHtml(t(source.nameKey)) + '</span>' +
        '<span class="source-tile__note">' + escapeHtml(t(soon ? source.noteKey : source.descKey)) + '</span>' +
      '</button>';
    }).join('');
    refreshIcons(strip);
  }

  const recent = $('#recent-table');
  if (recent) {
    const rows = state.recent.map((item) => {
      const e = entry(item.entryId);
      if (!e) return '';
      const plan = planFor(e.size, state.partMiB);
      return '<tr>' +
        '<td class="is-time">' + escapeHtml(fmtTime(item.at)) + '</td>' +
        '<td class="is-key" title="' + escapeHtml(e.key) + '">' + escapeHtml(shortcut(e.key)) + '</td>' +
        '<td><span class="tag tag--mini">' + modeBrief(plan) + '</span></td>' +
        '<td>' + statusTag(e.status) + '</td>' +
      '</tr>';
    }).join('');
    recent.innerHTML = '<table class="mini-table">' +
      '<thead><tr>' +
        '<th scope="col" style="width:22%">TIME</th>' +
        '<th scope="col">KEY</th>' +
        '<th scope="col" style="width:20%">MODE</th>' +
        '<th scope="col" style="width:26%">STATE</th>' +
      '</tr></thead><tbody>' + (rows || '<tr><td colspan="4">' + escapeHtml(t('upload.empty')) + '</td></tr>') + '</tbody></table>';
  }

  const mini = $('#queue-mini');
  if (mini) {
    const rows = state.tasks.slice(0, 4).map((task) => {
      const e = entry(task.entryId);
      const plan = taskPlan(task);
      const pct = Math.round(task.progress * 100);
      const cls = task.status === 'failed' ? 'is-fail' : task.status === 'paused' ? 'is-paused' : '';
      return '<div class="qmini__row">' +
        '<span class="qmini__name" title="' + escapeHtml(e ? e.key : '') + '">' + escapeHtml(e ? shortcut(e.key) : '—') + '</span>' +
        '<span class="qmini__pct">' + (plan.mode === 'single' ? 'PUT' : 'MP ×' + plan.parts) + ' · ' + pct + '%</span>' +
        '<progress class="progress is-small ' + cls + '" value="' + pct + '" max="100" aria-label="' +
          escapeHtml(t('upload.aria.progress', { name: e ? e.key : '' })) + '"></progress>' +
      '</div>';
    }).join('');
    mini.innerHTML = rows || '<p class="footnote">' + escapeHtml(t('upload.empty')) + '</p>';
  }
}

/* ------------------------------------------------------------------- entries */

function matchesQuery(e) {
  const q = state.query.trim().toLowerCase();
  if (!q) return true;
  const dest = resolveDest(e.key, e.dest).path.toLowerCase();
  return e.key.toLowerCase().includes(q) || dest.includes(q) || String(e.sha || '').toLowerCase().includes(q);
}

function visibleEntries() {
  return state.entries.filter((e) => (state.filter === 'all' || e.status === state.filter) && matchesQuery(e));
}

function updateFilterChips() {
  $$('#status-filters [data-filter]').forEach((btn) => {
    const on = btn.dataset.filter === state.filter;
    btn.classList.toggle('is-on', on);
    btn.setAttribute('aria-pressed', String(on));
  });
}

function renderEntries() {
  updateFilterChips();
  const body = $('#entries-body');
  if (!body) return;

  const conflicts = findConflicts();
  const conflictIds = new Set();
  conflicts.forEach((group) => group.entries.forEach((e) => conflictIds.add(e.id)));

  const list = visibleEntries();
  const rows = list.map((e, index) => {
    const resolved = resolveDest(e.key, e.dest);
    const plan = planFor(e.size, state.partMiB);
    const shaLabels = shortSha(e.sha);
    const conflict = conflictIds.has(e.id);
    const ruleTag = '<span class="tag tag--mini">' + escapeHtml(t('entries.rule.' + resolved.rule)) + '</span>';
    const subKey = 'entries.sub.' + e.status;
    const destDir = resolved.path.includes('/') ? resolved.path.slice(0, resolved.path.lastIndexOf('/') + 1) : '';
    const destBase = shortcut(resolved.path);
    return '<tr data-entry="' + e.id + '"' +
      (conflict ? ' class="is-conflict"' : '') +
      (e.status === 'disabled' ? ' data-off="1"' : '') + '>' +
      '<td><span class="row__idx">' + String(index + 1).padStart(3, '0') + '</span></td>' +
      '<td>' +
        '<div class="row__key" title="' + escapeHtml(e.key) + '">' +
          '<span class="row__key-name">' + escapeHtml(shortcut(e.key)) + '</span>' +
        '</div>' +
        '<span class="row__sub">' + escapeHtml(t(subKey)) + '</span>' +
      '</td>' +
      '<td>' +
        '<span class="row__dest" title="' + escapeHtml(resolved.path) + '">' + escapeHtml(destBase) + '</span>' +
        '<span class="row__dest-rule">' +
          (destDir ? '<span class="row__dest-dir" title="' + escapeHtml(destDir) + '">' + escapeHtml(destDir) + '</span>' : '') +
          ruleTag + (conflict ? '<span class="tag tag--warn">DEST</span>' : '') +
        '</span>' +
      '</td>' +
      '<td>' +
        '<span class="row__size">' + escapeHtml(fmtBytes(e.size)) + '</span>' +
        '<span class="row__mode" title="' + escapeHtml(planAria(plan)) + '">' +
          modeBrief(plan) + '</span>' +
      '</td>' +
      '<td>' +
        '<div class="row__sha">' +
          '<code title="' + escapeHtml(e.sha || t('form.shaPending')) + '">' + escapeHtml(shaLabels) + '</code>' +
          (e.sha
            ? '<button class="button is-small is-ghost rowbtn" type="button" data-action="copy-sha" data-sha="' + escapeHtml(e.sha) + '" data-id="' + e.id + '" aria-label="' + escapeHtml(t('entries.copySha.aria', { key: e.key })) + '"><span class="icon"><i data-lucide="copy"></i></span></button>'
            : '') +
        '</div>' +
      '</td>' +
      '<td>' +
        '<label class="checkbox"><input type="checkbox" data-action="toggle-sync" data-id="' + e.id + '"' +
          (e.sync ? ' checked' : '') + ' aria-label="' + escapeHtml(t('entries.sync.aria', { key: e.key })) + '"></label>' +
      '</td>' +
      '<td>' + statusTag(e.status) + '</td>' +
      '<td>' +
        '<div class="row__actions">' +
          '<button class="button is-small is-ghost rowbtn" type="button" data-action="entry-edit" data-id="' + e.id + '" aria-label="' + escapeHtml(t('entries.edit.aria', { key: e.key })) + '"><span class="icon"><i data-lucide="pencil"></i></span></button>' +
          '<button class="button is-small is-ghost rowbtn rowbtn--danger" type="button" data-action="entry-delete" data-id="' + e.id + '" aria-label="' + escapeHtml(t('entries.delete.aria', { key: e.key })) + '"><span class="icon"><i data-lucide="trash-2"></i></span></button>' +
        '</div>' +
      '</td>' +
    '</tr>';
  }).join('');

  if (rows) {
    body.innerHTML = rows;
  } else {
    body.innerHTML = '<tr><td colspan="8">' +
      '<div class="empty">' +
        '<span class="icon"><i data-lucide="inbox"></i></span>' +
        '<h3>' + escapeHtml(t('entries.empty.title')) + '</h3>' +
        '<p>' + escapeHtml(t('entries.empty.body')) + '</p>' +
        '<button class="button is-small" type="button" data-action="clear-filters">' + escapeHtml(t('entries.empty.reset')) + '</button>' +
      '</div></td></tr>';
  }

  const banner = $('#conflict-banner');
  if (banner) {
    if (conflicts.length && !state.conflictDismissed) {
      const first = conflicts[0];
      banner.hidden = false;
      banner.innerHTML =
        '<span class="icon is-small"><i data-lucide="triangle-alert"></i></span>' +
        '<div><p><strong>' + escapeHtml(t('entries.conflict.title', { n: conflicts.length })) + '</strong> ' +
          escapeHtml(t('entries.conflict.body', { dest: first.path })) + '</p></div>' +
        '<div class="banner__actions">' +
          '<button class="button is-small" type="button" data-action="find-conflict">' + escapeHtml(t('entries.conflict.action')) + '</button>' +
          '<button class="delete" type="button" data-action="dismiss-conflict" aria-label="' + escapeHtml(t('common.close')) + '"></button>' +
        '</div>';
    } else {
      banner.hidden = true;
      banner.innerHTML = '';
    }
  }

  const foot = $('#entries-foot');
  if (foot) {
    foot.textContent = t('entries.foot', {
      shown: list.length,
      total: state.entries.length,
      pending: entryCounts().pending
    });
  }

  $$('.entry-table tbody tr[data-off="1"]').forEach((tr) => tr.classList.add('row--off'));
  refreshIcons(body);
  if (banner) refreshIcons(banner);
}

/* -------------------------------------------------------------------- upload */

function partStates(task) {
  const plan = taskPlan(task);
  const n = plan.parts;
  const done = task.status === 'completed' ? n : Math.floor(task.progress * n);
  const activeIndex = Math.min(done, n - 1);
  const out = [];
  for (let i = 0; i < n; i++) {
    let value = i < done ? 'done' : 'queued';
    if (i === activeIndex) {
      if (task.status === 'uploading') value = 'active';
      else if (task.status === 'paused') value = 'paused';
      else if (task.status === 'failed') value = 'failed';
    }
    out.push(value);
  }
  return out;
}

function taskStateKey(task) {
  return task.status === 'uploading' ? 'upload.state.uploading'
    : task.status === 'paused' ? 'upload.state.paused'
      : task.status === 'failed' ? 'upload.state.failed'
        : task.status === 'completed' ? 'upload.state.completed'
          : 'upload.state.cancelled';
}

function taskMetaHTML(task) {
  const plan = taskPlan(task);
  const doneBytes = Math.min(task.size, task.progress * task.size);
  if (task.status === 'uploading') {
    const remaining = Math.max(0, (1 - task.progress) * task.size);
    const seconds = (remaining / MIB) / Math.max(0.1, task.speedMiB);
    const speed = state.lang === 'en-US' ? task.speedMiB : task.speedMiB.toFixed(1);
    return '<span>' + escapeHtml(t('upload.bytes', { done: fmtBytes(doneBytes), total: fmtBytes(task.size) })) + '</span>' +
      '<span>' + escapeHtml(t('upload.speedEta', { speed: speed, eta: fmtEta(seconds) })) + '</span>' +
      '<b>' + escapeHtml(t('upload.req', { n: plan.requests })) + '</b>';
  }
  if (task.status === 'paused') {
    const paused = plan.mode === 'single'
      ? t('upload.pausedSingle')
      : t('upload.pausedParts', { done: Math.floor(task.progress * plan.parts), parts: plan.parts });
    return '<span>' + escapeHtml(t('upload.bytes', { done: fmtBytes(doneBytes), total: fmtBytes(task.size) })) + '</span>' +
      '<span>' + escapeHtml(paused) + '</span>';
  }
  if (task.status === 'failed') {
    const missing = task.error && task.error.missing ? task.error.missing : Math.max(1, plan.parts - Math.floor(task.progress * plan.parts));
    return '<span>' + escapeHtml(fmtBytes(doneBytes) + ' / ' + fmtBytes(task.size)) + '</span>' +
      '<span>' + escapeHtml(t('upload.failedParts', { n: (task.error && task.error.part) || plan.parts, m: missing })) + '</span>' +
      '<b>' + escapeHtml(t('upload.retryNote')) + '</b>';
  }
  return '<span>' + escapeHtml(fmtBytes(task.size)) + '</span>' +
    '<span>' + escapeHtml(t('upload.doneMeta')) + '</span>';
}

function taskButtonsHTML(task) {
  const out = [];
  if (task.status === 'uploading') {
    out.push('<button class="button is-small" type="button" data-action="pause-task" data-id="' + task.id + '"><span class="icon is-small"><i data-lucide="pause"></i></span>' + escapeHtml(t('upload.pause')) + '</button>');
    out.push('<button class="button is-small is-ghost" type="button" data-action="cancel-task" data-id="' + task.id + '"><span class="icon is-small"><i data-lucide="x"></i></span>' + escapeHtml(t('upload.cancel')) + '</button>');
  } else if (task.status === 'paused') {
    out.push('<button class="button is-small is-primary" type="button" data-action="resume-task" data-id="' + task.id + '"><span class="icon is-small"><i data-lucide="play"></i></span>' + escapeHtml(t('upload.resume')) + '</button>');
    out.push('<button class="button is-small is-ghost" type="button" data-action="cancel-task" data-id="' + task.id + '"><span class="icon is-small"><i data-lucide="x"></i></span>' + escapeHtml(t('upload.cancel')) + '</button>');
  } else if (task.status === 'failed') {
    out.push('<button class="button is-small is-primary" type="button" data-action="retry-task" data-id="' + task.id + '"><span class="icon is-small"><i data-lucide="rotate-ccw"></i></span>' + escapeHtml(t('upload.retry')) + '</button>');
    out.push('<button class="button is-small is-ghost" type="button" data-action="cancel-task" data-id="' + task.id + '"><span class="icon is-small"><i data-lucide="x"></i></span>' + escapeHtml(t('upload.cancel')) + '</button>');
  } else if (task.status === 'completed') {
    out.push('<button class="button is-small is-ghost" type="button" data-action="remove-task" data-id="' + task.id + '"><span class="icon is-small"><i data-lucide="trash-2"></i></span>' + escapeHtml(t('upload.remove')) + '</button>');
  } else {
    out.push('<button class="button is-small" type="button" data-action="cleanup-task" data-id="' + task.id + '"><span class="icon is-small"><i data-lucide="trash-2"></i></span>' + escapeHtml(t('upload.cleanup')) + '</button>');
    out.push('<button class="button is-small is-ghost" type="button" data-action="retry-task" data-id="' + task.id + '"><span class="icon is-small"><i data-lucide="rotate-ccw"></i></span>' + escapeHtml(t('upload.retry')) + '</button>');
  }
  return out.join('');
}

function taskHTML(task, index) {
  const e = entry(task.entryId);
  const plan = taskPlan(task);
  const pct = Math.round(task.progress * 100);
  const states = partStates(task);
  const done = Math.floor(task.progress * plan.parts);
  const errorOpen = !!state.errorOpen[task.id];
  const barsClass = task.status === 'completed' ? 'is-done' : task.status === 'failed' ? 'is-fail' : task.status === 'paused' ? 'is-pause' : '';
  const shimmer = task.status === 'uploading' ? ' is-active' : '';
  const cardClass = 'task' + (task.status === 'failed' ? ' is-failed' : task.status === 'completed' ? ' is-done' : '');
  const dest = e ? resolveDest(e.key, e.dest).path : '—';

  const partsHTML = states.map((value, i) => {
    const label = plan.parts > 1 ? String(i + 1).padStart(2, '0') : '1';
    return '<span class="part is-' + value + '" title="' + escapeHtml('part ' + (i + 1) + ' / ' + plan.parts) + '">' + label + '</span>';
  }).join('');

  const errorHTML = task.status === 'failed' ? (
    '<div class="task__error">' +
      '<span class="icon is-small"><i data-lucide="triangle-alert"></i></span>' +
      '<div>' + escapeHtml(t('upload.err.slowdown')) +
        '<span class="detail"><code>' + escapeHtml(task.error ? task.error.code : 'SlowDown') + '</code> · ' +
        escapeHtml(task.error ? task.error.detail : t('upload.err.detail')) +
        (errorOpen ? '<br>RequestId: mock-7f3a9c21-4e1b · upload_id: mp-4c9d7e2a<br>parts kept: ' + Math.min(done, plan.parts) + '/' + plan.parts + ' · etag cache: local' : '') +
        '</span>' +
      '</div>' +
      '<button class="button is-small is-ghost" type="button" data-action="toggle-error" data-id="' + task.id + '">' +
        escapeHtml(errorOpen ? t('common.hide') : t('common.details')) + '</button>' +
    '</div>'
  ) : '';

  return '<article class="' + cardClass + '" data-task="' + task.id + '">' +
    '<div class="task__main">' +
      '<div class="task__top">' +
        '<span class="task__idx">U-' + String(index + 1).padStart(2, '0') + '</span>' +
        '<span class="task__name">' + escapeHtml(e ? e.key : '—') + '</span>' +
        statusTag(task.status) +
      '</div>' +
      '<div class="task__dest">→ ' + escapeHtml(dest) + '</div>' +
      '<div class="task__badges">' +
        modeChip(plan) +
        '<span class="tag modechip">' + escapeHtml(t('upload.req', { n: plan.requests })) + '</span>' +
      '</div>' +
      (plan.mode === 'single' ? '' : '<div class="partmap" aria-hidden="true">' + partsHTML + '</div>') +
      '<div class="pbar-row">' +
        '<div class="progress-wrap' + shimmer + '">' +
          '<progress class="progress is-small ' + barsClass + '" value="' + pct + '" max="100" aria-label="' +
            escapeHtml(t('upload.aria.progress', { name: e ? e.key : task.id })) + '">' + pct + '%</progress>' +
        '</div>' +
        '<span class="pbar__pct">' + pct + '%</span>' +
        '<span class="pbar__state">' + escapeHtml(t(taskStateKey(task))) + '</span>' +
      '</div>' +
      '<div class="task__meta">' + taskMetaHTML(task) + '</div>' +
      errorHTML +
    '</div>' +
    '<div class="task__side">' + taskButtonsHTML(task) + '</div>' +
  '</article>';
}

function renderUpload() {
  const host = $('#queue');
  if (!host) return;
  if (!state.tasks.length) {
    host.innerHTML = '<div class="empty">' +
      '<span class="icon"><i data-lucide="inbox"></i></span>' +
      '<h3>' + escapeHtml(t('upload.empty')) + '</h3>' +
      '<p>' + escapeHtml(t('upload.emptyBody')) + '</p>' +
    '</div>';
  } else {
    host.innerHTML = state.tasks.map(taskHTML).join('');
  }
  refreshIcons(host);
}

function updateTaskDom(task) {
  const card = document.querySelector('[data-task="' + task.id + '"]');
  if (!card) return;
  const plan = taskPlan(task);
  const pct = Math.round(task.progress * 100);
  const progress = card.querySelector('progress');
  if (progress) progress.value = pct;
  const pctEl = card.querySelector('.pbar__pct');
  if (pctEl) pctEl.textContent = pct + '%';
  const meta = card.querySelector('.task__meta');
  if (meta) meta.innerHTML = taskMetaHTML(task);
  const parts = card.querySelectorAll('.part');
  const states = partStates(task);
  parts.forEach((part, i) => {
    part.className = 'part is-' + (states[i] || 'queued');
    part.textContent = plan.parts > 1 ? String(i + 1).padStart(2, '0') : '1';
  });
}

function tickUploads() {
  let completed = null;
  state.tasks.forEach((task) => {
    if (task.status !== 'uploading') return;
    const bytesPerTick = (task.speedMiB * MIB) / 1000 * 650;
    task.progress = Math.min(1, task.progress + bytesPerTick / task.size);
    if (task.progress >= 1) {
      task.progress = 1;
      task.status = 'completed';
      task.doneAt = Date.now();
      const e = entry(task.entryId);
      if (e) {
        e.status = 'uploaded';
        e.prevStatus = 'uploaded';
        if (!e.sha) e.sha = pseudoSha(e.id + e.key + e.size);
        if (!state.recent.some((r) => r.entryId === e.id)) {
          state.recent.unshift({ entryId: e.id, at: Date.now() });
          state.recent = state.recent.slice(0, 4);
        }
      }
      completed = task;
    }
  });

  if (completed) {
    renderUpload();
    renderEntries();
    renderOverview();
    renderBindings();
    renderChrome();
    renderToml();
    const e = entry(completed.entryId);
    showToast('ok', t('upload.toast.done'), t('upload.toast.doneBody', { name: e ? e.key : completed.id }));
  } else {
    state.tasks.forEach((task) => {
      if (task.status === 'uploading') updateTaskDom(task);
    });
  }
}

/* ------------------------------------------------------------------- sources */

function renderSources() {
  const active = $('#sources-active');
  if (active) {
    const source = SOURCES.find((s) => s.active);
    active.innerHTML = '<div class="source-card">' +
      '<span class="source-card__icon"><i data-lucide="' + source.icon + '"></i></span>' +
      '<div>' +
        '<div class="source-card__name">' + escapeHtml(t(source.nameKey)) +
          '<span class="tag tag--live"><span class="led"></span>ACTIVE</span></div>' +
        '<p class="source-card__desc">' + escapeHtml(t(source.descKey)) + '</p>' +
        '<div class="source-card__meta">' + source.metaKeys.map((k) => '<span>' + escapeHtml(t(k)) + '</span>').join('') + '</div>' +
      '</div>' +
      '<div class="source-card__actions">' +
        '<button class="button is-small is-primary" type="button" data-action="goto-entries">' +
          '<span class="icon is-small"><i data-lucide="rows-3"></i></span>' + escapeHtml(t('source.local.open')) +
        '</button>' +
        '<button class="button is-small" type="button" data-action="entry-new">' +
          '<span class="icon is-small"><i data-lucide="plus"></i></span>' + escapeHtml(t('entries.new')) +
        '</button>' +
      '</div>' +
    '</div>';
    refreshIcons(active);
  }

  const soon = $('#sources-soon');
  if (soon) {
    soon.innerHTML = SOURCES.filter((s) => s.soon).map((source) =>
      '<article class="source-card source-card--soon">' +
        '<div class="source-card__icon"><i data-lucide="' + source.icon + '"></i></div>' +
        '<div>' +
          '<div class="source-card__name">' + escapeHtml(t(source.nameKey)) +
            '<span class="tag tag--soon">' + escapeHtml(t('sources.soon.chip')) + '</span></div>' +
          '<p class="source-card__desc">' + escapeHtml(t(source.descKey)) + '</p>' +
          '<p class="footnote">' + escapeHtml(t(source.noteKey)) + '</p>' +
        '</div>' +
        '<div class="source-card__foot">' +
          '<button class="button is-small" type="button" data-action="soon" data-source-id="' + source.id + '" aria-disabled="true">' +
            escapeHtml(t('sources.soon.button')) + '</button>' +
        '</div>' +
      '</article>'
    ).join('');
    refreshIcons(soon);
  }

  const roadmap = $('#roadmap-body');
  if (roadmap) {
    const names = { folder: 'source.folder.name', tar: 'source.tar.name', steam: 'source.steam.name' };
    roadmap.innerHTML = ROADMAP.map((row) =>
      '<tr>' +
        '<td><span class="row__key-name">' + escapeHtml(t(names[row.id])) + '</span></td>' +
        '<td><span class="tag roadmap-state ' + (row.state === 'planned' ? 'tag--soon' : '') + '">' +
          escapeHtml(t('roadmap.state.' + row.state)) + '</span></td>' +
        '<td><span class="row__dest">' + escapeHtml(t(row.detailKey)) + '</span></td>' +
      '</tr>'
    ).join('');
  }
}

/* ------------------------------------------------------------------ settings */

function initSettingsFields() {
  const set = (id, value) => { const el = $('#' + id); if (el) el.value = value; };
  set('f-endpoint', state.bucket.endpoint);
  set('f-bucket', state.bucket.bucket);
  set('f-region', state.bucket.region);
  const path = $('#f-pathstyle');
  if (path) path.checked = !!state.bucket.pathStyle;
  const part = $('#f-partsize');
  if (part) part.value = String(state.partMiB);
  const conc = $('#concurrency');
  if (conc) conc.value = String(state.concurrency);
}

function renderSettingsDynamic() {
  const creds = $('#creds-list');
  if (creds) {
    const sourceLabel = state.credentials === 'environment' ? t('settings.creds.env') : '.env';
    creds.innerHTML = [
      { k: 'BUCKET_ACCESS_KEY', v: '••••••••••••', tag: t('settings.creds.masked') },
      { k: 'BUCKET_SECRET_KEY', v: '••••••••••••••••••••', tag: t('settings.creds.masked') },
      { k: 'BUCKET_SESSION_TOKEN', v: '—', tag: t('settings.creds.notSet') },
      { k: t('settings.creds.source'), v: sourceLabel, tag: state.credentials === 'environment' ? 'env' : '.env' }
    ].map((row) =>
      '<div class="creds__row">' +
        '<dt class="creds__k">' + escapeHtml(row.k) + '</dt>' +
        '<dd class="creds__v">' + escapeHtml(row.v) + '</dd>' +
        '<span class="tag creds__tag">' + escapeHtml(row.tag) + '</span>' +
      '</div>'
    ).join('');
  }
  const path = $('#env-path');
  if (path) path.textContent = './.env';
  renderProbe();
}

function renderProbe() {
  const host = $('#probe');
  if (!host) return;
  const probe = state.probe;
  if (!probe) { host.innerHTML = ''; return; }
  const steps = ['probe.step.connect', 'probe.step.auth', 'probe.step.features'];
  const stepsHTML = steps.map((key, i) => {
    const done = probe.steps && probe.steps[i];
    const busy = probe.running && probe.current === i;
    return '<div class="probe__step' + (done ? ' is-done' : '') + (busy ? ' is-busy' : '') + '">' +
      '<span class="dot"></span><span>' + escapeHtml(t(key)) + '</span>' +
      '<span class="mono" style="margin-left:auto">' + (done ? 'OK' : busy ? '…' : '') + '</span></div>';
  }).join('');

  let resultHTML = '';
  if (probe.result) {
    const r = probe.result;
    resultHTML = '<div class="probe__result">' +
      '<div><dt>' + escapeHtml(t('probe.endpoint')) + '</dt><dd>' + escapeHtml(r.endpoint) + '</dd></div>' +
      '<div><dt>' + escapeHtml(t('probe.bucket')) + '</dt><dd>' + escapeHtml(r.bucket) + '</dd></div>' +
      '<div><dt>' + escapeHtml(t('probe.region')) + '</dt><dd>' + escapeHtml(r.region) + '</dd></div>' +
      '<div><dt>' + escapeHtml(t('probe.latency')) + '</dt><dd>' + escapeHtml(fmtInt(r.latency) + ' ms') + '</dd></div>' +
      '<div style="grid-column:1/-1"><dt>' + escapeHtml(t('probe.caps')) + '</dt><dd>' +
        '<span class="tag">' + escapeHtml(t('probe.cap.s3')) + '</span> ' +
        '<span class="tag">' + escapeHtml(t('probe.cap.checksum')) + '</span> ' +
        '<span class="tag">' + escapeHtml(t('probe.cap.multipart')) + '</span></dd></div>' +
    '</div>';
  }

  host.innerHTML = '<div class="probe__box">' +
    '<p class="probe__title' + (probe.running ? ' is-busy' : '') + '">' +
      '<span class="icon is-small"><i data-lucide="' + (probe.running ? 'loader-circle' : 'shield-check') + '"></i></span>' +
      escapeHtml(probe.running ? t('probe.running') : t('probe.done')) +
    '</p>' +
    '<div class="probe__steps">' + stepsHTML + '</div>' +
    resultHTML +
  '</div>';
  refreshIcons(host);
}

async function runProbe() {
  if (state.probe && state.probe.running) {
    showToast('info', t('probe.busy'));
    return;
  }
  const endpoint = ($('#f-endpoint') || {}).value ? $('#f-endpoint').value.trim() : '';
  const bucket = ($('#f-bucket') || {}).value ? $('#f-bucket').value.trim() : '';
  if (!endpoint || !bucket) {
    showToast('warn', t('probe.invalid.title'), t('probe.invalid.body'));
    return;
  }
  let host = endpoint.replace(/^https?:\/\//i, '').replace(/\/+$/, '');
  try { host = new URL(endpoint).host; } catch (e) { /* keep fallback */ }

  state.bucket.endpoint = endpoint;
  state.bucket.host = host;
  state.bucket.bucket = bucket;
  state.bucket.region = ($('#f-region') || {}).value ? $('#f-region').value.trim() : state.bucket.region;
  state.bucket.pathStyle = !!($('#f-pathstyle') || {}).checked;

  state.probe = { running: true, steps: [false, false, false], current: 0, result: null };
  renderProbe();
  renderBindings();

  for (let i = 0; i < 3; i++) {
    state.probe.current = i;
    if (i > 0) state.probe.steps[i - 1] = true;
    renderProbe();
    await sleep(420);
  }
  state.probe.steps = [true, true, true];
  state.probe.current = -1;
  state.probe.running = false;
  state.bucket.latency = 72 + Math.floor(Math.random() * 40);
  state.probe.result = {
    endpoint: host,
    bucket: state.bucket.bucket,
    region: state.bucket.region,
    latency: state.bucket.latency
  };
  renderProbe();
  renderBindings();
  renderOverview();
  showToast('ok', t('probe.toast.title'), t('probe.toast.body', { bucket: state.bucket.bucket, latency: state.bucket.latency }));
}

/* -------------------------------------------------------------------- export */

function exportedEntries() {
  return state.entries.filter((e) => (e.sync && e.status === 'uploaded') || !e.sync);
}

function tomlText(entries) {
  const lines = [
    '# sync_map.toml — generated by Bucket Sync Publisher (prototype)',
    '# server target: left4dead2/addons/sync_map.toml',
    '# fields: key, dest, sync, sha256',
    '# entries: ' + entries.length,
    ''
  ];
  entries.forEach((e) => {
    const resolved = resolveDest(e.key, e.dest);
    lines.push('[[files]]');
    lines.push('key = ' + JSON.stringify(e.key));
    lines.push('dest = ' + JSON.stringify(resolved.path));
    lines.push('sync = ' + (e.sync ? 'true' : 'false'));
    if (e.sha) lines.push('sha256 = ' + JSON.stringify(e.sha));
    lines.push('');
  });
  return lines.join('\n').trimEnd() + '\n';
}

function buildExport() {
  const conflicts = findConflicts();
  const entries = exportedEntries().slice().sort((a, b) => {
    const da = resolveDest(a.key, a.dest).path;
    const db = resolveDest(b.key, b.dest).path;
    return da.localeCompare(db) || a.key.localeCompare(b.key);
  });
  const toml = tomlText(entries);
  let size = toml.length;
  try { size = new TextEncoder().encode(toml).length; } catch (e) {}
  const skipped = state.entries.filter((e) => e.sync && e.status !== 'uploaded');
  return {
    conflicts,
    exported: entries,
    skipped,
    toml,
    size,
    sha: pseudoSha(toml),
    blocked: conflicts.length > 0
  };
}

function highlightToml(text) {
  return text.split('\n').map((line) => {
    if (line.startsWith('#')) return '<span class="t-comment">' + escapeHtml(line) + '</span>';
    if (line.startsWith('[[')) return '<span class="t-head">' + escapeHtml(line) + '</span>';
    const match = line.match(/^([a-z0-9_]+)(\s*=\s*)(.*)$/i);
    if (match) {
      const value = match[3];
      const cls = /^(true|false)$/.test(value) ? 't-bool' : 't-str';
      return '<span class="t-key">' + escapeHtml(match[1]) + '</span>' +
        escapeHtml(match[2]) + '<span class="' + cls + '">' + escapeHtml(value) + '</span>';
    }
    return escapeHtml(line);
  }).join('\n');
}

function renderToml() {
  const code = $('#toml-code');
  const plan = buildExport();
  if (code) code.innerHTML = highlightToml(plan.toml);
  const block = $('#toml-preview');
  if (block) block.setAttribute('aria-label', 'sync_map.toml ' + plan.size + ' bytes');
}

/* -------------------------------------------------------------------- toasts */

function showToast(kind, title, body) {
  const host = $('#toasts');
  if (!host) return;
  while (host.children.length >= 4) host.removeChild(host.firstElementChild);
  const icon = kind === 'warn' ? 'triangle-alert' : kind === 'ok' ? 'circle-check' : 'circle-alert';
  const toast = document.createElement('div');
  toast.className = 'toast toast--' + (kind === 'warn' ? 'warn' : kind === 'ok' ? 'ok' : 'info');
  toast.setAttribute('role', 'status');
  toast.innerHTML = '<div class="notification">' +
    '<span class="toast__icon"><i data-lucide="' + icon + '"></i></span>' +
    '<div class="toast__body"><strong>' + escapeHtml(title) + '</strong>' +
      (body ? '<span>' + escapeHtml(body) + '</span>' : '') + '</div>' +
    '<button class="delete" type="button" aria-label="' + escapeHtml(t('toast.close')) + '"></button>' +
  '</div>';
  host.appendChild(toast);
  refreshIcons(toast);
  const dismiss = () => {
    if (!toast.isConnected) return;
    toast.classList.add('is-leaving');
    setTimeout(() => toast.remove(), 200);
  };
  toast.querySelector('.delete').addEventListener('click', dismiss);
  setTimeout(dismiss, 4700);
}

async function copyText(text) {
  let ok = false;
  try {
    await navigator.clipboard.writeText(text);
    ok = true;
  } catch (e) {
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      ok = document.execCommand('copy');
      ta.remove();
    } catch (e2) { ok = false; }
  }
  if (ok) showToast('ok', t('common.copy'), t('export.copyOk', { n: text.length }));
  else showToast('warn', t('common.copy'), t('export.copyFail'));
  return ok;
}

/* -------------------------------------------------------------------- dialogs */

function openDialog(html, sizeClass) {
  const layer = $('#dialog-layer');
  const dialog = $('#dialog');
  if (!layer || !dialog) return;
  lastFocus = document.activeElement;
  dialog.className = 'modal-card' + (sizeClass ? ' ' + sizeClass : '');
  dialog.innerHTML = html;
  layer.classList.add('is-active');
  layer.setAttribute('aria-hidden', 'false');
  document.documentElement.classList.add('is-clipped');
  refreshIcons(dialog);
  const target = dialog.querySelector('[data-autofocus]') || dialog.querySelector('input, select, textarea, button');
  if (target) setTimeout(() => target.focus(), 40);
}

function closeDialog() {
  const layer = $('#dialog-layer');
  const dialog = $('#dialog');
  if (!layer || !dialog) return;
  layer.classList.remove('is-active');
  layer.setAttribute('aria-hidden', 'true');
  document.documentElement.classList.remove('is-clipped');
  dialog.innerHTML = '';
  state.dialog = null;
  if (lastFocus && typeof lastFocus.focus === 'function') lastFocus.focus();
  lastFocus = null;
}

function dialogShell(kicker, title, body, foot, sizeClass) {
  return '<header class="modal-card-head">' +
      '<p class="dialog__kicker">' + escapeHtml(kicker) + '</p>' +
      '<p class="modal-card-title" id="dialog-title">' + escapeHtml(title) + '</p>' +
      '<button class="delete" type="button" data-dialog-dismiss aria-label="' + escapeHtml(t('common.close')) + '"></button>' +
    '</header>' +
    '<section class="modal-card-body" tabindex="0">' + body + '</section>' +
    '<footer class="modal-card-foot">' + foot + '</footer>';
}

/* ---- entry dialog -------------------------------------------------------- */

function findDuplicateDest(draft, editingId) {
  const resolved = resolveDest(draft.key, draft.dest).path;
  return state.entries.find((e) => e.id !== editingId && e.sync && resolveDest(e.key, e.dest).path === resolved);
}

function renderEntryDialog() {
  const dialog = state.dialog;
  if (!dialog || dialog.type !== 'entry') return;
  const d = dialog.draft;
  const errors = dialog.errors || {};
  const editing = !!dialog.id;
  const resolved = resolveDest(d.key, d.dest);
  const duplicate = findDuplicateDest(d, dialog.id);
  const plan = planFor(d.size, state.partMiB);

  const errorLine = (key) => errors[key]
    ? '<p class="help is-danger">' + escapeHtml(t(errors[key])) + '</p>'
    : '';

  const body = '<div class="form-stack">' +
    '<p class="dialog__intro">' + escapeHtml(t('form.destHint')) + '</p>' +

    '<div class="field' + (errors.key ? ' is-invalid' : '') + '">' +
      '<label class="label" for="e-key">key</label>' +
      '<div class="control"><input class="input is-small" id="e-key" data-field="key" value="' + escapeHtml(d.key) + '" ' +
        'autocomplete="off" spellcheck="false" ' + (errors.key ? 'data-autofocus' : 'data-autofocus') + '></div>' +
      '<p class="help">' + escapeHtml(t('form.keyHint')) + '</p>' +
      errorLine('key') +
    '</div>' +

    '<div class="field">' +
      '<span class="label">' + escapeHtml(t('form.samples')) + '</span>' +
      '<div class="samples">' +
        SAMPLES.map((sample, i) =>
          '<button class="sample" type="button" data-action="sample" data-sample="' + i + '">' +
            escapeHtml(shortcut(sample.key)) + ' · ' + escapeHtml(fmtBytes(sample.size)) + '</button>'
        ).join('') +
      '</div>' +
    '</div>' +

    '<div class="field' + (errors.dest ? ' is-invalid' : '') + '">' +
      '<label class="label" for="e-dest">dest</label>' +
      '<div class="control"><input class="input is-small" id="e-dest" data-field="dest" value="' + escapeHtml(d.dest) + '" ' +
        'autocomplete="off" spellcheck="false" placeholder="left4dead2/addons/"></div>' +
      errorLine('dest') +
      '<div class="dest-preview" id="dest-preview" style="margin-top:6px">' +
        '<span class="dest-preview__label"><span>' + escapeHtml(t('form.destPreview')) + '</span>' +
          '<span class="tag tag--mini">' + escapeHtml(t('entries.rule.' + resolved.rule)) + '</span></span>' +
        '<span class="dest-preview__arrow">→</span> ' + escapeHtml(resolved.path) +
      '</div>' +
    '</div>' +

    '<div class="columns is-multiline is-variable is-2" style="margin-bottom:0">' +
      '<div class="column is-half field">' +
        '<span class="label">' + escapeHtml(t('form.size')) + '</span>' +
        '<p class="readout" id="e-size">' + escapeHtml(d.size ? fmtBytes(d.size) : '—') + '</p>' +
        '<p class="help">' + escapeHtml(modeBrief(plan) + ' · ' + t('upload.req', { n: plan.requests })) + '</p>' +
      '</div>' +
      '<div class="column is-half field' + (errors.sha ? ' is-invalid' : '') + '">' +
        '<label class="label" for="e-sha">sha256</label>' +
        '<div class="control"><input class="input is-small" id="e-sha" data-field="sha" value="' + escapeHtml(d.sha) + '" ' +
          'autocomplete="off" spellcheck="false" placeholder="' + escapeHtml(t('form.shaPending')) + '"></div>' +
        errorLine('sha') +
      '</div>' +
    '</div>' +

    '<div class="field">' +
      '<label class="checkbox" for="e-sync"><input type="checkbox" id="e-sync" data-field="sync"' + (d.sync ? ' checked' : '') + '> ' +
        '<b>sync</b> · ' + escapeHtml(t('form.syncHint')) + '</label>' +
    '</div>' +

    (duplicate
      ? '<div class="dialog__warn"><span class="icon is-small"><i data-lucide="triangle-alert"></i></span>' +
        '<p>' + escapeHtml(t('form.duplicate', { dest: resolveDest(duplicate.key, duplicate.dest).path })) + '</p></div>'
      : '') +
    (editing
      ? '<p class="help">' + escapeHtml(t('form.editDirty')) + '</p>'
      : '') +
  '</div>';

  const foot = '<span class="dialog__foot-note">' + escapeHtml('key · dest · sync · sha256') + '</span>' +
    '<button class="button" type="button" data-dialog-dismiss>' + escapeHtml(t('common.cancel')) + '</button>' +
    '<button class="button is-primary" type="button" data-action="save-entry">' + escapeHtml(t('common.save')) + '</button>';

  openDialog(dialogShell(t('form.kicker'), t(editing ? 'form.editTitle' : 'form.newTitle'), body, foot), 'modal-card--wide');
}

function openEntryDialog(id) {
  const existing = id ? entry(id) : null;
  state.dialog = {
    type: 'entry',
    id: existing ? existing.id : null,
    errors: {},
    draft: existing
      ? { key: existing.key, dest: existing.dest, size: existing.size, sha: existing.sha || '', sync: existing.sync }
      : { key: '', dest: '', size: 0, sha: '', sync: true }
  };
  renderEntryDialog();
}

function updateDestPreview() {
  if (!state.dialog || state.dialog.type !== 'entry') return;
  const d = state.dialog.draft;
  const box = $('#dest-preview');
  if (!box) return;
  const resolved = resolveDest(d.key, d.dest);
  box.innerHTML = '<span class="dest-preview__label"><span>' + escapeHtml(t('form.destPreview')) + '</span>' +
    '<span class="tag tag--mini">' + escapeHtml(t('entries.rule.' + resolved.rule)) + '</span></span>' +
    '<span class="dest-preview__arrow">→</span> ' + escapeHtml(resolved.path);
  const duplicate = findDuplicateDest(d, state.dialog.id);
  const existing = $('#dup-warning');
  if (existing) existing.remove();
  if (duplicate) {
    const warn = document.createElement('div');
    warn.className = 'dialog__warn';
    warn.id = 'dup-warning';
    warn.innerHTML = '<span class="icon is-small"><i data-lucide="triangle-alert"></i></span><p>' +
      escapeHtml(t('form.duplicate', { dest: resolveDest(duplicate.key, duplicate.dest).path })) + '</p>';
    box.parentElement.appendChild(warn);
    refreshIcons(warn);
  }
}

function validateDraft(d) {
  const errors = {};
  const key = String(d.key || '').trim();
  const dest = String(d.dest || '').trim();
  const sha = String(d.sha || '').trim().toLowerCase();
  if (!key) errors.key = 'entry.err.keyEmpty';
  else if (/^(https?|s3):\/\//i.test(key)) errors.key = 'entry.err.keyUrl';
  if (dest.startsWith('/') || /^[a-zA-Z]:[\\/]/.test(dest) || dest.split(/[\\/]/).includes('..')) {
    errors.dest = 'entry.err.destEscape';
  }
  if (sha && !/^[0-9a-f]{64}$/.test(sha)) errors.sha = 'entry.err.sha';
  return errors;
}

function saveEntry() {
  const dialog = state.dialog;
  if (!dialog || dialog.type !== 'entry') return;
  const errors = validateDraft(dialog.draft);
  if (Object.keys(errors).length) {
    dialog.errors = errors;
    renderEntryDialog();
    return;
  }
  const d = dialog.draft;
  const key = d.key.trim();
  const dest = d.dest.trim();
  const sha = d.sha.trim().toLowerCase();
  if (dialog.id) {
    const e = entry(dialog.id);
    if (e) {
      e.key = key;
      e.dest = dest;
      e.sha = sha;
      e.sync = d.sync;
      if (!d.sync) {
        if (e.status !== 'disabled') e.prevStatus = e.status;
        e.status = 'disabled';
      } else if (e.status === 'disabled') {
        e.status = e.prevStatus || 'draft';
      }
    }
  } else {
    const id = 'e' + (Date.now().toString(36).slice(-4));
    state.entries.push({
      id,
      key,
      dest,
      size: d.size || 0,
      sha: sha || '',
      sync: d.sync,
      status: d.sync ? 'draft' : 'disabled',
      prevStatus: 'draft'
    });
  }
  closeDialog();
  renderEntries();
  renderOverview();
  renderChrome();
  renderBindings();
  renderToml();
  showToast('ok', t('entry.saved'), key);
}

function applySample(index) {
  const dialog = state.dialog;
  const sample = SAMPLES[index];
  if (!dialog || dialog.type !== 'entry' || !sample) return;
  dialog.draft.key = sample.key;
  dialog.draft.size = sample.size;
  dialog.draft.sha = pseudoSha(sample.key + sample.size);
  const keyInput = $('#e-key');
  if (keyInput) keyInput.value = sample.key;
  const shaInput = $('#e-sha');
  if (shaInput) shaInput.value = dialog.draft.sha;
  const sizeEl = $('#e-size');
  if (sizeEl) sizeEl.textContent = fmtBytes(sample.size);
  updateDestPreview();
}

/* ---- delete dialog ------------------------------------------------------- */

function renderDeleteDialog() {
  const dialog = state.dialog;
  if (!dialog || dialog.type !== 'delete') return;
  const e = entry(dialog.id);
  if (!e) { closeDialog(); return; }
  const resolved = resolveDest(e.key, e.dest);

  const summary = '<div class="summary-list">' +
    '<div><dt>key</dt><dd>' + escapeHtml(e.key) + '</dd></div>' +
    '<div><dt>dest</dt><dd>' + escapeHtml(resolved.path) + '</dd></div>' +
    '<div><dt>' + escapeHtml(t('entries.th.size')) + '</dt><dd>' + escapeHtml(fmtBytes(e.size)) + '</dd></div>' +
    '<div><dt>' + escapeHtml(t('entries.th.status')) + '</dt><dd>' + escapeHtml(t('status.' + e.status)) + '</dd></div>' +
  '</div>';

  let body;
  let foot;
  if (dialog.step === 2) {
    body = '<div class="form-stack">' +
      '<div class="dialog__danger"><h4>' + escapeHtml(t('delete.step2.title')) + '</h4>' +
        '<p>' + escapeHtml(t('delete.step2.body', { key: e.key })) + '</p></div>' +
      summary +
    '</div>';
    foot = '<span class="dialog__foot-note">' + escapeHtml(t('delete.remoteHint')) + '</span>' +
      '<button class="button" type="button" data-dialog-dismiss>' + escapeHtml(t('common.cancel')) + '</button>' +
      '<button class="button is-primary" type="button" data-action="delete-entry-confirm">' + escapeHtml(t('delete.step2.confirm')) + '</button>';
  } else {
    body = '<div class="form-stack">' +
      '<p class="dialog__intro">' + escapeHtml(t('delete.body')) + '</p>' +
      summary +
      '<label class="checkline"><input type="checkbox" id="delete-remote"' + (dialog.remote ? ' checked' : '') + ' data-dialog-remote>' +
        '<span>' + escapeHtml(t('delete.remote')) + ' <span class="help" style="display:inline">' + escapeHtml(t('delete.remoteHint')) + '</span></span></label>' +
    '</div>';
    foot = '<button class="button" type="button" data-dialog-dismiss>' + escapeHtml(t('common.cancel')) + '</button>' +
      '<button class="button is-primary" type="button" data-action="delete-entry">' +
        escapeHtml(dialog.remote ? t('delete.continue') : t('common.delete')) + '</button>';
  }

  openDialog(dialogShell(t('delete.kicker'), t('delete.title'), body, foot), 'modal-card--narrow');
}

function openDeleteDialog(id) {
  state.dialog = { type: 'delete', id, step: 1, remote: false };
  renderDeleteDialog();
}

function deleteEntry(opts) {
  const dialog = state.dialog;
  if (!dialog || dialog.type !== 'delete') return;
  const e = entry(dialog.id);
  if (!e) { closeDialog(); return; }
  if (!opts || !opts.remote) {
    if (dialog.remote) {
      dialog.step = 2;
      renderDeleteDialog();
      return;
    }
  }
  const key = e.key;
  state.entries = state.entries.filter((x) => x.id !== e.id);
  state.tasks = state.tasks.filter((task) => task.entryId !== e.id);
  state.recent = state.recent.filter((item) => item.entryId !== e.id);
  closeDialog();
  renderAll();
  showToast('ok', t('delete.done'), opts && opts.remote ? t('delete.doneRemote') : key);
}

/* ---- export dialog ------------------------------------------------------- */

function renderExportDialog() {
  const dialog = state.dialog;
  if (!dialog || dialog.type !== 'export') return;
  const plan = buildExport();
  const first = plan.conflicts[0];
  const summary = '<div class="summary-list">' +
    '<div><dt>' + escapeHtml(t('export.path')) + '</dt><dd>./out/sync_map.toml</dd></div>' +
    '<div><dt>' + escapeHtml(t('export.size')) + '</dt><dd>' + escapeHtml(fmtKB(plan.size)) + '</dd></div>' +
    '<div><dt>' + escapeHtml(t('export.entries')) + '</dt><dd>' + escapeHtml(String(plan.exported.length)) + '</dd></div>' +
    '<div><dt>' + escapeHtml(t('export.sha')) + '</dt><dd>' + escapeHtml(shortSha(plan.sha, 12, 8)) + '</dd></div>' +
  '</div>';

  const blocked = plan.blocked
    ? '<div class="notification banner" style="margin-top:12px">' +
        '<span class="icon is-small"><i data-lucide="triangle-alert"></i></span>' +
        '<div><p><strong>' + escapeHtml(t('export.blocked')) + '</strong> ' +
          escapeHtml(t('export.blockedBody', { n: plan.conflicts.length, dest: first ? first.path : '' })) + '</p></div>' +
        '<div class="banner__actions"><button class="button is-small" type="button" data-action="find-conflict-dialog">' +
          escapeHtml(t('export.find')) + '</button></div>' +
      '</div>'
    : '';

  const body = '<div class="form-stack">' + summary + blocked +
    '<div class="toml-head"><span class="mono">TOML PREVIEW</span><span class="mono">' +
      escapeHtml(t('export.readonly')) + '</span></div>' +
    '<pre class="toml"><code>' + highlightToml(plan.toml) + '</code></pre>' +
    (plan.skipped.length
      ? '<p class="help">' + escapeHtml(t('export.skipNote', { n: plan.skipped.length })) + '</p>'
      : '') +
  '</div>';

  const foot = '<span class="dialog__foot-note">' + escapeHtml(t('export.hint')) + '</span>' +
    '<div class="buttons are-small mb-0">' +
      '<button class="button is-small" type="button" data-action="copy-export">' +
        '<span class="icon is-small"><i data-lucide="copy"></i></span>' + escapeHtml(t('export.copy')) + '</button>' +
      '<button class="button is-small" type="button" data-dialog-dismiss>' + escapeHtml(t('common.close')) + '</button>' +
      '<button class="button is-small is-primary" type="button" data-action="confirm-export"' + (plan.blocked ? ' disabled' : '') + '>' +
        escapeHtml(t('export.confirm')) + '</button>' +
    '</div>';

  openDialog(dialogShell(t('export.dialogKicker'), t('export.title'), body, foot), 'modal-card--wide');
}

function openExportDialog() {
  state.dialog = { type: 'export' };
  renderExportDialog();
}

function confirmExport() {
  const plan = buildExport();
  if (plan.blocked) return;
  state.exportAt = Date.now();
  closeDialog();
  renderToml();
  renderBindings();
  showToast('ok', t('export.done'), t('export.doneBody', { n: plan.exported.length, size: fmtKB(plan.size) }));
}

/* ---- confirm dialog ------------------------------------------------------ */

function openConfirmDialog(config) {
  state.dialog = { type: 'confirm', config };
  const body = '<div class="form-stack"><p class="dialog__intro">' + escapeHtml(t(config.bodyKey)) + '</p></div>';
  const foot = '<button class="button" type="button" data-dialog-dismiss>' + escapeHtml(t('common.cancel')) + '</button>' +
    '<button class="button is-primary" type="button" data-action="' + config.action + '">' + escapeHtml(t(config.confirmKey)) + '</button>';
  openDialog(dialogShell(t(config.kickerKey || 'reset.kicker'), t(config.titleKey), body, foot), 'modal-card--narrow');
}

/* -------------------------------------------------------------------- actions */

function setView(name) {
  if (!VIEWS[name]) return;
  state.view = name;
  try { history.replaceState(null, '', '#' + name); } catch (e) {}
  $$('.view[data-view]').forEach((section) => { section.hidden = section.dataset.view !== name; });
  renderChrome();
  renderHeader();
  renderViewActions();
  renderView();
  renderBindings();
  const scroll = $('.sheet__scroll');
  if (scroll) scroll.scrollTop = 0;
  animateView();
}

function animateView() {
  const head = $('#sheet-head');
  const view = document.querySelector('.view[data-view="' + state.view + '"]');
  [head, view].forEach((el) => {
    if (!el) return;
    el.classList.remove('is-in');
  });
  void document.body.offsetWidth;
  if (head) head.classList.add('is-in');
  if (view) view.classList.add('is-in');
}

function sourceById(id) { return SOURCES.find((s) => s.id === id); }

function pauseTask(id) {
  const task = state.tasks.find((x) => x.id === id);
  if (!task || task.status !== 'uploading') return;
  task.status = 'paused';
  renderUpload();
  renderChrome();
  renderBindings();
  const e = entry(task.entryId);
  showToast('info', t('upload.toast.paused'), e ? e.key : '');
}

function resumeTask(id) {
  const task = state.tasks.find((x) => x.id === id);
  if (!task || (task.status !== 'paused' && task.status !== 'failed' && task.status !== 'cancelled')) return;
  task.status = 'uploading';
  task.error = null;
  renderUpload();
  renderChrome();
  renderBindings();
  const e = entry(task.entryId);
  showToast('info', t('upload.toast.resumed'), e ? e.key : '');
}

function cancelTask(id) {
  const task = state.tasks.find((x) => x.id === id);
  if (!task || task.status === 'completed' || task.status === 'cancelled') return;
  task.status = 'cancelled';
  renderUpload();
  renderChrome();
  renderBindings();
  showToast('info', t('upload.toast.cancelled'), t('upload.keepBreakpoint'));
}

function cleanupTask(id) {
  state.tasks = state.tasks.filter((task) => task.id !== id);
  renderUpload();
  renderChrome();
  renderBindings();
  showToast('ok', t('upload.toast.cleanup'));
}

function retryTask(id) {
  const task = state.tasks.find((x) => x.id === id);
  if (!task) return;
  if (task.status === 'completed') return;
  task.status = 'uploading';
  task.error = null;
  renderUpload();
  renderChrome();
  renderBindings();
  const e = entry(task.entryId);
  showToast('ok', t('upload.toast.retried'), (e ? e.key : '') + ' · ' + t('upload.retryNote'));
}

function pauseAll() {
  let changed = false;
  state.tasks.forEach((task) => {
    if (task.status === 'uploading') { task.status = 'paused'; changed = true; }
  });
  renderUpload();
  renderChrome();
  renderBindings();
  if (changed) showToast('info', t('upload.toast.paused'), '');
}

function resumeAll() {
  let changed = false;
  state.tasks.forEach((task) => {
    if (task.status === 'paused' || task.status === 'cancelled') { task.status = 'uploading'; task.error = null; changed = true; }
  });
  renderUpload();
  renderChrome();
  renderBindings();
  if (changed) showToast('info', t('upload.toast.resumed'), '');
}

function clearBreakpoints() {
  const before = state.tasks.length;
  state.tasks = state.tasks.filter((task) => task.status !== 'cancelled');
  renderUpload();
  renderChrome();
  renderBindings();
  showToast('ok', t('upload.toast.cleanup'), before !== state.tasks.length ? '' : t('upload.noBreakpoints'));
}

function refreshCatalog(button) {
  if (button && button.classList.contains('is-loading')) return;
  if (button) button.classList.add('is-loading');
  setTimeout(() => {
    state.catalog.hit = Math.min(99, state.catalog.hit + (state.catalog.hit < 98 ? 1 : 0));
    state.catalog.refreshedAt = Date.now();
    if (button) button.classList.remove('is-loading');
    renderChrome();
    renderBindings();
    showToast('ok', t('margin.cache.action'), t('margin.cache.toast'));
  }, 850);
}

function focusConflict() {
  const conflicts = findConflicts();
  if (!conflicts.length) return;
  const base = shortcut(conflicts[0].path);
  state.filter = 'all';
  state.query = base;
  state.conflictDismissed = true;
  const search = $('#entry-search');
  if (search) search.value = base;
  updateFilterChips();
  renderEntries();
  renderBindings();
  if (state.dialog) closeDialog();
  setView('entries');
  showToast('info', t('entries.conflict.action'), conflicts[0].path);
}

function resetDemo() {
  const lang = state.lang;
  const themeChoice = state.themeChoice;
  const typeScale = state.typeScale;
  state = createState();
  state.lang = lang;
  state.themeChoice = themeChoice;
  state.typeScale = typeScale;
  document.documentElement.setAttribute('data-type-scale', typeScale);
  initSettingsFields();
  closeDialog();
  renderAll();
  syncTypeScaleUI();
  showToast('ok', t('reset.done'));
}

function handleAction(el) {
  const action = el.dataset.action;
  const id = el.dataset.id;
  switch (action) {
    case 'goto-settings': setView('settings'); break;
    case 'goto-upload': setView('upload'); break;
    case 'goto-entries': setView('entries'); break;
    case 'entry-new': if (state.dialog) closeDialog(); openEntryDialog(null); break;
    case 'entry-edit': openEntryDialog(id); break;
    case 'entry-delete': openDeleteDialog(id); break;
    case 'save-entry': saveEntry(); break;
    case 'sample': applySample(Number(el.dataset.sample)); break;
    case 'delete-entry': deleteEntry({ remote: false }); break;
    case 'delete-entry-confirm': deleteEntry({ remote: true }); break;
    case 'export':
    case 'open-export': openExportDialog(); break;
    case 'confirm-export': confirmExport(); break;
    case 'copy-export': {
      const plan = buildExport();
      copyText(plan.toml);
      break;
    }
    case 'copy-toml': {
      const plan = buildExport();
      copyText(plan.toml);
      break;
    }
    case 'download-toml':
      showToast('info', t('export.title'), t('export.mockDownload'));
      break;
    case 'copy-sha': copyText(el.dataset.sha || ''); break;
    case 'find-conflict':
    case 'find-conflict-dialog': focusConflict(); break;
    case 'dismiss-conflict': state.conflictDismissed = true; renderEntries(); break;
    case 'clear-filters':
      state.filter = 'all';
      state.query = '';
      { const search = $('#entry-search'); if (search) search.value = ''; }
      updateFilterChips();
      renderEntries();
      renderBindings();
      break;
    case 'test-connection':
      setView('settings');
      setTimeout(() => { runProbe(); }, 80);
      break;
    case 'refresh-catalog': refreshCatalog(el); break;
    case 'pause-all': pauseAll(); break;
    case 'resume-all': resumeAll(); break;
    case 'pause-task': pauseTask(id); break;
    case 'resume-task': resumeTask(id); break;
    case 'cancel-task': cancelTask(id); break;
    case 'cleanup-task': cleanupTask(id); break;
    case 'retry-task': retryTask(id); break;
    case 'remove-task': cleanupTask(id); break;
    case 'clear-breakpoints': clearBreakpoints(); break;
    case 'toggle-error':
      state.errorOpen[id] = !state.errorOpen[id];
      renderUpload();
      renderChrome();
      break;
    case 'soon': {
      const source = sourceById(el.dataset.sourceId);
      showToast('warn', t('sources.soon.toast.title'), t('sources.soon.toast.body', { name: source ? t(source.nameKey) : '' }));
      break;
    }
    case 'reset-demo':
      openConfirmDialog({
        titleKey: 'reset.title', bodyKey: 'reset.body', confirmKey: 'reset.confirm',
        action: 'reset-confirm', kickerKey: 'reset.kicker'
      });
      break;
    case 'reset-confirm': resetDemo(); break;
    default: break;
  }
}

/* --------------------------------------------------------------------- events */

function isTypingTarget(target) {
  if (!target) return false;
  const tag = (target.tagName || '').toLowerCase();
  return tag === 'input' || tag === 'textarea' || tag === 'select' || target.isContentEditable;
}

function trapFocus(event) {
  const dialog = $('#dialog');
  if (!dialog) return;
  const focusables = $$('button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])', dialog)
    .filter((el) => el.offsetParent !== null);
  if (!focusables.length) return;
  const first = focusables[0];
  const last = focusables[focusables.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

function bindEvents() {
  document.addEventListener('click', (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;

    if (!target.closest('#theme-dropdown')) closeThemeMenu();

    const langBtn = target.closest('[data-lang]');
    if (langBtn) {
      setLang(langBtn.dataset.lang);
      return;
    }

    const themeOption = target.closest('[data-theme-choice]');
    if (themeOption && themeOption.closest('#theme-dropdown')) {
      applyTheme(themeOption.dataset.themeChoice, { notify: true });
      const trigger = $('#theme-btn');
      if (trigger) trigger.focus();
      return;
    }

    const typeScaleBtn = target.closest('button[data-type-scale]');
    if (typeScaleBtn) {
      applyTypeScale(typeScaleBtn.dataset.typeScale);
      return;
    }

    const dismiss = target.closest('[data-dialog-dismiss]');
    if (dismiss) {
      closeDialog();
      return;
    }

    const copyEl = target.closest('[data-copy]');
    if (copyEl) {
      copyText(copyEl.dataset.copy || '');
      return;
    }

    const filterBtn = target.closest('[data-filter]');
    if (filterBtn) {
      state.filter = filterBtn.dataset.filter;
      updateFilterChips();
      renderEntries();
      renderBindings();
      return;
    }

    const navEl = target.closest('[data-nav]');
    if (navEl) {
      event.preventDefault();
      setView(navEl.dataset.nav);
      return;
    }

    const actionEl = target.closest('[data-action]');
    if (actionEl) {
      /* Native controls own their state; the change handler reacts to them. */
      if (actionEl instanceof HTMLInputElement) return;
      event.preventDefault();
      handleAction(actionEl);
      return;
    }

    if (target.closest('.toast .delete')) {
      const toast = target.closest('.toast');
      if (toast) toast.remove();
    }
  });

  document.addEventListener('change', (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;

    if (target.matches('[data-action="toggle-sync"]')) {
      const e = entry(target.dataset.id);
      if (!e) return;
      if (target.checked) {
        e.sync = true;
        e.status = e.prevStatus && e.prevStatus !== 'disabled' ? e.prevStatus : 'draft';
      } else {
        e.sync = false;
        if (e.status !== 'disabled') e.prevStatus = e.status;
        e.status = 'disabled';
      }
      state.conflictDismissed = false;
      renderEntries();
      renderChrome();
      renderBindings();
      renderToml();
      renderOverview();
      return;
    }

    if (target.id === 'concurrency') {
      state.concurrency = Number(target.value) || 4;
      showToast('info', t('upload.concurrency'), t('settings.concurrencyToast', { n: state.concurrency }));
      renderHeader();
      renderViewActions();
      return;
    }

    if (target.id === 'f-partsize') {
      state.partMiB = Number(target.value) || 48;
      renderEntries();
      renderOverview();
      renderBindings();
      showToast('info', t('settings.strategy.part'), t('settings.strategy.partToast', { n: state.partMiB }));
      return;
    }

    if (target.id === 'f-pathstyle') {
      state.bucket.pathStyle = target.checked;
      return;
    }

    if (target.id === 'e-sync' && state.dialog && state.dialog.type === 'entry') {
      state.dialog.draft.sync = target.checked;
      return;
    }

    if (target.matches('[data-dialog-remote]') && state.dialog && state.dialog.type === 'delete') {
      state.dialog.remote = target.checked;
      renderDeleteDialog();
      return;
    }
  });

  document.addEventListener('input', (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;

    if (target.id === 'entry-search') {
      state.query = target.value;
      renderEntries();
      return;
    }

    if (target.dataset.field && state.dialog && state.dialog.type === 'entry') {
      const field = target.dataset.field;
      if (field === 'sync') state.dialog.draft.sync = target.checked;
      else state.dialog.draft[field] = target.value;
      if (field === 'key' || field === 'dest') updateDestPreview();
      return;
    }
  });

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      if (state.dialog) { closeDialog(); return; }
      if ($('#theme-dropdown') && $('#theme-dropdown').classList.contains('is-active')) {
        closeThemeMenu();
        const trigger = $('#theme-btn');
        if (trigger) trigger.focus();
        return;
      }
    }

    if (state.dialog && event.key === 'Tab') trapFocus(event);

    if (event.key === '/' && !isTypingTarget(event.target) && state.view === 'entries') {
      const search = $('#entry-search');
      if (search) {
        event.preventDefault();
        search.focus();
        search.select();
      }
    }
  });

  const themeBtn = $('#theme-btn');
  if (themeBtn) {
    themeBtn.addEventListener('click', (event) => {
      event.stopPropagation();
      toggleThemeMenu();
    });
  }

  $$('[data-cred]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.credentials = btn.dataset.cred;
      $$('[data-cred]').forEach((b) => {
        const on = b.dataset.cred === state.credentials;
        b.classList.toggle('is-on', on);
        b.setAttribute('aria-pressed', String(on));
      });
      renderSettingsDynamic();
      showToast('info', t('settings.creds.title'), state.credentials === 'environment' ? t('settings.creds.env') : '.env');
    });
  });

  const reveal = $('#reveal-secret');
  if (reveal) {
    reveal.addEventListener('click', () => {
      showToast('warn', t('settings.creds.maskTitle'), t('settings.creds.revealToast'));
    });
  }

  const media = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  if (media) {
    themeMedia = media;
    const onChange = () => {
      if (state.themeChoice === 'system') {
        document.documentElement.setAttribute('data-theme', resolveTheme('system'));
        syncThemeUI();
      }
    };
    if (typeof media.addEventListener === 'function') media.addEventListener('change', onChange);
    else if (typeof media.addListener === 'function') media.addListener(onChange);
  }
}

function setLang(lang) {
  state.lang = lang === 'en-US' ? 'en-US' : 'zh-CN';
  document.documentElement.lang = state.lang;
  try { localStorage.setItem(STORAGE.lang, state.lang); } catch (e) {}
  syncLanguageButtons();
  refreshI18n(document);
  renderAll();
}

function init() {
  state = createState();
  state.lang = readLang();
  state.themeChoice = readThemeChoice();
  state.typeScale = readTypeScale();
  document.documentElement.lang = state.lang;
  document.documentElement.setAttribute('data-theme', resolveTheme(state.themeChoice));
  document.documentElement.setAttribute('data-theme-choice', state.themeChoice);
  document.documentElement.setAttribute('data-type-scale', state.typeScale);

  initSettingsFields();
  bindEvents();
  syncLanguageButtons();
  syncTypeScaleUI();
  refreshI18n(document);
  renderAll();

  if (window.lucide && lucide.createIcons) refreshIcons(document);

  const hash = (location.hash || '').replace('#', '');
  if (VIEWS[hash]) setView(hash);
  else {
    $$('.view[data-view]').forEach((section) => { section.hidden = section.dataset.view !== state.view; });
    animateView();
  }

  uploadTimer = setInterval(tickUploads, 650);
}

function readLang() {
  let lang = 'zh-CN';
  try { lang = localStorage.getItem(STORAGE.lang) || 'zh-CN'; } catch (e) {}
  return lang === 'en-US' ? 'en-US' : 'zh-CN';
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
