#include "bucket_sync/download/sequential.h"

namespace bucket_sync
{

Result<void> SequentialCopy(const SequentialRead &read, ByteSink &sink,
                            const CancellationToken &token,
                            std::span<std::byte> buffer)
{
    if (buffer.empty())
        return Fail("sequential download buffer is empty");

    while (true)
    {
        if (token.IsCancelled())
            return Fail("cancelled");

        Result<std::size_t> got = read(buffer);
        if (!got)
            return Fail(got.error().message);
        if (*got == 0)
            return {};
        if (*got > buffer.size())
            return Fail("sequential read returned more bytes than the buffer");

        Result<void> consumed = sink.Consume(buffer.first(*got));
        if (!consumed)
            return consumed;
    }
}

} // namespace bucket_sync
