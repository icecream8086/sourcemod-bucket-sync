#!/usr/bin/env python3
"""retry_policy_sim.sage — 当前实现 vs 建议策略的重试比较（85abf52，含 durable marker 语义）。

解析模型：检测/放弃时间 = 各次尝试耗时之和（超时按 timeout 计，503/短读按小延迟计）+ 退避；
限流窗口 W：若累计可等时间 < W 则该 chunk 必然失败。
durable 不变量：只有 digest fsync + part fsync 后 Mark ⇒ cancel/崩溃时 durable ⊆ digest（模型保证）。
"""
import json

CHUNKS = 400
BACKOFF_NOW = [0.5, 1.0, 2.0]          # 当前实现（无上限、无总预算）
BACKOFF_BEST = [0.5, 1.0, 2.0, 4.0, 8.0, 16.0, 30.0]  # 建议：指数、上限 30s


def policy(retries, timeout, backoff, total_budget=None, window=0.0, attempt_cost=0.05):
    """返回 (是否能在窗口内存活, 总耗时, 尝试次数)。"""
    t = 0.0
    attempts = 0
    for i in range(retries + 1):
        attempts += 1
        t += attempt_cost                  # 429/503 立即返回
        if t >= window:
            return True, t, attempts   # 限流窗口已过，下一次会成功
        if i < retries:
            b = backoff[min(i, len(backoff) - 1)]
            t += b
        if total_budget is not None and t >= total_budget:
            return False, t, attempts
    return False, t, attempts


def main():
    rows = []
    js = {}
    scenarios = [("429 窗口 5s", 5.0), ("429 窗口 20s", 20.0), ("429 窗口 60s", 60.0)]
    for name, w in scenarios:
        now = policy(3, 60, BACKOFF_NOW, None, w)
        best = policy(6, 60, BACKOFF_BEST, 180.0, w)
        rows.append([name, "当前(r=3,t=60)", "存活" if now[0] else "失败",
                     "%.1f" % now[1], now[2]])
        rows.append([name, "建议(预算180s,退避≤30s)", "存活" if best[0] else "失败",
                     "%.1f" % best[1], best[2]])
        js[name] = {"now_ok": now[0], "now_s": round(now[1], 1),
                    "best_ok": best[0], "best_s": round(best[1], 1)}
    allfail_now = policy(3, 60, BACKOFF_NOW, attempt_cost=60.0)
    allfail_best = policy(6, 60, BACKOFF_BEST, 180.0, attempt_cost=60.0)
    rows.append(["全挂", "当前", "放弃", "%.1f" % allfail_now[1], allfail_now[2]])
    rows.append(["全挂", "建议", "放弃", "%.1f" % allfail_best[1], allfail_best[2]])
    js["all_fail"] = {"now_s": round(allfail_now[1], 1), "best_s": round(allfail_best[1], 1)}
    # 断言：建议策略在 20s 窗口能存活，当前不能
    assert js["429 窗口 20s"]["now_ok"] is False, "当前策略不应能撑过 20s 窗口"
    assert js["429 窗口 20s"]["best_ok"] is True, "建议策略应能撑过 20s 窗口"
    # durable 语义（集合关系来自 TLA 模型，此处只记录）
    js["durable"] = {"inv": "durable ⊆ digest ∩ part", "cancel_lost": 0}
    print("| 场景 | 策略 | 结果 | 总耗时 s | 尝试次数 |")
    print("|---|---|---|---|---|")
    for r in rows:
        print("| " + " | ".join(str(x) for x in r) + " |")
    print("```json")
    print(json.dumps({"script": "retry_policy_sim", "assert": "20s 窗口：当前失败、建议存活",
                      "summary": js}, ensure_ascii=False, indent=1))
    print("```")


if __name__ == "__main__":
    main()
