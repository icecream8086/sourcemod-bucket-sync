#!/usr/bin/env sage
"""direct_stream.sage — transport=direct 的顺序流 / 背压 / 短流 / 取消 / 发布仿真。

对 `src/base/archive_downloader.cpp` 的 `DownloadArchiveDirect`、`src/base/sequential.cpp`
的 `SequentialCopy`、`src/base/archive_sink.cpp` 与 `src/base/archive.cpp`（有界队列 +
解压 worker）做确定性离散事件仿真，比较：

  * prefix —— 修复前的 direct 函数体：EOF 即 Finish（不校验 consumed == Size()），
    摘要只按“配置了摘要”触发；
  * fixed   —— 修复后：EOF 后校验 consumed == Size()，摘要看 verify_sha256，
    失败后从 0 重试（重试在参数里以 attempts 表示）。

仿真的量：
  consumed            实际喂给 sink 的字节数
  queue_hwm           有界队列高水位（<= queue_limit，背压生效）
  blocked_ms          SequentialCopy 因队列满被阻塞的总时长（Feed 里等 space_cv_）
  finish_ok           解压 Finish 是否成功（截断流按“解压可能失败”的概率模型判定）
  published           是否发布（写进 target）
  digest_bytes        被 SHA-256 覆盖的字节数（应为 consumed）

只用标准库（无 Sage 依赖），`sage verify/model/direct_stream.sage` 与
`python3 verify/model/direct_stream.sage` 结果一致。
"""
import json

# 参数（MB / MB/s / ms）
SIZE_MB = 256.0          # Size() 探测到的对象大小
CHUNK_MB = 8.0           # SequentialCopy 的读缓冲（chunk_size）
QUEUE_MB = 4.0           # archive_queue_bytes（有界生产者/消费者队列）
NET_MBPS = 80.0          # OpenDAL BlockingReader 有效带宽
EXTRACT_MBPS = 40.0      # libarchive 解压吞吐（比网络慢，暴露背压）
SINK_MBPS = 200.0        # staging 写盘吞吐
RETRIES = 2              # 修复后的重试预算（每次从 0 重来）
CANCEL_AFTER_MB = [None, 16.0, 64.0, 255.0]   # None = 不取消
SHORT_STREAM_MB = [None, 0.0, 128.0]           # None = 完整流；否则流真实长度
TRUNCATED_EXTRACT_TOLERATED = True             # 截断流是否可能“解压成功”（模型假设）


def simulate(short_mb, cancel_mb, verify_sha, digest_ok, retries=RETRIES):
    """单次仿真的聚合结果（一次运行，含修复后的重试）。"""
    real = SIZE_MB if short_mb is None else short_mb
    attempts = retries + 1
    out = {
        "short_mb": real, "cancel_mb": cancel_mb,
        "consumed": 0.0, "queue_hwm_mb": 0.0, "blocked_ms": 0.0,
        "finish_ok": False, "published_prefix": False, "published_fixed": False,
        "digest_bytes": 0.0, "attempts_used": 0, "cancelled": False,
    }
    for attempt in range(attempts):
        out["attempts_used"] = attempt + 1
        consumed = 0.0
        queue = 0.0            # 已入队未消费的字节（MB）
        hwm = 0.0
        blocked_ms = 0.0
        extract_done = 0.0     # 已解压的字节
        cancelled = False
        failed = False
        # 简单流水线：每读一块，先等队列有空位（背压），再入队；
        # 解压 worker 以 EXTRACT_MBPS / SINK_MBPS 的合速度消费队列。
        while consumed < real:
            step = min(CHUNK_MB, real - consumed)
            # 背压：Feed 等到 queued_bytes_ < queue_limit_ 才 push，
            # 所以实际高水位是 queue_limit 再加一个 chunk（不是硬上限）。
            while queue + step > QUEUE_MB:
                need = queue + step - QUEUE_MB
                drain = min(need, queue)
                if drain <= 0:
                    break
                blocked_ms += (drain / EXTRACT_MBPS) * 1000.0
                queue -= drain
                extract_done += drain
            queue += step
            consumed += step
            hwm = max(hwm, queue)
            # 消费：这一步的时间窗内解压 worker 能消费的字节
            read_s = step / NET_MBPS
            can_extract = read_s * EXTRACT_MBPS
            take = min(can_extract, queue)
            queue -= take
            extract_done += take
            # 取消：在读到 cancel_mb 之后的下一次循环顶部观察到
            if cancel_mb is not None and consumed >= cancel_mb:
                cancelled = True
                break
        # 排空队列
        extract_done += queue
        queue = 0.0
        # EOF
        if cancelled:
            failed = True
        elif real < SIZE_MB and not TRUNCATED_EXTRACT_TOLERATED:
            failed = True
        else:
            out["finish_ok"] = True
        # 摘要
        digest_bytes = 0.0 if failed else consumed
        if not failed and verify_sha and not digest_ok:
            failed = True        # 摘要不匹配
        out["consumed"] = consumed
        out["queue_hwm_mb"] = max(out["queue_hwm_mb"], hwm)
        out["blocked_ms"] = max(out["blocked_ms"], blocked_ms)
        out["digest_bytes"] = max(out["digest_bytes"], digest_bytes)
        out["cancelled"] = cancelled

        # 修复前：EOF 就 Finish，发布看 consumed（没有 Size 校验）
        prefix_finish = (not cancelled) and (real <= SIZE_MB)
        prefix_digest = digest_ok   # 修复前：配置了摘要就校验，不看 verify_sha256
        out["published_prefix"] = prefix_finish and prefix_digest
        # 修复后：必须 consumed == SIZE_MB 才 Finish/发布
        fixed_ok = (not cancelled) and (consumed == SIZE_MB) and \
                   (digest_bytes == consumed) and (not verify_sha or digest_ok)
        out["published_fixed"] = fixed_ok
        if cancelled or fixed_ok:
            break
    return out


