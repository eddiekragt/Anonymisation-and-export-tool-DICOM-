import logging
import hashlib
import shutil
import time
import uuid
from pathlib import Path
from threading import RLock

import pydicom
from pydicom.dataset import Dataset
from pydicom.uid import AllTransferSyntaxes
from pynetdicom import AE, evt, build_role

from .i18n import _
from pynetdicom.presentation import AllStoragePresentationContexts
from pynetdicom.sop_class import (
    StudyRootQueryRetrieveInformationModelFind,
    StudyRootQueryRetrieveInformationModelGet,
    StudyRootQueryRetrieveInformationModelMove,
    Verification,
)


log = logging.getLogger(__name__)

def _reference(value):return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:12]


def _text(value):
    return "" if value is None else str(value)


def _association(settings, contexts,dimse_timeout=120):
    ae = AE(ae_title=settings["calling_aet"])
    ae.acse_timeout=30;ae.dimse_timeout=dimse_timeout;ae.network_timeout=30
    for context in contexts: ae.add_requested_context(context)
    assoc = ae.associate(settings["qr_host"], int(settings["qr_port"]), ae_title=settings["qr_aet"])
    if not assoc.is_established: raise ConnectionError(_("DICOM-associatie met Q/R-bron is mislukt."))
    return assoc


def echo(settings):
    from pynetdicom.sop_class import Verification
    assoc = _association(settings, [Verification])
    try:
        status = assoc.send_c_echo()
        return bool(status and status.Status == 0x0000)
    finally: assoc.release()


def find_studies(settings, patient_id):
    query = Dataset(); query.QueryRetrieveLevel = "STUDY"; query.PatientID = str(patient_id)
    for keyword in ("PatientName","StudyInstanceUID","StudyID","StudyDate","StudyDescription","ModalitiesInStudy","NumberOfStudyRelatedSeries","NumberOfStudyRelatedInstances"):
        setattr(query, keyword, "")
    assoc = _association(settings, [StudyRootQueryRetrieveInformationModelFind])
    results=[]
    try:
        for status, identifier in assoc.send_c_find(query, StudyRootQueryRetrieveInformationModelFind):
            if status and status.Status in (0xFF00,0xFF01) and identifier:
                results.append({key:_text(getattr(identifier,key,"")) for key in ("PatientName","PatientID","StudyInstanceUID","StudyID","StudyDate","StudyDescription","ModalitiesInStudy","NumberOfStudyRelatedSeries","NumberOfStudyRelatedInstances")})
    finally: assoc.release()
    return results


PLANNER_STUDY_KEYS=("StudyInstanceUID","StudyID","AccessionNumber","StudyDate","StudyDescription","ModalitiesInStudy","NumberOfStudyRelatedSeries","NumberOfStudyRelatedInstances")


def find_patient_studies(settings, patient_id):
    """Study-level metadata for the batch planner; deliberately without PatientName."""
    query = Dataset(); query.QueryRetrieveLevel = "STUDY"; query.PatientID = str(patient_id)
    for keyword in PLANNER_STUDY_KEYS: setattr(query, keyword, "")
    assoc = _association(settings, [StudyRootQueryRetrieveInformationModelFind]); results=[]; final_status=None
    try:
        for status, identifier in assoc.send_c_find(query, StudyRootQueryRetrieveInformationModelFind):
            if status and status.Status in (0xFF00,0xFF01) and identifier:
                results.append({key:_text(getattr(identifier,key,"")) for key in PLANNER_STUDY_KEYS})
            elif status: final_status=int(status.Status)
    finally: assoc.release()
    if final_status!=0x0000: raise RuntimeError(_("Study C-FIND is niet volledig afgerond.") if final_status is None else _("Study C-FIND eindigde met status {status}.", status=f"0x{final_status:04X}"))
    return [item for item in results if item["StudyInstanceUID"]]


def find_studies_by_key(settings, key, value):
    """Find studies by a configured unique study-level identifier."""
    if key not in {"StudyID", "AccessionNumber", "StudyInstanceUID"}: raise ValueError(_("Ongeldige batchquery."))
    query = Dataset(); query.QueryRetrieveLevel = "STUDY"; setattr(query, key, str(value))
    for keyword in ("PatientName","PatientID","StudyInstanceUID","StudyID","AccessionNumber","StudyDate","StudyDescription","ModalitiesInStudy","NumberOfStudyRelatedSeries","NumberOfStudyRelatedInstances"):
        if not hasattr(query, keyword): setattr(query, keyword, "")
    assoc = _association(settings, [StudyRootQueryRetrieveInformationModelFind]); results=[]
    try:
        for status, identifier in assoc.send_c_find(query, StudyRootQueryRetrieveInformationModelFind):
            if status and status.Status in (0xFF00,0xFF01) and identifier:
                results.append({key:_text(getattr(identifier,key,"")) for key in ("PatientName","PatientID","StudyInstanceUID","StudyID","AccessionNumber","StudyDate","StudyDescription","ModalitiesInStudy","NumberOfStudyRelatedSeries","NumberOfStudyRelatedInstances")})
    finally: assoc.release()
    return results


