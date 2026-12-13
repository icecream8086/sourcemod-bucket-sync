# gui-recon：功能对账（GUI 与服务模块通用）

> **注解是规格，Z3 是证明器，报告是对账单。**

`gui-recon` 用一行装饰器声明功能（entity / CRUD / component / action / FSM /
FSM 关联 / capability），用一个 CLI 输出可进 CI 的对账报告。它不绑定 GUI：
同一套注解既描述 PySide6 的视图和上传状态机，也描述纯后端的订单服务、
支付 FSM 和模块 capability。工具本身不 import 任何业务项目，发行名
`gui-recon`，模块名 `gui_recon`。

它回答四类问题：

1. **FSM 图对不对**：状态是否都可达、迁移是否完整、终态是否泄漏、事件是否冲突；
2. **两个 FSM 能不能按 link 串起来**：用乘积自动机证明“关联事件在某个可达状态对同时可用”；
3. **CRUD 是否补齐**：每个 entity 的 C/R/U/D 是否都有 handler，action 引用是否悬空；
4. **命名与能力是否重复造轮子**：重名、近似名、action 命名规范、capability 覆盖重叠。

---

## 1. 安装与快速开始

依赖 Python 3.11+ 与 `z3-solver`。

```powershell
cd publisher/tools
..\.venv\Scripts\python.exe -m pip install -r requirements.txt
# 或者把工具本身装进环境，得到 gui-recon 命令
..\.venv\Scripts\python.exe -m pip install -e .

# 完整正确示例（纯后端）
..\.venv\Scripts\python.exe -m gui_recon check --module examples.generic_order.app
# GUI + 上传示例
..\.venv\Scripts\python.exe -m gui_recon check --module examples.publisher_entry_upload.app
# 故意写坏的示例：退出码 1，并写出 JSON
..\.venv\Scripts\python.exe -m gui_recon check `
    --module examples.publisher_entry_upload.broken --json report.json
```

`pip install -e .` 之后也可以直接用 console script：

```bash
gui-recon check --config recon.toml
```

退出码：默认 `--fail-on error`（有 error 返回 1）；`--fail-on warning|info`
提高门槛，`--fail-on none` 只出报告。命令本身用错（参数、模块导入失败、
配置非法）返回 2，与“检查发现 error”区分。

---

## 2. 注解 DSL

所有装饰器只给对象挂 marker 并原样返回，不做全局注册；收集发生在 collector
里，因此重复 import 不会污染结果。

| 装饰器 | 挂在哪 | 关键参数 | 语义 |
|---|---|---|---|
| `@entity(name, table=None, description="")` | 类 | 实体名、可选表名 | 一个需要 CRUD 覆盖的实体 |
| `@crud(entity=..., op="C"\|"R"\|"U"\|"D", waived_reason=None)` | 函数/方法 | `waived_reason` 表示显式不做 | 一个 CRUD handler |
| `@component(name, kind="view"\|"service"\|"module"\|"other", title="")` | 类 | kind 决定 action 命名约定 | 视图 / 服务 / 模块 |
| `@screen(name, title="")` | 类 | 等价于 `@component(kind="view")` | GUI 兼容别名 |
| `@action(name, component=None, entity=None, op=None, screen=None)` | 函数/方法 | `screen=` 是 `component=` 别名 | 对外动作；带 `op` 时参与 CRUD 对账 |
| `@fsm(name, initial=..., states=None, terminal=(), description="")` | 类 | `states` 可省略（从迁移推导），`initial` 必填 | 状态机声明 |
| `@transition(event, src=..., dst=..., action=None)` | `@fsm` 类的方法 | `action` 可选，给了必须能解析到已注册 action | 一条迁移 |
| `@link(src="<fsm>.<event>", dst="<fsm>.<event>", description="")` | 函数/方法 | 两端都必须是已注册 FSM 的已声明事件 | 跨 FSM 关联 |
| `@capability(name, provides=[...], description="")` | 函数/方法 | `provides` 是字符串 token（如 `"Order:C"`） | 能力集合，用于查重叠 |

最小完整示例（纯后端，没有任何 GUI 概念）：

```python
from dataclasses import dataclass
from gui_recon import (
    action, capability, component, crud, entity, fsm, link, transition,
)

