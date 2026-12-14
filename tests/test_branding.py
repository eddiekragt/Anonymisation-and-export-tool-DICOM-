import tempfile
import unittest
from pathlib import Path

from dicom_export import create_app

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


class BrandingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(); self.data = Path(self.directory.name)
        self.app = create_app({"TESTING": True, "DATA_DIR": self.data, "SECRET_KEY": "test"})
        self.settings = self.app.extensions["dicom_settings"]

    def tearDown(self): self.directory.cleanup()

    def test_logo_is_reachable_on_the_login_page_without_signing_in(self):
        (self.data / "branding").mkdir(); (self.data / "branding" / "logo.png").write_bytes(PNG)
        self.settings.update({"application_logo": "logo.png"})
        client = self.app.test_client()
        self.assertIn('src="/branding/logo.png"', client.get("/login").get_data(as_text=True))
        logo = client.get("/branding/logo.png")
        self.assertEqual(logo.status_code, 200); self.assertEqual(logo.mimetype, "image/png"); self.assertEqual(logo.data, PNG)
        self.assertEqual(client.get("/branding/secrets.txt").status_code, 404)
        self.assertEqual(client.get("/api/batch/projects").status_code, 401)

    def test_uploaded_logo_is_saved_and_shown(self):
        from tests.test_core import login_as
        import io
        client = self.app.test_client(); token = login_as(self.app, client, "beheer", admin=True)
        uploaded = client.post("/api/settings/logo", data={"logo": (io.BytesIO(PNG), "mijn logo.PNG")}, headers={"X-CSRF-Token": token}, content_type="multipart/form-data")
        self.assertEqual(uploaded.status_code, 200, uploaded.get_json())
        self.assertEqual(self.settings.snapshot()["application_logo"], "logo.png")
        self.assertIn('src="/branding/logo.png"', self.app.test_client().get("/login").get_data(as_text=True))
        self.assertEqual(client.delete("/api/settings/logo", headers={"X-CSRF-Token": token}).status_code, 200)
        self.assertEqual(self.settings.snapshot()["application_logo"], "")
        with self.assertRaises(ValueError): self.settings.update({"application_logo": "../secret.png"})

    def test_missing_logo_file_is_not_shown(self):
        self.settings.update({"application_logo": "logo.png"})
        self.assertNotIn("/branding/", self.app.test_client().get("/login").get_data(as_text=True))


if __name__ == "__main__": unittest.main()
