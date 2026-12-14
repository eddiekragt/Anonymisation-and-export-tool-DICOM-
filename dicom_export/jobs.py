import logging
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pydicom

from .anonymize import Anonymizer, passes_filters
from .dicom import move_series
from .package import build_package, sha256
from .resources import CapacityGuard
from .store import utc_now
from .i18n import _
from .dicom import find_studies_by_key, find_series
from .batch import project_path, schedule_allows, safe_name, write_project_overview


log=logging.getLogger(__name__)

BATCH_RUNTIME_KEYS={
    "batch_enabled","batch_schedule","batch_output_path",
    "minimum_free_gb","max_cpu_percent","min_available_memory_gb",
    "inter_file_delay_ms","capacity_poll_seconds",
}


class CancelledError(Exception):pass
class BatchPaused(Exception):pass


class ExportWorker:
    def __init__(self,store,receiver,data_dir,settings_manager=None):
        self.store=store;self.receiver=receiver;self.data_dir=Path(data_dir);self.settings_manager=settings_manager;self.stop_event=threading.Event();self.thread=None

    def start(self):
        self.store.reset_orphans()
        for job in self.store.list_jobs(None,1000,include_dismissed=True):
            if job["status"] in {"cancel_requested","cancelled"}:
                self.purge(job["id"]);self.store.update_job(job["id"],status="cancelled",finished_utc=utc_now(),error="",progress=100)
                self.store.redact_job(job["id"],job["options"].get("viewer",False),job["options"].get("delivery","zip"));self.store.hide_job(job["id"],job["owner"])
        self.thread=threading.Thread(target=self.run,name="export-worker",daemon=True);self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:self.thread.join(timeout=10)

    def run(self):
        last_log_check=0
        while not self.stop_event.is_set():
            self.cleanup_downloads()
            current={}
            if self.settings_manager:
                current=self.settings_manager.snapshot(public=True)
                for expired in self.store.cleanup_batch_metadata(current.get("batch_retention_days",30)):
                    self.store.audit(expired.get("last_job_id") or "BATCH_PROJECT","SYSTEM","","BATCH_METADATA_EXPIRED",[],{"project_id":expired["id"]})
                for plan_id in self.store.cleanup_planners(current.get("batch_retention_days",30)):
                    self.store.audit("BATCH_PLANNER","SYSTEM","","PLANNER_EXPIRED",[],{"plan_id":plan_id})
                if time.monotonic()-last_log_check >= 60:
                    self._monitor_logs(current); last_log_check=time.monotonic()
            batch_runnable=bool(current.get("batch_enabled",True)) and schedule_allows(current.get("batch_schedule",{})) if current else True
            job=self.store.claim_next(batch_runnable=batch_runnable)
            if not job:self.stop_event.wait(1);continue
            try:self.process(job)
            except BatchPaused:
                log.info("batch_paused_for_single job_id=%s",job["id"])
            except CancelledError:
                self.receiver.deactivate();self.store.update_job(job["id"],status="cancelled",finished_utc=utc_now(),error="",progress=100)
                self.store.audit(job["id"],job["owner"],job["client_ip"],"CANCELLED",job["study_ids"],{})
                self.purge(job["id"]);self.store.redact_job(job["id"],job["options"].get("viewer",False),job["options"].get("delivery","zip"))
            except Exception as exc:
                log.exception("Exporttaak %s mislukt",job["id"])
                self.receiver.deactivate()
                self.store.update_job(job["id"],status="failed",finished_utc=utc_now(),error=str(exc),progress=100)
                self.store.audit(job["id"],job["owner"],job["client_ip"],"FAILED",job["study_ids"],{"error":str(exc)})
                self.purge(job["id"]);self.store.redact_job(job["id"],job["options"].get("viewer",False),job["options"].get("delivery","zip"))
            self.cleanup(job["settings"].get("temp_retention_minutes",60));self.store.cleanup_audit(job["settings"].get("audit_retention_days",1825))
            self.stop_event.wait(.25)

    def _monitor_logs(self, settings):
        log_dir=self.data_dir/"logs"; limit=int(settings.get("log_retention_mb",100))*1024*1024; cutoff=time.time()-int(settings.get("log_retention_days",30))*86400
        files=sorted(log_dir.glob("application.log*"),key=lambda p:p.stat().st_mtime,reverse=True)
        for path in files[1:]:
            try:
                if path.stat().st_mtime<cutoff: path.unlink()
            except OSError: pass
        files=sorted(log_dir.glob("application.log.*"),key=lambda p:p.stat().st_mtime,reverse=True);total=sum(p.stat().st_size for p in files)+((log_dir/"application.log").stat().st_size if (log_dir/"application.log").exists() else 0)
        while total>limit and files:
            path=files.pop();size=path.stat().st_size
            try: path.unlink(); total-=size
            except OSError: break
        if total>limit: log.warning("log_retention_limit_exceeded bytes=%s limit_bytes=%s",total,limit)

    def cleanup_downloads(self):
        now=datetime.now(timezone.utc)
        for job in self.store.list_jobs(None,1000,include_dismissed=True):
            if job["status"]!="downloaded" or not job.get("finished_utc"):continue
            minutes=max(1,int(job["settings"].get("post_download_retention_minutes",5)))
            try:downloaded=datetime.fromisoformat(job["finished_utc"])
            except ValueError:continue
            if downloaded+timedelta(minutes=minutes)>now:continue
            self.purge(job["id"]);self.store.update_job(job["id"],status="delivered",result_path="",error="",progress=100)
            self.store.audit(job["id"],job["owner"],job["client_ip"],"DOWNLOADED_AND_PURGED",job["study_ids"],{"delete_after_minutes":minutes})
            self.store.redact_job(job["id"],job["options"].get("viewer",False),"zip");self.store.hide_job(job["id"],job["owner"])
            log.info("download_retention_purged job_id=%s owner=%s retention_minutes=%s",job["id"],job["owner"],minutes)

    def wait_for_capacity(self,guard,job_id,phase,cancel):
        def capacity(cpu,memory):
            cpu_text=_("onbekend") if cpu is None else f"{cpu:.0f}%"
            memory_text=_("onbekend") if memory is None else f"{memory:.1f} GB"
            self.store.update_job(job_id,status="waiting_capacity",error=_("Wacht op servercapaciteit · CPU {cpu} · vrij geheugen {memory}", cpu=cpu_text, memory=memory_text))
        waited=guard.wait(cancel,capacity)
        if waited:self.store.update_job(job_id,status=phase,error="")
        return waited

    def process(self,job):
        if job["options"].get("batch"): return self.process_batch(job)
        settings=job["settings"];options=job["options"];selection=job["selection"]
        guard=CapacityGuard(settings,self.stop_event)
        self.wait_for_capacity(guard,job["id"],"starting",lambda:self.check_cancel(job["id"]))
        root=self.data_dir/"jobs"/job["id"];incoming=root/"incoming";anonymized=root/"anonymized";package_dir=root/"package";zip_path=root/(Path(options.get("file_name") or "").name or "DICOM-export-"+job["id"][:8]+".zip")
        free=shutil.disk_usage(self.data_dir).free/(1024**3)
        if free<float(settings.get("minimum_free_gb",10)):raise RuntimeError(_("Onvoldoende vrije schijfruimte ({free} GB).", free=f"{free:.1f}"))
        series=[item["series_uid"] for item in selection]
        self.store.update_job(job["id"],status="retrieving",progress=5)
        if not self.receiver.activate(incoming,series):raise RuntimeError(_("De DICOM-ontvanger is nog bezig; probeer de export opnieuw."))
        move_series(settings,selection);received=self.receiver.deactivate()
        self.check_cancel(job["id"])
        if not received:raise RuntimeError(_("Het PACS heeft geen DICOM-objecten aangeleverd."))
        self.store.update_job(job["id"],received_count=len(received),status="filtering",progress=40)
        included=[];filtered=0
        for path in received:
            self.check_cancel(job["id"])
            self.wait_for_capacity(guard,job["id"],"filtering",lambda:self.check_cancel(job["id"]))
            ds=pydicom.dcmread(path,stop_before_pixels=True)
            passed,_reasons=passes_filters(ds,settings["filters"])
            if passed:included.append(path)
            else:filtered+=1
        if not included:raise RuntimeError(_("Alle ontvangen objecten zijn door de actieve filters uitgesloten."))
        self.store.update_job(job["id"],filtered_count=filtered,status="anonymizing",progress=55)
        engine=Anonymizer(settings["profile"],options["new_patient_id"],options["new_patient_name"]);outputs=[]
        for index,path in enumerate(included):
            self.check_cancel(job["id"])
            self.wait_for_capacity(guard,job["id"],"anonymizing",lambda:self.check_cancel(job["id"]))
            target=anonymized/f"{index+1:08d}.dcm";engine.apply(path,target);outputs.append(target)
            self.store.update_job(job["id"],progress=55+int(25*(index+1)/len(included)))
            guard.rest()
        self.store.update_job(job["id"],status="packaging",progress=82)
        self.check_cancel(job["id"])
        viewer=None
        if options.get("viewer"):
            viewer_name=settings.get("viewer_file","");viewer=self.data_dir/"viewer"/viewer_name
            if viewer_name and not viewer.is_file():viewer=self.data_dir.parent/"offline-assets"/viewer_name
            if not viewer_name or not viewer.is_file():raise RuntimeError(_("Het viewerpakket is niet door beheer geïnstalleerd."))
            expected=settings.get("viewer_sha256","")
            if expected and sha256(viewer)!=expected:raise RuntimeError(_("De checksum van het viewerpakket is ongeldig."))
        self.wait_for_capacity(guard,job["id"],"packaging",lambda:self.check_cancel(job["id"]))
        def package_checkpoint():
            self.wait_for_capacity(guard,job["id"],"packaging",lambda:self.check_cancel(job["id"]))
        build_package(outputs,package_dir,zip_path,viewer,rest=package_checkpoint)
        shutil.rmtree(incoming,ignore_errors=True);shutil.rmtree(anonymized,ignore_errors=True)
        self.store.update_job(job["id"],status="ready",progress=100,finished_utc=utc_now(),result_path=str(zip_path),exported_count=len(outputs))
        self.store.audit(job["id"],job["owner"],job["client_ip"],"COMPLETED",job["study_ids"],{"series":len(series),"received":len(received),"exported":len(outputs),"filtered":filtered,"viewer":bool(viewer),"delivery":options.get("delivery","zip")})

    def process_batch(self, job):
        settings=dict(job["settings"]); options=job["options"]
        if self.settings_manager:
            current=self.settings_manager.snapshot(public=True)
            settings.update({key:current[key] for key in BATCH_RUNTIME_KEYS if key in current})
        if not settings.get("batch_enabled",True): raise RuntimeError(_("Batch-export is door beheer uitgeschakeld."))
        project_id=options.get("project_id")
        if not schedule_allows(settings.get("batch_schedule",{})):
            self.store.wait_batch(job["id"],project_id,"waiting_schedule",_("Wacht op het ingestelde batchrooster."));return
        base=Path(settings.get("batch_output_path") or self.data_dir/"exports")
        project=base/safe_name(options["project_name"],"batch"); project.mkdir(parents=True,exist_ok=True)
        used=set();rows=options["rows"];existing=self.store.get_batch_project(project_id) if project_id else None
        terminal={"success","error","no_images","filtered_out"};done={int(item["position"]) for item in existing["items"] if item["status"] in terminal} if existing else set();completed=len(done)
        errors=[item["message"] for item in existing["items"] if item["status"] in {"error","no_images","filtered_out"} and item["message"]] if existing else []
        guard=CapacityGuard(settings,self.stop_event)
        if job.get("status") in {"paused_for_single","waiting_schedule","waiting_disk"}:
            self.store.audit(job["id"],job["owner"],job["client_ip"],"BATCH_RESUMED",[],{"project_id":project_id})
        if project_id:self.store.update_batch_project(project_id,"running",project)
        for position,row in enumerate(rows,1):
            if position in done:continue
            self.batch_checkpoint(job,position);query_value=row.get("query_value") or row.get("exam_id","")
            free=shutil.disk_usage(base).free/(1024**3)
            if free<float(settings.get("minimum_free_gb",10)):
                message=_("Wacht op vrije schijfruimte · {free} GB beschikbaar.", free=f"{free:.1f}")
                self.store.wait_batch(job["id"],project_id,"waiting_disk",message,position);return
            target=None;detail={"study_date":"","study_description":"","modality":"","original_study_id":"","series":{}}
            try:
                if project_id:self.store.update_batch_item(project_id,position,"running")
                self.wait_for_capacity(guard,job["id"],"retrieving",lambda:self.batch_checkpoint(job,position,target))
                selection=row.get("selection",[])
                if not selection:
                    found=self.find_studies_with_retry(settings,row.get("query_key",settings["batch_query_key"]),query_value)
                    self.batch_checkpoint(job,position,target)
                    if not found: raise RuntimeError(_("Zoekwaarde {value}: geen onderzoeken gevonden.", value=query_value))
                    detail["original_study_id"]=found[0].get("StudyID",query_value)
                    detail["study_matches"]=len(found)
                    selection=[]
                    for study in found:
                        series=find_series(settings,study["StudyInstanceUID"])
                        selection.extend({"study_uid":study["StudyInstanceUID"],"series_uid":item["SeriesInstanceUID"]} for item in series)
                    self.batch_checkpoint(job,position,target)
                    if not selection: raise RuntimeError(_("Geen series gevonden voor het onderzoek."))
                elif selection:
                    detail["original_study_id"]=selection[0].get("study_id","")
                root=self.data_dir/"jobs"/job["id"]/"batch"/safe_name(query_value); incoming=root/"incoming"; incoming.mkdir(parents=True,exist_ok=True)
                if not self.receiver.activate(incoming,[item["series_uid"] for item in selection]): raise RuntimeError(_("DICOM-ontvanger is bezet."))
                move_series(settings,selection); received=self.receiver.deactivate()
                self.batch_checkpoint(job,position,target)
                if not received:raise RuntimeError("GEEN_BEELDEN")
                included=[];raw_export=bool(options.get("raw_export"))
                self.store.update_job(job["id"],status="filtering",received_count=len(received))
                for path in received:
                    self.batch_checkpoint(job,position,target);self.wait_for_capacity(guard,job["id"],"filtering",lambda:self.batch_checkpoint(job,position,target))
                    ds=pydicom.dcmread(path,stop_before_pixels=True);passed=True if raw_export else passes_filters(ds,settings["filters"])[0]
                    if not detail["study_date"]:detail["study_date"]=str(getattr(ds,"StudyDate",""))
                    if not detail["study_description"]:detail["study_description"]=str(getattr(ds,"StudyDescription",""))
                    if not detail["modality"]:detail["modality"]=str(getattr(ds,"Modality",""))
                    series_entry=detail["series"].setdefault(str(getattr(ds,"SeriesInstanceUID","")),{"number":str(getattr(ds,"SeriesNumber","")),"description":str(getattr(ds,"SeriesDescription","")),"included":False})
                    if passed:included.append(path);series_entry["included"]=True
                if not included:raise RuntimeError("ALLES_UITGEFILTERD")
                target=project_path(base,options["project_name"],row["new_patient_id"],used); target.mkdir(parents=True,exist_ok=True)
                engine=None if raw_export else Anonymizer(settings["profile"],row["new_patient_id"],row["new_patient_name"],{key:(value.get("desired") or value.get("new", "")) for key,value in row.get("mapping",{}).items()})
                self.store.update_job(job["id"],status="anonymizing",filtered_count=len(received)-len(included))
                for number,path in enumerate(included,1):
                    self.batch_checkpoint(job,position,target);self.wait_for_capacity(guard,job["id"],"anonymizing",lambda:self.batch_checkpoint(job,position,target))
                    destination=target/f"{number:08d}.dcm"
                    if raw_export:shutil.copy2(path,destination)
                    else:engine.apply(path,destination)
                    guard.rest()
                self.batch_checkpoint(job,position,target)
                shutil.rmtree(root,ignore_errors=True); completed+=1
                filtered=len(received)-len(included)
                message=_("Succes (onbewerkt)") if raw_export else _("Succes (filters toegepast)") if filtered else _("Succes")
                if project_id:self.store.update_batch_item(project_id,position,"success",message,len(included),target,detail)
                self.store.update_job(job["id"],progress=int(completed*100/len(rows)),exported_count=completed)
            except (BatchPaused,CancelledError):raise
            except Exception as exc:
                self.receiver.deactivate();shutil.rmtree(self.data_dir/"jobs"/job["id"]/"batch"/safe_name(query_value),ignore_errors=True)
                if target:shutil.rmtree(target,ignore_errors=True)
                raw=str(exc);status="no_images" if raw=="GEEN_BEELDEN" else "filtered_out" if raw=="ALLES_UITGEFILTERD" else "error";message=_("Geen beelden") if status=="no_images" else _("Na filtering alle objecten uitgesloten") if status=="filtered_out" else raw
                if project_id:self.store.update_batch_item(project_id,position,status,message,detail=detail)
                errors.append(message); self.store.update_job(job["id"],error="; ".join(errors))
        final_status="failed" if errors else "delivered"
        self.store.update_job(job["id"],status=final_status,progress=100,finished_utc=utc_now(),result_path=str(project),error="; ".join(errors))
        if project_id:
            self.store.update_batch_project(project_id,final_status,project)
            if not errors: write_project_overview(project,self.store.get_batch_project(project_id)["items"])
        self.store.audit(job["id"],job["owner"],job["client_ip"],"RAW_BATCH_FAILED" if options.get("raw_export") and errors else "RAW_BATCH_COMPLETED" if options.get("raw_export") else "BATCH_FAILED" if errors else "BATCH_COMPLETED",[],{"project":options["project_name"],"completed":completed,"total":len(rows),"errors":len(errors),"delivery":"folder","viewer":False,"export_profile":options.get("export_profile",{})})

    @staticmethod
    def find_studies_with_retry(settings, query_key, query_value):
        delay=max(0,float(settings.get("cfind_retry_delay_seconds",5)))
        for attempt in range(5):
            found=find_studies_by_key(settings,query_key,query_value)
            if found:return found
            if attempt<4 and delay:time.sleep(delay)
        return []

    def batch_checkpoint(self,job,item_position=None,target=None):
        self.check_cancel(job["id"])
        if not self.store.has_waiting_single():return
        self.receiver.deactivate()
        if target:shutil.rmtree(target,ignore_errors=True)
        self.purge(job["id"])
        project_id=job["options"].get("project_id")
        self.store.pause_batch(job["id"],project_id,item_position)
        self.store.audit(job["id"],job["owner"],job["client_ip"],"BATCH_PAUSED_FOR_SINGLE",[],{"project_id":project_id})
        raise BatchPaused()

    def check_cancel(self,job_id):
        job=self.store.get_job(job_id)
        if job and job["status"]=="cancel_requested":raise CancelledError()

    def purge(self,job_id):
        shutil.rmtree(self.data_dir/"jobs"/job_id,ignore_errors=True)

    def cleanup(self,minutes):
        cutoff=datetime.now(timezone.utc)-timedelta(minutes=int(minutes));jobs_dir=self.data_dir/"jobs"
        if not jobs_dir.exists():return
        for path in jobs_dir.iterdir():
            try:
                modified=datetime.fromtimestamp(path.stat().st_mtime,timezone.utc)
                if modified<cutoff:
                    job=self.store.get_job(path.name)
                    if job and job["status"] not in {"ready","failed","cancelled","expired","delivered"}:continue
                    shutil.rmtree(path)
                    if job and job["status"]=="ready":
                        self.store.update_job(path.name,status="expired",result_path="",error=_("Downloadtermijn verlopen."))
                        self.store.audit(job["id"],job["owner"],job["client_ip"],"EXPIRED_AND_PURGED",job["study_ids"],{})
                        self.store.redact_job(job["id"],job["options"].get("viewer",False),job["options"].get("delivery","zip"))
            except OSError:log.exception("Kon tijdelijke taakmap niet opruimen: %s",path)
