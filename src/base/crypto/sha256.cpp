#include "bucket_sync/sha256.h"

#include "sha256_x86.h"

#include <algorithm>
#include <atomic>

#if defined(__i386__) || defined(__x86_64__)
#include <cpuid.h>
#endif
#include <cstring>
#include <fstream>

namespace bucket_sync
{
namespace
{

constexpr std::array<std::uint32_t, 64> kK = {
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1,
    0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3,
    0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786,
    0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147,
    0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13,
    0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
    0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a,
    0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208,
    0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};

constexpr std::uint32_t Rotr(std::uint32_t x, int n)
{
    return (x >> n) | (x << (32 - n));
}

} // namespace

Sha256::Sha256()
{
    state_ = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f,
              0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
}

namespace
{
std::atomic<bool> g_force_scalar{false};

bool DetectShaNi()
{
#if defined(__i386__) || defined(__x86_64__)
    unsigned eax = 0;
    unsigned ebx = 0;
    unsigned ecx = 0;
    unsigned edx = 0;
    if (__get_cpuid_count(7, 0, &eax, &ebx, &ecx, &edx) == 0)
        return false;
    return (ebx & (1u << 29)) != 0;
#else
    return false;
#endif
}
} // namespace

bool Sha256::ShaNiSupported()
{
    static const bool available = DetectShaNi();
    return available;
}

bool Sha256::ShaNiAvailable()
{
    return ShaNiSupported() && !g_force_scalar.load(std::memory_order_relaxed);
}

void Sha256::ForceScalar(bool force)
{
    g_force_scalar.store(force, std::memory_order_relaxed);
}

void Sha256::Transform(std::span<const std::byte> block)
{
    if (ShaNiAvailable())
    {
        sha256_process_x86(state_.data(),
                           reinterpret_cast<const std::uint8_t *>(block.data()),
                           static_cast<std::uint32_t>(block.size()));
        return;
    }

    std::array<std::uint32_t, 64> w{};
    for (std::size_t i = 0; i < 16; ++i)
    {
        w[i] = (static_cast<std::uint32_t>(
                    std::to_integer<unsigned>(block[i * 4]))
                << 24) |
               (static_cast<std::uint32_t>(
                    std::to_integer<unsigned>(block[i * 4 + 1]))
                << 16) |
               (static_cast<std::uint32_t>(
                    std::to_integer<unsigned>(block[i * 4 + 2]))
                << 8) |
               static_cast<std::uint32_t>(
                   std::to_integer<unsigned>(block[i * 4 + 3]));
    }
    for (std::size_t i = 16; i < 64; ++i)
    {
        const std::uint32_t s0 =
            Rotr(w[i - 15], 7) ^ Rotr(w[i - 15], 18) ^ (w[i - 15] >> 3);
        const std::uint32_t s1 =
            Rotr(w[i - 2], 17) ^ Rotr(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }

    std::uint32_t a = state_[0];
    std::uint32_t b = state_[1];
    std::uint32_t c = state_[2];
    std::uint32_t d = state_[3];
    std::uint32_t e = state_[4];
    std::uint32_t f = state_[5];
    std::uint32_t g = state_[6];
    std::uint32_t h = state_[7];

    for (std::size_t i = 0; i < 64; ++i)
    {
        const std::uint32_t s1 = Rotr(e, 6) ^ Rotr(e, 11) ^ Rotr(e, 25);
        const std::uint32_t ch = (e & f) ^ (~e & g);
        const std::uint32_t temp1 = h + s1 + ch + kK[i] + w[i];
        const std::uint32_t s0 = Rotr(a, 2) ^ Rotr(a, 13) ^ Rotr(a, 22);
        const std::uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
        const std::uint32_t temp2 = s0 + maj;

        h = g;
        g = f;
        f = e;
        e = d + temp1;
        d = c;
        c = b;
        b = a;
        a = temp1 + temp2;
    }

    state_[0] += a;
    state_[1] += b;
    state_[2] += c;
    state_[3] += d;
    state_[4] += e;
    state_[5] += f;
    state_[6] += g;
    state_[7] += h;
}

void Sha256::Update(std::span<const std::byte> data)
{
    total_bytes_ += data.size();

    std::size_t offset = 0;
    while (offset < data.size())
    {
        const std::size_t take =
            std::min(buffer_.size() - buffer_size_, data.size() - offset);
        const auto destination =
            std::as_writable_bytes(std::span(buffer_)).subspan(buffer_size_,
                                                                take);
        std::copy(data.subspan(offset, take).begin(),
                  data.subspan(offset, take).end(), destination.begin());
        buffer_size_ += take;
        offset += take;
        if (buffer_size_ == buffer_.size())
        {
            Transform(std::as_bytes(std::span(buffer_)));
            buffer_size_ = 0;
        }
    }
}

std::array<std::byte, 32> Sha256::Final()
{
    const std::uint64_t bit_length = total_bytes_ * 8;
    const std::array<std::byte, 1> pad{std::byte{0x80}};
    Update(pad);

    const std::array<std::byte, 1> zero{std::byte{0}};
    while (buffer_size_ != 56)
        Update(zero);

    std::array<std::byte, 8> length_bytes{};
    const auto length_span = std::span(length_bytes);
    for (std::size_t i = 0; i < length_span.size(); ++i)
        length_span[i] = static_cast<std::byte>(bit_length >> (56 - i * 8));
    Update(length_bytes);

    std::array<std::byte, 32> digest{};
    const auto digest_span = std::span(digest);
    for (std::size_t i = 0; i < 8; ++i)
    {
        digest_span[i * 4] = static_cast<std::byte>(state_[i] >> 24);
        digest_span[i * 4 + 1] = static_cast<std::byte>(state_[i] >> 16);
        digest_span[i * 4 + 2] = static_cast<std::byte>(state_[i] >> 8);
        digest_span[i * 4 + 3] = static_cast<std::byte>(state_[i]);
    }
    return digest;
}

std::array<std::byte, 32> Sha256::Hash(std::span<const std::byte> data)
{
    Sha256 hasher;
    hasher.Update(data);
    return hasher.Final();
}

std::string Sha256::Hex(std::span<const std::byte> digest)
{
    static constexpr std::string_view kHex = "0123456789abcdef";
    std::string out;
    out.reserve(digest.size() * 2);
    for (const std::byte value : digest)
    {
        const auto byte = std::to_integer<unsigned>(value);
        out.push_back(kHex[byte >> 4]);
        out.push_back(kHex[byte & 0x0f]);
    }
    return out;
}

std::string Sha256::FileHex(const std::string &path, std::string &error)
{
    std::ifstream in(path, std::ios::binary);
    if (!in)
    {
        error = "cannot open for sha256: " + path;
        return {};
    }

    Sha256 hasher;
    std::array<char, 64 * 1024> buffer{};
    while (in)
    {
        in.read(buffer.data(), buffer.size());
        const std::streamsize got = in.gcount();
        if (got > 0)
            hasher.Update(std::as_bytes(std::span(buffer)).first(
                static_cast<std::size_t>(got)));
    }
    if (in.bad())
    {
        error = "read error while hashing: " + path;
        return {};
    }
    return Hex(hasher.Final());
}

} // namespace bucket_sync
