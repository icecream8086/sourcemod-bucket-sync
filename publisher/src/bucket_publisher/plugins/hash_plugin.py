"""``plugin.sha256`` generation and verification (PLUGIN-CONTRACT section 3).

The sidecar file is delivered *by the plugin author*, not computed by the host
at install time: there is no trust-on-first-use path, and a missing sidecar is
as fatal as a bad digest. Its only job is to catch accidental edits and
half-finished updates (a forgotten file, an edited module, a crash in the middle
of a copy) — it is not a signature and must never be advertised as one.

Format, byte for byte (identical to ``sha256sum`` output):

    <64 lowercase hex><two spaces><POSIX relative path>\\n

Covered set: every ``*.py`` under ``<plugin_dir>``, recursively, excluding
``__pycache__/``. ``plugin.toml``, ``plugin.sha256`` and every non-``.py``
resource are *not* covered. Lines are sorted by the byte value of the UTF-8
relative path (``LC_ALL=C sort``), so the file is reproducible across locales.

CLI::

    python -m bucket_publisher.plugins.hash_plugin <plugin_dir>            # write
    python -m bucket_publisher.plugins.hash_plugin <plugin_dir> --check    # verify
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .diagnostics import Codes

MANIFEST_NAME = "plugin.sha256"
#: Exactly two spaces between digest and path (the ``sha256sum`` spelling).
HASH_LINE_PATTERN = re.compile(r"^([0-9a-f]{64})  (.+)$")
_DIGEST_CHARS = re.compile(r"^[0-9a-f]{64}$")
_PYCACHE = "__pycache__"
_PY_SUFFIX = ".py"


@dataclass(frozen=True, slots=True)
class IntegrityReport:
    """Result of one integrity check; ``ok=False`` always names a reason."""

    ok: bool
    code: str | None = None
    detail: str = ""
    file_count: int = 0

    def __bool__(self) -> bool:  # so ``if not report:`` reads naturally
        return self.ok


def _is_ignored(relative: Path) -> bool:
    return _PYCACHE in relative.parts


def python_files(plugin_dir: str | Path) -> list[str]:
    """Relative POSIX paths of every covered ``*.py``, C-locale sorted."""
    root = Path(plugin_dir)
    if not root.is_dir():
        return []
    found: list[str] = []
    for path in root.rglob("*"):
        try:
            if not path.is_file():
                continue
        except OSError:  # pragma: no cover - unreadable entry, treat as absent
            continue
        relative = path.relative_to(root)
        if _is_ignored(relative) or relative.suffix != _PY_SUFFIX:
            continue
        found.append(relative.as_posix())
    found.sort(key=lambda item: item.encode("utf-8"))
    return found


def compute_digests(plugin_dir: str | Path) -> dict[str, str]:
    """``{relative posix path: lowercase hex digest}`` for the covered set."""
    root = Path(plugin_dir)
    digests: dict[str, str] = {}
    for relative in python_files(root):
        data = (root / relative).read_bytes()
        digests[relative] = hashlib.sha256(data).hexdigest()
    return digests


def render_manifest(plugin_dir: str | Path) -> str:
    """The exact sidecar text: sorted, two-space separated, trailing LF."""
    digests = compute_digests(plugin_dir)
    lines = [f"{digests[path]}  {path}" for path in sorted(digests, key=lambda p: p.encode("utf-8"))]
    return "".join(line + "\n" for line in lines)


def write_manifest(plugin_dir: str | Path) -> Path:
    """Write (or overwrite) ``plugin.sha256`` atomically with LF endings."""
    root = Path(plugin_dir)
    target = root / MANIFEST_NAME
    payload = render_manifest(root).encode("utf-8")
    root.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".plugin.sha256.", dir=str(root))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:  # pragma: no cover - best effort cleanup
            pass
        raise
    return target


def _valid_relative_path(value: str) -> bool:
    if not value or value.startswith("/") or "\\" in value:
        return False
    if value.endswith("/") or value in {".", ".."}:
        return False
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return False
    if _PYCACHE in parts:
        return False
    return value.endswith(_PY_SUFFIX)


def parse_manifest_text(text: str) -> tuple[dict[str, str], str]:
    """Parse sidecar text into ``{path: digest}``; second item is an error detail.

    Returns ``({}, "")`` only for a genuinely empty (but valid) file.
    """
    entries: dict[str, str] = {}
    for number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line
        if not line.strip():
            continue
        match = HASH_LINE_PATTERN.match(line)
        if match is None:
            if _DIGEST_CHARS.match(line.split(" ", 1)[0]) and "  " not in line:
                return {}, f"manifest_format:line{number}:separator"
            return {}, f"manifest_format:line{number}"
        digest, relative = match.group(1), match.group(2)
        if not _valid_relative_path(relative):
            return {}, f"manifest_format:line{number}:path"
        if relative in entries:
            return {}, f"manifest_format:line{number}:duplicate"
        entries[relative] = digest
    return entries, ""


def verify_plugin(plugin_dir: str | Path) -> IntegrityReport:
    """Recompute and compare every file *before* the loader imports anything."""
    root = Path(plugin_dir)
    if not root.is_dir():
        return IntegrityReport(False, Codes.INTEGRITY, "plugin_dir_missing")
    manifest_path = root / MANIFEST_NAME
    if not manifest_path.is_file():
        return IntegrityReport(False, Codes.INTEGRITY, "manifest_missing")
    try:
        text = manifest_path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return IntegrityReport(False, Codes.INTEGRITY, f"manifest_unreadable:{type(exc).__name__}")
    registered, error = parse_manifest_text(text)
    if error:
        return IntegrityReport(False, Codes.INTEGRITY, error)

    on_disk = set(python_files(root))
    for relative in sorted(registered, key=lambda p: p.encode("utf-8")):
        path = root / relative
        if not path.is_file():
            return IntegrityReport(
                False, Codes.INTEGRITY, f"file_missing:{relative}", len(registered)
            )
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError as exc:
            return IntegrityReport(
                False,
                Codes.INTEGRITY,
                f"file_unreadable:{relative}:{type(exc).__name__}",
                len(registered),
            )
        if digest != registered[relative]:
            return IntegrityReport(
                False, Codes.INTEGRITY, f"digest_mismatch:{relative}", len(registered)
            )
    extra = sorted(on_disk - set(registered), key=lambda p: p.encode("utf-8"))
    if extra:
        return IntegrityReport(
            False, Codes.INTEGRITY, f"file_unregistered:{extra[0]}", len(registered)
        )
    return IntegrityReport(True, None, "ok", len(registered))


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m bucket_publisher.plugins.hash_plugin",
        description=(
            "Generate or verify a plugin's plugin.sha256 sidecar "
            "(sha256sum-compatible: '<digest>  <relative/path>', C-locale sorted)."
        ),
    )
    parser.add_argument("plugin_dir", help="directory containing the plugin's .py files")
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify only; exit code 1 when the sidecar is missing or does not match",
    )
    parser.add_argument("--quiet", action="store_true", help="print nothing on success")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: ``0`` ok, ``1`` verification failure, ``2`` usage error."""
    parser = build_arg_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse already printed the usage line
        return int(exc.code or 2)
    root = Path(args.plugin_dir)
    if not root.is_dir():
        print(f"error: not a directory: {root}", file=sys.stderr)
        return 2
    if args.check:
        report = verify_plugin(root)
        if report.ok:
            if not args.quiet:
                print(f"ok: {report.file_count} file(s)")
            return 0
        print(f"{report.code}: {report.detail}", file=sys.stderr)
        return 1
    if not python_files(root):
        print(f"error: no *.py files under {root}", file=sys.stderr)
        return 2
    target = write_manifest(root)
    if not args.quiet:
        print(f"wrote {target} ({len(python_files(root))} file(s))")
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised through main()
    raise SystemExit(main())


__all__ = [
    "HASH_LINE_PATTERN",
    "IntegrityReport",
    "MANIFEST_NAME",
    "compute_digests",
    "main",
    "parse_manifest_text",
    "python_files",
    "render_manifest",
    "verify_plugin",
    "write_manifest",
]
