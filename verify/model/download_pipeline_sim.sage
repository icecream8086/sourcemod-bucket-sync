#!/usr/bin/env sage
"""download_pipeline_sim.sage — digest 队列 / 单 writer / fsync 的离散事件仿真。

模型（9a388fc）：
  worker:   write 8MB → SHA-256 → queue.Push（满则阻塞）→ ready 置位
  persister: Pop → pwrite 32B；每 batch 条或 100ms → fsync(F)
  收尾：workers join → Close → drain → fsync

参数假设（可在顶部改）：
  chunk = 8MB；每 worker 写带宽 = disk_mbps/W；SHA = 1500 MB/s（单核）
  fsync 延迟：常数（1/10/50/200 ms），单位 ms
仿真到 N 个 chunk 全部完成；统计吞吐、worker 等待、队列高水位、全局停顿（所有 worker 同时阻塞）。

只用标准库，`python3 download_pipeline_sim.sage` 可直接复现。
"""
import heapq
import json

CHUNK_MB = 8
DISK_MBPS = 400.0        # 磁盘总写入带宽
SHA_MBPS = 1500.0        # 单核 SHA-256
N_CHUNKS = 2000
W = 4                    # worker 数
FSYNC_MS = [1, 10, 50, 200]
CAPS = [16, 64, 256]
BATCHES = [16, 64]
SEED = 20261202


class Lcg:
    def __init__(self, seed):
        self.s = seed & 0xFFFFFFFF

    def next(self):
        self.s = (1664525 * self.s + 1013904223) & 0xFFFFFFFF
        return self.s / 4294967296.0


def simulate(cap, batch, fsync_ms, workers=W, n=N_CHUNKS):
    """返回 (throughput_mbps, mean_wait_ms, max_wait_ms, hwm, stalls, stall_p95)."""
    chunk_time = CHUNK_MB / (DISK_MBPS / workers) + CHUNK_MB / SHA_MBPS   # 秒
    fsync_s = fsync_ms / 1000.0

    free = [0.0] * workers          # 每个 worker 空闲时刻
    queue = []                      # 已 push 未 pop 的记录数（用计数即可）
    q_len = 0
    hwm = 0
    done = 0
    # persister 状态
    fsync_until = 0.0
    last_sync = 0.0
    since_sync = 0
    pop_ready = []                  # 到达时间（FIFO 近似：记录到达即可 pop，单 writer 顺序）
    waits = []
    stalls = []                     # (start, duration)
    blocked_at = None
    t = 0.0

    while done < n:
        # 下一个 worker 完成时刻
        i = min(range(workers), key=lambda k: free[k])
        arrive = free[i] + chunk_time
        # 若队列满，等到 persister 能 pop 一个（fsync 结束或本就在跑）
        if q_len >= cap:
            # 需要等到 fsync 结束 + 一个 pop
            wait_start = arrive
            if fsync_until > arrive:
                arrive = fsync_until
            q_len -= 1               # pop 一个，腾出位置
            waits.append((arrive - wait_start) * 1000.0)
            # 记录全局停顿：所有 worker 都在这段等待（近似：队列满且 fsync 进行中）
            if fsync_until > wait_start:
                stalls.append((wait_start, fsync_until - wait_start))
        # push
        q_len += 1
        hwm = max(hwm, q_len)
        since_sync += 1
        done += 1
        # persister 处理：单 writer，pop 后若到批次就 fsync（占住 persister）
        if since_sync >= batch:
            start = max(arrive, fsync_until)
            fsync_until = start + fsync_s
            since_sync = 0
        else:
            # 队列条目由 persister 消费（每次 pop 一个）
            if q_len > 0 and fsync_until <= arrive:
                q_len -= 1
        free[i] = arrive
        t = max(t, arrive)

    total_mb = n * CHUNK_MB
    span = max(max(free), fsync_until)
    tput = total_mb / span if span > 0 else 0.0
    mean_wait = sum(waits) / len(waits) if waits else 0.0
    max_wait = max(waits) if waits else 0.0
    st = sorted(d[1] * 1000.0 for d in stalls)
    p95 = st[int(0.95 * len(st))] if st else 0.0
    return tput, mean_wait, max_wait, hwm, len(stalls), p95


def main():
    rng = Lcg(SEED)
    rows = []
    json_out = {}
    prev_ok = {}
    for fsync_ms in FSYNC_MS:
        for cap in CAPS:
            for batch in BATCHES:
                tput, mw, xw, hwm, nst, p95 = simulate(cap, batch, fsync_ms)
                rows.append([fsync_ms, cap, batch, "%.0f" % tput,
                             "%.2f" % mw, "%.2f" % xw, hwm, nst, "%.1f" % p95])
                json_out["f%d_c%d_b%d" % (fsync_ms, cap, batch)] = {
                    "tput_mbps": round(tput, 1), "mean_wait_ms": round(mw, 2),
                    "max_wait_ms": round(xw, 2), "hwm": hwm,
                    "stalls": nst, "stall_p95_ms": round(p95, 1)}
                assert tput > 0.0, "吞吐为 0"
                assert hwm <= cap, "高水位超过容量"
    # 断言：容量增大 ⇒ 吞吐不降（背压缓解）
    for fsync_ms in FSYNC_MS:
        for batch in BATCHES:
            t16 = simulate(16, batch, fsync_ms)[0]
            t256 = simulate(256, batch, fsync_ms)[0]
            assert t256 >= t16 - 1e-6, "容量 256 吞吐低于 16（fsync=%d）" % fsync_ms
    print("| fsync ms | cap | batch | 吞吐 MB/s | 平均等待 ms | 最大等待 ms | 队列高水位 | 全局停顿次数 | 停顿 p95 ms |")
    print("|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        print("| " + " | ".join(str(x) for x in r) + " |")
    print("```json")
    print(json.dumps({"script": "download_pipeline_sim", "chunks": N_CHUNKS,
                      "workers": W, "chunk_mb": CHUNK_MB, "disk_mbps": DISK_MBPS,
                      "assert": "吞吐>0；高水位<=cap；cap 越大吞吐不降", "by_case": json_out}))
    print("```")


if __name__ == "__main__":
    main()
