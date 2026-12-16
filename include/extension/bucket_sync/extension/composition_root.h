#pragma once

#include "bucket_sync/extension/sync_dependencies.h"
#include "bucket_sync/extension/status_view_model.h"

#include <cstddef>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace bucket_sync
{

// The only place that knows concrete OpenDAL/libcurl/resolver implementations.
[[nodiscard]] SyncDependencies MakeDefaultSyncDependencies();

struct RuntimePaths;

// Owns every business object and runtime resource for one extension lifetime.
// The SourceMod adapter only translates SDK callbacks into these operations.
class ExtensionRuntime
{
public:
    explicit ExtensionRuntime(RuntimePaths paths);
    ~ExtensionRuntime();

    ExtensionRuntime(const ExtensionRuntime &) = delete;
    ExtensionRuntime &operator=(const ExtensionRuntime &) = delete;

    [[nodiscard]] bool DiagnosticsStarted() const noexcept;

    [[nodiscard]] int Start(bool force, bool players_present,
                            std::vector<std::string> filters = {});
    void Cancel();
    void OnPlayerJoined();
    [[nodiscard]] int Clean(std::string filter = {});
    [[nodiscard]] int Prune(std::string filter = {});
    [[nodiscard]] int ResetConf();
    [[nodiscard]] bool ReloadAsync();

    [[nodiscard]] std::size_t FileCount() const;
    [[nodiscard]] std::optional<std::size_t>
    FileIndex(std::string_view key) const;
    [[nodiscard]] FileStatusViewModel FileStatus(int index) const;
    [[nodiscard]] StatusViewModel Status() const;
    [[nodiscard]] int State() const;
    void LastError(char *buffer, std::size_t maxlen) const;
    [[nodiscard]] unsigned IdleSeconds() const;

    void Shutdown();

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

} // namespace bucket_sync
