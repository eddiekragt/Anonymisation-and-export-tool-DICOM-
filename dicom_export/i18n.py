"""Bilingual user interface (Dutch / English).

Dutch text is the source text and doubles as the lookup key; English
translations live in ``i18n/en.json`` (``{"Dutch source": "English text"}``).

* Python:    ``_("Vul een geldig patiëntnummer in.")``
             ``_("{field} is verplicht.", field=name)``
* Templates: ``{{ _('Enkele export') }}``
* JavaScript ``T('Export in de wachtrij geplaatst: {name}', {name: value})``

The language of a request is the ``lang`` cookie (set with the language switch)
or else the administrator's default ``ui_language`` setting. Work done outside a
request (export worker, batch reports) uses that default language.
"""
import json
import os
from pathlib import Path

from flask import Response, g, has_request_context, jsonify, request

LANGUAGES = ("en", "nl")
LANGUAGE_NAMES = {"en": "English", "nl": "Nederlands"}
COOKIE = "lang"
CATALOG_DIR = Path(__file__).resolve().parent / "i18n"
_catalogs = {}
_default_language = "en"


def normalize(value, fallback="en"):
    value = str(value or "").strip().lower()[:2]
    return value if value in LANGUAGES else fallback


def catalog(language):
    if language == "nl":
        return {}
    if language not in _catalogs:
        path = CATALOG_DIR / f"{language}.json"
        _catalogs[language] = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return _catalogs[language]


def set_default_language(language):
    global _default_language
    _default_language = normalize(os.environ.get("DICOM_EXPORT_LANGUAGE") or language)


def default_language():
    return normalize(os.environ.get("DICOM_EXPORT_LANGUAGE") or _default_language)


def current_language():
    if has_request_context():
        return getattr(g, "lang", None) or default_language()
    return default_language()


def translate(text, language=None, **values):
    language = language or current_language()
    result = catalog(language).get(text, text)
    return result.format(**values) if values else result


def _(text, **values):
    return translate(text, None, **values)


def init_app(app, settings):
    set_default_language(settings.snapshot(public=True).get("ui_language", "en"))

    @app.before_request
    def choose_language():
        cookie = request.cookies.get(COOKIE)
        g.lang = normalize(cookie) if cookie in LANGUAGES else default_language()

    @app.context_processor
    def language_context():
        return {"_": _, "ui_lang": current_language(), "ui_languages": LANGUAGE_NAMES}

    @app.get("/i18n.js")
    def i18n_script():
        language = current_language()
        body = ("window.I18N_LANG=%s;window.I18N=%s;"
                "window.T=function(text,values){var s=Object.prototype.hasOwnProperty.call(window.I18N,text)?window.I18N[text]:text;"
                "if(values){s=s.replace(/\\{(\\w+)\\}/g,function(m,k){return Object.prototype.hasOwnProperty.call(values,k)?String(values[k]):m})}return s};"
                % (json.dumps(language), json.dumps(catalog(language), ensure_ascii=False)))
        response = Response(body, mimetype="application/javascript")
        response.headers["Cache-Control"] = "no-store, max-age=0"
        return response

    @app.post("/api/language")
    def choose_language_api():
        payload = request.get_json(silent=True) or {}
        language = str(payload.get("language", "")).strip().lower()
        if language not in LANGUAGES:
            return jsonify(error=_("Onbekende taal.")), 400
        response = jsonify(ok=True, language=language)
        response.set_cookie(COOKIE, language, max_age=365 * 24 * 3600, httponly=False, samesite="Strict",
                            secure=bool(app.config.get("SESSION_COOKIE_SECURE")))
        return response
