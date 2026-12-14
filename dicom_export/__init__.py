from pathlib import Path

from flask import Flask

from .config import SettingsManager
from . import i18n
from .store import ExportStore
from .web import register_routes


def create_app(test_config=None):
    base = Path(__file__).resolve().parents[1]
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.config.update(
        BASE_DIR=base,
        DATA_DIR=base / "data",
        SECRET_KEY=None,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=False,
        SESSION_COOKIE_SAMESITE="Strict",
        MAX_CONTENT_LENGTH=512 * 1024 * 1024,
    )
    if test_config:
        app.config.update(test_config)
    app.config["DATA_DIR"].mkdir(parents=True, exist_ok=True)
    settings = SettingsManager(base, app.config["DATA_DIR"])
    app.config["SESSION_COOKIE_SECURE"]=bool(settings.snapshot().get("https_enabled"))
    app.secret_key = app.config.get("SECRET_KEY") or settings.secret_key
    store = ExportStore(app.config["DATA_DIR"] / "exports.sqlite3")
    app.extensions["dicom_settings"] = settings
    app.extensions["dicom_store"] = store
    @app.context_processor
    def application_branding():
        cfg=settings.snapshot(public=True)
        logo=cfg.get("application_logo", "")
        # Only show a logo that really exists; otherwise browsers show a broken-image box.
        if logo not in {"logo.png", "logo.jpg"} or not (app.config["DATA_DIR"] / "branding" / logo).is_file(): logo=""
        return {"application_title": cfg.get("application_title", "DICOM*DICOM"), "application_logo": logo}
    i18n.init_app(app, settings)
    register_routes(app)
    return app
