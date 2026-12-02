from copy import deepcopy
from datetime import datetime
from pathlib import Path
import re

import pydicom
from pydicom.dataset import Dataset
from pydicom.datadict import keyword_dict
from pydicom.tag import Tag
from pydicom.uid import generate_uid, UID

from .i18n import _


# Date/time and UID values are identifiers, not free text. Including them causes
# false positives for common numeric patient IDs (for example "123").
TEXT_VRS={"AE","CS","LO","LT","PN","SH","ST","UC","UR","UT"}
PRESERVE_UID_KEYWORDS={"SOPClassUID","MediaStorageSOPClassUID","TransferSyntaxUID","ImplementationClassUID","CodingSchemeUID"}
CANONICAL_KEYWORDS={keyword.casefold():keyword for keyword in keyword_dict}


def _tag(value): return Tag(int(value[1:5],16),int(value[6:10],16))


def _datasets(ds):
    yield ds
    for element in ds:
        if element.VR=="SQ":
            for item in element.value: yield from _datasets(item)


def _values(ds,keyword,index=-1):
    value=getattr(ds,CANONICAL_KEYWORDS.get(str(keyword).casefold(),str(keyword)),None)
    if value is None:return []
    values=list(value) if isinstance(value,(list,tuple,pydicom.multival.MultiValue)) else [value]
    if index>=0:return values[index:index+1]
    return values


def rule_matches(ds,rule):
    values=[str(value) for value in _values(ds,rule["keyword"],int(rule.get("index",-1)))]
    condition=rule["condition"].casefold();expected=str(rule.get("value","")).casefold()
    if condition=="is defined":return bool(values)
    if condition=="is not defined":return not values
    checks=[]
    for raw in values:
        actual=raw.casefold()
        if condition=="is equal to":checks.append(actual==expected)
        elif condition=="is not equal to":checks.append(actual!=expected)
        elif condition=="contains":checks.append(expected in actual)
        elif condition=="does not contain":checks.append(expected not in actual)
        elif condition=="starts with":checks.append(actual.startswith(expected))
        elif condition=="does not start with":checks.append(not actual.startswith(expected))
        elif condition=="ends with":checks.append(actual.endswith(expected))
        elif condition=="does not end with":checks.append(not actual.endswith(expected))
        else: checks.append(False)
    return any(checks) if checks else condition.startswith("is not") or condition.startswith("does not")


def passes_filters(ds,groups):
    for group in groups:
        if not group.get("enabled",True):continue
        checks=[rule_matches(ds,rule) for rule in group.get("rules",[])]
        passed=all(checks) if group.get("logic","AND").upper()=="AND" else any(checks)
        if not passed:return False,group.get("name","Onbekend filter")
    return True,""


