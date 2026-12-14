import os
os.environ.setdefault("DICOM_EXPORT_LANGUAGE", "nl")  # assertions use the Dutch source texts
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from dicom_export import create_app
from dicom_export import planner
from dicom_export.batch import parse_rows
from dicom_export.jobs import ExportWorker
from dicom_export.store import ExportStore
from tests.test_core import login_as


def study(uid, date="20250101", description="CT Thorax", modalities="CT", study_id="", accession=""):
    return {"StudyInstanceUID": uid, "StudyID": study_id or uid, "AccessionNumber": accession, "StudyDate": date,
            "StudyDescription": description, "ModalitiesInStudy": modalities, "NumberOfStudyRelatedSeries": "2", "NumberOfStudyRelatedInstances": "10"}


def row(**values):
    base = {"study_uid": "1", "study_id": "", "accession": "", "study_date": "20250101", "description": "", "modalities": ""}
    base.update(values); return base


class PlannerLogicTests(unittest.TestCase):
    def test_parse_patient_rows_merges_duplicates_and_validates(self):
        patients, notes = planner.parse_patient_rows([{"patient_id": " 123 "}, {"patient_id": "123", "desired_patient_id": "P-1"}, {"patient_id": ""}, {"patient_id": "456"}])
        self.assertEqual([p["patient_id"] for p in patients], ["123", "456"])
        self.assertEqual(patients[0]["desired_patient_id"], "P-1"); self.assertTrue(notes)
        with self.assertRaises(ValueError): planner.parse_patient_rows([{"patient_id": "1", "desired_patient_id": "A"}, {"patient_id": "1", "desired_patient_id": "B"}])
        with self.assertRaises(ValueError): planner.parse_patient_rows([{"patient_id": "1", "desired_patient_id": "A"}, {"patient_id": "2", "desired_patient_id": "a"}])
        with self.assertRaises(ValueError): planner.parse_patient_rows([{"patient_id": "x" * 65}])
        with self.assertRaises(ValueError): planner.parse_patient_rows([])

    def test_filter_tree_and_between_groups_or_within(self):
        tree = planner.normalize_filter({"groups": [
            {"conditions": [{"field": "modality", "op": "equals", "value": "CT"}, {"field": "modality", "op": "equals", "value": "MG"}]},
            {"conditions": [{"field": "description", "op": "contains", "value": "mammo, punctie"}]},
            {"conditions": [{"field": "description", "op": "not_contains", "value": "links"}]},
            {"conditions": [{"field": "bogus", "op": "contains", "value": "x"}]},
        ]})
        self.assertEqual(len(tree["groups"][3]["conditions"]), 0)
        self.assertTrue(planner.study_matches(row(modalities="MG\\SR", description="Mammografie rechts"), tree))
        self.assertTrue(planner.study_matches(row(modalities="CT", description="CT geleide PUNCTIE"), tree))
        self.assertFalse(planner.study_matches(row(modalities="MR", description="Mammo"), tree))
        self.assertFalse(planner.study_matches(row(modalities="MG", description="Echo"), tree))
        self.assertFalse(planner.study_matches(row(modalities="MG", description="Mammo links"), tree))
        self.assertTrue(planner.study_matches(row(modalities="MG", description="x"), planner.normalize_filter({"groups": [{"conditions": [{"field": "description", "op": "contains", "value": " , "}]}]})))

    def test_date_range_and_starts_with(self):
        tree = planner.normalize_filter({"date_from": "2025-01-01", "date_to": "2025-12-31", "groups": [{"conditions": [{"field": "study_id", "op": "starts_with", "value": "ab"}]}]})
        self.assertTrue(planner.study_matches(row(study_id="AB12", study_date="20250601"), tree))
        self.assertFalse(planner.study_matches(row(study_id="AB12", study_date="20240601"), tree))
        self.assertFalse(planner.study_matches(row(study_id="AB12", study_date=""), tree))
        self.assertFalse(planner.study_matches(row(study_id="XAB", study_date="20250601"), tree))
        self.assertEqual(planner.normalize_filter({"date_from": "01-01-2025"})["date_from"], "")

    def test_listing_pages_sorts_and_tracks_review(self):
        patients = [{"position": i, "patient_id": str(i), "status": "done", "message": "", "study_count": 1, "desired_patient_id": "", "desired_patient_name": "", "reviewed": int(i == 1)} for i in range(1, 4)]
        studies = [dict(row(study_uid=f"{p}.{d}", study_date=d, modalities="CT" if p != 2 else "MR"), patient_position=p, selected=0, handoff_project_id="", handoff_project_name="", series_count="", instance_count="") for p in (1, 2, 3) for d in ("20240101", "20250101")]
        tree = planner.normalize_filter({"groups": [{"conditions": [{"field": "modality", "op": "equals", "value": "CT"}]}]})
        listing = planner.build_listing(patients, studies, tree, page=1, per_page=10, only_matches=True)
        self.assertEqual([p["patient_id"] for p in listing["patients"]], ["1", "3"])
        self.assertEqual(listing["patients"][0]["studies"][0]["study_date"], "20250101")
        self.assertEqual(listing["matching_studies"], 4); self.assertEqual(listing["unreviewed_pages"], [1])
        asc = planner.build_listing(patients, studies, tree, per_page=10, sort="asc")
        self.assertEqual(asc["patients"][0]["studies"][0]["study_date"], "20240101")
        self.assertEqual(planner.build_listing(patients, studies, tree, page=9, per_page=999)["per_page"], 25)


