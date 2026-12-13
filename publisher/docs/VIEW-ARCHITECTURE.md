# View layer architecture

The standard-MVC rules live in [ARCHITECTURE.md](ARCHITECTURE.md) §4.1. This
document is the **view-only** map: what belongs where, and which duplication is
forbidden.

## Directory map

```text
ui/
  views/
    base.py            PageBase: fixed sheet head + scroll container + build_body() contract
    overview.py        page composition + controller binding only
    entries.py
    upload.py
    sources.py
    settings.py
  components/          shared presentational primitives (no services)
    field.py           StatTile, StatusPill, Banner, SectionHead, repolish()
  widgets/             generic widgets that are not page chrome (world map)
  models/              Qt table models + issue text mapping (presentation only)
  controllers/         intent -> application service -> Qt signals
  dialogs/             modal forms; emit signals, never call services
  format.py            pure formatting: bytes, sha, middle elision, EM_DASH
  motion.py            Qt motion helpers (fade/stagger/pulse, reduced motion)
  theme/               tokens + QSS renderer
resources/
  style.qss.tmpl       shell + shared components
  styles/<page>.qss.tmpl  page-scoped fragments (#entries…, #upload…, …)
```

## Page contract

1. A page subclasses `PageBase`, declares `page_id` / `page_index` / `title_key`
   / `subtitle_key`, and implements **`build_body(parent)`**.
2. `PageBase` owns the kicker/title/subtitle/rule; pages must not draw their own
   sheet head.
3. `retranslate()` calls `super().retranslate()` and then updates only text in
   the body. **Never rebuild widgets** during a language switch.
4. A page receives an optional controller via `bind_controller(controller)` and
   connects only controller→view signals; user intent goes out as view signals
   (`*Requested`) that the composition root wires.
5. Pages do not call services, query SQLite, use boto3, or import
   `infrastructure`. They may use domain enums/DTOs and controller types.

## Presentation primitives

Use `ui/components` for anything that appears on more than one page:

| primitive | purpose |
|---|---|
| `StatTile` | instrument tile: kicker / big value / meta, `tone=plain|signal|lime` |
| `StatusPill` | status chip, `state=draft|uploaded|failed|disabled` |
| `Banner` | inline warning/error strip, `tone=warning|error` |
| `SectionHead` | kicker + title + action row |
| `repolish` | re-evaluate QSS after a dynamic property change (including children) |

Forbidden in a page:

- a local `_repolish` / `_format_bytes` / `_short_sha` copy;
- `setStyleSheet(...)` or inline colours/animations;
- a second copy of a `Banner`/`StatusPill`/`StatTile` implementation;
- global QSS selectors (`QPushButton { … }`) — shared controls live in the base
  template.

## Styling

- One QSS fragment per page: `resources/styles/<page>.qss.tmpl`, loaded after
  the base by `ui/theme/qss.py`.
- Every selector is scoped with the page's object names (`#entries…`,
  `#upload…`, …); dynamic states use Qt properties + `repolish`.
- Tokens and `${fs_*}` only; no hex literals, no radius/shadow/animation in QSS.
- Strings come from `Translator.tr(key, default, **params)`; keys never reach
  the UI.

## Enforcement

`tests/test_view_architecture.py` checks the executable parts:

- every page has `build_body` and no `_build_placeholder_card`;
- no `setStyleSheet(` / local formatting or repolish helpers in `ui/views`;
- pages subclass `PageBase` and declare a stable `page_id`;
- QSS fragments are page-scoped and token-only;
- existing layering tests keep views free of backends.

If a page grows past "layout + binding", extract a section into
`ui/components` (shared) or a page-private `_parts` module (single page), not
into another page.
