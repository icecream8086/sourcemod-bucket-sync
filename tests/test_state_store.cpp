#include "bucket_sync/state_store.h"

#include <filesystem>
#include <fstream>
#include <iostream>
#include <string>

int main()
{
    namespace fs = std::filesystem;
    const fs::path dir = fs::temp_directory_path() / "bucket_state_test";
    std::error_code ec;
    fs::remove_all(dir, ec);
    fs::create_directories(dir);
    const fs::path path = dir / "state.json";

    bucket_sync::StateStore store(path);
    std::string error;
    if (!store.Load(error) || !error.empty())
        return 1;
    store.Update("addons/a.vpk", "maps/a.vpk", 3, std::string(64, 'a'));
    if (!store.Save(error))
        return 1;

    bucket_sync::StateStore loaded(path);
    if (!loaded.Load(error))
        return 1;
    if (!loaded.Match("addons/a.vpk", "maps/a.vpk", 3, std::string(64, 'a')))
        return 1;
    if (loaded.Match("addons/a.vpk", "maps/a.vpk", 4, std::string(64, 'a')))
        return 1;

    // Old URL identity can migrate once to the stable Steam/gamemaps identity
    // when the target content is unchanged.
    bool migrated = false;
    if (!loaded.MatchOrMigrate("addons/a.vpk", "steam:42", 3,
                               std::string(64, 'a'), &migrated) ||
        !migrated)
        return 1;
    if (!loaded.Match("addons/a.vpk", "steam:42", 3, std::string(64, 'a')))
        return 1;
    if (loaded.Match("addons/a.vpk", "maps/a.vpk", 3, std::string(64, 'a')))
        return 1;

    {
        std::ofstream bad(path);
        bad << "{not json";
    }
    bucket_sync::StateStore broken(path);
    if (broken.Load(error) || error.empty())
        return 1;

    fs::remove_all(dir, ec);
    std::cout << "state store tests passed\n";
    return 0;
}
