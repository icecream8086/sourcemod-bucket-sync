# Bucket Sync Publisher

Python GUI distribution client for `sourcemod-bucket-sync`.

Current status: **M1 catalogue + M2 upload engine + M3 plugin host implemented on
Windows** (827 tests). The window is no longer shell-only: it opens a real
workspace (`workspace.sqlite`), manages bucket profiles and entries, imports and
exports `sync_map.toml`, and the upload/probe/plugin layers are in place behind
their ports. Packaging is deliberately deferred: the Wine/PySide6 onefile PoC
comes later, Windows development runs from a local venv.

Architecture is **standard MVC** (Model = `domain/`+`application/`+`ports/`,
View = `ui/views|widgets|models/`, Controller = `ui/controllers/`, one-way
dependencies, `app.py` the only composition root) plus ports/adapters inside the
Model. Database access is **SQLAlchemy 2.0 ORM only** (no hand-built data SQL)
with **optimistic locking on every mutation** (`revision` + `RevisionConflict`).
See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) §4.1 and ADR-021/ADR-022.

## Distribution

- primary target: **Windows single-file exe**; no Python install, no pip, no
  separate Python runtime;
- Linux users run from source; no official Linux package;
- uploads only target object storage with **S3 standard semantics**; a backend
  missing standard checksum/multipart features is marked degraded; WebDAV is
  not supported;
- credentials come from the process environment or `.env` **next to the exe**
  (source runs read the project `.env`);
- environment variables win over `.env`; `.env` is only a fallback;
- `.env` is plaintext and is never committed or packaged; ship
  `.env.example` instead;
- secrets are never written to the local catalog, logs or `sync_map.toml`;
- Windows exe is built inside a Linux container via Wine + Windows CPython +
  PyInstaller; this is Windows-runtime emulation, not native cross-compilation.

## Features

- [catalog.feature](features/catalog.feature): local bucket/object catalog,
  cache-first publishing, explicit remote refresh.
- [upload.feature](features/upload.feature): S3 single-PUT threshold,
  multipart upload, resume, retry, SHA-256 checksums; object storage only.
- [map_entries.feature](features/map_entries.feature): local CRUD for
  `sync_map.toml`, validation, import/export.
- [publish.feature](features/publish.feature): upload + map generation flow,
  partial failure, restart, WinSCP-only deployment.
- [i18n.feature](features/i18n.feature): zh-CN/en-US, runtime switch, fallback,
  locale formatting, language packs bundled into the exe.
- [distribution.feature](features/distribution.feature): single-file exe,
  environment/`.env` credentials, secret redaction, build-image boundary.

## Architecture

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): entry point. Layering
  (MVC + use-case layer + ports/adapters), package tree, dependency rules,
  threading, state ownership, milestones M0–M4, ADRs, Gherkin traceability.
- [docs/PLUGIN-CONTRACT.md](docs/PLUGIN-CONTRACT.md): plugin API v1
  (`bucket_publisher.plugins` entry points and `exe_dir/plugins/<id>/`),
  8 extension points, lifecycle, integrity sidecar `plugin.sha256`,
  failure isolation, trust model.
- [docs/DOMAIN-MODEL.md](docs/DOMAIN-MODEL.md): entities, validation codes,
  `sync_map.toml` contract, SQLite DDL and migrations, credential model.
- [docs/UPLOAD-PIPELINE.md](docs/UPLOAD-PIPELINE.md): `ObjectStorage` port,
  capability probing, single PUT vs multipart, cross-restart resume,
  checksums, retry/backoff, concurrency.
- [packaging/README.md](packaging/README.md): Windows wheel/exe commands, artifacts and
  frozen self-check results.
- [docs/PATHS.md](docs/PATHS.md): one path layer for source, wheel and
  frozen exe; `platformdirs` + `importlib.resources`, scratch dirs, env overrides.
- [docs/CRASH-CONSISTENCY.md](docs/CRASH-CONSISTENCY.md): client commit
  ordering, crash windows, pending recovery and the “never mark a bad file
  good” local/remote checksum guards.
- [docs/THREADING.md](docs/THREADING.md): thread roles, isolated io/upload pools,
  no-blocking-on-T-main rules and the responsiveness tests.
- [docs/VIEW-ARCHITECTURE.md](docs/VIEW-ARCHITECTURE.md): the view-only map:
  `PageBase.build_body` contract, shared `ui/components`, per-page QSS
  fragments, formatting/motion helpers and the forbidden duplications.
- [docs/UI-LAYER.md](docs/UI-LAYER.md): PySide6 views, controllers,
  table model, theme tokens, i18n facade, fixed shell and scroll regions.
- [docs/REVIEW-ARCHITECTURE.md](docs/REVIEW-ARCHITECTURE.md) and
  [docs/REVIEW-RESOLUTION.md](docs/REVIEW-RESOLUTION.md): adversarial review
  and item-by-item resolution (R-01…R-32, R2-01…R2-17).