@entity("Order", table="orders")
@dataclass
class Order:
    order_id: str
    status: str = "created"

@crud(entity="Order", op="C")
def create_order(payload: dict) -> Order: ...
@crud(entity="Order", op="R")
def read_order(order_id: str) -> Order: ...
@crud(entity="Order", op="U")
def update_order(order: Order, **changes) -> Order: ...
@crud(entity="Order", op="D")
def delete_order(order_id: str) -> None: ...

@component("orders", kind="service", title="Order service")
class OrderService:
    @action("orders.create", component="orders", entity="Order", op="C")
    def create(self, payload: dict) -> Order: ...

@fsm("order", initial="created",
     states=["created", "paid", "shipped", "canceled"],
     terminal=["shipped", "canceled"])
class OrderFsm:
    @transition("pay", src="created", dst="paid", action="orders.pay")
    def pay(self) -> None: ...
    @transition("ship", src="paid", dst="shipped")
    def ship(self) -> None: ...
    @transition("cancel", src="created", dst="canceled")
    def cancel(self) -> None: ...

@link(src="payment.capture", dst="order.ship")
def captured_payment_allows_shipping() -> None: ...

@capability("order-crud", provides=["Order:C", "Order:R", "Order:U", "Order:D"])
def order_crud() -> None: ...
```

GUI 项目只需把 `@component(kind="service")` 换成 `@screen(...)`（或
`@component(kind="view")`），action 名用 `<component>.<verb>`。示例见
`examples/publisher_entry_upload/app.py`。

---

## 3. 四层架构边界

| 层 | 文件 | 职责 | 可替换性 |
|---|---|---|---|
| 注解层 | `annotations.py` / `model.py` | 装饰器只挂不可变 marker；数据模型是层间契约 | API 冻结，后加注解不破坏已有项目 |
| 收集器 | `collector.py` | `Collector.collect() -> Registry`；默认 `PythonImportCollector` | 可加 AST / TOML / Qt C++ / 配置文件等后端 |
| 检查器 | `checks/` | 纯函数：Registry → `list[Issue]` | FSM/CRUD/命名/复用各自独立，可单独跑 |
| 报告器 | `report.py` / `cli.py` | Issue/Report、文本与 JSON、退出码 | 可换成 SARIF / JUnit / 自己的 dashboards |

收集器是 **Protocol**，不是基类：

```python
from gui_recon import Collector, PythonImportCollector, Registry

class AstCollector:
    def collect(self) -> Registry: ...   # 自己解析 AST，产出同一 Registry

collector: Collector = PythonImportCollector(["myapp.services"])
registry = collector.collect()
```

**Z3 只出现在 `checks/fsm.py`。** 其他检查是纯 Python 集合/图/字符串运算，
换掉证明器不会影响 CRUD、命名、复用检查；换掉注解来源（AST 等）也不会影响检查器。

---

## 4. 项目配置 `recon.toml`

无配置时用 `--module`；有配置时 `--config` 指向文件，命令行参数覆盖文件值。

```toml
[recon]
modules = ["myapp.ui", "myapp.services"]
fail_on = "error"          # error | warning | info | none
z3_timeout_ms = 5000

[recon.naming]
# {component} / {screen} 会替换成转义后的组件名；用 TOML 字面量字符串保留反斜杠
action = '^{component}\.[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$'