class Anonymizer:
    def __init__(self,profile,new_patient_id,new_patient_name,mapping=None):
        self.profile=deepcopy(profile);self.patient_id=str(new_patient_id);self.patient_name=str(new_patient_name)
        self.uid_map={};self.accession_map={};self.study_id_map={}
        self.mapping=mapping or {}

    def uid(self,value):
        value=str(value)
        if value not in self.uid_map:self.uid_map[value]=generate_uid()
        return self.uid_map[value]

    def _generated(self,mapping,key,prefix,max_length=16):
        key=str(key)
        if key not in mapping:mapping[key]=(prefix+generate_uid().split('.')[-1])[:max_length]
        return mapping[key]

    def apply(self,source,target):
        ds=pydicom.dcmread(source,force=False)
        original_id=str(getattr(ds,"PatientID",""));original_name=str(getattr(ds,"PatientName",""))
        self._set_patient_age(ds)
        if self.profile.get("remove_private_tags",True):
            for item in _datasets(ds):item.remove_private_tags()
        actions=self.profile.get("actions",{})
        for item in _datasets(ds):
            for entry in actions.get("remove",[]):
                tag=_tag(entry["tag"])
                if tag in item:del item[tag]
            for entry in actions.get("empty",[]):
                tag=_tag(entry["tag"])
                if tag in item:item[tag].value=""
        study_uid=str(getattr(ds,"StudyInstanceUID",""));accession=str(getattr(ds,"AccessionNumber",study_uid));study_id=str(getattr(ds,"StudyID",study_uid))
        ds.PatientID=self.patient_id;ds.PatientName=self.patient_name
        ds.AccessionNumber=self._generated(self.accession_map,accession,"ACC")
        ds.StudyID=self._generated(self.study_id_map,study_id or study_uid,"ST")
        ds.ClinicalTrialProtocolName="ANONYMIZED";ds.InstitutionName="ANONYMIZED"
        for keyword, value in self.mapping.items():
            if keyword in {"PatientID","PatientName","InstitutionName","AccessionNumber","StudyID"} and str(value).strip(): setattr(ds,keyword,str(value).strip())
        if self.profile.get("generate_new_uids",True):
            for item in _datasets(ds):
                for element in item:
                    if element.VR=="UI" and element.keyword not in PRESERVE_UID_KEYWORDS:
                        if isinstance(element.value,pydicom.multival.MultiValue):element.value=[self.uid(v) for v in element.value if v]
                        elif element.value:element.value=self.uid(element.value)
            if hasattr(ds,"file_meta") and ds.file_meta:
                ds.file_meta.MediaStorageSOPInstanceUID=ds.SOPInstanceUID
        if self.profile.get("mark_deidentified",True):
            ds.PatientIdentityRemoved="YES";ds.DeidentificationMethod="Managed anonymization profile"
        self.validate_structure(ds)
        leaks=self.find_leaks(ds,[original_id,original_name])
        if leaks:raise ValueError(_("Oorspronkelijke patiëntgegevens zijn na anonimisering aangetroffen in: {tags}", tags=", ".join(sorted(leaks))))
        Path(target).parent.mkdir(parents=True,exist_ok=True);ds.save_as(target,write_like_original=False)
        return ds

    @staticmethod
    def _set_patient_age(ds):
        if str(getattr(ds,"PatientAge","")).strip():return
        try:
            study=datetime.strptime(str(ds.StudyDate),"%Y%m%d").date();birth=datetime.strptime(str(ds.PatientBirthDate),"%Y%m%d").date()
            years=study.year-birth.year-((study.month,study.day)<(birth.month,birth.day))
            if 0<=years<=999:ds.PatientAge=f"{years:03d}Y"
        except (AttributeError,TypeError,ValueError):
            return

    @staticmethod
    def validate_structure(ds):
        required=("SOPClassUID","SOPInstanceUID","StudyInstanceUID","SeriesInstanceUID","PatientID","PatientName","StudyID")
        missing=[keyword for keyword in required if not str(getattr(ds,keyword,""))]
        if "PixelData" in ds:
            missing.extend(keyword for keyword in ("Rows","Columns","SamplesPerPixel","PhotometricInterpretation","BitsAllocated","BitsStored","HighBit","PixelRepresentation") if getattr(ds,keyword,None) in (None,""))
        if not str(getattr(ds,"AccessionNumber","")): missing.append("AccessionNumber")
        if not getattr(ds,"file_meta",None) or not getattr(ds.file_meta,"TransferSyntaxUID",None):raise ValueError(_("DICOM-bestand mist een geldige TransferSyntaxUID."))
        for keyword in ("SOPInstanceUID","StudyInstanceUID","SeriesInstanceUID"):
            if not UID(str(getattr(ds,keyword,""))).is_valid: raise ValueError(_("DICOM-bestand mist een geldige {keyword}.", keyword=keyword))
        if missing: raise ValueError(_("DICOM-structuur mist verplichte waarden na anonimisering: {tags}", tags=", ".join(sorted(set(missing)))))

    @staticmethod
    def find_leaks(ds,needles):
        needles=[value.casefold() for value in needles if value]
        found=set()
        for item in _datasets(ds):
            for element in item:
                if element.VR not in TEXT_VRS or element.VR=="SQ":continue
                text=str(element.value).casefold()
                for needle in needles:
                    matched=(re.search(rf"(?<![A-Za-z0-9]){re.escape(needle)}(?![A-Za-z0-9])",text) is not None) if needle.isdecimal() else needle in text
                    if matched:
                        found.add(element.keyword or str(element.tag));break
        return found
