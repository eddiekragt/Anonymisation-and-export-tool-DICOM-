import json
import os
os.environ.setdefault("DICOM_EXPORT_LANGUAGE","nl")  # existing assertions use the Dutch source texts
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pydicom
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, SecondaryCaptureImageStorage, generate_uid

from dicom_export import create_app
from dicom_export.anonymize import Anonymizer, passes_filters
from dicom_export.config import SettingsManager, parse_filters, parse_profile, valid_local_password
from dicom_export.package import build_package, export_file_name
from dicom_export.resources import CapacityGuard, cpu_percent
from dicom_export.store import ExportStore
from dicom_export.jobs import BatchPaused, ExportWorker
from dicom_export.ad_auth import authenticate_ad
from dicom_export.batch import parse_rows, project_code, project_path, write_project_overview


def fake_sampler(values):
    """Mimic CapacityGuard.sample: a forced or first call reads a new value, other calls return the cached one."""
    values=iter(values);cache=[]
    def sample(force=False):
        if force or not cache:cache[:]=[next(values)]
        return cache[0]
    return sample

BASE=Path(__file__).resolve().parents[1]

def login_as(app,client,username="tester",admin=False):
    store=app.extensions["dicom_store"]
    try:store.create_user(username,"Temporary1234",username,admin)
    except Exception:pass
    store.change_password(username,"ValidPassword123")
    client.get("/login")
    with client.session_transaction() as value:token=value["csrf"]
    response=client.post("/api/login",headers={"X-CSRF-Token":token},json={"username":username,"password":"ValidPassword123"})
    return response.json["csrf"]


def dicom(path, patient_id="ORIGINAL", patient_name="Original^Patient"):
    meta=FileMetaDataset();meta.MediaStorageSOPClassUID=SecondaryCaptureImageStorage;meta.MediaStorageSOPInstanceUID=generate_uid();meta.TransferSyntaxUID=ExplicitVRLittleEndian
    ds=FileDataset(str(path),{},file_meta=meta,preamble=b"\0"*128)
    values={"SOPClassUID":SecondaryCaptureImageStorage,"SOPInstanceUID":meta.MediaStorageSOPInstanceUID,"StudyInstanceUID":generate_uid(),"SeriesInstanceUID":generate_uid(),"FrameOfReferenceUID":generate_uid(),"PatientID":patient_id,"PatientName":patient_name,"StudyID":"123","AccessionNumber":"ACC123","StudyDate":"20260101","StudyTime":"120000","StudyDescription":"Test","SeriesNumber":"1","SeriesDescription":"Series","Modality":"OT","InstanceNumber":"1","Rows":1,"Columns":1,"SamplesPerPixel":1,"PhotometricInterpretation":"MONOCHROME2","BitsAllocated":8,"BitsStored":8,"HighBit":7,"PixelRepresentation":0,"PixelData":b"\0"}
    for key,value in values.items():setattr(ds,key,value)
    ds.save_as(path,write_like_original=False);return ds


