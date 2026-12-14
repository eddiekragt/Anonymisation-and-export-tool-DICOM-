import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("DICOM_EXPORT_LANGUAGE", "nl")
BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "tools"))

import i18n_check  # noqa: E402
from dicom_export import create_app  # noqa: E402
from dicom_export.i18n import translate  # noqa: E402
from tests.test_core import login_as  # noqa: E402

PAGES = ["/", "/help", "/help/admin", "/batch", "/batch/projects", "/audit", "/manage/exports", "/settings",
         "/settings/ldap", "/settings/dicom", "/settings/batch", "/settings/resources", "/settings/viewer",
         "/settings/branding", "/settings/export-profiles", "/settings/export-profiles/standaardprofiel"]
# Words that only occur in Dutch; matched on the visible text of server-rendered pages.
DUTCH = re.compile(r"(?<![\w-])(de|het|een|wordt|worden|niet|onderzoeken|instellingen|opslaan|verwijderen|gebruiker|gebruikers|bewaring|wachtwoord|aanmelden|afmelden|zoeken|selecteer|nieuwe|alleen|voor|naar|met|bij|ingesteld|beheer)(?![\w-])", re.I)
ALLOWED = {"Standaardprofiel", "Nederlands", "DICOM-EXPORT-BEHEER"}


def visible_text(html):
    html = re.sub(r"<(script|style)\b.*?</\1>", " ", html, flags=re.S | re.I)
    html = re.sub(r"<[^>]+>", " ", html)
    for word in ALLOWED:
        html = html.replace(word, " ")
    return re.sub(r"\s+", " ", html)


class TranslationTests(unittest.TestCase):
    def test_every_text_has_an_english_translation(self):
        missing, _unused, empty, placeholders, problems = i18n_check.check()
        self.assertEqual((missing, empty, placeholders, problems), ([], [], [], []))

    def test_translate_with_placeholders(self):
        self.assertEqual(translate("Export in de wachtrij geplaatst: {name}", "en", name="P1"), "Export queued: P1")
        self.assertEqual(translate("Export in de wachtrij geplaatst: {name}", "nl", name="P1"), "Export in de wachtrij geplaatst: P1")

    def test_pages_render_in_english_without_dutch(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app({"TESTING": True, "DATA_DIR": Path(directory), "SECRET_KEY": "test"}); client = app.test_client()
            login_as(app, client, "admin", admin=True); client.set_cookie("lang", "en")
            leftovers = {}
            for page in PAGES:
                response = client.get(page); self.assertEqual(response.status_code, 200, page)
                self.assertIn('lang="en"', response.get_data(as_text=True), page)
                found = sorted({m.group(0) for m in DUTCH.finditer(visible_text(response.get_data(as_text=True)))})
                if found: leftovers[page] = found
            self.assertEqual(leftovers, {})

    def test_batch_planner_renders_in_english(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app({"TESTING": True, "DATA_DIR": Path(directory), "SECRET_KEY": "test"}); client = app.test_client()
            token = login_as(app, client, "admin", admin=True); client.set_cookie("lang", "en"); headers = {"X-CSRF-Token": token}
            plan_id = client.post("/api/planner/plans", json={"name": "P1", "rows": [{"patient_id": "A"}]}, headers=headers).json["id"]
            store = app.extensions["dicom_store"]
            store.save_planner_result(plan_id, 1, "done", "", [{"StudyInstanceUID": "1.2", "StudyID": "S1", "AccessionNumber": "", "StudyDate": "20250101",
                                                                 "StudyDescription": "CT", "ModalitiesInStudy": "CT", "NumberOfStudyRelatedSeries": "1", "NumberOfStudyRelatedInstances": "1"}])
            for page in ("/batch/planner", f"/batch/planner/{plan_id}"):
                html = client.get(page).get_data(as_text=True)
                self.assertIn('lang="en"', html, page)
                self.assertEqual(sorted({m.group(0) for m in DUTCH.finditer(visible_text(html))}), [], page)
            self.assertIn("Patient ID", client.get(f"/batch/planner/{plan_id}").get_data(as_text=True))
            self.assertEqual(client.put(f"/api/planner/plans/{plan_id}/pseudonyms", json={"entries": [{"patient_id": "X", "desired_patient_id": "1"}]}, headers=headers).json["error"],
                             "Patient ID X is not in this plan.")
            client.post(f"/api/planner/plans/{plan_id}/selection", json={"uids": ["1.2"], "selected": True}, headers=headers)
            response = client.get(f"/api/planner/plans/{plan_id}/export.xlsx?columns=patient_id,study_date")
            self.assertEqual(response.status_code, 200); self.assertIn("-selection-", response.headers["Content-Disposition"])

    def test_login_page_follows_language_cookie(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app({"TESTING": True, "DATA_DIR": Path(directory), "SECRET_KEY": "test"}); client = app.test_client()
            client.set_cookie("lang", "en"); self.assertIn("Sign in", client.get("/login").get_data(as_text=True))
            client.set_cookie("lang", "nl"); self.assertIn("Aanmelden", client.get("/login").get_data(as_text=True))

    def test_language_switch_and_script(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app({"TESTING": True, "DATA_DIR": Path(directory), "SECRET_KEY": "test"}); client = app.test_client()
            token = login_as(app, client)
            self.assertEqual(client.post("/api/language", headers={"X-CSRF-Token": token}, json={"language": "xx"}).status_code, 400)
            response = client.post("/api/language", headers={"X-CSRF-Token": token}, json={"language": "en"})
            self.assertEqual(response.status_code, 200); self.assertIn("lang=en", response.headers["Set-Cookie"])
            script = client.get("/i18n.js").get_data(as_text=True)
            self.assertIn('window.I18N_LANG="en"', script); self.assertIn('"Export queued: {name}"', script)
            client.set_cookie("lang", "nl"); self.assertIn("window.I18N={}", client.get("/i18n.js").get_data(as_text=True))

    def test_api_errors_follow_language(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app({"TESTING": True, "DATA_DIR": Path(directory), "SECRET_KEY": "test"}); client = app.test_client()
            token = login_as(app, client); client.set_cookie("lang", "en")
            response = client.post("/api/jobs", headers={"X-CSRF-Token": token}, json={"selection": []})
            self.assertEqual(response.status_code, 400); self.assertEqual(response.json["error"], "Select at least one series.")

    def test_admin_default_language_is_saved(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app({"TESTING": True, "DATA_DIR": Path(directory), "SECRET_KEY": "test"})
            settings = app.extensions["dicom_settings"]
            self.assertEqual(settings.snapshot()["ui_language"], "en")
            self.assertEqual(settings.update({"ui_language": "nl"})["ui_language"], "nl")
            with self.assertRaises(ValueError): settings.update({"ui_language": "de"})


if __name__ == "__main__":
    unittest.main()
