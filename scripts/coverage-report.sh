#!/usr/bin/env bash
# Run the host tests under GCC gcov and summarize line coverage for project TUs.
# Usage: coverage-report.sh <build-dir> [report-dir]
set -euo pipefail

build=${1:?usage: coverage-report.sh <build-dir> [report-dir]}
report=${2:-"$build/coverage"}
root=$(cd "$(dirname "$0")/.." && pwd)
mkdir -p "$report"

ctest --test-dir "$build" --output-on-failure

raw=$(mktemp)
trap 'rm -f "$raw"' EXIT

while IFS= read -r -d '' gcda; do
    gcov -b -c -o "$(dirname "$gcda")" "$gcda" >>"$raw" 2>/dev/null || true
done < <(find "$build" -name '*.gcda' -print0)

python3 - "$root" "$raw" "$report/files.tsv" <<'PY'
import pathlib, re, sys
root = pathlib.Path(sys.argv[1]).resolve()
raw = pathlib.Path(sys.argv[2]).read_text(errors="replace").splitlines()
rows = []
current = None
for line in raw:
    if line.startswith("File '"):
        current = line[6:-1]
    elif line.startswith("Lines executed:"):
        m = re.search(r"([0-9.]+)% of ([0-9]+)", line)
        if not m or current is None:
            continue
        path = pathlib.Path(current)
        try:
            rel = path.resolve().relative_to(root)
        except ValueError:
            continue
        if rel.parts[:1] != ("src",) and rel.parts[:1] != ("include",):
            continue
        # Headers are emitted once per including TU; keep the summary on .cpp
        # translation units so totals are not double counted.
        if rel.suffix != ".cpp":
            continue
        rows.append((str(rel), float(m.group(1)), int(m.group(2))))
out = pathlib.Path(sys.argv[3])
out.write_text("".join(f"{p}\t{pct:.2f}%\t{total}\n" for p, pct, total in sorted(rows)))
total = sum(n for _, _, n in rows)
covered = sum(n * pct / 100 for _, pct, n in rows)
print(f"coverage files: {len(rows)}")
print(f"coverage lines: {covered:.0f}/{total} ({100 * covered / total if total else 0:.2f}%)")
for p, pct, total in sorted(rows)[:15]:
    print(f"  {pct:6.2f}%  {total:5d}  {p}")
PY

echo "coverage report: $report/files.tsv"
