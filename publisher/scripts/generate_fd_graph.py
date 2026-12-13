"""Render the functional-dependency graph of schema.toml with Graphviz.

An ERD drawn from foreign keys looks like a tree because every entity belongs
to a profile. That is inclusion-dependency topology, not normal-form structure:
3NF is about functional dependencies between attributes.

This script draws the FD graph at attribute granularity but compresses each
table's dependent columns into one attribute-block node, so the important shape
is visible: every edge goes from a candidate key to an attribute block, with no
non-key determinant and no attribute -> attribute chain (the only key -> key
edge is the unique `upload_id -> id`, which is BCNF-clean).

Usage (WSL, graphviz installed):
    python3 publisher/scripts/generate_fd_graph.py
    dot -Tsvg publisher/docs/diagrams/fd-graph.dot -o publisher/docs/diagrams/fd-graph.svg
"""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "schema" / "pgdesign" / "schema.toml"
OUT = ROOT / "docs" / "diagrams" / "fd-graph.dot"

KEY_COLOUR = "#1f4e79"
BAD_COLOUR = "#c0392b"
FILL = "#eef4fb"


def quote(value: str) -> str:
    return '"' + value.replace('"', '\\"') + '"'


def table_keys(table: dict) -> set[frozenset[str]]:
    keys: set[frozenset[str]] = set()
    pk = table.get("pk") or []
    if pk:
        keys.add(frozenset(pk))
    for unique in (table.get("unique") or {}).values():
        columns = unique.get("columns") or []
        if columns:
            keys.add(frozenset(columns))
    for index in (table.get("indexes") or {}).values():
        columns = index.get("columns") or []
        # A partial unique index is not a global candidate key: its FD only
        # holds inside the predicate, so it must not license an FD.
        if index.get("unique") and not index.get("where") and columns:
            keys.add(frozenset(columns))
    return keys


def main() -> int:
    data = tomllib.loads(SCHEMA.read_text(encoding="utf-8"))
    tables: dict[str, dict] = data.get("tables", {})

    lines: list[str] = [
        "digraph fd {",
        '  graph [rankdir=LR, fontname="Helvetica", fontsize=10, pad=0.3, nodesep=0.35, ranksep=1.0, splines=true];',
        '  node [fontname="Helvetica", fontsize=9];',
        '  edge [color="#1f4e79", arrowsize=0.7];',
        '  label="FD graph: candidate key -> attributes (no non-key determinant, no transitive chain)";',
        '  labelloc="t";',
    ]

    bad: list[str] = []
    for table_name, table in tables.items():
        keys = table_keys(table)
        columns = list((table.get("columns") or {}).keys())
        deps = table.get("dependencies") or []
        determinants = [frozenset(dep.get("determinant") or []) for dep in deps]
        dependent_all = set().union(*[set(dep.get("dependent") or []) for dep in deps]) if deps else set()
        key_columns = set().union(*keys) if keys else set()
        blocks = sorted(dependent_all - key_columns)

        lines.append(f"  subgraph cluster_{table_name} {{")
        lines.append(f"    label={quote(table_name)};")
        lines.append('    style="rounded"; color="#b8c4ce"; fontsize=11;')
        block_text = chr(10).join(blocks) if len(blocks) <= 6 else f"{len(blocks)} attributes"
        lines.append(f"    {quote(table_name + '.attrs')} [shape=box, style=\"rounded,filled\", fillcolor=\"#f7f9fb\", label={quote(block_text or '(no non-key attributes)')}];")

        key_node: dict[frozenset[str], str] = {}
        for index, dep in enumerate(deps):
            determinant = frozenset(dep.get("determinant") or [])
            dependent = dep.get("dependent") or []
            if not determinant or not dependent:
                continue
            node = f"{table_name}.k{index}"
            key_node[determinant] = node
            is_key = determinant in keys
            colour = KEY_COLOUR if is_key else BAD_COLOUR
            if not is_key:
                bad.append(f"{table_name}: {sorted(determinant)}")
            label = "{" + ", ".join(sorted(determinant)) + "}"
            lines.append(
                f"    {quote(node)} [shape=diamond, style=filled, fillcolor={quote(FILL)}, "
                f"color={quote(colour)}, fontcolor={quote(colour)}, label={quote(label)}, penwidth=1.4];"
            )

        for determinant, node in key_node.items():
            # A key -> key edge (e.g. upload_id -> id) is drawn to the key node;
            # every other dependent set is represented by the attribute block.
            dep = next(
                d for d in deps if frozenset(d.get("determinant") or []) == determinant
            )
            targets = frozenset(dep.get("dependent") or [])
            other = key_node.get(targets)
            if other is not None and other != node:
                lines.append(
                    f"    {quote(node)} -> {quote(other)} [color={quote(KEY_COLOUR)}, penwidth=1.1];"
                )
            elif targets & set(columns):
                lines.append(
                    f"    {quote(node)} -> {quote(table_name + '.attrs')} "
                    f"[penwidth=1.1];"
                )
        lines.append("  }")

    if bad:
        note = "non-key determinants:\\n" + "\\n".join(bad)
        lines.append(
            f'  warning [shape=note, style=filled, fillcolor="#fdecea", fontcolor="#c0392b", label={quote(note)}];'
        )

    lines.append("}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT} ({len(tables)} tables, {sum(len(t.get('dependencies') or []) for t in tables.values())} FDs)")
    if bad:
        print("NON-KEY DETERMINANTS:", bad)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
