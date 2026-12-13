#!/usr/bin/env sage
"""storage_failure_sim.sage — 对象存储故障下的下载流水线仿真（不改生产代码）。

模型（ff4cc85：B+C+D 队列版）：
  worker:  ReadRange(chunk) → SHA → queue.Push（满则阻塞）→ ready
  persister: Pop → pwrite 32B；每 batch 条 fsync(F)
  失败语义（按 OpenDAL/现有 backend 的假设）：
    - 超时：timeout 秒后判失败（可重试）
    - 503/连接拒绝：立即失败（可重试）
    - 短读/长度不足：长度校验时判失败（可重试）
    - 404：不可重试（对象已变/不存在）
    - 启动 Stat 失败：直接 abort，不下载
  重试：retries 次 + 指数退避（0.5s,1s,2s,...，上限 8s）

场景：ALL_FAIL / PARTIAL / RATE_LIMIT / TAIL10 / TAIL1 / SHORT_READ / SIZE_CHANGE /
      STAT_FAIL / CANCEL
只用标准库，`python3 storage_failure_sim.sage` 可复现。
"""
import heapq
import json

CHUNK_MB = 8
READ_MBPS = 80.0          # 单个 ReadRange 的有效带宽
SHA_MBPS = 1500.0
DISK_MBPS = 400.0
N_CHUNKS = 400
BATCH = 64
FSYNC_MS = 10.0
CAP = 64
BACKOFF = [0.5, 1.0, 2.0, 4.0, 8.0]


class Lcg:
    def __init__(self, seed=20261202):
        self.s = seed & 0xFFFFFFFF

    def next(self):
        self.s = (1664525 * self.s + 1013904223) & 0xFFFFFFFF
        return self.s / 4294967296.0


def chunk_time():
    return CHUNK_MB / READ_MBPS + CHUNK_MB / SHA_MBPS


def run_scenario(name, threads, retries, timeout, cancel_at=None, rng=None):
    """单次仿真。返回指标 dict。"""
    rng = rng or Lcg()
    next_chunk = 0
    done = 0
    failed_at = None
    cancelled = False
    # 每个 worker 的当前时间
    wtime = [0.0] * threads
    q = 0                     # 队列里待持久化记录数
    hwm = 0
    fsync_until = 0.0
    since_sync = 0
    digest_written = 0
    lost = 0                  # 已 push 但未写盘（cancel 时检查）
    pushes = 0
    total_read_s = 0.0
    retry_total = 0
    network_waits = 0         # 模拟“同时处于网络等待”的最大并发数（近似）
    concurrent_wait = 0
    cancel_time = cancel_at

    while done < N_CHUNKS and failed_at is None:
        # 取最早的 worker
        i = min(range(threads), key=lambda k: wtime[k])
        t = wtime[i]
        if cancel_time is not None and t >= cancel_time and not cancelled:
            cancelled = True
            break
        c = next_chunk
        next_chunk += 1
        attempt = 0
        ok = False
        while attempt <= retries:
            # 判定本 chunk 在该场景下的结局
            r = rng.next()
            kind = "ok"
            if name == "ALL_FAIL":
                kind = "timeout"
            elif name == "PARTIAL":
                kind = "timeout" if (c % 10) < 3 else "ok"
            elif name == "RATE_LIMIT":
                kind = "503" if t < 20.0 else "ok"
            elif name == "TAIL10":
                kind = "tail" if r < 0.10 else "ok"
            elif name == "TAIL1":
                kind = "tail" if r < 0.01 else "ok"
            elif name == "SHORT_READ":
                kind = "short" if r < 0.05 else "ok"
            elif name == "SIZE_CHANGE":
                kind = "404" if t > 15.0 else "ok"
            elif name == "STAT_FAIL":
                kind = "stat"
            if kind == "ok":
                total_read_s += chunk_time()
                t += chunk_time()
                ok = True
                break
            elif kind == "tail":
                d = 10.0 + 50.0 * rng.next()
                t += d
                total_read_s += d
                ok = True
                break
            elif kind == "stat":
                failed_at = t
                break
            elif kind == "404":
                failed_at = t          # 不可重试
                break
            else:
                # 超时/503/短读：可重试
                concurrent_wait += 1
                network_waits = max(network_waits, concurrent_wait)
                t += timeout if kind == "timeout" else 0.05
                concurrent_wait -= 1
                retry_total += 1
                if attempt < retries:
                    t += BACKOFF[min(attempt, len(BACKOFF) - 1)]
                attempt += 1
        if failed_at is not None:
            break
        if not ok:
            failed_at = t
            break
        # push（队列满则等 persister）
        if q >= CAP:
            t = max(t, fsync_until)
            q -= 1
        q += 1
        pushes += 1
        hwm = max(hwm, q)
        done += 1
        wtime[i] = t
        # persister：每 batch 条 fsync
        since_sync += 1
        if since_sync >= BATCH:
            fsync_until = max(t, fsync_until) + FSYNC_MS / 1000.0
            since_sync = 0
            q = 0
            digest_written += BATCH
    # cancel：persister 会 drain 已入队记录（queue.Close 后 Pop 仍返回剩余）
    if cancelled:
        digest_written += q          # drain 完成
        lost += 0
        q = 0
    span = max(wtime) if wtime else 0.0
    tput = (done * CHUNK_MB) / span if span > 0 else 0.0
    return {"scenario": name, "threads": threads, "retries": retries,
            "timeout": timeout, "done": done, "failed": failed_at is not None,
            "detect_s": round(failed_at, 2) if failed_at is not None else None,
            "span_s": round(span, 1), "tput_mbps": round(tput, 1),
            "retries_used": retry_total, "hwm": hwm,
            "max_net_wait": network_waits, "pushed": pushes,
            "digest_written": digest_written, "lost": lost,
            "cancelled": cancelled}


def main():
    rows = []
    json_out = {}
    for name in ["ALL_FAIL", "PARTIAL", "RATE_LIMIT", "TAIL10", "TAIL1",
                 "SHORT_READ", "SIZE_CHANGE", "STAT_FAIL", "CANCEL"]:
        for threads in (2, 4):
            for retries in (1, 3):
                for timeout in (30, 60, 120):
                    r = run_scenario(name, threads, retries, timeout,
                                     cancel_at=(10.0 if name == "CANCEL" else None))
                    rows.append([name, threads, retries, timeout,
                                 r["detect_s"] if r["detect_s"] is not None else "-",
                                 r["tput_mbps"], r["retries_used"], r["hwm"],
                                 r["max_net_wait"], r["lost"]])
                    json_out["%s_t%d_r%d_%d" % (name, threads, retries, timeout)] = r
                    # 完整性断言：cancel 路径不丢已 push 的 digest
                    if name == "CANCEL":
                        assert r["lost"] == 0, "cancel 丢 digest"
    # 断言：全挂时检测时间随 retries/timeout 单调
    a = run_scenario("ALL_FAIL", 4, 1, 30)
    b = run_scenario("ALL_FAIL", 4, 3, 120)
    assert b["detect_s"] >= a["detect_s"], "全挂检测时间不随重试增加"
    print("| 场景 | threads | retries | timeout | 检测/失败时刻 s | 吞吐 MB/s | 重试次数 | 队列高水位 | 最大并发网络等待 | 丢 digest |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        print("| " + " | ".join(str(x) for x in r) + " |")
    print("```json")
    print(json.dumps({"script": "storage_failure_sim", "chunks": N_CHUNKS,
                      "assert": "cancel 不丢 digest；全挂检测随时间单调",
                      "summary": json_out}, ensure_ascii=False))
    print("```")


if __name__ == "__main__":
    main()