def find_series(settings, study_uid, receiver=None, temp_root=None):
    query=Dataset();query.QueryRetrieveLevel="SERIES";query.StudyInstanceUID=str(study_uid)
    keys=("SeriesInstanceUID","SeriesNumber","SeriesDescription","ProtocolName","PerformedProcedureStepDescription","BodyPartExamined","Modality","NumberOfSeriesRelatedInstances")
    for keyword in keys:
        setattr(query,keyword,"")
    study_ref=_reference(study_uid);log.info("series_find_start study_ref=%s requested_keys=%s",study_ref,",".join(keys))
    assoc=_association(settings,[StudyRootQueryRetrieveInformationModelFind]);results=[];final_status=None
    try:
        for status,identifier in assoc.send_c_find(query,StudyRootQueryRetrieveInformationModelFind):
            if status and status.Status in (0xFF00,0xFF01) and identifier:
                item={key:_text(getattr(identifier,key,"")) for key in ("StudyInstanceUID",*keys)};results.append(item)
                log.info("series_find_match study_ref=%s series_ref=%s status=0x%04X description_present=%s protocol_present=%s returned_keywords=%s",study_ref,_reference(item["SeriesInstanceUID"]),int(status.Status),bool(item["SeriesDescription"]),bool(item["ProtocolName"]),",".join(element.keyword or str(element.tag) for element in identifier))
            elif status:final_status=int(status.Status)
    finally: assoc.release()
    log.info("series_find_complete study_ref=%s final_status=%s matches=%s missing_description=%s",study_ref,"missing" if final_status is None else f"0x{final_status:04X}",len(results),sum(not item.get("SeriesDescription") for item in results))
    if final_status!=0x0000:raise RuntimeError(_("Series C-FIND is niet volledig afgerond") if final_status is None else _("Series C-FIND eindigde met status {status}.", status=f"0x{final_status:04X}"))
    missing=[item for item in results if not item.get("SeriesDescription")]
    for index,item in enumerate(missing,1):
        log.info("series_description_fallback_start study_ref=%s series_ref=%s",study_ref,_reference(item["SeriesInstanceUID"]))
        description,sop_uid,sop_class_uid=_find_instance_metadata(settings,study_uid,item["SeriesInstanceUID"],1000+index)
        if description:item["SeriesDescription"]=description;item["DescriptionLookup"]="IMAGE";log.info("series_description_resolved method=image_find series_ref=%s",_reference(item["SeriesInstanceUID"]))
        elif sop_uid and sop_class_uid:
            description=_get_instance_series_description(settings,study_uid,item["SeriesInstanceUID"],sop_uid,sop_class_uid)
            if description:item["SeriesDescription"]=description;item["DescriptionLookup"]="CGET";log.info("series_description_resolved method=c_get series_ref=%s",_reference(item["SeriesInstanceUID"]))
        if not item.get("SeriesDescription") and sop_uid and receiver and temp_root:
            description=_move_instance_series_description(settings,receiver,Path(temp_root),study_uid,item["SeriesInstanceUID"],sop_uid)
            if description:item["SeriesDescription"]=description;item["DescriptionLookup"]="CMOVE";log.info("series_description_resolved method=c_move series_ref=%s",_reference(item["SeriesInstanceUID"]))
        if not item.get("SeriesDescription"):log.warning("series_description_unavailable study_ref=%s series_ref=%s image_find_sop_present=%s image_find_class_present=%s",study_ref,_reference(item["SeriesInstanceUID"]),bool(sop_uid),bool(sop_class_uid))
    return results