[recon.ignore]
codes = ["NAME_SIMILAR"]
```

优先级：命令行 `--module` > `[recon].modules`；`--fail-on` > `[recon].fail_on`；
`--z3-timeout-ms` > 配置；`--ignore-code` 在配置的忽略码之外追加。

常用命令：

```bash
python -m gui_recon check --config recon.toml
python -m gui_recon check --config recon.toml --module myapp.extra   # 覆盖模块
python -m gui_recon check --module myapp.services --list-annotations
python -m gui_recon check --module myapp.services --json report.json
```

---

## 5. 检查清单：证明什么 / 不证明什么

### 5.1 FSM 图性质（Z3 原生证明）

`checks/fsm.py` 用 `z3.Fixedpoint` 建 datalog：

```text
reach(initial).                 // 初始状态
reach(dst) :- reach(src).       // 每条 @transition
```

对每个状态问 `reach(i)`，`unsat` 即不可达。**这不是 BFS 后贴个 Z3 标签**：
可达性判定本身由 Z3 fixedpoint 引擎完成。

| code | 严重级 | 证明/发现 |
|---|---|---|
| `FSM_EMPTY` | error | 声明了空状态集 |
| `FSM_BAD_INITIAL` | error | initial 不在 states |
| `FSM_UNKNOWN_STATE` | error | 迁移或 terminal 引用了未声明状态 |
| `FSM_NO_EVENTS` | error | 没有任何迁移（事件集为空） |
| `FSM_NONDETERMINISTIC` | error | 同一 `(src, event)` 指向两个不同 dst |
| `FSM_UNREACHABLE_STATE` | error | Z3 证明从 initial 不可达 |
| `FSM_TRANSITION_UNREACHABLE` | error | 迁移的 src（或 dst）不可达，事件永远不触发 |
| `FSM_DEAD_END` | error | 非终态且无出边 |
| `FSM_TERMINAL_HAS_EGRESS` | warning | 终态仍有出边 |
| `FSM_MISSING_ACTION` | error | transition 的 action 引用未注册 |
| `FSM_ORPHAN_TRANSITION` | warning | `@transition` 不在 `@fsm` 类里，被忽略 |
| `FSM_Z3_UNKNOWN` | warning | Z3 超时/unknown（提高 `z3_timeout_ms`） |

**证明的是声明的迁移图**：所有状态从 initial 可达、事件确定、终态封闭。
**不证明**：运行时真的按这张图走、并发下的事件顺序、迁移副作用、Qt 信号是否接对。

### 5.2 FSM 关联（乘积自动机）

对每条 `@link(src="A.e1", dst="B.e2")`：

1. 解析 `<fsm>.<event>`，两端必须已注册（`LINK_BAD_FORMAT` /
   `LINK_UNKNOWN_FSM` / `LINK_UNKNOWN_EVENT`）；
2. 在 Z3 里构造二元关系 `pair(a, b)`：A 的内部迁移、B 的内部迁移，
   以及 link 的同步迁移（A.e1 与 B.e2 同一步发生）；
3. 再建 `enabled_A(e1)`、`enabled_B(e2)`，问是否存在可达 `(a, b)` 使两者同时 enabled；
   不可达 → `LINK_UNREACHABLE`（error），hint 给出双方事件可用的状态集合。

当存在多个 FSM 但零 link 时报告 `FSM_UNLINKED`（多个 FSM 为 warning，单个为 info），
并跳过乘积检查；只有一条 link 也不代表“关联充分”，它只证明这一条。

**证明的是图上的联合可达性**。**不证明**运行时副作用顺序、失败重试语义、消息总线是否真投递。

### 5.3 CRUD（集合覆盖）

- 每个 entity 的 C/R/U/D 都必须有 `@crud`：缺失 `CRUD_MISSING_OP`（error）；
- 有 `waived_reason` 的缺失算显式豁免：`CRUD_WAIVED`（warning）；
- `@action` 带 `op` 时，entity/op 必须存在：否则 `CRUD_ORPHAN_ACTION`（error）；
- 同一 `(entity, op)` 多个 handler：`CRUD_DUPLICATE_HANDLER`（warning）；
- 同一 handler 被多个 `(entity, op)` 复用：`CRUD_SHARED_HANDLER`（info）。

这是**声明层的集合覆盖**，与 UI 无关：服务模块里的 `@crud` 函数同样计入。
**不证明** handler 真能工作、权限是否正确、事务边界是否合理。

### 5.4 命名（启发式）

- entity/component/fsm/action 各自跨模块重名 → `NAME_DUPLICATE`（error）；
- 单个 FSM 内 state 重名 → `NAME_DUPLICATE`（error）；
- action 名不匹配配置的正则 → `NAME_BAD_ACTION`（warning）；
- action 名不以所属 component 前缀开头 → `NAME_BAD_ACTION`（warning）；
- action 引用的 component/entity、crud 引用的 entity 不存在 → `NAME_UNKNOWN_REF`（error）；
- 同类型名字 `difflib.SequenceMatcher` 相似度 ≥ 0.9 → `NAME_SIMILAR`（info），
  用于发现 `EntryView` / `EntriesView` 这类近似拼写。

命名是**字符串启发式**，不读懂语义；它不判断名字是否“好”，只判断是否冲突/可疑。
不同命名空间允许同名（例如 `upload` 视图与 `upload` 状态机可以共存），
重名检查按类型进行。

没有 view 的项目不会因为没有 `@screen` 报错——component 的 kind 可以是
`service` / `module` / `other`，报告不会要求“缺页面”。

### 5.5 复用（capability 重叠）

- 两个 capability 的 `provides` 有交集 → `REUSE_OVERLAP`（warning，列出交集）；
- 完全相同 → `REUSE_DUPLICATE`（warning，只报 duplicate 不重复报 overlap）；
- 同一 entity/op token 被 3 个及以上 capability 提供 → 额外 `REUSE_OVERLAP`（token 级）。

capability 的 token 是人工声明的字符串，检查只做集合比较。
**不根据代码 clone 判断**（不会发现“两个函数长得一样”），这是刻意的：
语义重复需要人判断，工具只把“声明的能力面重叠”摆出来。

---

## 6. 报告

文本按 severity 分组，每行 `CODE subject: message (hint: ...)`，末尾 summary：

```text
error (2)
  CRUD_MISSING_OP entity:BucketProfile/U: no @crud(...) handler is declared
  FSM_UNREACHABLE_STATE fsm:entry_lifecycle:state:orphaned: ...
