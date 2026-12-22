#!/usr/bin/env python3
"""Repository-level architecture checks.

CMake owns target compile/link resolution. This script enforces the rules that
are visible only across the whole tree:

- domain targets never link concrete technology adapters;
- only adapter translation units may include concrete technology headers;
- public headers do not expose concrete technology headers;
- base code does not include extension headers;
- raw threads, direct ownership persistence and legacy maintenance APIs keep
  their explicit allowlists.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

RAW_THREAD_ALLOWLIST = {
    "src/base/async/async.cpp",
    "src/base/archive/archive.cpp",
    "src/base/download/file_downloader.cpp",
    "tests/test_remote.cpp",
}

# Concrete adapter targets. Linking any of these from a protected target would
# pull a concrete technology into the domain/application layer.
CONCRETE_ADAPTER_TARGETS = {
    "bucket_archive",
    "bucket_http",
    "bucket_libuv",
    "bucket_openssl_crypto",
    "bucket_sync_archive_libarchive",
    "bucket_sync_http_curl",
    "bucket_sync_platform_libuv",
    "bucket_sync_storage_opendal",
}

PROTECTED_TARGETS = {
    "bucket_sync_archive_port",
    "bucket_sync_async",
    "bucket_sync_config",
    "bucket_sync_contracts",
    "bucket_sync_crypto",
    "bucket_sync_download",
    "bucket_sync_http",
    "bucket_sync_maintenance",
    "bucket_sync_platform",
    "bucket_sync_remote",
    "bucket_sync_state",
    "bucket_sync_util",
}

REQUIRED_RUNTIME_TARGETS = {
    "bucket_sync_platform_libuv",
    "bucket_sync_storage_opendal",
    "bucket_sync_remote",
}

# Each rule is (technology, regex, allowed relative path prefixes). The regex
# is matched against the include target without angle brackets or quotes.
TECHNOLOGY_INCLUDE_RULES = (
    ("curl", re.compile(r"^curl/"), ("src/base/http/http_curl.cpp",)),
    ("opendal", re.compile(r"^opendal\.h$"), ("src/base/storage/backend.cpp",)),
    (
        "nlohmann-json",
        re.compile(r"^json\.hpp$"),
        ("src/base/state/", "src/base/remote/", "src/remote/"),
    ),
    ("toml++", re.compile(r"^toml\.hpp$"), ("src/base/config/config.cpp",)),
    ("ada", re.compile(r"^ada\.h$"), ("src/base/codec/url_codec.cpp",)),
    ("openssl", re.compile(r"^openssl/"), ("src/base/crypto/sha256.cpp",)),
    ("spdlog", re.compile(r"^spdlog/"), ("src/base/async/async_log.cpp",)),
    (
        "libarchive/zstd/zlib",
        re.compile(r"^(?:archive\.h|archive_entry\.h|zstd\.h|zlib\.h)$"),
        ("src/base/archive/archive.cpp",),
    ),
    ("libuv", re.compile(r"^uv\.h$"), ("src/platform/libuv/",)),
    (
        "linux-platform-header",
        re.compile(r"^(?:unistd\.h|dlfcn\.h|fcntl\.h|poll\.h|sys/.*)$"),
        ("src/platform/libuv/",),
    ),
)

PUBLIC_HEADER_FORBIDDEN = re.compile(
    r"^\s*#\s*include\s*[<\"](?:curl/|opendal\.h|uv\.h|archive\.h|archive_entry\.h|"
    r"zstd\.h|zlib\.h|openssl/|toml\.hpp|json\.hpp|ada\.h|spdlog/|dlfcn\.h|"
    r"unistd\.h|sys/)"
)

INCLUDE_LINE = re.compile(r'^\s*#\s*include\s*[<"]([^">]+)[">]')

FACTORY_CALL = re.compile(
    r"\b(?:CreateBackend|MakeCurlHttpTransport|MakeRemoteResolver|"
    r"MakeDefaultSyncDependencies)\s*\("
)
OWNERSHIP_CONSTRUCTION = re.compile(r"\bOwnershipRepository\s*[({]")
FACTORY_DEFINITION_FILES = {
    "src/base/http/http_curl.cpp",
    "src/base/http/http_unavailable.cpp",
    "src/base/remote/remote.cpp",
    "src/base/storage/backend.cpp",
}


def rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def source_files() -> list[Path]:
    files: list[Path] = []
    for base in ("src", "include", "tests"):
        root = ROOT / base
        if root.exists():
            files.extend(
                p for p in root.rglob("*") if p.suffix in {".cpp", ".h", ".hpp"}
            )
    return sorted(files)


def strip_cmake_comments(text: str) -> str:
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


def cmake_calls(text: str, name: str) -> list[list[str]]:
    calls: list[list[str]] = []
    pattern = re.compile(rf"(?ms)^\s*{re.escape(name)}\s*\(([^)]*)\)")
    for match in pattern.finditer(text):
        args = [token.strip('"') for token in match.group(1).split()]
        if args:
            calls.append(args)
    return calls


def check_target_links(cmake_text: str) -> list[str]:
    violations: list[str] = []
    normalized = strip_cmake_comments(cmake_text)
    libraries = cmake_calls(normalized, "add_library")
    links = cmake_calls(normalized, "target_link_libraries")
    by_target: dict[str, set[str]] = {}
    for args in links:
        by_target.setdefault(args[0], set()).update(args[1:])

    targets = {args[0] for args in libraries}
    for target in sorted(PROTECTED_TARGETS):
        if target not in targets:
            violations.append(f"CMake: protected target missing: {target}")
            continue
        linked = sorted(by_target.get(target, set()) & CONCRETE_ADAPTER_TARGETS)
        for adapter in linked:
            violations.append(
                f"CMake: protected target {target} links concrete adapter {adapter}"
            )
        if "bucket_sync_runtime" in by_target.get(target, set()):
            violations.append(
                f"CMake: protected target {target} must not link bucket_sync_runtime"
            )

    if by_target.get("bucket_sync_contracts"):
        violations.append(
            "CMake: bucket_sync_contracts must remain a dependency-free interface"
        )
    runtime_links = by_target.get("bucket_sync_runtime", set())
    for target in sorted(REQUIRED_RUNTIME_TARGETS - runtime_links):
        violations.append(f"CMake: bucket_sync_runtime does not link {target}")
    return violations


def include_violations(relative: str, text: str) -> list[str]:
    # Tests deliberately exercise third-party headers and both include roots.
    if relative.startswith("tests/"):
        return []
    violations: list[str] = []
    is_public_header = relative.startswith(("include/bucket_sync/", "include/extension/"))
    for number, line in enumerate(text.splitlines(), 1):
        if is_public_header and PUBLIC_HEADER_FORBIDDEN.search(line):
            violations.append(
                f"{relative}:{number}: concrete technology in public header"
            )
        match = INCLUDE_LINE.match(line)
        if not match:
            continue
        include_target = match.group(1)
        if relative.startswith(("src/base/", "include/bucket_sync/")) and (
            include_target.startswith("bucket_sync/extension/")
            or include_target.startswith("src/")
        ):
            violations.append(
                f"{relative}:{number}: base code includes private/extension header "
                f"{include_target}"
            )
        for label, pattern, allowed in TECHNOLOGY_INCLUDE_RULES:
            if not pattern.search(include_target):
                continue
            if not relative.startswith(allowed):
                violations.append(
                    f"{relative}:{number}: {label} include outside adapter "
                    f"({include_target})"
                )
    return violations


def concrete_factory_violation(relative: str, line: str) -> str | None:
    if not relative.startswith("src/base/"):
        return None
    if relative not in FACTORY_DEFINITION_FILES and FACTORY_CALL.search(line):
        return "concrete factory call outside composition root"
    if (
        relative != "src/base/state/ownership_repository.cpp"
        and OWNERSHIP_CONSTRUCTION.search(line)
    ):
        return "concrete ownership construction outside composition root"
    return None


def check_sources() -> list[str]:
    violations: list[str] = []
    for path in source_files():
        name = rel(path)
        text = path.read_text(encoding="utf-8", errors="replace")
        violations.extend(include_violations(name, text))
        for number, line in enumerate(text.splitlines(), 1):
            factory = concrete_factory_violation(name, line)
            if factory:
                violations.append(f"{name}:{number}: {factory}")
            if re.search(r"\bstd::(?:j?thread)\b", line) and not any(
                token in line
                for token in ("std::vector", "#include", "//", "*")
            ):
                if name not in RAW_THREAD_ALLOWLIST:
                    violations.append(
                        f"{name}:{number}: raw thread outside allowlist"
                    )
            if name not in {"src/base/state/ownership_repository.cpp"} and (
                name.startswith("src/base/download/")
                or name.startswith("src/base/maintenance/")
            ):
                if re.search(r"\.(?:Save|Load)\s*\(", line):
                    violations.append(
                        f"{name}:{number}: direct ownership persistence"
                    )
                if "ArchiveManifestDirectory(" in line:
                    violations.append(
                        f"{name}:{number}: direct manifest directory"
                    )
            if re.search(
                r"\b(?:CleanupPartialFiles|PruneDownloadedFiles)\s*\(", line
            ):
                violations.append(
                    f"{name}:{number}: legacy maintenance string-error API"
                )
    return violations


def self_test() -> list[str]:
    failures: list[str] = []

    bad_cmake = """
    add_library(bucket_sync_contracts INTERFACE)
    add_library(bucket_sync_platform INTERFACE)
    add_library(bucket_sync_platform_libuv STATIC stub.cpp)
    add_library(bucket_sync_archive_port INTERFACE)
    add_library(bucket_sync_async STATIC a.cpp)
    add_library(bucket_sync_config STATIC a.cpp)
    add_library(bucket_sync_crypto STATIC a.cpp)
    add_library(bucket_sync_state STATIC a.cpp)
    add_library(bucket_sync_util STATIC a.cpp)
    add_library(bucket_sync_download STATIC a.cpp)
    add_library(bucket_sync_maintenance STATIC a.cpp)
    add_library(bucket_sync_http STATIC a.cpp)
    add_library(bucket_sync_http_curl STATIC a.cpp)
    add_library(bucket_sync_remote STATIC a.cpp)
    add_library(bucket_sync_storage_opendal STATIC a.cpp)
    add_library(bucket_sync_archive_libarchive STATIC a.cpp)
    target_link_libraries(bucket_sync_download PUBLIC bucket_sync_http_curl)
    target_link_libraries(bucket_sync_platform_libuv PUBLIC stub)
    target_link_libraries(bucket_sync_runtime INTERFACE
        bucket_sync_platform_libuv bucket_sync_storage_opendal bucket_sync_remote)
    """
    if not any(
        "bucket_sync_download links concrete adapter bucket_sync_http_curl" in item
        for item in check_target_links(bad_cmake)
    ):
        failures.append("self-test: concrete link violation not detected")

    leaked = include_violations(
        "src/base/download/leak.cpp", '#include <curl/curl.h>\n'
    )
    if not any("curl include outside adapter" in item for item in leaked):
        failures.append("self-test: concrete include violation not detected")

    public_leak = include_violations(
        "include/bucket_sync/leak.h", "#include <opendal.h>\n"
    )
    if not any("concrete technology in public header" in item for item in public_leak):
        failures.append("self-test: public header leak not detected")

    allowed = include_violations(
        "src/base/http/http_curl.cpp", "#include <curl/curl.h>\n"
    )
    if allowed:
        failures.append("self-test: adapter include falsely rejected")

    extension_leak = include_violations(
        "src/base/download/leak.cpp",
        '#include "bucket_sync/extension/config_store.h"\n',
    )
    if not any("base code includes private/extension header" in item for item in extension_leak):
        failures.append("self-test: base-to-extension include not detected")
    if concrete_factory_violation(
        "src/base/download/leak.cpp", "auto b = CreateBackend(config, error);"
    ) is None:
        failures.append("self-test: concrete factory call not detected")
    if concrete_factory_violation(
        "src/base/download/leak.cpp", "auto repo = OwnershipRepository(path);"
    ) is None:
        failures.append("self-test: concrete ownership construction not detected")
    if concrete_factory_violation(
        "src/base/storage/backend.cpp",
        "std::unique_ptr<StorageBackend> CreateBackend(const StorageConfig &config, std::string &error)",
    ) is not None:
        failures.append("self-test: adapter factory definition falsely rejected")
    return failures


def main() -> int:
    if "--self-test" in sys.argv[1:]:
        failures = self_test()
        if failures:
            for item in failures:
                print(f"SELF-TEST: {item}", file=sys.stderr)
            return 1
        print("module boundary checker self-test passed")
        return 0

    cmake_path = ROOT / "CMakeLists.txt"
    violations = check_target_links(cmake_path.read_text(encoding="utf-8"))
    violations.extend(check_sources())
    if violations:
        for item in violations:
            print(f"BOUNDARY: {item}", file=sys.stderr)
        return 1
    print("module boundary checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