def _find_instance_metadata(settings,study_uid,series_uid,msg_id):
    """Ask for one IMAGE-level record when the series index omitted (0008,103E)."""
    query=Dataset();query.QueryRetrieveLevel="IMAGE";query.StudyInstanceUID=str(study_uid);query.SeriesInstanceUID=str(series_uid);query.SOPInstanceUID="";query.SOPClassUID="";query.SeriesDescription=""
    series_ref=_reference(series_uid);assoc=_association(settings,[StudyRootQueryRetrieveInformationModelFind],dimse_timeout=20);description="";sop_uid="";sop_class_uid="";last_status=None
    try:
        for status,identifier in assoc.send_c_find(query,StudyRootQueryRetrieveInformationModelFind,msg_id=msg_id):
            if status:last_status=int(status.Status)
            if status and status.Status in (0xFF00,0xFF01):
                description=_text(getattr(identifier,"SeriesDescription","")) if identifier else ""
                sop_uid=_text(getattr(identifier,"SOPInstanceUID","")) if identifier else ""
                sop_class_uid=_text(getattr(identifier,"SOPClassUID","")) if identifier else ""
                assoc.send_c_cancel(msg_id,query_model=StudyRootQueryRetrieveInformationModelFind)
                break
    except Exception as exc:
        log.warning("series_description_image_find_failed series_ref=%s error=%s",series_ref,exc)
    finally:
        if assoc.is_established:assoc.abort()
    log.info("series_description_image_find_complete series_ref=%s status=%s description_present=%s sop_present=%s class_present=%s",series_ref,"missing" if last_status is None else f"0x{last_status:04X}",bool(description),bool(sop_uid),bool(sop_class_uid));return description,sop_uid,sop_class_uid


def _get_instance_series_description(settings,study_uid,series_uid,sop_uid,sop_class_uid):
    """Retrieve exactly one selected instance in memory; never persist it on the server."""
    received=[];series_ref=_reference(series_uid);statuses=[]
    def handle_store(event):
        received.append(_text(getattr(event.dataset,"SeriesDescription","")))
        return 0x0000
    ae=AE(ae_title=settings["calling_aet"]);ae.acse_timeout=30;ae.dimse_timeout=60;ae.network_timeout=30
    ae.add_requested_context(StudyRootQueryRetrieveInformationModelGet)
    ae.add_requested_context(sop_class_uid,AllTransferSyntaxes)
    roles=[build_role(sop_class_uid,scp_role=True)]
    try:
        assoc=ae.associate(settings["qr_host"],int(settings["qr_port"]),ae_title=settings["qr_aet"],ext_neg=roles,evt_handlers=[(evt.EVT_C_STORE,handle_store)])
        if not assoc.is_established:log.warning("series_description_cget_association_failed series_ref=%s",series_ref);return ""
        query=Dataset();query.QueryRetrieveLevel="IMAGE";query.StudyInstanceUID=str(study_uid);query.SeriesInstanceUID=str(series_uid);query.SOPInstanceUID=str(sop_uid)
        try:
            for status,_identifier in assoc.send_c_get(query,StudyRootQueryRetrieveInformationModelGet):
                if status:statuses.append(int(status.Status))
                if received:break
        finally:
            if assoc.is_established:assoc.abort()
    except Exception as exc:
        log.warning("series_description_cget_failed series_ref=%s error=%s",series_ref,exc)
    log.info("series_description_cget_complete series_ref=%s statuses=%s objects_received=%s description_present=%s",series_ref,",".join(f"0x{value:04X}" for value in statuses) or "none",len(received),bool(received and received[0]));return received[0] if received else ""


def _move_instance_series_description(settings,receiver,temp_root,study_uid,series_uid,sop_uid):
    series_ref=_reference(series_uid);directory=temp_root/str(uuid.uuid4());acquired=False;statuses=[]
    try:
        acquired=receiver.activate(directory,[series_uid],wait_seconds=0)
        if not acquired:
            log.info("series_description_cmove_skipped series_ref=%s reason=storage_receiver_busy",series_ref);return ""
        assoc=_association(settings,[StudyRootQueryRetrieveInformationModelMove],dimse_timeout=60)
        query=Dataset();query.QueryRetrieveLevel="IMAGE";query.StudyInstanceUID=str(study_uid);query.SeriesInstanceUID=str(series_uid);query.SOPInstanceUID=str(sop_uid)
        try:
            for status,_identifier in assoc.send_c_move(query,settings["move_aet"],StudyRootQueryRetrieveInformationModelMove):
                if status:statuses.append(int(status.Status))
        finally:assoc.release()
        received=receiver.deactivate();acquired=False
        description=""
        if received:description=_text(getattr(pydicom.dcmread(received[0],stop_before_pixels=True),"SeriesDescription",""))
        log.info("series_description_cmove_complete series_ref=%s statuses=%s objects_received=%s description_present=%s",series_ref,",".join(f"0x{value:04X}" for value in statuses) or "none",len(received),bool(description));return description
    except Exception as exc:
        log.warning("series_description_cmove_failed series_ref=%s error=%s",series_ref,exc);return ""
    finally:
        if acquired:receiver.deactivate()
        shutil.rmtree(directory,ignore_errors=True)