warning (1)
  REUSE_OVERLAP capability:entry-read|entry-read-write: 1 shared capability token(s): MapEntry:R
summary: 2 errors, 1 warnings, 0 infos
```

JSON（`schema_version` 固定为 1，issue 字段稳定，便于其他项目接 CI）：

```json
{
  "schema_version": 1,
  "tool_version": "0.1.0",
  "generated_at": "2026-01-01T00:00:00Z",
  "summary": {"error": 1, "warning": 0, "info": 0, "total": 1},
  "issues": [
    {
      "code": "LINK_UNREACHABLE",
      "severity": "error",
      "subject": "link:A.go->B.jump",
      "message": "no reachable product state enables both events; the link never fires",
      "hint": "A.go enabled in ['a0']; B.jump enabled in ['b2']"
    }
  ]
}
```

issue 按 `(severity, code, subject, message, hint)` 稳定排序；`tool_version`
与 JSON 结构属于兼容契约，新增 code 不会改已有 code 的含义。

---

## 7. 示例

| 示例 | 位置 | 覆盖 |
|---|---|---|
| 纯后端订单/支付 | `examples/generic_order/app.py` | Order 实体 + 完整 CRUD、service component、order/payment 两个 FSM、`payment.capture -> order.ship` link、capability。**无任何 GUI 概念** |
| GUI + 上传 | `examples/publisher_entry_upload/app.py` | `@screen` 的 entries/upload、MapEntry/BucketProfile CRUD、upload FSM（idle/uploading/paused/completed/failed）、entry_lifecycle FSM、`upload.completed -> entry_lifecycle.mark_uploaded` |
| 故意写坏 | `examples/publisher_entry_upload/broken.py` | 不可达状态、缺 CRUD、重名、近似名、能力重叠/重复、断链、坏命名 |

```bash
python -m gui_recon check --module examples.generic_order.app             # exit 0
python -m gui_recon check --module examples.publisher_entry_upload.app    # exit 0
python -m gui_recon check --module examples.publisher_entry_upload.broken # exit 1
```

---

## 8. 后端用法（没有 GUI 也能用）

后端/服务/纯模块项目：

1. 给聚合根或表实体加 `@entity`，给仓储/服务里的读写函数加 `@crud`；
2. 给服务类加 `@component(name, kind="service")`，方法加
   `@action("<module>.<verb>", component=..., entity=..., op=...)`；
   action 名允许点分子路径（`orders.batch.create`），但必须以 component 名开头；
3. 状态机照常用 `@fsm` / `@transition`，跨服务状态机用 `@link`；
4. 不需要声明任何 `@screen`，报告不会要求 view；
5. 用 `recon.toml` 的 `modules` 收集多个包，接进 CI。

`examples/generic_order/app.py` 就是这一形态，可 `--module` 直接跑通。

---

## 9. 在其他项目接入（5 步）

1. **安装**：从本仓库 `pip install -e publisher/tools`（发布到私有源后
   `pip install gui-recon` 同名可用），依赖只多一个 `z3-solver`；
2. **声明实体与 CRUD**：`@entity` + 每个 entity 的 `@crud` 四件套
   （确实不做的写 `waived_reason`）；
3. **声明功能面**：`@component`（view/service/module）+ `@action`，
   action 名用 `<component>.<verb>`；
4. **声明状态机与关联**：`@fsm` / `@transition` / `@link`，可选
   `@capability` 标记能力包；
5. **接 CI**：写 `recon.toml`（modules + fail_on + ignore），在流水线跑
   `gui-recon check --config recon.toml --json artifacts/recon.json`，
   按退出码卡门禁。

注解是增量接入的：先只声明 FSM 与 link 也能跑（CRUD/命名检查在无色时不出噪音）。
工具不会自动推断代码结构，MVP 不解析 AST；`Collector` 已预留后端替换点。

---

## 10. 自举（dogfood）

工具用自己检查自己：`gui_recon/selfcheck.py` 用本工具的注解描述本工具的真实
函数与状态机（`@action` 直接打在 `PythonImportCollector.collect`、
`checks.fsm.check_fsm`、`Report.render_text`、`cli.main` 等真实 callable 上，
不是空壳）。

```powershell
cd publisher/tools
..\.venv\Scripts\python.exe -m gui_recon check --module gui_recon.selfcheck --list-annotations
```

真实输出：

```text
modules (1): gui_recon.selfcheck
entities (0): -
components (5): checks.crud [service], checks.fsm [service], cli [service], collector [service], report [service]
fsms (2): recon_run(initial=idle, states=5), reporting(initial=ready, states=3)
actions (8): checks.crud.check, checks.fsm.check, checks.fsm.link, cli.main, collector.collect, collector.scan, report.json, report.text
links (1): recon_run.checked -> reporting.write
capabilities (3): crud-coverage[CRUD:coverage], fsm-link[FSM:link], fsm-reachability[FSM:reachability]
no issues found
summary: 0 errors, 0 warnings, 0 infos
```

自举覆盖：component/action 命名、FSM 静态与 Z3 可达性（`recon_run` 5 状态全可达、
终态封闭）、第二条 FSM `reporting`、link 乘积可达性、capability 无重叠。
**不覆盖 CRUD**：工具自身没有“需要 C/R/U/D 的实体”，为了过检查而假造一个
entity + 四个空 handler 只会让注解说谎，所以 `selfcheck.py` 明确不声明 entity。
它证明的是“工具能检查工具自己的声明”，**不证明**注解本身描述了全部真实代码——
注解仍是人工声明，需要 code review 与覆盖率兜底。

---

## 11. 和现成工具比，为什么还要这层

| 方案 | 是什么 | 为什么不够 |
|---|---|---|
| `z3-solver` | SMT/fixedpoint 引擎 | 只是引擎，没有注解层、没有 CRUD/命名/复用对账，业务里要手写模型规则 |
| AltWalker / GraphWalker | 模型驱动测试执行 | 跑模型生成测试路径，不做静态完整性证明（“所有状态可达”仍需另证） |
| `hypothesis.stateful` | 随机状态机测试 | 采样能发现反例，但不能证明“所有状态可达/迁移完整” |
| `transitions` | 运行时 FSM 库 | 只是运行库，不校验图性质 |
| `pyModelChecking` | CTL/LTL 模型检查 | 要手写模型，且不覆盖 CRUD/命名/复用 |
| `import-linter` / `pytest-archon` | import 架构约束 | 只查依赖方向，不懂 FSM/CRUD |
| `jscpd` / `pylint duplicate-code` | 代码克隆检测 | 只比文本/结构，不懂 capability 语义与 FSM 语义 |

结论：没有“业务代码装饰器 + Z3 原生可达性 + CRUD/FSM/命名/复用对账 + 稳定
JSON 报告”的现成组合。逐项拼装（自己写模型、自己接 CI、自己维护 code 列表）
比维护这层薄工具更贵；这层的核心代码约 1k 行，注解 API 稳定后增量成本很低。

---

## 12. 局限（请当真）

1. **注解可能说谎**：工具证明的是“声明的图/集合”的性质。漏标一个迁移、
   写错一个 `@crud`，报告就会“全绿但错误”。需要 code review、测试覆盖率、
   以及把注解当成 PR 的一部分来审。
2. **不解析 PySide6 控件树**：MVP 不检查按钮是否真的连到 action、信号槽是否接对；
   action 只是声明层。
3. **link 只建图，不验证运行时副作用**：乘积自动机证明“两个事件在某个可达
   状态对同时可用”，不证明消息总线真的投递、失败回滚是否发生。
4. **Z3 只证明已声明的迁移**：没声明的行为不在证明范围；`FSM_Z3_UNKNOWN`
   时结论是“未知”而非“通过”。
5. **命名/复用是启发式**：相似度阈值、capability token 都是人工约定，
   会有误报/漏报；可按 code 忽略。
6. **MVP 不做 AST 自动推断**：装饰器 + import 收集；注解必须真的被 import。
   `Collector` Protocol 已为 AST / TOML / C++ 后端留位。
7. **单进程、静态分析**：不启动 GUI、不访问网络、不执行被测项目的业务函数
   （除 import 本身）。

---

## 13. 接入 pytest / CI

在项目测试里加一条（把 `gui_recon` 当普通依赖）：

```python
# tests/test_recon.py
from gui_recon.checks import CheckContext, run_all
from gui_recon.collector import PythonImportCollector

