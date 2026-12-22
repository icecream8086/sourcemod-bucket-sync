#include "bucket_sync/async.h"
#include "bucket_sync/extension/player_gate.h"

#include <atomic>
#include <chrono>
#include <iostream>
#include <latch>
#include <stdexcept>
#include <string_view>
#include <thread>

namespace
{

int g_failures = 0;

void Check(bool condition, std::string_view what)
{
    if (!condition)
    {
        std::cerr << "FAIL: " << what << '\n';
        ++g_failures;
    }
}

} // namespace

int main()
{
    {
        bucket_sync::ChunkPool pool(1024, 2);
        Check(pool.ChunkSize() == 1024, "chunk size");
        Check(pool.Capacity() == 2, "chunk count");
        auto first = pool.TryAcquire();
        auto second = pool.TryAcquire();
        Check(static_cast<bool>(first) && static_cast<bool>(second),
              "two buffers acquired");
        Check(!pool.TryAcquire(), "pool exhausted returns empty");
        pool.Release(first);
        Check(static_cast<bool>(pool.TryAcquire()), "released buffer reusable");
    }

    {
        std::atomic<int> completed{0};
        std::latch done(8);
        bucket_sync::WorkerPool pool(2, 16);
        for (int i = 0; i < 8; ++i)
        {
            const bool accepted = pool.TrySubmit([&](bucket_sync::CancellationToken &token) {
                if (!token.IsCancelled())
                {
                    completed.fetch_add(1, std::memory_order_relaxed);
                    done.count_down();
                }
            });
            Check(accepted, "task accepted");
        }
        done.wait();
        pool.RequestStop();
        pool.Join();
        Check(completed.load() == 8, "all tasks completed");
        Check(!pool.TrySubmit([](bucket_sync::CancellationToken &) {}),
              "submit rejected after stop");
    }

    {
        std::atomic<bool> started{false};
        std::atomic<bool> observed_cancel{false};
        bucket_sync::WorkerPool pool(2, 4);
        Check(pool.TrySubmit([&](bucket_sync::CancellationToken &token) {
                  started.store(true, std::memory_order_release);
                  for (int i = 0; i < 2000; ++i)
                  {
                      if (token.IsCancelled())
                      {
                          observed_cancel.store(true, std::memory_order_release);
                          return;
                      }
                      std::this_thread::sleep_for(std::chrono::milliseconds(1));
                  }
              }),
              "long task accepted");

        while (!started.load(std::memory_order_acquire))
            std::this_thread::sleep_for(std::chrono::milliseconds(1));

        const auto begin = std::chrono::steady_clock::now();
        pool.RequestStop();
        pool.Join();
        const auto elapsed = std::chrono::steady_clock::now() - begin;
        Check(observed_cancel.load(std::memory_order_acquire), "worker observed cancel");
        Check(elapsed < std::chrono::seconds(2), "cancel does not wait for full task");
    }

    {
        bucket_sync::PlayerGate gate;
        Check(gate.IsEmpty(), "gate starts empty");
        gate.OnClientConnected();
        gate.OnClientConnected();
        Check(gate.PlayerCount() == 2, "gate counts connects");
        gate.OnClientDisconnected();
        Check(gate.PlayerCount() == 1, "gate counts disconnects");
        gate.SetPlayerCount(0);
        Check(gate.IsEmpty(), "gate reset to empty");
        gate.OnClientDisconnected();
        Check(gate.PlayerCount() == 0, "underflow clamped");
    }

    {
        std::atomic<int> errors{0};
        std::latch reported(1);
        bucket_sync::WorkerPool pool(
            1, 4, [&](std::string_view message) {
                Check(message.find("boom") != std::string_view::npos,
                      "exception message propagated");
                errors.fetch_add(1, std::memory_order_relaxed);
                reported.count_down();
            });
        Check(pool.TrySubmit([](bucket_sync::CancellationToken &) {
                  throw std::runtime_error("boom");
              }),
              "throwing task accepted");
        reported.wait();
        pool.RequestStop();
        pool.Join();
        Check(errors.load(std::memory_order_relaxed) == 1,
              "thread exception reported once");
        Check(pool.Token().IsCancelled(),
              "thread exception cancels worker pool");
    }

    if (g_failures != 0)
    {
        std::cerr << g_failures << " test(s) failed\n";
        return 1;
    }
    std::cout << "async tests passed\n";
    return 0;
}
