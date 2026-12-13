#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <span>
#include <string>

namespace bucket_sync
{

class Sha256
{
public:
    Sha256();

    void Update(std::span<const std::byte> data);
    [[nodiscard]] std::array<std::byte, 32> Final();

    [[nodiscard]] static std::array<std::byte, 32> Hash(std::span<const std::byte> data);
    [[nodiscard]] static std::string Hex(std::span<const std::byte> digest);
    [[nodiscard]] static std::string FileHex(const std::string &path, std::string &error);

    // ISA dispatch controls (tests and forced-scalar debugging).
    [[nodiscard]] static bool ShaNiSupported();
    [[nodiscard]] static bool ShaNiAvailable();
    static void ForceScalar(bool force);

private:
    void Transform(std::span<const std::byte> block);

    std::array<std::uint32_t, 8> state_{};
    std::array<std::uint8_t, 64> buffer_{};
    std::uint64_t total_bytes_ = 0;
    std::size_t buffer_size_ = 0;
};

} // namespace bucket_sync
