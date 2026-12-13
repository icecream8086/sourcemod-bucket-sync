"""Compact table-level referential graph: 8 tables, 6 FKs, 1 logical join.

The attribute-level `fk-graph.svg` is exact but tall; this is the one-slide view
for reviews: which table points at which, through which column, and what the
delete action is.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "schema" / "pgdesign" / "schema.toml"
OUT = ROOT / "docs" / "diagrams" / "rel-graph.dot"

FK_COLOUR = "#1f4e79"
LOGICAL_COLOUR = "#b9770e"


def esc(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def html_label(table_name: str, table: dict) -> str:
    rows = [f"<b>{esc(table_name)}</b>"]
    pk = table.get("pk") or []
    if pk:
        rows.append(f"<font color='#1f4e79'>PK</font> {esc(', '.join(pk))}")
    for unique in (table.get("unique") or {}).values():
        cols = unique.get("columns") or []
        if cols:
            rows.append(f"<font color='#1f4e79'>UQ</font> {esc(', '.join(cols))}")
    for fk in (table.get("fks") or {}).values():
        cols = fk.get("columns") or []
        rows.append(
            f"<font color='#7a4b00'>FK</font> {esc(', '.join(cols))} → {esc(str(fk.get('ref_table')))}"
        )
    return "<" + "<br/>".join(rows) + ">"


def main() -> int:
    data = tomllib.loads(SCHEMA.read_text(encoding="utf-8"))
    tables: dict[str, dict] = data.get("tables", {})

    lines: list[str] = [
        "digraph rel {",
        '  graph [rankdir=LR, fontname="Helvetica", fontsize=10, pad=0.3, nodesep=0.5, ranksep=1.4, splines=true];',
        '  node [shape=box, style="rounded,filled", fillcolor="#f7f9fb", color="#7a8b9a", fontname="Helvetica", fontsize=9, margin="0.12,0.08"];',
        '  edge [fontname="Helvetica", fontsize=8, arrowsize=0.7];',
        '  label="Referential graph: 6 foreign keys (all ON DELETE CASCADE) + 1 logical join (no FK)";',
        '  labelloc="t";',
    ]

    for table_name, table in tables.items():
        lines.append(f"  {table_name} [label={html_label(table_name, table)}];")

    for table_name, table in tables.items():
        for fk in (table.get("fks") or {}).values():
            cols = ", ".join(fk.get("columns") or [])
            action = fk.get("on_delete", "NO ACTION")
            lines.append(
                f"  {table_name} -> {fk.get('ref_table')} "
                f'[color="{FK_COLOUR}", penwidth=1.3, label="{esc(cols)} · {esc(action)}"];'
            )

    lines.append(
        f'  entries -> objects [style=dashed, color="{LOGICAL_COLOUR}", '
        'label="(profile_id,key) · logical, no FK"];'
    )

    lines.append("}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