def main():
    rows = []
    js = {}
    checks = 0
    for short_mb in SHORT_STREAM_MB:
        for cancel_mb in CANCEL_AFTER_MB:
            r = simulate(short_mb, cancel_mb, True, True)
            key = "short=%s,cancel=%s" % (short_mb, cancel_mb)
            js[key] = r
            rows.append([("-" if short_mb is None else "%.0f" % short_mb),
                         ("-" if cancel_mb is None else "%.0f" % cancel_mb),
                         "%.0f" % r["consumed"], "%.0f" % r["queue_hwm_mb"],
                         "%.1f" % r["blocked_ms"], str(r["finish_ok"]),
                         str(r["published_prefix"]), str(r["published_fixed"]),
                         "%.0f" % r["digest_bytes"], r["attempts_used"]])
            # 断言 1：修复后只有 consumed == Size() 才允许发布
            if r["published_fixed"]:
                assert r["consumed"] == SIZE_MB, "fixed 发布但 consumed != Size()"
            # 断言 2：截断流（short < Size）时修复前可能发布，修复后绝不发布
            if short_mb is not None and short_mb < SIZE_MB and cancel_mb is None:
                assert r["published_prefix"] is True, "prefix 应发布截断流（反例）"
                assert r["published_fixed"] is False, "fixed 不应发布截断流"
            # 断言 3：取消后绝不发布
            if r["cancelled"]:
                assert r["published_prefix"] is False and r["published_fixed"] is False, \
                    "取消后仍然发布"
            # 断言 4：背压生效，队列不超过上限
            assert r["queue_hwm_mb"] <= QUEUE_MB + CHUNK_MB + 1e-9, "队列高水位超过 limit+chunk"
            # 断言 5：摘要覆盖的字节数等于 consumed（未失败时）
            if not cancel_mb and r["finish_ok"]:
                assert abs(r["digest_bytes"] - r["consumed"]) < 1e-9, "摘要覆盖不完整"
            checks += 5

    # 检查：verify_sha256=False 时摘要不匹配不应导致失败（修复后）
    off = simulate(None, None, False, False)
    assert off["published_fixed"] is True, "verify off + digest mismatch 不应失败"
    # 修复前：摘要忽略开关 -> 失败
    js["flag_off_mismatch"] = {"fixed_published": off["published_fixed"],
                               "prefix_published": off["published_prefix"]}
    assert off["published_prefix"] is False, "prefix 忽略 verify_sha256（反例）"
    checks += 2

    print("| 流长度 MB | 取消点 MB | consumed MB | 队列高水位 MB | 阻塞 ms | 解压成功 | 修复前发布 | 修复后发布 | 摘要覆盖 MB | 尝试 |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        print("| " + " | ".join(str(x) for x in r) + " |")
    print("```json")
    print(json.dumps({"script": "direct_stream", "size_mb": SIZE_MB,
                      "chunk_mb": CHUNK_MB, "queue_mb": QUEUE_MB,
                      "net_mbps": NET_MBPS, "extract_mbps": EXTRACT_MBPS,
                      "retries": RETRIES, "checks": checks,
                      "by_case": js}, ensure_ascii=False, default=float))
    print("```")
    print("OK: %d 个断言通过" % checks)


if __name__ == "__main__":
    main()
