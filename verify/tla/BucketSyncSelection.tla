---- MODULE BucketSyncSelection ----
EXTENDS Naturals, FiniteSets, TLC

\* `sync map k1,k2` 选择逻辑与 RunState 的交互（列表引理已在 Lean 证过，这里只证状态机）。
\* DEFECT 注入：
\*   "NONE"         —— 实现行为（精确匹配）
\*   "IGNORE_FILTER"—— 无视 keys，下载全部
\*   "PREFIX_MATCH" —— 前缀匹配（会误选相似 key）
\* MODE："EMPTY"（空 keys = 全量）/"FILTER"（非空时过滤）

CONSTANTS FILES, KEYS, MODE, DEFECT

\* key 用自然数编码；文件 3 的 key 是 22（用于前缀匹配场景）
KeyOf(f) == IF f = 3 THEN 22 ELSE f

StartsWith(x, k) == k > 0 /\ (x = k \/ (\E d \in 0..9 : x = 10 * k + d))

Exact == {f \in FILES : KeyOf(f) \in KEYS}
Prefix == {f \in FILES : \E k \in KEYS : StartsWith(KeyOf(f), k)}

\* 用户请求的集合（不含缺陷注入）：用于判定"是否只下载了请求的项"
UserRequested == IF MODE = "EMPTY" THEN FILES ELSE Exact

Requested ==
    IF MODE = "EMPTY" THEN FILES
    ELSE IF DEFECT = "IGNORE_FILTER" THEN FILES
    ELSE IF DEFECT = "PREFIX_MATCH" THEN Prefix
    ELSE Exact

VARIABLES state, sel, downloaded, progress, human, force

vars == <<state, sel, downloaded, progress, human, force>>

Init ==
    /\ state = "Idle" /\ sel = {} /\ downloaded = {} /\ progress = 0
    /\ human = 1 /\ force = FALSE

GateOpen == force \/ human = 0

Start ==
    /\ state = "Idle"
    /\ ~GateOpen
    /\ sel' = Requested
    /\ state' = IF Requested = {} THEN "Failed" ELSE "Running"
    /\ downloaded' = {}
    /\ progress' = 0
    /\ UNCHANGED <<human, force>>

\* 下载只允许作用于 sel
Download(f) ==
    /\ state = "Running"
    /\ f \in sel
    /\ f \notin downloaded
    /\ downloaded' = downloaded \union {f}
    /\ progress' = progress + 1
    /\ UNCHANGED <<state, sel, human, force>>

FinishRun ==
    /\ state \in {"Running", "Failed"}
    /\ state' = "Idle"
    /\ UNCHANGED <<sel, downloaded, progress, human, force>>

Next == Start \/ (\E f \in FILES : Download(f)) \/ FinishRun

Spec == Init /\ [][Next]_vars

\* ---- 不变量 ----
\* 1) 任何下载项都在 files 里，且其 key 被请求
SelectedSubset == downloaded \subseteq UserRequested

\* 2) 无匹配 ⇒ 无下载且不进入 Running
NoMatchNoDownload == (Requested = {}) => (downloaded = {} /\ state /= "Running")

\* 3) 空 keys ⇒ selected = files（全量）
EmptyKeysAll == (MODE = "EMPTY" /\ state \in {"Running", "Failed"}) => sel = FILES

\* 4) 只精确匹配（前缀/相似 key 不得被选中）
MultiKeyExact == downloaded \subseteq UserRequested

\* 5) 门禁与选择正交：选择不改 force/human，且门禁关闭时不能 Start
GateUnaffected == human = 1 /\ force = FALSE

\* 6) 单 runner：Running ⇔ sel 非空；失败态不下载
SingleRunner == (state = "Running") => (sel /= {})

\* 8) 实际选择 = Requested（含缺陷注入后的实现选择）
SelMatchesRequested == state \in {"Running", "Failed"} => sel = Requested

\* 7) progress 只累计选中项
ProgressSelected == progress = Cardinality(downloaded)

=============================================================================
