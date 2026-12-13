# Windows build / export

## Prerequisites

```powershell
.\.venv\Scripts\python.exe -m pip install pyinstaller build
```

## Package artifacts (wheel + sdist)

```powershell
.\.venv\Scripts\python.exe -m build --no-isolation --outdir dist
```

Produces `dist\bucket_publisher-0.1.0-py3-none-any.whl` and `.tar.gz`; resources
are package data, so the shared `importlib.resources` path layer finds them after
`pip install`.

## Frozen client

> Prefer the **onedir** build. The onefile bootloader must unpack ~65 MB into
> `%TEMP%` before any Python runs; antivirus, Controlled Folder Access or a
> restricted Temp directory can make it fail with `Could not create temporary
> directory!` (often described as “cannot create temp/template”). Onedir does
> no extraction and starts from its own folder.

```powershell
# recommended: onedir (fast start, no temp extraction, easiest to inspect)
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm `
  --distpath dist-windowed --workpath build\pyinstaller-windowed `
  packaging\bucket-publisher-onedir-windowed.spec

# optional: onefile
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm `
  --distpath dist --workpath build\pyinstaller packaging\bucket-publisher.spec
```

Outputs:

- `dist-windowed\BucketPublisher\BucketPublisher.exe` — windowed, onedir
- `dist\BucketPublisher.exe` — windowed, onefile
- `dist-onedir\BucketPublisher\BucketPublisher.exe` — console diagnostic build

## Frozen smoke

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
$env:LOCALAPPDATA   = "C:\bsp-temp"   # if the runner cannot write the real profile
.\dist-onedir\BucketPublisher\BucketPublisher.exe --self-check C:\bsp-temp\check.json
```

`startup-selfcheck.json` reports: `frozen`, Qt platform, resource root, QSS
template presence, style-fragment count, locale-pack count and `ok`.

## Results on this Windows host (2026-12-05)

| Artifact | Result |
|---|---|
| wheel + sdist | built successfully |
| onedir console self-check | `ok: true`, 6 styles, 2 locales, frozen `resources` under `_internal\bucket_publisher\resources` |
| onefile | built (~65 MB) but the DSH sandbox blocks the bootloader's temp extraction: `Could not create temporary directory`; needs a normal interactive Windows session to smoke |
| windowed onedir | built; headless self-check under the sandbox hangs before the Qt event loop (GUI subsystem), so the console build is the smoke target |

The frozen executable must not be judged by the sandbox-only failures above;
run the windowed build on a normal desktop and check `startup-selfcheck.json`
plus the actual window.

## Notes

- Resources are copied **once** to `bucket_publisher/resources`; the shared path
  layer resolves them in source, wheel and `_MEIPASS`/`_internal`.
- `.env` is not bundled; it lives next to the exe for the frozen build.
- External plugins live in `<exe_dir>/plugins`, never in `_internal`.
- Build directories are ignored by git; do not commit `dist*/`, `build/` or a
  real `.env`.
