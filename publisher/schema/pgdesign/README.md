# pgdesign schema (logical model + audit)

`publisher/schema/pgdesign/schema.toml` is the **pgdesign v0.27.1** model of the
workspace database. It is the machine-checked source for the 3NF/BCNF audit in
[../../docs/SCHEMA-NORMALIZATION.md](../../docs/SCHEMA-NORMALIZATION.md), and
the source of the ERD (`docs/diagrams/schema-pgdesign.svg`).

It is **not** the physical SQLite DDL. The v0.27.1 image has no `sqlite`
output (the docs mention one, the binary refuses `--format sqlite` and the
project config rejects `format = "sqlite"`). The physical DDL therefore stays
in `docs/DOMAIN-MODEL.md` §6.2 and both must be kept semantically equal by
review; `schema.pg.sql` is the PostgreSQL projection of the same model.

## What is checked

| Command (inside the mathlab role) | Result |
|---|---|
| `pgdesign generate --strict-nf /work/schema.toml` | rc=0, 8 tables / 68 columns / 9 declared FDs (6 of the columns are the optimistic-lock `revision`) |
| `pgdesign check --all --project-config /work/pgdesign.toml --ignore-warnings` | PASS `nf`, `structural`, `build`, `revision`; WARN `validation` (7), `coverage` (14), `design` (39) |
| counterexample: add `entries.profile_name` + `profile_id -> profile_name` | rc=1, `W102` + `W103` (the gate is live) |

Evidence transcripts: `evidence/` (real runs; each starts with the `set -x` command
trace and ends with the captured rc; ANSI colour codes are stripped).

The model has **no settings table, no plugin table, no JSON columns**. Config is
TOML (`config.toml`, `ui.toml`), logs go to `logging` text files, and plugin
metadata lives under `data_dir/plugins/`; see
[DOMAIN-MODEL.md](../../docs/DOMAIN-MODEL.md) §6 and [ARCHITECTURE.md](../../docs/ARCHITECTURE.md) §7.

The 7 validation warnings are dispositioned in SCHEMA-NORMALIZATION §10:
`schema_migrations` is intentionally standalone (W002), the four boolean
capability columns are flags rather than a state machine (W003), and
`objects` / `upload_parts` / `profile_capabilities` / `schema_migrations` use
`last_seen_at` / `updated_at` / `probed_at` / `applied_at` instead of
`created_at` (W005). `profiles` cascading to six tables (W014) is deliberate:
deleting a profile deletes its workspace data.

The `revision` columns add no warning and no FD: each is functionally determined
by its table's PK, and its `CHECK (revision >= 1)` clears the `C100`
"table has no check constraints" warning for `objects`, `profile_capabilities`
and `upload_sessions` (coverage 17 → 14). `check --all` without
`--ignore-warnings` therefore exits rc=1 while the only remaining findings are
warnings; with the flag it is rc=0.

## Running it

WSL account policy: run as the **mathlab** role, not the default account.
`mathctl` mounts `/home/mathlab/workspace` as `/work` and drops all caps.

```bash
REPO=/mnt/c/Users/zzbsn/Downloads/dockerfile_deliver/sourcemod-bucket-sync/publisher/schema/pgdesign
sudo cp "$REPO/schema.toml" "$REPO/pgdesign.toml" /home/mathlab/workspace/
sudo chown mathlab:mathlab /home/mathlab/workspace/schema.toml /home/mathlab/workspace/pgdesign.toml
sudo chmod 777 /home/mathlab/workspace/out

sudo -u mathlab -H sudo /usr/local/sbin/mathctl pgdesign generate --strict-nf /work/schema.toml
sudo -u mathlab -H sudo /usr/local/sbin/mathctl pgdesign check --all --project-config /work/pgdesign.toml
sudo -u mathlab -H sudo /usr/local/sbin/mathctl pgdesign build --project-config /work/pgdesign.toml --no-auto-commit
```

`build` writes `out/schema.pg.sql`, `out/schema.d2`, `out/schema.svg`,
`out/schema.md` under `/home/mathlab/workspace`, owned by root; copy them back
with `sudo cp` and `chmod 644`.

## Files

| File | Meaning |
|---|---|
| `schema.toml` | pgdesign model: semantic types, enums, tables, FKs, indexes, CHECKs, declared FDs |
| `pgdesign.toml` | project config: schema path, output targets, W100 suppressions |
| `out/schema.pg.sql` | generated PostgreSQL DDL (review aid, not shipped) |
| `out/schema.d2`, `out/schema.svg` | generated ERD source / render |
| `out/schema.md` | generated schema documentation |
| `evidence/*.txt` | raw CLI transcripts behind the claims above |

## Known gaps

- No SQLite emitter in 0.27.1; `WITHOUT ROWID`, `AUTOINCREMENT`, `GLOB` CHECKs
  and `%XX` semantics are not represented in the model.
- Partial unique index `ux_upload_sessions_resumable` is modelled with
  `where = ...`; the SQLite checker is not available to verify emission.
- The model uses PostgreSQL types (`int8`, `text`) and `auto_id`; the physical
  SQLite DDL uses `INTEGER PRIMARY KEY AUTOINCREMENT`.
- `counter` columns project as `DEFAULT 0` in the generated PG DDL. The
  physical DDL/ORM set `revision` to `DEFAULT 1`; the model declares the domain
  and the `CHECK (revision >= 1)` only, so the initial value is a physical-layer
  concern (see SCHEMA-NORMALIZATION §10.3).
