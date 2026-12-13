# Paths: one layer for source, wheel and frozen exe

All path questions go through **`bucket_publisher.foundation.paths`**. No UI
module does `Path(__file__).parents[n]`, no script guesses `%TEMP%`, and no
caller checks `sys._MEIPASS` by hand.

## Why a shared layer

The same file has to be found in three layouts:

| Layout | Code | Read-only resources | Writable data |
|---|---|---|---|
| source checkout | `publisher/src` | `src/bucket_publisher/resources` | `publisher/.local` |
| wheel | site-packages | package data next to the package | `%LOCALAPPDATA%\BucketSync\Publisher` (frozen) |
| PyInstaller | `_MEIPASS` / `_internal` | `bucket_publisher/resources` | per-user data dir |

Hard-coded `__file__` math worked for the checkout and broke the frozen build:
the UI looked under `<_MEIPASS>/bucket_publisher/resources`, while the old
packaging spec copied resources to `<_MEIPASS>/resources`. The shared layer
uses **`importlib.resources.files("bucket_publisher")`**, so all three layouts
resolve to the same package-relative location.

## Two wheels doing the hard parts

- **`platformdirs`** chooses the per-user data directory
  (`user_data_dir("Publisher", "BucketSync", roaming=False)` → historically
  `%LOCALAPPDATA%\BucketSync\Publisher` on Windows) instead of hand-reading
  `LOCALAPPDATA` with a fallback guess.
- **`importlib.resources`** resolves package data in a source tree, an installed
  wheel and a PyInstaller `_MEIPASS`/`_internal` tree without `sys.frozen`
  branches in UI code.

## API

```python
from bucket_publisher.foundation.paths import (
    data_dir, ensure_data_dir, resource_path, qss_template_path,
    locales_dir, scratch_dir_for, is_unc,
)

qss = qss_template_path()                 # source/wheel/frozen
with scratch_dir_for("bsp-capture-") as tmp:   # always removed
    ...
```

Environment overrides (used by tests, portable runs, CI and screenshot jobs):

| Variable | Purpose |
|---|---|
| `BSP_DATA_DIR` | replace the per-user writable root |
| `BSP_RESOURCE_DIR` | replace bundled resources (tests/fixtures) |
| `BSP_SCRATCH_DIR` | scratch root instead of `data_dir()/tmp` |

`scratch_dir_for()` is the only supported way to make a throw-away directory:
the previous screenshot scripts used `tempfile.mkdtemp()` and left
`bsp-capture-*` folders behind when a run failed.

## Layering

`foundation` is a shared kernel: it imports only the standard library and
`platformdirs`. It is safe for `ui` and `application` to import it, and the old
`infrastructure.packaging.paths` module is now a thin facade that keeps the
historical function names (`exe_dir`, `workspace_path`, `plugins_dir`, …).

The PyInstaller spec adds resources **once**, at `bucket_publisher/resources`;
the frozen self-check asserts the QSS template, six style fragments and two
locale packs are present.