class PlannerStoreTests(unittest.TestCase):
    def test_worker_saves_results_keeps_selection_and_recovers(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ExportStore(Path(directory) / "exports.sqlite3")
            store.create_planner("p1", "Plan", "owner", [{"patient_id": "A"}, {"patient_id": "B"}, {"patient_id": "C"}])
            results = {"A": [study("1.1"), study("1.2")], "B": [], "C": RuntimeError("PACS weg")}
            def finder(settings, patient_id):
                value = results[patient_id]
                if isinstance(value, Exception): raise value
                return value
            settings = type("S", (), {"snapshot": lambda self, public=False: {"cfind_retry_delay_seconds": 0, "planner_query_delay_seconds": 0}})()
            worker = planner.PlannerWorker(store, settings, finder)
            while worker.process_next(): pass
            status = {p["patient_id"]: p["status"] for p in store.planner_patients("p1")}
            self.assertEqual(status, {"A": "done", "B": "empty", "C": "error"})
            store.set_planner_selection("p1", ["1.1"], True, "owner")
            store.mark_planner_handoff("p1", ["1.2"], "proj", "Project", "owner")
            results["A"] = [study("1.1"), study("1.3")]; store.retry_planner_patients("p1", "owner")
            with store.connect() as con: con.execute("UPDATE planner_patients SET status='pending' WHERE patient_id='A'")
            while worker.process_next(): pass
            studies = {s["study_uid"]: s for s in store.planner_studies("p1")}
            self.assertEqual(set(studies), {"1.1", "1.2", "1.3"})
            self.assertEqual(studies["1.1"]["selected"], 1); self.assertEqual(studies["1.2"]["handoff_project_id"], "proj")
            self.assertEqual(store.set_planner_selection("p1", ["1.2"], False, "owner"), 0)
            with store.connect() as con: con.execute("UPDATE planner_patients SET status='running' WHERE patient_id='B'")
            self.assertEqual(store.reset_planner_orphans(), 1)

    def test_cleanup_removes_old_plans(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ExportStore(Path(directory) / "exports.sqlite3")
            store.create_planner("old", "Oud", "owner", [{"patient_id": "A"}]); store.create_planner("new", "Nieuw", "owner", [{"patient_id": "A"}])
            old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat(timespec="seconds")
            with store.connect() as con: con.execute("UPDATE planner_plans SET updated_utc=? WHERE id='old'", (old,))
            self.assertEqual(store.cleanup_planners(30), ["old"])
            self.assertEqual([p["id"] for p in store.list_planners()], ["new"]); self.assertEqual(store.planner_patients("old"), [])


class PlannerWebTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.app = create_app({"TESTING": True, "DATA_DIR": Path(self.directory.name), "SECRET_KEY": "test"}); self.store = self.app.extensions["dicom_store"]

    def tearDown(self): self.directory.cleanup()

    def user(self, name, shared=False):
        client = self.app.test_client(); token = login_as(self.app, client, name)
        self.store.update_local_user(name, name, False, True, batch_export_access=True, planner_shared_access=shared)
        return client, {"X-CSRF-Token": token}

    def fill(self, plan_id):
        for patient in self.store.planner_patients(plan_id):
            uid = f"{patient['patient_id']}.1"
            self.store.save_planner_result(plan_id, patient["position"], "done", "", [study(uid, description="Mammo punctie", modalities="MG"), study(f"{patient['patient_id']}.2", description="Echo", modalities="US")])

    def test_access_rights_and_sharing(self):
        owner, headers = self.user("owner"); other, other_headers = self.user("other"); shared, shared_headers = self.user("colleague", shared=True)
        created = owner.post("/api/planner/plans", json={"name": "Studie", "rows": [{"patient_id": "A"}]}, headers=headers)
        self.assertEqual(created.status_code, 201, created.json); plan_id = created.json["id"]
        self.assertEqual(other.get(f"/api/planner/plans/{plan_id}").status_code, 403)
        self.assertEqual(other.get("/api/planner/plans").json["plans"], [])
        self.assertEqual(shared.get(f"/api/planner/plans/{plan_id}").status_code, 200)
        self.assertEqual(len(shared.get("/api/planner/plans").json["plans"]), 1)
        self.assertEqual(shared.delete(f"/api/planner/plans/{plan_id}", headers=shared_headers).status_code, 403)
        self.assertEqual(shared.get(f"/batch/planner/{plan_id}").status_code, 200)
        self.assertIn("Batch planner", shared.get("/batch/planner").get_data(as_text=True))
        self.assertEqual(owner.delete(f"/api/planner/plans/{plan_id}", headers=headers).status_code, 200)
        self.assertEqual(self.store.list_users()[0].keys() >= {"planner_shared_access"}, True)

    def test_listing_selection_pseudonyms_and_handoff(self):
        owner, headers = self.user("owner")
        plan_id = owner.post("/api/planner/plans", json={"name": "Studie", "rows": [{"patient_id": "A", "desired_patient_id": "S-1"}, {"patient_id": "B"}, {"patient_id": "C"}]}, headers=headers).json["id"]
        self.fill(plan_id)
        tree = {"groups": [{"conditions": [{"field": "description", "op": "contains", "value": "punctie"}]}]}
        listing = owner.post(f"/api/planner/plans/{plan_id}/listing", json={"filter": tree, "view": {"per_page": 10}, "page": 1}, headers=headers).json
        self.assertEqual(listing["listing"]["matching_studies"], 3); self.assertEqual(self.store.get_planner(plan_id)["filter"]["groups"][0]["conditions"][0]["value"], "punctie")
        self.assertEqual(owner.post(f"/api/planner/plans/{plan_id}/selection", json={"uids": ["A.1", "B.1"], "selected": True, "review_positions": [1, 2, 3]}, headers=headers).json["changed"], 2)
        self.assertTrue(all(p["reviewed"] for p in self.store.planner_patients(plan_id)))
        self.assertEqual(owner.post(f"/api/planner/plans/{plan_id}/selection", json={"uids": ["A.1"], "selected": True, "review_positions": list(range(300))}, headers=headers).status_code, 400)
        handoff = owner.get(f"/api/planner/plans/{plan_id}/handoff", headers=headers)
        self.assertEqual(handoff.status_code, 409); self.assertIn("B", handoff.json["error"])
        self.assertEqual(owner.put(f"/api/planner/plans/{plan_id}/pseudonyms", json={"entries": [{"patient_id": "b", "desired_patient_id": "s-1", "desired_patient_name": ""}]}, headers=headers).status_code, 400)
        self.assertEqual(owner.put(f"/api/planner/plans/{plan_id}/pseudonyms", json={"entries": [{"patient_id": "ZZZ", "desired_patient_id": "X"}]}, headers=headers).status_code, 400)
        saved = owner.put(f"/api/planner/plans/{plan_id}/pseudonyms", json={"entries": [{"patient_id": "b", "desired_patient_id": "S-2", "desired_patient_name": "Naam^B"}]}, headers=headers)
        self.assertEqual(saved.status_code, 200, saved.json); self.assertEqual(saved.json["problems"], [])
        pseudo = owner.get(f"/api/planner/plans/{plan_id}/pseudonyms", headers=headers).json["patients"]
        self.assertEqual([p["patient_id"] for p in pseudo], ["A", "B"])
        rows = owner.get(f"/api/planner/plans/{plan_id}/handoff", headers=headers).json["rows"]
        self.assertEqual([(r["study_uid"], r["desired_patient_id"], r["desired_patient_name"]) for r in rows], [("A.1", "S-1", "S-1"), ("B.1", "S-2", "Naam^B")])
        self.assertEqual(owner.get(f"/batch?planner={plan_id}").status_code, 200)
        batch_rows = [{"query_key": "StudyInstanceUID", "query_value": r["study_uid"], "new_patient_id": r["desired_patient_id"], "new_patient_name": r["desired_patient_name"], "mapping": {"PatientID": {"current": r["patient_id"], "desired": r["desired_patient_id"]}}} for r in rows]
        roles = ["study_uid_current", "ignore", "patient_id_current", "patient_id_desired"]
        tampered = [dict(batch_rows[0], new_patient_id="ANDERS"), batch_rows[1]]
        self.assertEqual(owner.post("/api/batch/jobs", json={"project_name": "Studie", "query_mode": "StudyInstanceUID", "planner_id": plan_id, "column_roles": roles, "rows": tampered}, headers=headers).status_code, 409)
        self.assertEqual(owner.post("/api/batch/jobs", json={"project_name": "Studie", "query_mode": "StudyInstanceUID", "column_roles": roles, "rows": batch_rows}, headers=headers).status_code, 400)
        foreign = [dict(batch_rows[0], query_value="C.1")]
        self.assertEqual(owner.post("/api/batch/jobs", json={"project_name": "Studie", "query_mode": "StudyInstanceUID", "planner_id": plan_id, "column_roles": roles, "rows": foreign}, headers=headers).status_code, 409)
        started = owner.post("/api/batch/jobs", json={"project_name": "Studie", "query_mode": "StudyInstanceUID", "planner_id": plan_id, "column_roles": roles, "rows": batch_rows[:1]}, headers=headers)
        self.assertEqual(started.status_code, 201, started.json)
        project = self.store.get_batch_project(started.json["project_id"]); self.assertEqual(project["query_mode"], "StudyInstanceUID")
        studies = {s["study_uid"]: s for s in self.store.planner_studies(plan_id)}
        self.assertEqual(studies["A.1"]["handoff_project_id"], started.json["project_id"]); self.assertEqual(studies["B.1"]["handoff_project_id"], "")
        locked = owner.put(f"/api/planner/plans/{plan_id}/pseudonyms", json={"entries": [{"patient_id": "A", "desired_patient_id": "NIEUW"}]}, headers=headers)
        self.assertEqual(locked.status_code, 400); self.assertIn("vast", locked.json["error"])
        remaining = owner.get(f"/api/planner/plans/{plan_id}/handoff", headers=headers).json["rows"]
        self.assertEqual([r["study_uid"] for r in remaining], ["B.1"])
        self.assertEqual(owner.post(f"/api/planner/plans/{plan_id}/patients", json={"rows": [{"patient_id": "D", "desired_patient_id": "S-2"}]}, headers=headers).status_code, 400)
        added = owner.post(f"/api/planner/plans/{plan_id}/patients", json={"rows": [{"patient_id": "D"}, {"patient_id": "C", "desired_patient_id": "S-3"}]}, headers=headers).json
        self.assertEqual((added["added"], added["updated"]), (1, 1))
        events = [entry["event_type"] for entry in self.store.list_audit()]
        self.assertIn("PLANNER_HANDOFF", events); self.assertIn("PLANNER_CREATED", events)
        projects = owner.get("/api/batch/projects").json["projects"]
        self.assertNotIn("query_value", projects[0]["items"][0])

    @staticmethod
    def read_xlsx(data):
        import io, zipfile, xml.etree.ElementTree as ET
        ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        archive = zipfile.ZipFile(io.BytesIO(data))
        for part in ("[Content_Types].xml", "xl/workbook.xml", "xl/styles.xml", "_rels/.rels", "xl/_rels/workbook.xml.rels"): ET.fromstring(archive.read(part))
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        table = []
        for r in sheet.find("m:sheetData", ns):
            cells = []
            for c in r:
                inline = c.find("m:is/m:t", ns); value = c.find("m:v", ns)
                cells.append(("s", inline.text) if inline is not None else (("n" + c.get("s", ""), value.text) if value is not None else ("", "")))
            table.append(cells)
        return table, sheet

    def test_excel_export_of_selection(self):
        owner, headers = self.user("owner"); other, _ = self.user("other"); shared, _ = self.user("colleague", shared=True)
        plan_id = owner.post("/api/planner/plans", json={"name": "Studie Mammo/2026", "rows": [{"patient_id": "0012345", "desired_patient_id": "S-1"}, {"patient_id": "B"}, {"patient_id": "C", "desired_patient_id": "S-3", "desired_patient_name": "Naam^C"}]}, headers=headers).json["id"]
        for patient in self.store.planner_patients(plan_id):
            pid = patient["patient_id"]
            self.store.save_planner_result(plan_id, patient["position"], "done", "", [study(f"{pid}.1", date="20250301", description="Mammo punctie", modalities="MG\\SR", study_id=f"S{pid}", accession=f"ACC{pid}"), study(f"{pid}.2", date="20240115", description="Echo <links> & rechts", modalities="US")])
        url = f"/api/planner/plans/{plan_id}/export.xlsx?columns="
        self.assertEqual(owner.get(url + "patient_id").status_code, 409)
        owner.post(f"/api/planner/plans/{plan_id}/selection", json={"uids": ["0012345.1", "0012345.2", "C.1"], "selected": True}, headers=headers)
        self.store.mark_planner_handoff(plan_id, ["C.1"], "p1", "Project C", "owner")
        self.assertEqual(owner.get(url + "bogus").status_code, 400)
        self.assertEqual(other.get(url + "patient_id").status_code, 403)
        self.assertEqual(shared.get(url + "patient_id").status_code, 200)
        response = owner.get(url + "accession,patient_id,desired_patient_name,study_date,modality,description,batch_project,bogus")
        self.assertEqual(response.status_code, 200)
        self.assertIn("spreadsheetml", response.mimetype)
        self.assertIn('filename="Studie_Mammo_2026-selectie-', response.headers["Content-Disposition"])
        table, sheet = self.read_xlsx(response.data)
        self.assertEqual([v for _, v in table[0]], ["Patiëntnummer", "Gewenste patiëntnaam", "Onderzoeksdatum", "Modaliteit", "Beschrijving", "Accessionnummer", "Batchproject"])
        self.assertEqual(len(table), 4)
        first, second, third = table[1:]
        self.assertEqual(first[0], ("s", "0012345")); self.assertEqual(first[1], ("s", "S-1"))
        self.assertEqual(first[2], ("n2", "45306"))  # 15-01-2024 as Excel date, oldest first
        self.assertEqual(first[4], ("s", "Echo <links> & rechts"))
        self.assertEqual(second[3], ("s", "MG, SR")); self.assertEqual(second[5], ("s", "ACC0012345"))
        self.assertEqual(third[0], ("s", "C")); self.assertEqual(third[1], ("s", "Naam^C")); self.assertEqual(third[6], ("s", "Project C"))
        self.assertIsNotNone(sheet.find("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}autoFilter"))
        export_events = [e for e in self.store.list_audit() if e["event_type"] == "PLANNER_EXPORTED"]
        self.assertEqual(len(export_events), 2)
        self.assertNotIn("0012345", str(export_events))

    def test_batch_runner_queries_by_study_instance_uid(self):
        rows = parse_rows([{"query_key": "StudyInstanceUID", "query_value": "1.2.3", "new_patient_id": "S-1", "new_patient_name": "S-1", "mapping": {}}], "Studie", "StudyInstanceUID")
        self.assertEqual(rows[0]["query_key"], "StudyInstanceUID")
        with self.assertRaises(ValueError): parse_rows([{"query_key": "StudyInstanceUID", "query_value": "1.2.3", "mapping": {}}], "Studie", "StudyID")
        with patch("dicom_export.jobs.find_studies_by_key", return_value=[{"StudyInstanceUID": "1.2.3"}]) as finder:
            self.assertEqual(ExportWorker.find_studies_with_retry({}, "StudyInstanceUID", "1.2.3"), [{"StudyInstanceUID": "1.2.3"}])
            finder.assert_called_once_with({}, "StudyInstanceUID", "1.2.3")


if __name__ == "__main__": unittest.main()