- [docs/SCHEMA-NORMALIZATION.md](docs/SCHEMA-NORMALIZATION.md): 3NF /
  entity-attribute analysis of the 8-table schema, with
  [diagrams/schema-pgdesign.svg](docs/diagrams/schema-pgdesign.svg) and the
  [pgdesign machine audit](docs/SCHEMA-NORMALIZATION.md#10-pgdesign-机检v0271).
- [docs/diagrams/README.md](docs/diagrams/README.md): the four diagrams (ERD,
  FK graph, attribute-level FK graph, FD graph) and what each one answers.
- [tools/README.md](tools/README.md): `gui-recon`, the annotation + Z3
  reconciliation tool for CRUD/FSM/naming/reuse; usable by other projects
  (`pip install -e publisher/tools`).
- [schema/pgdesign/README.md](schema/pgdesign/README.md): the pgdesign v0.27.1
  logical model, its `--strict-nf` evidence and the generated ERD.

## Run on Windows (M1/M2/M3)

```powershell
cd publisher
python -m venv .venv
.venv\Scripts\python.exe -m pip install --index-url https://pypi.org/simple -e ".[dev]"
.venv\Scripts\python.exe -m bucket_publisher          # window (real workspace)
.venv\Scripts\python.exe -m pytest -q                 # 827 tests
.venv\Scripts\python.exe scripts\capture_shell.py     # docs/images/m0-*.png
```

`PySide6-Essentials` is used instead of the full `PySide6` meta-package: the
app needs QtWidgets/QtSvg/QtSvgWidgets only, and skipping WebEngine keeps the
future onefile smaller. Data lives under `publisher\.local\`
(`workspace.sqlite`, `config.toml`, `ui.toml`, `logs\publisher.log`); delete that
directory to start from an empty workspace (bucket objects and exported files
are never touched by that).

What is wired today: Overview dashboard, bucket-profile CRUD (Buckets page),
entry CRUD + filters + import/export (Entries page), the Upload page/controller
(offline plan, real progress via `EventPump`, Start/Cancel plus per-job
pause/resume/cancel/details), and the Settings/
Export console (paths, active bucket, preview/export, danger zone). Also
`config.toml`/`ui.toml` persistence, text logging, the S3/R2 `ObjectStorage`
adapter, resumable upload engine, capability probe, and the plugin
loader/manifest/integrity/state host.

Reference renders: [m1-overview.png](docs/images/m1-overview.png),
[m1-entries.png](docs/images/m1-entries.png),
[m1-sources.png](docs/images/m1-sources.png),
[m1-upload.png](docs/images/m1-upload.png) and
[m1-settings.png](docs/images/m1-settings.png) (1440×900, seeded throw-away
workspace, generated by `scripts/capture_m1.py`). Page styles are split into
`resources/styles/<page>.qss.tmpl` fragments over the shared base sheet.

The annotation guard-rail is executable: `publisher/recon.toml` +
`bucket_publisher/recon_spec.py` describe the real services/controllers and the
entry-status FSM, and `tests/test_recon.py` runs `gui-recon` (0 errors) plus a
negative case proving the CRUD checker can fail on a missing handler.

Headless visual check (the Qt analogue of a headless browser):

```powershell
.venv\Scripts\python.exe scripts\visual_check.py               # 5 pages x 3 themes
.venv\Scripts\python.exe scripts\visual_check.py --themes dark --pages overview
.venv\Scripts\python.exe scripts\visual_check.py --update      # write baselines
```

It boots the real composition root offscreen, seeds a deterministic workspace,
captures 1440×900 frames to `docs/visual/current/`, and fails on blank frames,
unresolved `$tokens`, missing i18n keys, or a pixel diff above `--threshold`
when a baseline exists. `tests/test_visual_check.py` runs a one-frame smoke of
the same harness. The harness forces `BSP_REDUCED_MOTION=1` so screenshots show
the final motion state.

Design-source probe (real headless browser, not Qt):

```powershell
.venv\Scripts\python.exe scripts\prototype_probe.py
```

Uses Playwright with the installed Microsoft Edge (`channel="msedge"`, no
browser download), renders the HTML prototype at 2× device scale, crops the
shell/rail/KPI/sources components into `docs/design/prototype@2x/`, and dumps
the real CSS animation/transition inventory to `animations.json` (`rise`,
`led-pulse`, `toast-in`, `stripe`, `shimmer`, `spin`, durations/easing/stagger).

## Real S3 smoke (RustFS / MinIO / R2)

The unit suite uses fakes; this script speaks the real protocol through the
production `S3ObjectStorage` + `UploadEngine`:

```powershell
$env:BSP_S3_ENDPOINT="http://127.0.0.1:9200"   # Windows side of the local RustFS pod, or R2
$env:BSP_S3_BUCKET="dev"
$env:BSP_S3_ACCESS_KEY="..."
$env:BSP_S3_SECRET_KEY="..."
$env:BSP_S3_REGION="us-east-1"                  # R2: auto
.venv\Scripts\python.exe scripts\s3_smoke.py
```

It checks probe, single PUT + HEAD, multipart create/part/list/complete + HEAD,
and a full `PublishService` batch (one single-PUT and one multipart entry)
against the live bucket, then deletes the `_bsp_smoke/` objects. Validated
against a local S3-compatible service and Cloudflare R2: both 4/4 PASS. R2
accepts single-object checksums but rejects per-part `x-amz-checksum-sha256`;
the engine and smoke both degrade to checksum-less multipart as designed.

## Analysis

- [prototype/index.html](prototype/index.html): interactive HTML/CSS/JS design
  prototype (Bulma + Lucide, mock data).
- [docs/STACK-ANALYSIS.md](docs/STACK-ANALYSIS.md): GUI/exe/storage/TOML/i18n
  comparison and the recommended stack.
- [containers/windows-builder.Dockerfile](containers/windows-builder.Dockerfile):
  Windows build container outline; comments only, intentionally not buildable
  until the Wine/PySide6 PoC passes.

## Open design decisions

- Wine/PySide6/PyInstaller packaging PoC before UI work (M0 exit);
- Windows code signing / release channel;
- third-party plugin opening is gated until M3 (built-ins only before that).

## Validate Gherkin

```bash
python3 -m pip install gherkin-official
python3 - <<'PY'
from gherkin.parser import Parser
from gherkin.token_scanner import TokenScanner
from pathlib import Path
for p in Path("publisher/features").glob("*.feature"):
    Parser().parse(TokenScanner(p.read_text(encoding="utf-8")))
    print("OK", p)
PY
```