class StorageReceiver:
    def __init__(self, settings):
        self.settings=settings;self.lock=RLock();self.active_directory=None;self.active_selection=set();self.received=[];self.server=None

    def start(self):
        ae=AE(ae_title=self.settings["move_aet"])
        ae.add_supported_context(Verification)
        for context in AllStoragePresentationContexts: ae.add_supported_context(context.abstract_syntax,AllTransferSyntaxes)
        self.server=ae.start_server(("0.0.0.0",int(self.settings["storage_port"])),block=False,evt_handlers=[(evt.EVT_C_STORE,self._store)])

    def stop(self):
        if self.server:self.server.shutdown();self.server=None

    def activate(self,directory,series_uids,wait_seconds=30):
        deadline=time.monotonic()+max(0,wait_seconds)
        while True:
            with self.lock:
                if self.active_directory is None:
                    self.active_directory=Path(directory);self.active_directory.mkdir(parents=True,exist_ok=True);self.active_selection=set(series_uids);self.received=[];return True
            if time.monotonic()>=deadline:return False
            time.sleep(.1)

    def deactivate(self):
        with self.lock:
            result=list(self.received);self.active_directory=None;self.active_selection=set();return result

    def _store(self,event):
        ds=event.dataset;ds.file_meta=event.file_meta
        with self.lock:
            if self.active_directory is None:return 0xA700
            series=_text(getattr(ds,"SeriesInstanceUID",""))
            if series not in self.active_selection:
                log.warning("Onverwachte C-STORE voor series %s",series);return 0xA801
            sop=_text(getattr(ds,"SOPInstanceUID",""))
            if not sop:return 0xC210
            path=self.active_directory/f"{sop}.dcm";ds.save_as(path,write_like_original=False);self.received.append(path)
        return 0x0000


def move_series(settings, selection):
    """Retrieve series with a fresh, monitored association and bounded retries."""
    statuses=[]; max_attempts=5; backoff=(2,5,15,30,60)
    for item in selection:
        series_uid=item["series_uid"]; query=Dataset();query.QueryRetrieveLevel="SERIES";query.StudyInstanceUID=str(item["study_uid"]);query.SeriesInstanceUID=str(series_uid)
        last_error=None
        for attempt in range(1,max_attempts+1):
            assoc=None
            try:
                log.info("c_move_association_open_start series_ref=%s attempt=%s/%s",_reference(series_uid),attempt,max_attempts)
                assoc=_association(settings,[StudyRootQueryRetrieveInformationModelMove])
                log.info("c_move_association_opened series_ref=%s attempt=%s active=%s",_reference(series_uid),attempt,assoc.is_established)
                if not assoc.is_established: raise ConnectionError(_("C-MOVE-association is niet actief."))
                current=[]
                for status,_identifier in assoc.send_c_move(query,settings["move_aet"],StudyRootQueryRetrieveInformationModelMove):
                    if status: current.append(int(status.Status))
                statuses.extend(current)
                if current and current[-1] not in (0x0000,0xB000,0xB006,0xB007):
                    raise RuntimeError("DEFINITIVE_DICOM_STATUS: "+_("C-MOVE voor serie {series_uid} eindigde met status {status}.", series_uid=series_uid, status=f"0x{current[-1]:04X}"))
                break
            except Exception as exc:
                last_error=exc;log.warning("c_move_retry series_ref=%s attempt=%s/%s association_active=%s error=%s",_reference(series_uid),attempt,max_attempts,bool(assoc and assoc.is_established),exc)
                if str(exc).startswith("DEFINITIVE_DICOM_STATUS:") or attempt==max_attempts:
                    raise RuntimeError(_("C-MOVE voor serie {series_uid} mislukt na {attempt} poging(en): {error}", series_uid=series_uid, attempt=attempt, error=exc)) from exc
                time.sleep(backoff[attempt-1])
            finally:
                if assoc:
                    log.info("c_move_association_close series_ref=%s attempt=%s active=%s",_reference(series_uid),attempt,assoc.is_established)
                    if assoc.is_established: assoc.release()
    return statuses
