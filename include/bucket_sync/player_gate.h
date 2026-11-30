#pragma once

#include <atomic>
#include <cstddef>

namespace bucket_sync
{

// Player presence gate. The SourceMod layer is the only writer: it installs an
// IClientListener (IPlayerHelpers.h) and calls SetPlayerCount() from
// OnClientConnected / OnClientDisconnected. No game-specific hooks are needed,
// so the same core works on any SourceMod game.
class PlayerGate
{
public:
    void SetPlayerCount(int count) noexcept
    {
        players_.store(count < 0 ? 0 : count, std::memory_order_relaxed);
    }

    void OnClientConnected() noexcept
    {
        players_.fetch_add(1, std::memory_order_relaxed);
    }

    void OnClientDisconnected() noexcept
    {
        int current = players_.load(std::memory_order_relaxed);
        while (current > 0 &&
               !players_.compare_exchange_weak(current, current - 1,
                                               std::memory_order_relaxed))
        {
        }
    }

    [[nodiscard]] int PlayerCount() const noexcept
    {
        return players_.load(std::memory_order_relaxed);
    }

    [[nodiscard]] bool IsEmpty() const noexcept { return PlayerCount() == 0; }

private:
    std::atomic<int> players_{0};
};

} // namespace bucket_sync
