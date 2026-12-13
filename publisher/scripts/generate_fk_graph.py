"""Render the referential graph (foreign keys + logical joins) of schema.toml.

The FD graph answers "is this relation in 3NF"; it deliberately has no FK edges.
This script answers the other question: "what actually references what, and
with which delete action". It draws attribute-level FK edges (child column ->
parent key column), plus the one logical join that is not an FK
(`entries(profile_id,key)` ~ `objects(profile_id,key)`, a cache lookup).

Usage (WSL, graphviz installed):
    python3 publisher/scripts/generate_fk_graph.py
    dot -Tsvg publisher/docs/diagrams/fk-graph.dot -o publisher/docs/diagrams/fk-graph.svg
"""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "schema" / "pgdesign" / "schema.toml"
OUT = ROOT / "docs" / "diagrams" / "fk-graph.dot"

FK_COLOUR = "#1f4e79"
LOGICAL_COLOUR = "#b9770e"


def quote(value: str) -> str:
    return '"' + value.replace('"', '\\"') + '"'


def main() -> int:
    data = tomllib.loads(SCHEMA.read_text(encoding="utf-8"))
    tables: dict[str, dict] = data.get("tables", {})

    lines: list[str] = [
        "digraph fk {",
        '  graph [rankdir=LR, fontname="Helvetica", fontsize=10, pad=0.35, nodesep=0.18, ranksep=1.2, splines=true];',
        '  node [fontname="Helvetica", fontsize=8.5, shape=ellipse, style=filled, fillcolor="white"];',
        '  edge [fontname="Helvetica", fontsize=7.5, arrowsize=0.65];',
        '  label="Referential graph: foreign keys (solid, ON DELETE action) + logical joins (dashed, no FK)";',
        '  labelloc="t";',
    ]

    fk_count = 0
    for table_name, table in tables.items():
        pk = set(table.get("pk") or [])
        lines.append(f"  subgraph cluster_{table_name} {{")
        lines.append(f"    label={quote(table_name)};")
        lines.append('    style="rounded"; color="#b8c4ce"; fontsize=10.5;')
        for column_name in (table.get("columns") or {}):
            colour = 'fillcolor="#dbe8f5", penwidth=1.3' if column_name in pk else ""
            lines.append(
                f"    {quote(table_name + '.' + column_name)} [label={quote(column_name)}{', ' + colour if colour else ''}];"
            )
        lines.append("  }")

    for table_name, table in tables.items():
        for fk_name, fk in (table.get("fks") or {}).items():
            child = fk.get("columns") or []
            parent = fk.get("ref_columns") or []
            ref_table = fk.get("ref_table")
            if not child or not parent or not ref_table:
                continue
            action = fk.get("on_delete", "NO ACTION")
            for child_col, parent_col in zip(child, parent):
                fk_count += 1
                lines.append(
                    f"  {quote(table_name + '.' + child_col)} -> {quote(ref_table + '.' + parent_col)} "
                    f"[color={quote(FK_COLOUR)}, penwidth=1.3, arrowhead=vee, label={quote(action)}];"
                )

    # The only logical join in v1: object cache lookup, deliberately not an FK
    # (entries may repeat a key, objects is a cache keyed by profile+key).
    lines.append(
        f"  {quote('entries.key')} -> {quote('objects.key')} "
        f"[style=dashed, color={quote(LOGICAL_COLOUR)}, label=\"logical (no FK)\"];"
    )
    lines.append(
        f"  {quote('entries.profile_id')} -> {quote('objects.profile_id')} "
        f"[style=dashed, color={quote(LOGICAL_COLOUR)}, label=\"logical (no FK)\"];"
    )

    lines.append("}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT} ({len(tables)} tables, {fk_count} FK column edges)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
