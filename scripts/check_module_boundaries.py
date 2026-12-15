#!/usr/bin/env python3
"""Repository-level module boundary checks.

Semantic analysis belongs to clang-tidy. This small check only enforces
project conventions that a single translation unit cannot see:
raw thread construction, cross-layer includes, and legacy maintenance APIs.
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


def check() -> list[str]:
    violations: list[str] = []
    for path in source_files():
        name = rel(path)
        text = path.read_text(encoding="utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), 1):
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

        if name.startswith("src/base/") or (
            name.startswith("include/bucket_sync/")
            and not name.startswith("include/bucket_sync/extension/")
        ):
            if re.search(
                r'#include\s+[<"](?:bucket_sync/)?extension/', text
            ):
                violations.append(f"{name}: base includes extension header")
            if re.search(
                r"#include\s+[<\"].*(?:smsdk_ext|IPlayerHelpers|sourcemod)",
                text,
                re.IGNORECASE,
            ):
                violations.append(f"{name}: base includes SourceMod SDK")
    return violations


def main() -> int:
    violations = check()
    if violations:
        for item in violations:
            print(f"BOUNDARY: {item}", file=sys.stderr)
        return 1
    print("module boundary checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
