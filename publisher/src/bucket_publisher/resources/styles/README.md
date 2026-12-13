# Per-view QSS fragments

`resources/style.qss.tmpl` is the **base** stylesheet (shell, chrome, rail,
shared widgets). Files in this directory are concatenated after the base, in
filename order, by `ui/theme/qss.py:load_stylesheet_text`.

Rules:

1. One file per page, owned by one author: `entries.qss.tmpl`,
   `upload.qss.tmpl`, `buckets.qss.tmpl`, `overview.qss.tmpl`,
   `settings.qss.tmpl`.
2. Prefix every selector with the page's object names (`#entriesTable`,
   `#uploadBody`, ...). Never restyle `QWidget`/`QPushButton` globally here —
   shared controls live in the base template.
3. Only use existing `$tokens` from `ui/theme/tokens.py` and `${fs_*}` sizes +
   `$font_ui`/`$font_mono`. A missing token stays visible as `$name` (the shell
   test catches it).
4. No `@import`, no animations, no `calc()`; Qt QSS only.
5. Dynamic variants use properties, e.g.
   `QLabel#statusPill[state="failed"] { ... }`; call `setProperty` and
   re-polish in Python.

Shared component object names (base template already styles them):
`statTile` (`tone=plain|signal|lime`), `statKicker`, `statValue`, `statMeta`,
`statusPill` (`state=draft|uploaded|failed|disabled`), `banner`
(`tone=warning|error`), `bannerText`, `sectionKicker`, `sectionTitle`,
`fieldLabel`, `emptyTitle`, `emptyBody`, `footNote`.

Design reference: `prototype/index.html` + `prototype/styles.css` (screenshots
under `docs/images/prototype-*.png`). Aim for the field-sheet look: hard 1px
rules, mono metadata, uppercase stamps, orange signal accents, lime for OK,
dense tables, no rounded corners, no drop shadows except hard offsets.