class CoreTests(unittest.TestCase):
    @staticmethod
    def queued_job(job_id,batch=False):
        return {"id":job_id,"owner":"tester","client_ip":"127.0.0.1","study_ids":[],"selection":[],"options":{"batch":batch},"settings":{}}

    def test_single_jobs_have_priority_and_paused_batch_resumes_after_them(self):
        with tempfile.TemporaryDirectory() as directory:
            store=ExportStore(Path(directory)/"jobs.sqlite3")
            store.create_job(self.queued_job("batch-old",True));store.create_job(self.queued_job("single-one"));store.create_job(self.queued_job("single-two"))
            self.assertEqual(store.claim_next()["id"],"single-one")
            store.update_job("single-one",status="delivered")
            self.assertEqual(store.claim_next()["id"],"single-two")
            store.update_job("single-two",status="delivered")
            claimed=store.claim_next();self.assertEqual(claimed["id"],"batch-old")
            store.pause_batch("batch-old",None)
            store.create_job(self.queued_job("single-three"))
            self.assertEqual(store.claim_next()["id"],"single-three")
            store.update_job("single-three",status="delivered")
            self.assertEqual(store.claim_next()["id"],"batch-old")

    def test_batch_checkpoint_pauses_without_cancelling(self):
        class Receiver:
            def deactivate(self):return []
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);store=ExportStore(root/"jobs.sqlite3")
            row={"query_value":"S-1"};store.create_job(self.queued_job("batch",True));store.create_batch_project("project","Project","tester","StudyID",[row],"batch")
            batch=store.claim_next();batch["options"]["project_id"]="project"
            store.create_job(self.queued_job("single"))
            worker=ExportWorker(store,Receiver(),root)
            with self.assertRaises(BatchPaused):worker.batch_checkpoint(batch,1)
            self.assertEqual(store.get_job("batch")["status"],"paused_for_single")
            project=store.get_batch_project("project");self.assertEqual(project["status"],"paused_for_single");self.assertEqual(project["items"][0]["status"],"queued")

    def test_batch_metadata_retention_keeps_output_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);store=ExportStore(root/"jobs.sqlite3");output=root/"exports/Project";output.mkdir(parents=True);(output/"image.dcm").write_bytes(b"dicom")
            store.create_job(self.queued_job("batch",True));store.create_batch_project("project","Project","tester","StudyID",[{"query_value":"S-1"}],"batch")
            store.update_batch_project("project","delivered",output)
            old=(datetime.now(timezone.utc)-timedelta(days=31)).isoformat(timespec="seconds")
            with store.connect() as con:con.execute("UPDATE batch_projects SET updated_utc=? WHERE id='project'",(old,))
            expired=store.cleanup_batch_metadata(30)
            self.assertEqual([item["id"] for item in expired],["project"]);self.assertIsNone(store.get_batch_project("project"));self.assertTrue((output/"image.dcm").is_file())
            self.assertTrue(store.get_job("batch")["dismissed"]);self.assertEqual(store.get_job("batch")["result_path"],"")

    def test_temporary_cleanup_preserves_active_job_directory(self):
        class Receiver:pass
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);store=ExportStore(root/"jobs.sqlite3");store.create_job(self.queued_job("active"))
            work=root/"jobs/active";work.mkdir(parents=True);(work/"part.dcm").write_bytes(b"data")
            old=(datetime.now(timezone.utc)-timedelta(hours=2)).timestamp();os.utime(work,(old,old))
            ExportWorker(store,Receiver(),root).cleanup(5)
            self.assertTrue(work.is_dir())

    def test_batch_waits_for_schedule_and_disk_without_failing_item(self):
        class Receiver:pass
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);store=ExportStore(root/"jobs.sqlite3");row={"query_value":"S-1"}
            options={"batch":True,"project_id":"project","project_name":"Project","rows":[row]};settings={"batch_enabled":True,"batch_schedule":{},"batch_output_path":str(root/"output"),"minimum_free_gb":10}
            job={**self.queued_job("batch",True),"options":options,"settings":settings};store.create_job(job);store.create_batch_project("project","Project","tester","StudyID",[row],"batch")
            worker=ExportWorker(store,Receiver(),root);worker.process_batch(store.claim_next())
            self.assertEqual(store.get_job("batch")["status"],"waiting_schedule");self.assertEqual(store.get_batch_project("project")["items"][0]["status"],"queued")
            store.update_job("batch",status="queued")
            with patch("dicom_export.jobs.schedule_allows",return_value=True),patch("dicom_export.jobs.shutil.disk_usage") as usage:
                usage.return_value.free=2*1024**3;worker.process_batch(store.claim_next())
            self.assertEqual(store.get_job("batch")["status"],"waiting_disk");self.assertEqual(store.get_batch_project("project")["items"][0]["status"],"queued")

    def test_waiting_batch_uses_current_schedule_and_capacity_settings(self):
        class Receiver:
            def deactivate(self):return []
        class CurrentSettings:
            def snapshot(self, public=True):
                return {
                    "batch_enabled":True,
                    "batch_schedule":{day:["00:00-23:59"] for day in ("monday","tuesday","wednesday","thursday","friday","saturday","sunday")},
                    "batch_output_path":"",
                    "minimum_free_gb":0,
                    "max_cpu_percent":90,
                    "min_available_memory_gb":.1,
                    "inter_file_delay_ms":0,
                    "capacity_poll_seconds":1,
                }
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);store=ExportStore(root/"jobs.sqlite3")
            old={"batch_enabled":True,"batch_schedule":{},"minimum_free_gb":999999}
            row={"query_key":"StudyID","query_value":"TEST","new_patient_id":"P1","new_patient_name":"P1","mapping":{},"selection":[]}
            store.create_job({"id":"batch-current","owner":"tester","client_ip":"127.0.0.1","study_ids":[],"selection":[],"options":{"batch":True,"project_id":"project-current","project_name":"Project","rows":[row]},"settings":old})
            store.create_batch_project("project-current","Project","tester","StudyID",[row],"batch-current",{},False)
            worker=ExportWorker(store,Receiver(),root,CurrentSettings())
            with patch("dicom_export.jobs.find_studies_by_key",return_value=[]):
                worker.process_batch(store.claim_next())
            self.assertEqual(store.get_job("batch-current")["status"],"failed")
            self.assertNotEqual(store.get_job("batch-current")["status"],"waiting_schedule")

    def test_waiting_batch_is_not_reclaimed_outside_schedule(self):
        with tempfile.TemporaryDirectory() as directory:
            store=ExportStore(Path(directory)/"jobs.sqlite3")
            store.create_job(self.queued_job("batch-wait",True))
            store.update_job("batch-wait",status="waiting_schedule")
            self.assertIsNone(store.claim_next(batch_runnable=False))
            self.assertEqual(store.claim_next(batch_runnable=True)["id"],"batch-wait")

    def test_restart_recovers_interrupted_batch_state(self):
        with tempfile.TemporaryDirectory() as directory:
            store=ExportStore(Path(directory)/"jobs.sqlite3");row={"query_value":"S-1"};store.create_job(self.queued_job("batch",True));store.create_batch_project("project","Project","tester","StudyID",[row],"batch")
            store.update_job("batch",status="waiting_capacity");store.update_batch_project("project","running");store.update_batch_item("project",1,"running")
            self.assertEqual(store.reset_orphans(),1)
            self.assertEqual(store.get_job("batch")["status"],"queued");project=store.get_batch_project("project");self.assertEqual(project["status"],"queued");self.assertEqual(project["items"][0]["status"],"queued")

    def test_navigation_is_consistent_active_and_permission_aware(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app({"TESTING":True,"DATA_DIR":Path(directory),"SECRET_KEY":"test"})
            admin_client=app.test_client();login_as(app,admin_client,"nav-admin",True)
            admin_html=admin_client.get("/settings/ldap").get_data(as_text=True)
            self.assertIn('href="/settings/ldap" aria-current="page"',admin_html)
            self.assertIn('>Gebruikers &amp; groepen</a>',admin_html)
            self.assertIn('>Batchprojecten</a>',admin_html)
            self.assertIn('>Alle exports</a>',admin_html)
            self.assertNotIn('nav-link active" href="/settings"',admin_html)
            self.assertIn('>Applicatie-instellingen</summary>',admin_html)

            user_client=app.test_client();login_as(app,user_client,"nav-user")
            user_html=user_client.get("/").get_data(as_text=True)
            self.assertIn('href="/" aria-current="page"',user_html)
            self.assertNotIn('>Batchprojecten</a>',user_html)
            self.assertNotIn('>Gebruikers &amp; groepen</a>',user_html)
            self.assertNotIn('>Audit</a>',user_html)

            app.extensions["dicom_store"].update_local_user("nav-user","nav-user",False,True,batch_export_access=True)
            batch_html=user_client.get("/batch").get_data(as_text=True)
            self.assertIn('nav-link active" href="/batch/projects"',batch_html)
            self.assertNotIn('>Batchexport</a>',batch_html)
            self.assertNotIn('>Batchinstellingen</a>',batch_html)

            profile_id=app.extensions["dicom_settings"].snapshot()["default_export_profile_id"]
            for path in ("/","/batch","/batch/projects","/settings","/settings/ldap","/settings/dicom","/settings/batch","/settings/resources","/settings/viewer","/settings/export-profiles",f"/settings/export-profiles/{profile_id}","/audit","/manage/exports"):
                html=admin_client.get(path).get_data(as_text=True)
                self.assertEqual(html.count('aria-current="page"'),1,path)
                self.assertEqual(html.count('id="globalLogoutButton"'),1,path)

    def test_help_is_role_aware_and_admin_help_is_protected(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app({"TESTING":True,"DATA_DIR":Path(directory),"SECRET_KEY":"test"})
            user=app.test_client();login_as(app,user,"help-user")
            html=user.get("/help").get_data(as_text=True)
            self.assertIn('id="single-help"',html);self.assertNotIn('id="batch-help"',html);self.assertNotIn("Open beheerderhelp",html)
            self.assertEqual(user.get("/help/admin").status_code,403)
            app.extensions["dicom_store"].update_local_user("help-user","help-user",False,True,batch_export_access=True)
            self.assertIn('id="batch-help"',user.get("/help").get_data(as_text=True))
            admin=app.test_client();login_as(app,admin,"help-admin",True)
            admin_help=admin.get("/help/admin");self.assertEqual(admin_help.status_code,200);self.assertIn("Beheerderhandleiding",admin_help.get_data(as_text=True))
            for path in ("/help","/help/admin"):
                page=admin.get(path).get_data(as_text=True);self.assertEqual(page.count('aria-current="page"'),1,path)

    def test_batch_project_metadata_lifecycle_and_safe_rerun_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);store=ExportStore(root/"exports.sqlite3")
            row={"query_key":"StudyID","query_value":"S-1","new_patient_id":"P-1","new_patient_name":"Anon^One","mapping":{}}
            store.create_batch_project("project-1","Project","owner","StudyID",[row],"job-1")
            store.update_batch_item("project-1",1,"success","Succes (filters toegepast)",3,root/"output")
            project=store.get_batch_project("project-1")
            self.assertEqual(project["items"][0]["object_count"],3)
            self.assertEqual(project["items"][0]["payload"]["query_value"],"S-1")
            existing=root/"Project"/"P-1";existing.mkdir(parents=True)
            self.assertEqual(project_path(root,"Project","P-1",set()).name,"P-1-02")
            self.assertEqual(store.delete_batch_project("project-1"),1)
            self.assertTrue(existing.is_dir());self.assertIsNone(store.get_batch_project("project-1"))

    def test_batch_users_share_project_list_but_only_owner_manages(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app({"TESTING":True,"DATA_DIR":Path(directory),"SECRET_KEY":"test"});store=app.extensions["dicom_store"]
            owner_client=app.test_client();owner_token=login_as(app,owner_client,"owner")
            store.update_local_user("owner","owner",False,True,batch_export_access=True)
            row={"query_key":"StudyID","query_value":"S-1","new_patient_id":"P-1","new_patient_name":"Anon^One","mapping":{}}
            store.create_batch_project("shared","Gedeeld","owner","StudyID",[row],"job-old")
            other_client=app.test_client();other_token=login_as(app,other_client,"other")
            store.update_local_user("other","other",False,True,batch_export_access=True)
            listing=other_client.get("/api/batch/projects")
            self.assertEqual(listing.status_code,200);self.assertEqual(listing.json["projects"][0]["name"],"Gedeeld")
            self.assertFalse(listing.json["projects"][0]["can_manage"]);self.assertNotIn("payload",listing.json["projects"][0]["items"][0])
            self.assertEqual(other_client.delete("/api/batch/projects/shared",headers={"X-CSRF-Token":other_token}).status_code,403)
            self.assertEqual(owner_client.delete("/api/batch/projects/shared",headers={"X-CSRF-Token":owner_token}).status_code,200)

    def test_retry_errors_reuses_project_export_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app({"TESTING":True,"DATA_DIR":Path(directory),"SECRET_KEY":"test"});store=app.extensions["dicom_store"];manager=app.extensions["dicom_settings"]
            client=app.test_client();token=login_as(app,client,"owner")
            store.update_local_user("owner","owner",False,True,batch_export_access=True)
            profile=manager.get_export_profile(manager.snapshot()["default_export_profile_id"]);meta={"id":profile["id"],"name":profile["name"],"version":profile["version"]}
            rows=[{"query_key":"StudyID","query_value":f"S-{i}","new_patient_id":f"P-{i}","new_patient_name":"Anon^One","mapping":{}} for i in (1,2)]
            store.create_batch_project("retry","Retry","owner","StudyID",rows,"job-old",meta)
            store.update_batch_item("retry",1,"success","Succes",1,Path(directory)/"out");store.update_batch_item("retry",2,"error","Fout")
            response=client.post("/api/batch/projects/retry/retry",json={"only_errors":True},headers={"X-CSRF-Token":token})
            self.assertEqual(response.status_code,201,response.json)
            project=store.get_batch_project("retry");self.assertEqual([i["status"] for i in project["items"]],["success","queued"])
            self.assertEqual(store.get_job(response.json["id"])["options"]["export_profile"],meta)
            store.update_batch_item("retry",2,"error","Fout")
            manager.update_export_profile(profile["id"],{"name":profile["name"],"filters":profile["filters"],"profile":profile["profile"],"expected_version":profile["version"]})
            self.assertEqual(client.post("/api/batch/projects/retry/retry",json={"only_errors":True},headers={"X-CSRF-Token":token}).status_code,409)

    def test_batch_rows_use_query_value_and_safe_project_defaults(self):
        rows=parse_rows([{"query_key":"StudyID","query_value":"CURRENT-1","mapping":{}}],"Long onderzoek 2026","StudyID")
        self.assertEqual(rows[0]["query_value"],"CURRENT-1")
        self.assertEqual(rows[0]["new_patient_id"],"LONG_ONDERZOEK_2026-0001")
        self.assertEqual(rows[0]["new_patient_name"],"LONG_ONDERZOEK_2026-0001")
        self.assertEqual(rows[0]["mapping"]["InstitutionName"]["desired"],"ANONYMIZED")

    def test_batch_rows_accept_legacy_exam_id_temporarily(self):
        rows=parse_rows([{"exam_id":"LEGACY-1","new_patient_id":"P-1","new_patient_name":"P-1","mapping":{}}],"Project","StudyID")
        self.assertEqual(rows[0]["query_value"],"LEGACY-1")
        self.assertNotIn("exam_id",rows[0])

    def test_batch_query_key_must_match_management_setting(self):
        with self.assertRaisesRegex(ValueError,"beheerinstelling"):
            parse_rows([{"query_key":"AccessionNumber","query_value":"A-1","mapping":{}}],"Project","StudyID")

    def test_batch_desired_study_fields_override_generated_values(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);manager=SettingsManager(BASE,root/"data");dicom(root/"source.dcm")
            mapping={"StudyID":"GEWENST-STUDY","AccessionNumber":"GEWENST-ACC","InstitutionName":"ONDERZOEKSCENTRUM"}
            Anonymizer(manager.snapshot(public=True)["profile"],"PROJECT-0001","PROJECT-0001",mapping).apply(root/"source.dcm",root/"out.dcm")
            result=pydicom.dcmread(root/"out.dcm")
            self.assertEqual(result.StudyID,"GEWENST-STUDY");self.assertEqual(result.AccessionNumber,"GEWENST-ACC");self.assertEqual(result.InstitutionName,"ONDERZOEKSCENTRUM")

    def test_batch_rejects_desired_study_value_above_dicom_limit(self):
        with self.assertRaisesRegex(ValueError,"langer dan 16"):
            parse_rows([{"query_value":"S-1","mapping":{"StudyID":{"desired":"X"*17}}}],"Project","StudyID")

    def test_batch_page_offers_patient_and_configured_direct_query(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app({"TESTING":True,"DATA_DIR":Path(directory),"SECRET_KEY":"test"});client=app.test_client();login_as(app,client,"admin",True)
            page=client.get("/batch")
            self.assertEqual(page.status_code,200);self.assertIn(b'value="PatientID"',page.data);self.assertIn(b'value="StudyID"',page.data);self.assertNotIn(b'value="AccessionNumber"',page.data)

    def test_patient_batch_requires_manual_series_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app({"TESTING":True,"DATA_DIR":Path(directory),"SECRET_KEY":"test"});client=app.test_client();token=login_as(app,client,"admin",True)
            payload={"project_name":"Project","query_mode":"PatientID","column_roles":[],"rows":[{"query_value":"P-1","new_patient_id":"NEW-1","new_patient_name":"Anon^One","selection":[]}]}
            response=client.post("/api/batch/jobs",headers={"X-CSRF-Token":token},json=payload)
            self.assertEqual(response.status_code,400);self.assertIn("nog niet volledig geselecteerd",response.json["error"])
            payload["rows"][0]["selection"]=[{"study_id":"S-1","study_uid":"1.2.3","series_uid":"1.2.3.4"}]
            response=client.post("/api/batch/jobs",headers={"X-CSRF-Token":token},json=payload)
            self.assertEqual(response.status_code,201);job=app.extensions["dicom_store"].get_job(response.json["id"]);self.assertEqual(job["options"]["query_mode"],"PatientID");self.assertFalse(job["options"]["viewer"])

    def test_batch_rejects_unconfigured_direct_query_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app({"TESTING":True,"DATA_DIR":Path(directory),"SECRET_KEY":"test"});client=app.test_client();token=login_as(app,client,"admin",True)
            response=client.post("/api/batch/jobs",headers={"X-CSRF-Token":token},json={"project_name":"Project","query_mode":"AccessionNumber","rows":[]})
            self.assertEqual(response.status_code,400);self.assertIn("niet door beheer toegestaan",response.json["error"])

    def test_bootstrap_requires_explicit_password_and_is_not_forced_to_change(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app({"TESTING":True,"DATA_DIR":Path(directory),"SECRET_KEY":"test"})
            store=app.extensions["dicom_store"]
            self.assertIsNone(store.authenticate_user("beheer","BekendWachtwoord1"))
            self.assertTrue(store.ensure_bootstrap_user("UniekBeheerWachtwoord1"))
            user=store.authenticate_user("beheer","UniekBeheerWachtwoord1")
            self.assertIsNotNone(user);self.assertTrue(user["is_admin"]);self.assertFalse(user["must_change_password"])

    def test_bootstrap_never_changes_existing_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            store=ExportStore(Path(directory)/"exports.sqlite3")
            store.create_user("bestaand","BestaandWachtwoord1","Bestaand",True)
            self.assertFalse(store.ensure_bootstrap_user("NieuwWachtwoord2"))
            self.assertIsNotNone(store.authenticate_user("bestaand","BestaandWachtwoord1"))
            self.assertIsNone(store.authenticate_user("beheer","NieuwWachtwoord2"))

    def test_local_password_policy_is_shared(self):
        self.assertTrue(valid_local_password("VeiligWachtwoord1"))
        for invalid in ("Kort1A", "alleenkleineletters1", "ALLEENHOOFDLETTERS1", "GeenCijfersHier"):
            self.assertFalse(valid_local_password(invalid))

    def test_beheer_link_is_only_visible_for_admin(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app({"TESTING":True,"DATA_DIR":Path(directory),"SECRET_KEY":"test"});client=app.test_client()
            login_as(app,client,"gebruiker",False);self.assertNotIn(b'href="/settings"',client.get("/").data)
            with client.session_transaction() as value:value.clear()
            login_as(app,client,"admin",True);self.assertIn(b'href="/settings"',client.get("/").data)

    def test_user_can_log_out_and_log_in_as_another_user(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app({"TESTING":True,"DATA_DIR":Path(directory),"SECRET_KEY":"test"});client=app.test_client();token=login_as(app,client,"eerste")
            page=client.get("/");self.assertIn(b'Afmelden',page.data)
            response=client.post("/api/logout",headers={"X-CSRF-Token":token},json={});self.assertEqual(response.status_code,200);self.assertEqual(client.get("/").status_code,401)
            token=login_as(app,client,"tweede");self.assertEqual(client.get("/").status_code,200)

    def test_imported_configuration(self):
        profile=parse_profile((BASE/"config-source/default-profile.txt").read_text())
        filters=parse_filters((BASE/"config-source/default-filters.txt").read_text())
        self.assertEqual({k:len(v) for k,v in profile["actions"].items()},{"update":6,"remove":19,"empty":333})
        self.assertEqual(len(filters),13);self.assertEqual(sum(len(x["rules"]) for x in filters),32)

    def test_filter_group(self):
        ds=pydicom.dataset.Dataset();ds.Modality="CT"
        groups=[{"enabled":True,"logic":"AND","name":"No SR","rules":[{"keyword":"Modality","condition":"Is not equal to","index":-1,"value":"SR"}]}]
        self.assertTrue(passes_filters(ds,groups)[0]);ds.Modality="SR";self.assertFalse(passes_filters(ds,groups)[0])

    def test_filter_keywords_are_canonicalized(self):
        groups=parse_filters("Name\n\nStorage\n\nInclusion criteria\n\nAND\n\nRules\n\nSopClassUid\n\nIs equal to\n\n-1\n\n1.2.3\n")
        self.assertEqual(groups[0]["rules"][0]["keyword"],"SOPClassUID")
        ds=pydicom.dataset.Dataset();ds.SOPClassUID="1.2.3"
        self.assertTrue(passes_filters(ds,groups)[0])

    def test_anonymization_and_uid_mapping(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);manager=SettingsManager(BASE,root/"data");source=dicom(root/"source.dcm");old_uid=source.StudyInstanceUID
            out=root/"anon.dcm";Anonymizer(manager.snapshot(public=True)["profile"],"NEW-001","Research^One").apply(root/"source.dcm",out);result=pydicom.dcmread(out)
            self.assertEqual(result.PatientID,"NEW-001");self.assertEqual(str(result.PatientName),"Research^One");self.assertNotEqual(result.StudyInstanceUID,old_uid);self.assertEqual(result.PatientIdentityRemoved,"YES");self.assertEqual(result.InstitutionName,"ANONYMIZED")

    def test_profile_rejects_structural_tag_removal(self):
        with tempfile.TemporaryDirectory() as directory:
            manager=SettingsManager(BASE,Path(directory));profile=manager.snapshot(public=True)["profile"]
            profile["actions"]["remove"].append({"keyword":"PixelData","tag":"(7FE0,0010)"})
            with self.assertRaisesRegex(ValueError,"mag niet worden verwijderd"):
                manager.update({"profile":profile})

    def test_capacity_settings_are_validated(self):
        with tempfile.TemporaryDirectory() as directory:
            manager=SettingsManager(BASE,Path(directory))
            with self.assertRaisesRegex(ValueError,"capaciteitsgrenzen"):
                manager.update({"max_cpu_percent":100})
            updated=manager.update({"max_cpu_percent":45,"min_available_memory_gb":3,"inter_file_delay_ms":40})
            self.assertEqual(updated["max_cpu_percent"],45);self.assertEqual(updated["min_available_memory_gb"],3)

    def test_ldap_access_and_admin_groups_are_configurable(self):
        with tempfile.TemporaryDirectory() as directory:
            manager=SettingsManager(BASE,Path(directory));updated=manager.update({"ldap_admin_group":"anders","ldap_allowed_groups":["RAD-Gebruikers","rad-gebruikers","DICOM-EXPORT-BEHEER"]})
            self.assertEqual(updated["ldap_admin_group"],"anders");self.assertEqual(updated["ldap_allowed_groups"],["RAD-Gebruikers","DICOM-EXPORT-BEHEER"])

    def test_ad_authorization_uses_recursive_group_result(self):
        class Completed:
            returncode=0;stderr=""
            stdout=json.dumps({"ok":True,"username":"tester","displayName":"Test Gebruiker","directGroupCount":2,"groupNames":["Bovenliggende-Groep"],"groupDns":[]}).encode("utf-8")
        settings={"ldap_server":"server","ldap_port":389,"ldap_tls_mode":"StartTLS","ldap_verify_certificate":False,"ldap_realm":"realm","ldap_search_base":"dc=test","ldap_admin_group":"DICOM-EXPORT-BEHEER","ldap_allowed_groups":["Bovenliggende-Groep"]}
        with patch("dicom_export.ad_auth.subprocess.run",return_value=Completed()):
            user=authenticate_ad(BASE,settings,"tester","geheim")
        self.assertEqual(user["username"],"tester");self.assertFalse(user["is_admin"]);self.assertEqual(user["auth_source"],"ldap")

    def test_ad_helper_input_is_utf8_without_bom(self):
        captured={}
        class Completed:
            returncode=0;stderr=b""
            stdout=json.dumps({"ok":True,"username":"admin","displayName":"Beheer","directGroupCount":1,"groupNames":["DICOM-EXPORT-BEHEER"],"groupDns":[]}).encode("utf-8")
        def run(*args,**kwargs):captured["input"]=kwargs["input"];return Completed()
        settings={"ldap_server":"server","ldap_port":389,"ldap_tls_mode":"StartTLS","ldap_verify_certificate":False,"ldap_realm":"realm","ldap_search_base":"dc=test","ldap_admin_group":"DICOM-EXPORT-BEHEER","ldap_allowed_groups":[]}
        with patch("dicom_export.ad_auth.subprocess.run",side_effect=run):authenticate_ad(BASE,settings,"testér","geheim")
        self.assertTrue(captured["input"].startswith(b'{'));self.assertFalse(captured["input"].startswith(b'\xef\xbb\xbf'))

    def test_ad_admin_group_grants_management(self):
        class Completed:
            returncode=0;stderr=""
            stdout=json.dumps({"ok":True,"username":"admin","displayName":"AD Beheer","directGroupCount":1,"groupNames":["dicom-export-beheer"],"groupDns":[]}).encode("utf-8")
        settings={"ldap_server":"server","ldap_port":389,"ldap_tls_mode":"StartTLS","ldap_verify_certificate":False,"ldap_realm":"realm","ldap_search_base":"dc=test","ldap_admin_group":"DICOM-EXPORT-BEHEER","ldap_allowed_groups":[]}
        with patch("dicom_export.ad_auth.subprocess.run",return_value=Completed()):user=authenticate_ad(BASE,settings,"admin","geheim")
        self.assertTrue(user["is_admin"])

    def test_authorized_ad_user_is_registered_with_groups(self):
        with tempfile.TemporaryDirectory() as directory:
            store=ExportStore(Path(directory)/"exports.sqlite3")
            store.record_ad_login("gebruiker1234","Voorbeeld Gebruiker",False,["Groep-B","Groep-A","Groep-A"])
            user=next(item for item in store.list_users() if item["username"]=="gebruiker1234")
            self.assertEqual(user["auth_source"],"ldap");self.assertEqual(user["groups"],["Groep-A","Groep-B"]);self.assertIsNotNone(user["last_login_utc"])
            self.assertEqual(store.list_known_ad_groups(),["Groep-A","Groep-B"])

    def test_last_active_local_admin_is_protected(self):
        with tempfile.TemporaryDirectory() as directory:
            store=ExportStore(Path(directory)/"exports.sqlite3");store.ensure_bootstrap_user("UniekBeheerWachtwoord1")
            with self.assertRaisesRegex(ValueError,"laatste actieve lokale beheeraccount"):
                store.update_local_user("beheer","Beheerder",False,True)
            store.create_user("tweede","TweedeBeheer123","Tweede beheerder",True)
            self.assertTrue(store.update_local_user("beheer","Beheerder",False,True))

    def test_local_user_can_be_added_without_forced_password_change(self):
        with tempfile.TemporaryDirectory() as directory:
            store=ExportStore(Path(directory)/"exports.sqlite3");store.create_user("fallback","FallbackPass123","Fallback",False)
            user=store.authenticate_user("fallback","FallbackPass123")
            self.assertIsNotNone(user);self.assertFalse(user["must_change_password"])


    def test_capacity_guard_waits_and_recovers(self):
        guard=CapacityGuard({"max_cpu_percent":50,"min_available_memory_gb":2,"capacity_poll_seconds":1})
        guard.sample=fake_sampler([(80,4),(30,4)]);guard.poll=0
        states=[];guard.wait(status=lambda cpu,memory:states.append((cpu,memory)))
        self.assertEqual(states,[(80,4)])

    def test_capacity_guard_ignores_unknown_cpu_but_still_checks_memory(self):
        guard=CapacityGuard({"max_cpu_percent":50,"min_available_memory_gb":2,"capacity_poll_seconds":1})
        guard.sample=lambda force=False:(None,4)
        self.assertFalse(guard.wait())
        guard.sample=fake_sampler([(None,1),(None,4)]);guard.poll=0
        self.assertTrue(guard.wait())

    def test_capacity_guard_caches_samples(self):
        guard=CapacityGuard({"max_cpu_percent":50,"min_available_memory_gb":2,"capacity_poll_seconds":1})
        with patch("dicom_export.resources.cpu_percent",return_value=10) as cpu, patch("dicom_export.resources.available_memory_gb",return_value=4):
            self.assertEqual(guard.sample(),(10,4))
            self.assertEqual(guard.sample(),(10,4))
            cpu.assert_called_once_with()
            guard.sample(force=True)
            self.assertEqual(cpu.call_count,2)

    def test_capacity_guard_zero_delay_does_not_sleep(self):
        guard=CapacityGuard({"inter_file_delay_ms":0})
        with patch("dicom_export.resources.time.sleep") as sleep:
            guard.rest()
            sleep.assert_not_called()

    def test_windows_cpu_uses_fresh_bvo_style_sample(self):
        values=iter([(100,500,500),(160,600,600)])
        class Kernel:
            @staticmethod
            def GetSystemTimes(idle,kernel,user):
                idle._obj.value,kernel._obj.value,user._obj.value=next(values);return 1
        windll=type("Windll",(),{"kernel32":Kernel()})()
        with patch("dicom_export.resources.os.name","nt"),patch("dicom_export.resources.ctypes.windll",windll,create=True),patch("dicom_export.resources.time.sleep"):
            self.assertAlmostEqual(cpu_percent(),70.0)

    def test_windows_cpu_rejects_non_increasing_counter(self):
        values=iter([(100,500,500),(110,500,500)])
        class Kernel:
            @staticmethod
            def GetSystemTimes(idle,kernel,user):
                idle._obj.value,kernel._obj.value,user._obj.value=next(values);return 1
        windll=type("Windll",(),{"kernel32":Kernel()})()
        with patch("dicom_export.resources.os.name","nt"),patch("dicom_export.resources.ctypes.windll",windll,create=True),patch("dicom_export.resources.time.sleep"):
            self.assertIsNone(cpu_percent())

    def test_capacity_status_is_cleared_when_job_resumes(self):
        class Receiver:pass
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);store=ExportStore(root/"jobs.sqlite3");store.create_job(self.queued_job("capacity"));store.claim_next()
            guard=CapacityGuard({"max_cpu_percent":50,"min_available_memory_gb":2});guard.poll=0
            guard.sample=fake_sampler([(100,4),(4,4)])
            worker=ExportWorker(store,Receiver(),root)
            self.assertTrue(worker.wait_for_capacity(guard,"capacity","filtering",lambda:None))
            job=store.get_job("capacity");self.assertEqual(job["status"],"filtering");self.assertEqual(job["error"],"")

    def test_anonymizer_rejects_missing_structural_uid(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);manager=SettingsManager(BASE,root/"data");ds=dicom(root/"source.dcm");del ds.SeriesInstanceUID;ds.save_as(root/"source.dcm",write_like_original=False)
            with self.assertRaisesRegex(ValueError,"SeriesInstanceUID"):
                Anonymizer(manager.snapshot(public=True)["profile"],"NEW","Anon^Name").apply(root/"source.dcm",root/"out.dcm")

    def test_leak_scan_blocks_free_text(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);manager=SettingsManager(BASE,root/"data");ds=dicom(root/"source.dcm");ds.StudyDescription="Contains ORIGINAL";ds.save_as(root/"source.dcm",write_like_original=False)
            with self.assertRaisesRegex(ValueError,"StudyDescription"):Anonymizer(manager.snapshot(public=True)["profile"],"NEW","Anon^Name").apply(root/"source.dcm",root/"out.dcm")

    def test_numeric_patient_id_does_not_false_match_uids(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);manager=SettingsManager(BASE,root/"data");dicom(root/"source.dcm","1","Original^Patient")
            Anonymizer(manager.snapshot(public=True)["profile"],"NEW","Anon^Name").apply(root/"source.dcm",root/"out.dcm")

    def test_package_has_root_dicomdir_and_dicom_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=dicom(root/"anon.dcm","NEW","Anon^Name");viewer=root/"Weasis-test-x86-64.msi";viewer.write_bytes(b"offline-msi-test")
            build_package([root/"anon.dcm"],root/"package",root/"export.zip",viewer)
            directory_file=pydicom.dcmread(root/"package/DICOMDIR");references=[list(x.ReferencedFileID) for x in directory_file.DirectoryRecordSequence if "ReferencedFileID" in x]
            self.assertTrue(references);self.assertTrue(all(parts[0]=="DICOM" for parts in references));self.assertTrue((root/"export.zip").is_file());self.assertTrue((root/"package/VIEWER/Weasis-test-x86-64.msi").is_file())

    def test_web_identity_admin_and_csrf(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app({"TESTING":True,"DATA_DIR":Path(directory),"SECRET_KEY":"test"});client=app.test_client();token=login_as(app,client,admin=True)
            self.assertEqual(client.get("/").status_code,200)
            response=client.get("/api/settings");self.assertEqual(response.status_code,200);self.assertNotIn("secret_key",response.json["settings"])
            tags=client.get("/api/settings/dicom-tags");self.assertEqual(tags.status_code,200);self.assertTrue(any(item["keyword"]=="SeriesDescription" for item in tags.json["tags"]))
            self.assertEqual(client.get("/audit").status_code,200);self.assertEqual(client.get("/manage/exports").status_code,200)
            self.assertEqual(client.get("/settings/export-profiles").status_code,200)
            self.assertEqual(client.get("/settings/profile").status_code,302);self.assertIn("tab=anonymization",client.get("/settings/profile").headers["Location"])
            self.assertEqual(client.get("/settings/filters").status_code,302);self.assertIn("tab=filters",client.get("/settings/filters").headers["Location"])
            self.assertEqual(client.get("/manage/users").status_code,302)
            for path in ("/settings/ldap","/settings/dicom","/settings/resources","/settings/viewer"):
                self.assertEqual(client.get(path).status_code,200)
            restart=client.post("/api/system/restart",headers={"X-CSRF-Token":token},json={});self.assertEqual(restart.status_code,200);self.assertFalse(restart.json["restarting"])

    def test_admin_health_uses_shared_snapshot_and_is_protected(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app({"TESTING":True,"DATA_DIR":Path(directory),"SECRET_KEY":"test"})
            user=app.test_client();login_as(app,user,"health-user",False)
            self.assertEqual(user.get("/api/admin/health").status_code,403)
            admin=app.test_client();login_as(app,admin,"health-admin",True)
            health={"cpu_percent":4.0,"available_memory_gb":12.5,"free_disk_gb":200.0}
            with patch("dicom_export.web.resource_snapshot",return_value=health) as measured:
                response=admin.get("/api/admin/health")
            self.assertEqual(response.status_code,200);self.assertEqual(response.json["health"],health)
            measured.assert_called_once_with(Path(directory))
            page=admin.get("/settings/resources").get_data(as_text=True)
            self.assertIn('id="healthCards"',page);self.assertIn('/static/settings-resources.js',page)

    def test_dicom_echo_uses_current_unsaved_form_values(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app({"TESTING":True,"DATA_DIR":Path(directory),"SECRET_KEY":"test"});client=app.test_client();token=login_as(app,client,"echo-admin",True)
            supplied={"qr_host":"192.0.2.10","qr_port":11113,"qr_aet":"pacs_qr","calling_aet":"new_export"}
            with patch("dicom_export.web.echo",return_value=True) as mocked:
                response=client.post("/api/settings/echo",headers={"X-CSRF-Token":token},json=supplied)
            self.assertEqual(response.status_code,200);self.assertTrue(response.json["ok"])
            tested=mocked.call_args.args[0]
            self.assertEqual(tested["qr_host"],"192.0.2.10");self.assertEqual(tested["qr_port"],11113)
            self.assertEqual(tested["qr_aet"],"PACS_QR");self.assertEqual(tested["calling_aet"],"NEW_EXPORT")
            self.assertEqual(app.extensions["dicom_settings"].snapshot()["qr_host"],"127.0.0.1")

    def test_admin_can_change_local_beheer_password(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app({"TESTING":True,"DATA_DIR":Path(directory),"SECRET_KEY":"test"});app.extensions["dicom_store"].ensure_bootstrap_user("EersteBeheer123");client=app.test_client();token=login_as(app,client,"admin",True)
            response=client.post("/api/users/local-password",headers={"X-CSRF-Token":token},json={"password":"NieuwBeheer123"})
            self.assertEqual(response.status_code,200);self.assertIsNotNone(app.extensions["dicom_store"].authenticate_user("beheer","NieuwBeheer123"))

    def test_admin_can_delete_only_safe_local_users(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app({"TESTING":True,"DATA_DIR":Path(directory),"SECRET_KEY":"test"});client=app.test_client();token=login_as(app,client,"delete-admin",True);store=app.extensions["dicom_store"]
            store.create_user("tijdelijk","Temporary1234","Tijdelijk")
            self.assertEqual(client.delete("/api/users/tijdelijk",headers={"X-CSRF-Token":token}).status_code,200)
            self.assertFalse(any(user["username"]=="tijdelijk" for user in store.list_users()))
            self.assertEqual(client.delete("/api/users/delete-admin",headers={"X-CSRF-Token":token}).status_code,409)
            store.record_ad_login("ad-user","AD User",False,["groep"])
            self.assertEqual(client.delete("/api/users/ad-user",headers={"X-CSRF-Token":token}).status_code,409)
            isolated=ExportStore(Path(directory)/"isolated.sqlite3");isolated.ensure_bootstrap_user("UniekBeheerWachtwoord1")
            with self.assertRaisesRegex(ValueError,"laatste actieve"):isolated.delete_local_user("beheer")

    def test_job_delivery_is_always_zip(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app({"TESTING":True,"DATA_DIR":Path(directory),"SECRET_KEY":"test"});client=app.test_client();token=login_as(app,client)
            payload={"selection":[{"study_id":"ST-1","study_uid":"1.2.3","series_uid":"1.2.3.4"}],"options":{"new_patient_id":"NEW","new_patient_name":"Anon^Name","delivery":"folder"}}
            response=client.post("/api/jobs",headers={"X-CSRF-Token":token},json=payload)
            self.assertEqual(response.status_code,201)
            job=app.extensions["dicom_store"].get_job(response.json["id"])
            self.assertEqual(job["options"]["delivery"],"zip")
            public=client.get("/api/jobs").json["jobs"][0];self.assertEqual(public["status"],"waiting");self.assertEqual(public["options"]["new_patient_id"],"NEW")

    def test_export_file_name_uses_new_patient_data_only(self):
        self.assertEqual(export_file_name({"new_patient_id":"STUDIE-1234","new_patient_name":"STUDIE^ONDERZOEK"}),"STUDIE-1234_STUDIE_ONDERZOEK.zip")
        self.assertEqual(export_file_name({"new_patient_id":"ANONIEM","new_patient_name":"ANONIEM"}),"ANONIEM.zip")
        self.assertEqual(export_file_name({"new_patient_id":"","new_patient_name":"Proef persoon"}),"Proef_persoon.zip")
        self.assertEqual(export_file_name({"new_patient_id":"P1","new_patient_name":"^^"}),"P1.zip")
        self.assertEqual(export_file_name({"new_patient_id":"../..","new_patient_name":""}),"DICOM-export.zip")
        self.assertEqual(export_file_name({}),"DICOM-export.zip")

    def test_single_job_gets_readable_zip_name(self):
        with tempfile.TemporaryDirectory() as directory:
            data=Path(directory);app=create_app({"TESTING":True,"DATA_DIR":data,"SECRET_KEY":"test"});client=app.test_client();token=login_as(app,client)
            payload={"selection":[{"study_id":"ST-1","study_uid":"1.2.3","series_uid":"1.2.3.4"}],"options":{"new_patient_id":"STUDIE-1234","new_patient_name":"STUDIE^ONDERZOEK"}}
            response=client.post("/api/jobs",headers={"X-CSRF-Token":token},json=payload)
            self.assertEqual(response.status_code,201);self.assertEqual(response.json["file_name"],"STUDIE-1234_STUDIE_ONDERZOEK.zip")
            store=app.extensions["dicom_store"];job_id=response.json["id"];self.assertEqual(store.get_job(job_id)["options"]["file_name"],"STUDIE-1234_STUDIE_ONDERZOEK.zip")
            task=data/"jobs"/job_id;task.mkdir(parents=True);archive=task/"STUDIE-1234_STUDIE_ONDERZOEK.zip";archive.write_bytes(b"zip")
            store.update_job(job_id,status="ready",result_path=str(archive))
            download=client.get(f"/api/jobs/{job_id}/download",buffered=True)
            self.assertEqual(download.status_code,200);self.assertIn("STUDIE-1234_STUDIE_ONDERZOEK.zip",download.headers["Content-Disposition"]);download.close()

    def test_correct_batch_item_query_then_retry_uses_new_value(self):
        with tempfile.TemporaryDirectory() as directory:
            data=Path(directory);app=create_app({"TESTING":True,"DATA_DIR":data,"SECRET_KEY":"test"});client=app.test_client();token=login_as(app,client,admin=True)
            store=app.extensions["dicom_store"];headers={"X-CSRF-Token":token}
            rows=[{"query_key":"StudyID","query_value":v,"new_patient_id":f"P{i}","new_patient_name":f"P{i}","mapping":{}} for i,v in enumerate(("ST-1","ST-2X"),1)]
            store.create_batch_project("proj-1","PROJ","tester","StudyID",rows,"",{},True)
            store.update_batch_project("proj-1","failed",data/"exports"/"PROJ")
            store.update_batch_item("proj-1",1,"success","Succes",3);store.update_batch_item("proj-1",2,"error","Zoekwaarde ST-2X: geen onderzoeken gevonden.")
            url="/api/batch/projects/proj-1/items/{}/query"
            listed=client.get("/api/batch/projects").json["projects"][0]["items"]
            self.assertNotIn("query_value",listed[0]);self.assertEqual(listed[1]["query_value"],"ST-2X");self.assertNotIn("payload",listed[1])
            self.assertEqual(client.post(url.format(1),headers=headers,json={"query_value":"ST-9"}).status_code,409)
            self.assertEqual(client.post(url.format(2),headers=headers,json={"query_value":"  "}).status_code,400)
            self.assertEqual(client.post(url.format(2),headers=headers,json={"query_value":"X"*17}).status_code,400)
            response=client.post(url.format(2),headers=headers,json={"query_value":" ST-2 "})
            self.assertEqual(response.status_code,200,response.get_data(as_text=True))
            item=store.get_batch_project("proj-1")["items"][1]
            self.assertEqual(item["payload"]["query_value"],"ST-2");self.assertEqual(item["status"],"error");self.assertIn("ST-2X",item["message"])
            self.assertTrue(any(entry["event_type"]=="BATCH_ITEM_QUERY_CORRECTED" for entry in store.list_audit()))
            retry=client.post("/api/batch/projects/proj-1/retry",headers=headers,json={"only_errors":True})
            self.assertEqual(retry.status_code,201,retry.get_data(as_text=True))
            rows_sent=store.get_job(retry.json["id"])["options"]["rows"]
            self.assertEqual([row["query_value"] for row in rows_sent],["ST-1","ST-2"])
            self.assertEqual(client.post(url.format(2),headers=headers,json={"query_value":"ST-3"}).status_code,409)

    def test_correct_batch_item_query_refused_after_accept_and_for_other_user(self):
        with tempfile.TemporaryDirectory() as directory:
            data=Path(directory);app=create_app({"TESTING":True,"DATA_DIR":data,"SECRET_KEY":"test"});client=app.test_client();token=login_as(app,client,admin=True)
            store=app.extensions["dicom_store"];headers={"X-CSRF-Token":token}
            row={"query_key":"StudyID","query_value":"ST-1X","new_patient_id":"P1","new_patient_name":"P1","mapping":{}}
            store.create_batch_project("proj-1","PROJ","someone-else","StudyID",[row],"",{},False)
            store.update_batch_project("proj-1","delivered",data/"exports"/"PROJ");store.update_batch_item("proj-1",1,"error","Geen onderzoeken gevonden.")
            self.assertEqual(client.post("/api/batch/projects/proj-1/items/1/query",headers=headers,json={"query_value":"ST-1"}).status_code,409)
            store.update_batch_project("proj-1","failed")
            other=app.test_client();other_token=login_as(app,other,"tester2")
            response=other.post("/api/batch/projects/proj-1/items/1/query",headers={"X-CSRF-Token":other_token},json={"query_value":"ST-1"})
            self.assertEqual(response.status_code,403)
            self.assertEqual(store.get_batch_project("proj-1")["items"][0]["payload"]["query_value"],"ST-1X")

    def test_job_dismissal_is_per_user_and_audit_filters(self):
        with tempfile.TemporaryDirectory() as directory:
            store=ExportStore(Path(directory)/"audit.sqlite3")
            for owner,job_id in (("DOMAIN\\a","a"),("DOMAIN\\b","b")):
                store.create_job({"id":job_id,"owner":owner,"client_ip":"127.0.0.1","study_ids":[f"ST-{job_id}"],"selection":[],"options":{},"settings":{}});store.update_job(job_id,status="failed")
            self.assertEqual(store.dismiss_terminal("DOMAIN\\a"),1);self.assertEqual(store.list_jobs("DOMAIN\\a"),[]);self.assertEqual(len(store.list_jobs("DOMAIN\\b")),1)
            self.assertEqual(len(store.list_audit(filters={"owner":"DOMAIN\\b","study_id":"ST-b"})),1)

    def test_retention_hours_migrates_to_minutes(self):
        with tempfile.TemporaryDirectory() as directory:
            data=Path(directory);first=SettingsManager(BASE,data);saved=first.snapshot();saved.pop("temp_retention_minutes");saved["temp_retention_hours"]=2;first.path.write_text(json.dumps(saved),encoding="utf-8")
            self.assertEqual(SettingsManager(BASE,data).snapshot()["temp_retention_minutes"],120)

    def test_proxy_identity_headers_are_not_accepted_as_login(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app({"TESTING":True,"DATA_DIR":Path(directory),"SECRET_KEY":"test"});client=app.test_client()
            self.assertEqual(client.get("/",headers={"X-Forwarded-For":"192.0.2.10"}).status_code,401)
            self.assertEqual(client.get("/",headers={"X-Forwarded-For":"192.0.2.10","X-Remote-User":"DOMAIN\\werkplek"}).status_code,401)

    def test_delivery_confirmation_purges_files_but_keeps_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            data=Path(directory);app=create_app({"TESTING":True,"DATA_DIR":data,"SECRET_KEY":"test"});client=app.test_client();token=login_as(app,client)
            store=app.extensions["dicom_store"];job_id="11111111-1111-4111-8111-111111111111"
            store.create_job({"id":job_id,"owner":"tester","client_ip":"127.0.0.1","study_ids":["STUDY-1"],"selection":[],"options":{"delivery":"zip"},"settings":{}})
            task=data/"jobs"/job_id;task.mkdir(parents=True);archive=task/"export.zip";archive.write_bytes(b"test")
            store.update_job(job_id,status="ready",result_path=str(archive))
            response=client.post(f"/api/jobs/{job_id}/complete",headers={"X-CSRF-Token":token},json={})
            self.assertEqual(response.status_code,200);self.assertFalse(task.exists());saved=store.get_job(job_id);self.assertEqual(saved["status"],"delivered")
            self.assertEqual(saved["selection"],[]);self.assertEqual(saved["settings"],{});self.assertNotIn("new_patient_id",saved["options"])
            self.assertTrue(any(event["event_type"]=="DELIVERED_AND_PURGED" for event in store.list_audit()))

    def test_download_is_purged_after_configured_delay(self):
        with tempfile.TemporaryDirectory() as directory:
            data=Path(directory);app=create_app({"TESTING":True,"DATA_DIR":data,"SECRET_KEY":"test"});client=app.test_client();login_as(app,client)
            store=app.extensions["dicom_store"];job_id="22222222-2222-4222-8222-222222222222"
            store.create_job({"id":job_id,"owner":"tester","client_ip":"127.0.0.1","study_ids":["STUDY-2"],"selection":[],"options":{"delivery":"zip"},"settings":{"post_download_retention_minutes":1}})
            task=data/"jobs"/job_id;task.mkdir(parents=True);archive=task/"export.zip";archive.write_bytes(b"complete zip")
            store.update_job(job_id,status="ready",result_path=str(archive))
            response=client.get(f"/api/jobs/{job_id}/download",buffered=True);self.assertEqual(response.status_code,200);self.assertEqual(response.data,b"complete zip");response.close()
            self.assertTrue(task.exists());self.assertEqual(store.get_job(job_id)["status"],"downloaded")
            old=(datetime.now(timezone.utc)-timedelta(minutes=2)).isoformat(timespec="seconds");store.update_job(job_id,finished_utc=old)
            ExportWorker(store,None,data).cleanup_downloads()
            self.assertFalse(task.exists());self.assertEqual(store.get_job(job_id)["status"],"delivered");self.assertEqual(store.list_jobs("tester"),[])

    def test_cancelled_job_disappears_immediately(self):
        with tempfile.TemporaryDirectory() as directory:
            data=Path(directory);app=create_app({"TESTING":True,"DATA_DIR":data,"SECRET_KEY":"test"});client=app.test_client();token=login_as(app,client)
            store=app.extensions["dicom_store"];job_id="33333333-3333-4333-8333-333333333333"
            store.create_job({"id":job_id,"owner":"tester","client_ip":"127.0.0.1","study_ids":["STUDY-3"],"selection":[],"options":{"delivery":"zip"},"settings":{}})
            response=client.delete(f"/api/jobs/{job_id}",headers={"X-CSRF-Token":token});self.assertEqual(response.status_code,200);self.assertEqual(store.list_jobs("tester"),[])

    def test_export_profiles_start_with_migrated_dicom_default(self):
        with tempfile.TemporaryDirectory() as directory:
            manager=SettingsManager(BASE,Path(directory));settings=manager.snapshot(public=True)
            self.assertEqual(len(settings["export_profiles"]),1);self.assertEqual(settings["export_profiles"][0]["name"],"Standaardprofiel")
            self.assertEqual(settings["default_export_profile_id"],settings["export_profiles"][0]["id"])
            duplicate=manager.create_export_profile("Onderzoek B",settings["default_export_profile_id"]);manager.set_default_export_profile(duplicate["id"])
            manager.delete_export_profile("standaardprofiel")
            with self.assertRaisesRegex(ValueError,"ander exportprofiel"):manager.delete_export_profile(duplicate["id"])

    def test_export_profile_combined_update_and_version_conflict(self):
        with tempfile.TemporaryDirectory() as directory:
            manager=SettingsManager(BASE,Path(directory));original=manager.snapshot()["export_profiles"][0]
            with self.assertRaisesRegex(ValueError,"basis"):manager.create_export_profile("Zonder bron")
            duplicate=manager.create_export_profile("Gecombineerd",original["id"])
            payload={"name":"Gecombineerd aangepast","filters":duplicate["filters"],"profile":duplicate["profile"],"expected_version":1}
            payload["filters"][0]["name"]="Aangepast filter"
            payload["profile"]["remove_private_tags"]=not payload["profile"]["remove_private_tags"]
            saved=manager.update_export_profile(duplicate["id"],payload)
            self.assertEqual(saved["version"],2);self.assertEqual(saved["filters"][0]["name"],"Aangepast filter")
            with self.assertRaisesRegex(Exception,"intussen"):manager.update_export_profile(duplicate["id"],payload)

    def test_export_profile_api_returns_409_for_stale_editor(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app({"TESTING":True,"DATA_DIR":Path(directory),"SECRET_KEY":"test"});client=app.test_client();token=login_as(app,client,"profile-admin",True)
            source=client.get("/api/export-profiles").json["profiles"][0]
            created=client.post("/api/export-profiles",headers={"X-CSRF-Token":token},json={"name":"API-profiel","source_id":source["id"]}).json["profile"]
            payload={"name":created["name"],"filters":created["filters"],"profile":created["profile"],"expected_version":created["version"]}
            self.assertEqual(client.put(f'/api/export-profiles/{created["id"]}',headers={"X-CSRF-Token":token},json=payload).status_code,200)
            self.assertEqual(client.put(f'/api/export-profiles/{created["id"]}',headers={"X-CSRF-Token":token},json=payload).status_code,409)

    def test_configured_profile_snapshot_drives_single_export_dicom_result(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);app=create_app({"TESTING":True,"DATA_DIR":root,"SECRET_KEY":"test"});client=app.test_client();token=login_as(app,client,"chain-admin",True);manager=app.extensions["dicom_settings"]
            profile=manager.get_export_profile(manager.snapshot()["default_export_profile_id"])
            profile["filters"]=[{"name":"Alleen OT","enabled":True,"logic":"AND","rules":[{"keyword":"Modality","condition":"Is equal to","index":-1,"value":"OT"}]}]
            profile["profile"]["actions"]["empty"].append({"keyword":"StudyDescription","tag":"(0008,1030)"})
            saved=manager.update_export_profile(profile["id"],{"name":profile["name"],"filters":profile["filters"],"profile":profile["profile"],"expected_version":profile["version"]})
            selection=[{"study_id":"123","study_uid":"1.2.3","series_uid":"1.2.3.4"}]
            response=client.post("/api/jobs",headers={"X-CSRF-Token":token},json={"selection":selection,"options":{"new_patient_id":"NEW","new_patient_name":"Anon^Patient"}})
            self.assertEqual(response.status_code,201);job=app.extensions["dicom_store"].get_job(response.json["id"])
            self.assertEqual(job["options"]["export_profile"]["version"],saved["version"]);self.assertEqual(job["settings"]["filters"][0]["rules"][0]["value"],"OT")
            newer=manager.get_export_profile(profile["id"]);newer["filters"][0]["rules"][0]["value"]="CT";manager.update_export_profile(profile["id"],{"name":newer["name"],"filters":newer["filters"],"profile":newer["profile"],"expected_version":newer["version"]})
            source=dicom(root/"chain.dcm");self.assertTrue(passes_filters(source,job["settings"]["filters"])[0])
            result=Anonymizer(job["settings"]["profile"],"NEW","Anon^Patient").apply(root/"chain.dcm",root/"chain-out.dcm")
            self.assertEqual(result.PatientID,"NEW");self.assertFalse(str(result.StudyDescription))

    def test_web_port_default_custom_and_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            manager=SettingsManager(BASE,Path(directory));self.assertEqual(manager.snapshot()["web_port"],8095)
            self.assertEqual(manager.update({"web_port":9123})["web_port"],9123)
            with self.assertRaisesRegex(ValueError,"webpoort"):manager.update({"web_port":70000})

    def test_patient_age_is_calculated_before_birth_date_is_emptied(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=dicom(root/"source.dcm");source.PatientBirthDate="19800520";source.StudyDate="20260519";source.save_as(root/"source.dcm",write_like_original=False)
            manager=SettingsManager(BASE,root/"data");result=Anonymizer(manager.snapshot(public=True)["profile"],"NEW","Anon^Name").apply(root/"source.dcm",root/"out.dcm")
            self.assertEqual(result.PatientAge,"045Y");self.assertFalse(str(getattr(result,"PatientBirthDate","")))

    def test_existing_patient_age_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=dicom(root/"source.dcm");source.PatientAge="012Y";source.PatientBirthDate="19800520";source.save_as(root/"source.dcm",write_like_original=False)
            manager=SettingsManager(BASE,root/"data");result=Anonymizer(manager.snapshot(public=True)["profile"],"NEW","Anon^Name").apply(root/"source.dcm",root/"out.dcm")
            self.assertEqual(result.PatientAge,"012Y")

    def test_patient_age_year_boundaries_and_invalid_dates(self):
        cases=[("19800520","20260520","046Y"),("20000229","20230228","022Y"),("20000229","20230301","023Y")]
        for birth,study,expected in cases:
            with self.subTest(birth=birth,study=study):
                ds=pydicom.dataset.Dataset();ds.PatientBirthDate=birth;ds.StudyDate=study;Anonymizer._set_patient_age(ds);self.assertEqual(ds.PatientAge,expected)
        for birth,study in [("","20260101"),("19800101",""),("20260102","20260101"),("ongeldig","20260101")]:
            ds=pydicom.dataset.Dataset();ds.PatientBirthDate=birth;ds.StudyDate=study;Anonymizer._set_patient_age(ds);self.assertFalse(str(getattr(ds,"PatientAge","")))

    def test_raw_batch_requires_explicit_permission(self):
        with tempfile.TemporaryDirectory() as directory:
            app=create_app({"TESTING":True,"DATA_DIR":Path(directory),"SECRET_KEY":"test"});client=app.test_client();token=login_as(app,client,"batcher")
            store=app.extensions["dicom_store"];store.update_local_user("batcher","batcher",False,True,batch_export_access=True)
            payload={"project_name":"Raw","query_mode":"StudyID","raw_export":True,"rows":[{"query_value":"S-1","new_patient_id":"CODE-1","new_patient_name":"CODE-1","mapping":{}}]}
            self.assertEqual(client.post("/api/batch/jobs",headers={"X-CSRF-Token":token},json=payload).status_code,403)
            store.update_local_user("batcher","batcher",False,True,batch_export_access=True,raw_export_access=True)
            self.assertEqual(client.post("/api/batch/jobs",headers={"X-CSRF-Token":token},json=payload).status_code,201)

    def test_project_report_contains_only_processed_series_and_no_original_study_id(self):
        with tempfile.TemporaryDirectory() as directory:
            write_project_overview(Path(directory), [{"position":1,"status":"success","message":"Succes (filters toegepast)","object_count":12,"output_path":str(Path(directory)/"CODE-1"),"payload":{"new_patient_id":"CODE-1"},"detail":{"study_date":"20260916","study_description":"CT Thorax","modality":"CT","original_study_id":"PRIVATE-123","series":{"1":{"number":"1","description":"Thorax","included":True},"2":{"number":"2","description":"Niet opnemen","included":False}}}}])
            text=Path(directory)/"project_rapport.csv";contents=text.read_text(encoding="utf-8-sig")
            self.assertIn("Mapnaam",contents);self.assertIn("Nieuwe PatientID",contents);self.assertIn("CODE-1",contents);self.assertIn("1 - Thorax",contents);self.assertNotIn("PRIVATE-123",contents);self.assertNotIn("Niet opnemen",contents);self.assertNotIn("inclusief",contents);self.assertNotIn("exclusief",contents)


if __name__=="__main__":unittest.main()
