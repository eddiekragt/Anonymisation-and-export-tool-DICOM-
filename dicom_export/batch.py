import csv
import os
from datetime import datetime
from pathlib import Path
import re

from .i18n import _, translate

ALLOWED = {"PatientID", "PatientName", "InstitutionName", "AccessionNumber", "StudyID"}
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
STATUS_LABELS = {
    "success": "Succes",
    "error": "Fout",
    "no_images": "Geen beelden gevonden",
    "filtered_out": "Alle beelden uitgefilterd",
}
REPORT_FILENAME = "project_rapport.csv"


def _status_label_keys():
    """Translation keys for STATUS_LABELS (translated lazily with translate())."""
    return (_("Succes"), _("Fout"), _("Geen beelden gevonden"), _("Alle beelden uitgefilterd"))

def safe_name(value, fallback="item"):
    value = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value).strip()).strip("._")
    return value[:100] or fallback

def project_code(value):
    return safe_name(value,"PROJECT").upper()[:40]

def parse_rows(rows, project_name="PROJECT", configured_query_key="StudyID"):
    if not isinstance(rows, list) or not rows: raise ValueError(_("Plak minimaal één batchregel."))
    result=[]
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict): raise ValueError(_("Batchregel {index} is ongeldig.", index=index))
        query_key=str(row.get("query_key") or configured_query_key).strip()
        if query_key not in {"StudyID","AccessionNumber","StudyInstanceUID"} or query_key != configured_query_key: raise ValueError(_("Batchregel {index}: de zoeksleutel komt niet overeen met de beheerinstelling.", index=index))
        query_value=str(row.get("query_value") or row.get("exam_id", "")).strip()
        if not query_value:
            if query_key=="StudyID": raise ValueError(_("Batchregel {index}: het huidige onderzoeksnummer ontbreekt.", index=index))
            if query_key=="AccessionNumber": raise ValueError(_("Batchregel {index}: het huidige accessionnummer ontbreekt.", index=index))
            raise ValueError(_("Batchregel {index}: de huidige StudyInstanceUID ontbreekt.", index=index))
        code=f"{project_code(project_name)}-{index:04d}"
        patient_id=str(row.get("new_patient_id", "")).strip() or code
        patient_name=str(row.get("new_patient_name", "")).strip() or code
        for key in row.get("mapping", {}):
            if key not in ALLOWED: raise ValueError(_("Batchregel {index}: onbekend mappingveld {key}.", index=index, key=key))
        mapping=row.get("mapping", {})
        limits={"PatientID":64,"PatientName":64,"InstitutionName":64,"AccessionNumber":16,"StudyID":16}
        for key,value in mapping.items():
            desired=str(value.get("desired") or value.get("new","")).strip()
            if len(desired)>limits[key]:raise ValueError(_("Batchregel {index}: gewenste waarde voor {key} is langer dan {limit} tekens.", index=index, key=key, limit=limits[key]))
        mapping.setdefault("InstitutionName",{"current":"","desired":"ANONYMIZED"})
        result.append({"query_key":query_key,"query_value":query_value,"new_patient_id":patient_id,"new_patient_name":patient_name,"mapping":mapping})
    return result

def schedule_allows(schedule, now=None):
    now=now or datetime.now().astimezone(); windows=schedule.get(DAYS[now.weekday()], [])
    minute=now.hour*60+now.minute
    for window in windows:
        try:
            start,end=(int(x[:2])*60+int(x[3:5]) for x in str(window).split("-"))
            if start <= end and start <= minute < end: return True
            if start > end and (minute >= start or minute < end): return True
        except (ValueError, IndexError): continue
    return False

def project_path(base, project, patient_id, used):
    stem=safe_name(patient_id); candidate=stem; number=2
    project_root=Path(base)/safe_name(project,"batch")
    while candidate.casefold() in used or (project_root/candidate).exists():
        candidate=f"{stem}-{number:02d}";number+=1
    used.add(candidate.casefold()); return project_root/candidate

def format_study_date(value):
    value=str(value or "").strip()
    if len(value)==8 and value.isdigit():
        return f"{value[6:8]}-{value[4:6]}-{value[0:4]}"
    return value

def format_series(series):
    parts=[]
    for info in (series or {}).values():
        if not info.get("included"): continue
        description=str(info.get("description") or "").strip() or _("(zonder omschrijving)")
        number=str(info.get("number") or "").strip()
        parts.append(f"{number} - {description}" if number else description)
    return "; ".join(parts)

def write_project_overview(project_dir, items):
    project_dir=Path(project_dir); project_dir.mkdir(parents=True,exist_ok=True)
    final_path=project_dir/REPORT_FILENAME; temp_path=project_dir/f"{REPORT_FILENAME}.tmp"
    with temp_path.open("w",newline="",encoding="utf-8-sig") as stream:
        writer=csv.writer(stream,delimiter=";")
        writer.writerow([_("Datum onderzoek"),_("Omschrijving onderzoek"),_("Modaliteit"),_("Mapnaam"),_("Nieuwe PatientID"),_("Aantal DICOM-bestanden"),_("Status"),_("Melding"),_("Verwerkte series")])
        for item in sorted(items,key=lambda entry:entry["position"]):
            detail=item.get("detail") or {}; payload=item.get("payload") or {}
            folder=Path(item["output_path"]).name if item.get("output_path") else str(payload.get("new_patient_id",""))
            patient_id=str(payload.get("new_patient_id","")).strip()
            writer.writerow([
                format_study_date(detail.get("study_date","")),
                detail.get("study_description",""),
                detail.get("modality",""),
                folder,
                patient_id,
                item.get("object_count",0),
                translate(STATUS_LABELS[item.get("status")]) if item.get("status") in STATUS_LABELS else item.get("status",""),
                item.get("message",""),
                format_series(detail.get("series")),
            ])
    os.replace(temp_path,final_path)
    return final_path
