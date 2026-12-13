"""Composition root (standard MVC).

Builds the QApplication, the infrastructure adapters, the application services,
the controllers and the views, then injects everything explicitly. This is the
only module that may import infrastructure *and* ui (ARCHITECTURE section 3/4.1).

Usage::

    python -m bucket_publisher [--lang zh-CN|en-US] [--theme system|default|dark|eye-care]
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox

from .application.catalog_service import CatalogService
from .application.entry_service import EntryService
from .application.export_service import ExportService
from .application.import_service import ImportService
from .application.publish_service import PublishService
from .application.upload_engine import UploadEngine
from .constants import (
    APP_ID,
    APP_NAME,
    APP_VERSION,
    DEFAULT_LANGUAGE,
    DEFAULT_THEME,
    ORG_NAME,
    SUPPORTED_LANGUAGES,
)
from .domain.errors import DomainError
from .domain.events import EntryChanged, ProfileChanged
from .domain.models import EntryStatus
from .infrastructure.catalog import open_catalog
from .infrastructure.clock import SystemClock
from .infrastructure.config import TomlConfigStore, TomlUiSettings
from .infrastructure.credentials import DotenvCredentialSource
from .infrastructure.events.inproc_bus import InprocEventBus
from .infrastructure.logging import configure as configure_logging
from .infrastructure.packaging import paths
from .infrastructure.storage import S3ObjectStorage
from .infrastructure.sync_map import TomlGateway
from .ports.events import EventBus
from .ui.controllers import (
    EntriesController,
    OverviewController,
    SettingsController,
    SourcesController,
    UploadController,
)
from .ui.event_pump import EventPump
from .ui.i18n.translator import Translator
from .ui.main_window import MainWindow, default_ui_settings
from .ui.tasks import TaskRunner
from .ui.theme.tokens import ThemeMode

logger = logging.getLogger(__name__)


def create_application(argv: list[str] | None = None) -> QApplication:
    """Return the process-wide ``QApplication``, creating it on first call."""
    existing = QApplication.instance()
    if existing is not None:
        return existing  # type: ignore[return-value]

    # Qt6 scales by default; PassThrough keeps fractional DPI layouts honest.
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    args = list(argv) if argv is not None else ([sys.argv[0]] if sys.argv else [APP_ID])
    app = QApplication(args)
    app.setOrganizationName(ORG_NAME)
    app.setApplicationName(APP_ID)
    app.setApplicationDisplayName(APP_NAME)
    return app


def create_window(
    *,
    language: str | None = None,
    theme: str | ThemeMode | None = None,
    settings: object | None = None,
    bus: EventBus | None = None,
    translator: Translator | None = None,
    template_path: Path | str | None = None,
) -> MainWindow:
    """Wire one window; explicit ``language``/``theme`` win over saved values.

    ``settings`` is duck-typed ``value``/``setValue``: ``QSettings`` in tests,
    ``TomlUiSettings`` from :func:`main` (ADR-019 keeps ui/ adapter-free).
    """
    create_application()
    ui_settings = settings if settings is not None else default_ui_settings()

    resolved_language = language or str(ui_settings.value("i18n/language") or DEFAULT_LANGUAGE)
    if resolved_language not in SUPPORTED_LANGUAGES:
        resolved_language = DEFAULT_LANGUAGE

    active_translator = translator or Translator(
        paths.locales_dir(), language=resolved_language
    )
    event_bus = bus if bus is not None else InprocEventBus()
    pump = EventPump(event_bus)

    resolved_theme = theme
    if resolved_theme is None:
        resolved_theme = ui_settings.value("theme/mode") or DEFAULT_THEME

    window = MainWindow(
        bus=event_bus,
        translator=active_translator,
        pump=pump,
        settings=ui_settings,
        theme=resolved_theme,
        template_path=template_path if template_path is not None else paths.qss_template_path(),
    )
    # Persist the effective defaults on first run, but never let a one-shot CLI
    # override (used by tests and the screenshot script) rewrite the preference.
    if language is None and not ui_settings.value("i18n/language"):
        ui_settings.setValue("i18n/language", active_translator.language())
    if theme is None and not ui_settings.value("theme/mode"):
        ui_settings.setValue("theme/mode", window.theme_mode().value)
    return window


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="bucket_publisher",
        description="Bucket Sync Publisher (M1 desktop client)",
    )
    parser.add_argument(
        "--lang",
        choices=list(SUPPORTED_LANGUAGES),
        default=None,
        help="UI language for this run (does not overwrite the saved preference)",
    )
    parser.add_argument(
        "--theme",
        choices=[mode.value for mode in ThemeMode],
        default=None,
        help="Theme for this run (does not overwrite the saved preference)",
    )
    parser.add_argument("--verbose", action="store_true", help="DEBUG logging")
    parser.add_argument(
        "--self-check",
        nargs="?",
        const="",
        default=None,
        metavar="JSON_PATH",
        help="validate bundled Qt/resources, write startup-selfcheck.json, then exit",
    )
    return parser.parse_args(argv)


def _run_self_check(target: str | None = None) -> int:
    """Frozen-build smoke: Qt platform + bundled resources, no workspace needed."""
    app = create_application([])
    root = paths.resource_root()
    locales = paths.locales_dir()
    checks = {
        "frozen": paths.is_frozen(),
        "platform": app.platformName(),
        "platform_ok": bool(app.platformName()),
        "resources_root": str(root),
        "resources_ok": root.is_dir(),
        "qss_ok": (root / "style.qss.tmpl").is_file(),
        "styles": len(tuple((root / "styles").glob("*.qss.tmpl"))),
        "locales": len(tuple(locales.glob("*.json"))),
    }
    checks["ok"] = bool(
        checks["platform_ok"]
        and checks["resources_ok"]
        and checks["qss_ok"]
        and checks["styles"] >= 5
        and checks["locales"] >= 2
    )
    payload = {"version": APP_VERSION, **checks}
    out = Path(target) if target else paths.exe_dir() / "startup-selfcheck.json"
    try:
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    if sys.stdout is not None:
        print(json.dumps(payload, ensure_ascii=False))
    return 0 if checks["ok"] else 1


class _LazyCredentials:
    """Resolve ``.env``/environment only when the storage adapter first needs it.

    Planning is offline (UPLOAD-PIPELINE §3) and must work before credentials
    are configured; resolving in the factory would make the Upload page fail
    just because no secret exists yet.
    """

    def __init__(self, source, profile) -> None:
        self._source = source
        self._profile = profile
        self._handle = None

    def _resolve(self):
        if self._handle is None:
            self._handle = self._source.resolve(self._profile)
        return self._handle

    @property
    def access_key(self) -> str:
        return self._resolve().access_key

    @property
    def secret_key(self) -> str:
        return self._resolve().secret_key

    @property
    def session_token(self) -> str | None:
        return self._resolve().session_token

    @property
    def source(self) -> str:
        return self._resolve().source


class _PublishSessionAdapter:
    """Bind one profile's storage/engine to the ``PublishSession`` protocol.

    Built by the composition root (the only place allowed to know boto3), then
    handed to ``UploadController`` as a plain callable factory.
    """

    def __init__(self, service: PublishService, engine: UploadEngine) -> None:
        self._service = service
        self._engine = engine

    def plan(self, profile_id: int, entry_ids=None):
        return self._service.plan(profile_id, entry_ids)

    def publish(self, profile_id: int, entry_ids=None):
        return self._service.start(profile_id, entry_ids)

    def pause(self, job_id: str) -> None:
        self._service.pause(job_id)

    def resume(self, job_id: str) -> None:
        self._service.resume(job_id)

    def cancel_job(self, job_id: str) -> None:
        self._service.cancel_job(job_id)

    def job_views(self):
        return self._service.job_views()

    def cancel(self) -> bool:
        jobs = [job for job in self._engine.registry.jobs() if not job.is_terminal]
        for job in jobs:
            self._engine.cancel(job.id)
        return bool(jobs)

    def close(self) -> None:
        # The engine/service are per session; no background thread survives a
        # completed ``start`` (the engine joins its part pool before returning).
        pass


def _bind_controllers(
    window: MainWindow, catalog_store, config
) -> tuple[EntriesController, SourcesController, UploadController]:
    """Construct the MVC controllers and attach them to their pages."""
    clock = SystemClock()
    gateway = TomlGateway()
    bus = window.bus
    translator = window.translator

    catalog_service = CatalogService(catalog_store, config, bus, clock)
    entry_service = EntryService(catalog_store, bus, clock)
    import_service = ImportService(catalog_store, bus, clock, gateway)
    export_service = ExportService(catalog_store, config, bus, clock, gateway)

    credential_source = DotenvCredentialSource(env_path=paths.env_path())

    def publish_session_factory(profile_id: int) -> _PublishSessionAdapter:
        profile = catalog_service.require_profile(profile_id)
        credentials = _LazyCredentials(credential_source, profile)
        storage = S3ObjectStorage(
            profile, credentials, config.load().upload, clock=clock
        )
        engine = UploadEngine(
            storage=storage,
            catalog=catalog_store,
            clock=clock,
            config=config,
            bus=bus,
        )
        service = PublishService(
            catalog=catalog_store,
            config=config,
            clock=clock,
            engine=engine,
            bus=bus,
        )
        return _PublishSessionAdapter(service, engine)

    # One pool per controller: a stuck probe/import/export can never starve
    # another page. Upload keeps a single dedicated slot for byte transfer.
    runners = {
        "entries": TaskRunner(window, max_threads=2, object_name="entriesRunner"),
        "sources": TaskRunner(window, max_threads=1, object_name="sourcesRunner"),
        "overview": TaskRunner(window, max_threads=1, object_name="overviewRunner"),
        "settings": TaskRunner(window, max_threads=1, object_name="settingsRunner"),
        "upload": TaskRunner(window, max_threads=1, object_name="uploadRunner"),
    }
    window.task_runners = tuple(runners.values())  # type: ignore[attr-defined]
    window.settings_runner = runners["settings"]  # type: ignore[attr-defined]
    entries_controller = EntriesController(
        entry_service,
        catalog_service,
        import_service,
        export_service,
        translator=translator,
        runner=runners["entries"],
        parent=window,
    )
    sources_controller = SourcesController(
        catalog_service,
        translator=translator,
        runner=runners["sources"],
        parent=window,
    )
    upload_controller = UploadController(
        publish_session_factory,
        catalog_service,
        translator=translator,
        runner=runners["upload"],
        parent=window,
        event_source=window.pump,
    )
    overview_controller = OverviewController(
        catalog_service,
        entry_service,
        translator=translator,
        runner=runners["overview"],
        parent=window,
    )
    settings_controller = SettingsController(
        catalog_service,
        export_service,
        translator=translator,
        runner=runners["settings"],
        parent=window,
    )

    for view in window.router.views():
        if view.page_id == "overview" and hasattr(view, "bind_controller"):
            view.bind_controller(overview_controller)
            view.addEntryRequested.connect(lambda: window.router.navigate("entries"))
            view.uploadRequested.connect(lambda: window.router.navigate("upload"))
            view.bucketsRequested.connect(lambda: window.router.navigate("sources"))
            view.exportRequested.connect(lambda: window.router.navigate("settings"))
        elif view.page_id == "entries" and hasattr(view, "bind_controller"):
            view.bind_controller(entries_controller)
        elif view.page_id == "sources" and hasattr(view, "bind_controller"):
            view.bind_controller(sources_controller)
        elif view.page_id == "upload" and hasattr(view, "bind_controller"):
            view.bind_controller(upload_controller)
        elif view.page_id == "settings" and hasattr(view, "bind_controller"):
            view.bind_controller(settings_controller)

            def load_settings_paths() -> dict[str, str]:
                # File reads stay off T-main as well; ``set_paths`` is called
                # back on the GUI thread by TaskRunner.
                return {
                    "data_dir": str(paths.data_dir()),
                    "workspace_db": str(paths.workspace_path()),
                    "log_path": str(paths.log_path()),
                    "export_dir": config.load().export.default_dir
                    or str(paths.data_dir()),
                }

            runners["settings"].submit(load_settings_paths, on_done=view.set_paths)
            view.set_appearance(
                language=translator.language(),
                theme=window.theme_mode().value,
                font_scale=window.font_scale(),
            )
            view.fontScaleRequested.connect(window.set_font_scale)
            view.reloadRequested.connect(settings_controller.load)
            view.previewRequested.connect(settings_controller.preview_export)
            view.exportRequested.connect(settings_controller.export_now)
            view.bucketsRequested.connect(lambda: window.router.navigate("sources"))

            def clear_workspace() -> None:
                answer = QMessageBox.question(
                    window,
                    translator.tr("settings.danger.title", "DANGER ZONE"),
                    translator.tr(
                        "settings.danger.body",
                        "Clears the local workspace: profiles, entries and upload "
                        "state. Bucket objects and exported files are kept.",
                    ),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if answer == QMessageBox.StandardButton.Yes:
                    # The service call runs in the IO pool; completion is a
                    # signal, never a blocking wait on T-main.
                    entries_controller.clear_workspace()

            view.clearRequested.connect(clear_workspace)

    window.translator.languageChanged.connect(
        lambda code: window.router.views()[4].set_appearance(language=code)
    )
    window.themeChanged.connect(
        lambda mode: window.router.views()[4].set_appearance(theme=mode)
    )
    window.fontScaleChanged.connect(
        lambda scale: window.router.views()[4].set_appearance(font_scale=scale)
    )

    window.margin.set_workspace(str(paths.workspace_path()))
    window.margin.set_cache_state(None)

    # The shell is a pure projection of already-loaded controller snapshots.
    # No SQLite/config read happens on T-main here; Overview/Sources workers
    # push the data through their signals.
    shell_state: dict[str, object] = {
        "profile": None,
        "counts": {},
        "total": 0,
        "profiles": 0,
    }

    def apply_chip(profile: object | None) -> None:
        if profile is None:
            window.chrome.set_bucket(None)
            window.margin.set_bucket(None)
            window.chrome.set_bucket_status(None)
            return
        window.chrome.set_bucket(getattr(profile, "name", None))
        window.margin.set_bucket(getattr(profile, "region", None))
        window.chrome.set_bucket_status(
            translator.tr("overview.kpi.s3.value", "NOT PROBED"),
            tone="unknown",
        )

    def render_shell() -> None:
        profile = shell_state["profile"]
        counts = shell_state["counts"]
        if profile is None:
            window.rail.set_badges({"sources": str(shell_state["profiles"])})
            window.rail.set_pipeline(0, 0, 0)
            return
        draft = int(counts.get(EntryStatus.DRAFT, 0))  # type: ignore[union-attr]
        failed = int(counts.get(EntryStatus.FAILED, 0))  # type: ignore[union-attr]
        pending = draft + failed
        window.rail.set_badges(
            {
                "entries": str(shell_state["total"]),
                "upload": str(pending),
                "sources": str(shell_state["profiles"]),
            }
        )
        window.rail.set_pipeline(pending, 0, failed)

    def on_overview(snapshot: object) -> None:
        shell_state["profile"] = getattr(snapshot, "profile", None)
        shell_state["counts"] = dict(getattr(snapshot, "counts", {}) or {})
        shell_state["total"] = int(getattr(snapshot, "total_entries", 0) or 0)
        apply_chip(shell_state["profile"])
        render_shell()

    def on_profiles(payload: object) -> None:
        try:
            profiles, active_id = payload  # type: ignore[misc]
        except (TypeError, ValueError):
            return
        shell_state["profiles"] = len(profiles)
        if shell_state["profile"] is None:
            for profile in profiles:
                if getattr(profile, "id", None) == active_id:
                    shell_state["profile"] = profile
                    apply_chip(profile)
                    break
        render_shell()

    overview_controller.snapshotReady.connect(on_overview)
    sources_controller.profilesChanged.connect(on_profiles)
    sources_controller.activeChanged.connect(
        lambda _profile_id: (
            entries_controller.refresh(),
            upload_controller.refresh(),
            overview_controller.refresh(),
        )
    )
    entries_controller.workspaceCleared.connect(
        lambda _report: (
            entries_controller.refresh(),
            overview_controller.refresh(),
            settings_controller.load(),
        )
    )
    translator.languageChanged.connect(lambda _code: apply_chip(shell_state["profile"]))

    # Live updates: events are notifications, so refresh (idempotent) instead
    # of applying deltas. JobProgress is intentionally ignored (throttled UI
    # work belongs to the Upload page's own controller).
    def on_event(event: object) -> None:
        if isinstance(event, (EntryChanged, ProfileChanged)):
            entries_controller.refresh()
            overview_controller.refresh()
        if isinstance(event, ProfileChanged):
            sources_controller.refresh()
            upload_controller.refresh()

    window.pump.eventReceived.connect(on_event)
    return entries_controller, sources_controller, upload_controller


def main(argv: list[str] | None = None) -> int:
    """Entry point for ``python -m bucket_publisher`` and the console script."""
    args = _parse_args(argv)
    app = create_application()
    if args.self_check is not None:
        return _run_self_check(args.self_check or None)
    paths.ensure_data_dir()
    configure_logging(
        logging.DEBUG if args.verbose else logging.INFO,
        log_path=paths.log_path(),
        console=args.verbose,
    )

    try:
        catalog_store = open_catalog(paths.workspace_path())
        config = TomlConfigStore(paths.config_path())
        ui_settings = TomlUiSettings(paths.ui_config_path())
    except DomainError as exc:
        logger.exception("startup failed: %s", exc.code)
        QMessageBox.critical(
            None,
            APP_NAME,
            f"Workspace could not be opened:\n{paths.workspace_path()}\n\n{exc}",
        )
        return 2

    window = create_window(
        language=args.lang,
        theme=args.theme,
        settings=ui_settings,
        translator=None,
    )
    entries_controller, sources_controller, upload_controller = _bind_controllers(
        window, catalog_store, config
    )
    # ui.toml writes are tiny but can block on AV/roaming profiles; keep them
    # in the IO pool like every other file access.
    window.set_preference_writer(
        lambda key, value: window.settings_runner.submit(  # type: ignore[attr-defined]
            lambda: ui_settings.setValue(key, value)
        )
    )
    window.show()
    entries_controller.refresh()
    sources_controller.refresh()
    # The window opens on Overview, so its pageChanged hook never fires.
    overview_view = window.router.views()[0]
    if hasattr(overview_view, "play_enter_motion"):
        overview_view.play_enter_motion()
    if hasattr(overview_view, "on_enter"):
        overview_view.on_enter()
    upload_controller.refresh()
    def shutdown() -> None:
        # Never wait for a stuck network/DB task during window close. Upload
        # workers get a cooperative cancel; queued UI work is dropped.
        upload_controller.cancel()
        for runner in window.task_runners:  # type: ignore[attr-defined]
            runner.shutdown(0)
        catalog_store.close()

    app.aboutToQuit.connect(shutdown)
    return int(app.exec())


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