def test_functional_reconciliation_is_green():
    registry = PythonImportCollector(["myapp.services", "myapp.ui"]).collect()
    issues = run_all(registry, CheckContext(z3_timeout_ms=10_000))
    assert not [issue for issue in issues if issue.severity.value == "error"], [
        f"{issue.code} {issue.subject}: {issue.message}" for issue in issues
    ]
```

CI（GitHub Actions 片段）：

```yaml
- name: Functional reconciliation
  run: |
    pip install -e publisher/tools
    gui-recon check --config recon.toml --fail-on error --json recon-report.json
- name: Upload report
  if: always()
  uses: actions/upload-artifact@v4
  with:
    name: recon-report
    path: recon-report.json
```

`--fail-on warning` 用于把“缺 CRUD、能力重叠、近似命名”也当门禁；迁移期先用
`--fail-on error`，在 `[recon.ignore].codes` 里逐步清债。

---

## 14. 目录

```text
publisher/tools/
  pyproject.toml            # 发行名 gui-recon，console script，依赖 z3-solver
  requirements.txt
  recon.example.toml        # 复制成项目根 recon.toml
  README.md
  gui_recon/
    __init__.py             # 公共 API（装饰器 + Registry/Collector）
    annotations.py          # 装饰器与 marker 挂载
    model.py                # Entity/Crud/Component/Action/FSM/Transition/Link/Capability
    collector.py            # Collector Protocol、PythonImportCollector、RegistryBuilder
    config.py               # recon.toml 解析与默认值
    report.py               # Issue/Report、文本/JSON、退出码、schema_version
    cli.py / __main__.py    # gui-recon check
    selfcheck.py            # 自举注解（dogfood）
    checks/
      fsm.py                # 唯一 import z3 的地方：可达性 + 乘积自动机
      crud.py
      names.py
      reuse.py
  examples/
    generic_order/          # 纯后端：订单 + 支付
    publisher_entry_upload/ # GUI + 上传；含 broken.py
  tests/                    # pytest，覆盖 Z3 可达性/link 不可达/CLI/报告/自举
```

测试：

```powershell
cd publisher/tools
..\.venv\Scripts\python.exe -m pytest -q
```
