import hashlib
import json
import os
import re
import secrets
import uuid
from datetime import datetime, timezone
from copy import deepcopy
from pathlib import Path
from threading import RLock

from pydicom.datadict import keyword_dict, tag_for_keyword

from .i18n import _


PROFILE_ACTIONS = {"Tags to update": "update", "Tags to remove": "remove", "Tags to empty": "empty"}
CANONICAL_KEYWORDS={keyword.casefold():keyword for keyword in keyword_dict}
FILTER_CONDITIONS={"is defined","is not defined","is equal to","is not equal to","contains","does not contain","starts with","does not start with","ends with","does not end with"}
REQUIRED_UPDATE_TAGS={"(0008,0050)","(0012,0021)","(0008,0080)","(0010,0020)","(0010,0010)","(0020,0010)"}
PROTECTED_TAGS=REQUIRED_UPDATE_TAGS|{
    "(0002,0002)","(0002,0003)","(0002,0010)","(0002,0012)",
    "(0008,0016)","(0008,0018)","(0020,000D)","(0020,000E)","(0020,0052)",
    "(0028,0002)","(0028,0004)","(0028,0006)","(0028,0008)","(0028,0010)","(0028,0011)",
    "(0028,0100)","(0028,0101)","(0028,0102)","(0028,0103)","(7FE0,0010)",
}

class ExportProfileVersionConflict(ValueError):
    pass


def canonical_keyword(value):
    return CANONICAL_KEYWORDS.get(str(value).casefold(),str(value))


def parse_profile(text):
    actions = {"update": [], "remove": [], "empty": []}
    current = None
    for raw in text.splitlines():
        line = raw.strip()
        if line in PROFILE_ACTIONS:
            current = PROFILE_ACTIONS[line]
            continue
        match = re.fullmatch(r"(.+?)\s+\(([0-9A-Fa-f]{4}),([0-9A-Fa-f]{4})\)", line)
        if current and match:
            item = {"keyword": match.group(1), "tag": f"({match.group(2).upper()},{match.group(3).upper()})"}
            if item not in actions[current]:
                actions[current].append(item)
    return {
        "name": "Standaardprofiel",
        "version": 1,
        "mark_deidentified": True,
        "generate_new_uids": True,
        "remove_private_tags": True,
        "name_handling": "user",
        "nationality": "US",
        "actions": actions,
    }


def parse_filters(text):
    lines = [line.strip() for line in text.splitlines()]
    groups, index = [], 0
    while index < len(lines):
        if lines[index] != "Name":
            index += 1
            continue
        index += 1
        while index < len(lines) and not lines[index]: index += 1
        if index >= len(lines): break
        name = lines[index]; index += 1
        while index < len(lines) and lines[index] != "Inclusion criteria": index += 1
        index += 1
        while index < len(lines) and not lines[index]: index += 1
        logic = lines[index] if index < len(lines) else "AND"; index += 1
        while index < len(lines) and lines[index] != "Rules": index += 1
        index += 1
        while index < len(lines) and (not lines[index] or lines[index].startswith("Tag\t")): index += 1
        rules = []
        while index < len(lines) and lines[index] != "Name":
            keyword = lines[index]
            if not keyword:
                index += 1; continue
            index += 1
            while index < len(lines) and not lines[index]: index += 1
            if index >= len(lines) or lines[index] == "Name": break
            condition = lines[index]; index += 1
            while index < len(lines) and not lines[index]: index += 1
            rule_index = lines[index] if index < len(lines) else "-1"; index += 1
            while index < len(lines) and not lines[index]: index += 1
            value = lines[index] if index < len(lines) and lines[index] != "Name" else ""
            if value: index += 1
            rules.append({"keyword": canonical_keyword(keyword), "condition": condition, "index": int(rule_index), "value": value})
        groups.append({"name": name, "enabled": True, "logic": logic, "rules": rules})
    return groups


def password_hash(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 310_000)
    return f"pbkdf2_sha256$310000${salt.hex()}${digest.hex()}"


def password_matches(password, encoded):
    try:
        kind, rounds, salt, expected = encoded.split("$")
        if kind != "pbkdf2_sha256": return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), int(rounds))
        return secrets.compare_digest(actual.hex(), expected)
    except (ValueError, TypeError):
        return False


def valid_local_password(password):
    return (
        len(password) >= 12
        and any(character.islower() for character in password)
        and any(character.isupper() for character in password)
        and any(character.isdigit() for character in password)
    )


class SettingsManager:
    def __init__(self, base_dir, data_dir):
        self.base_dir, self.data_dir = Path(base_dir), Path(data_dir)
        self.path = self.data_dir / "settings.json"
        self.lock = RLock()
        profile_text = (self.base_dir / "config-source" / "default-profile.txt").read_text(encoding="utf-8")
        filters_text = (self.base_dir / "config-source" / "default-filters.txt").read_text(encoding="utf-8")
        self.defaults = {
            "application_title": "DICOM*DICOM", "application_logo": "", "ui_language": "en", "cfind_retry_delay_seconds": 5,
            "web_port": 8095,
            "qr_host": "127.0.0.1", "qr_port": 104, "qr_aet": "PACS_QR",
            "calling_aet": "DICOM_EXPORT", "move_aet": "DICOM_EXPORT", "storage_port": 11112,
            "minimum_free_gb": 10.0, "audit_retention_days": 1825, "temp_retention_minutes": 60,
            "post_download_retention_minutes": 5,
            "log_retention_mb": 100, "log_retention_days": 30,
            "ldap_enabled": True, "ldap_server": "ldap.example.invalid", "ldap_port": 389,
            "ldap_tls_mode": "StartTLS", "ldap_verify_certificate": False,
            "ldap_ca_file":"", "https_enabled":False, "https_certificate_file":"", "https_private_key_file":"",
            "ldap_realm": "example.invalid", "ldap_search_base": "DC=example,DC=invalid",
            "ldap_admin_group": "DICOM-EXPORT-BEHEER", "ldap_allowed_groups": [],
            "max_cpu_percent": 50, "min_available_memory_gb": 2.0,
            "inter_file_delay_ms": 5, "capacity_poll_seconds": 1,
            "batch_query_key": "StudyID", "batch_output_path": "", "batch_retention_days": 30,
            "batch_schedule": {"monday": [], "tuesday": [], "wednesday": [], "thursday": [], "friday": [], "saturday": [], "sunday": []},
            "batch_enabled": True, "batch_allowed_users": [], "batch_denied_users": [], "batch_allowed_groups": [],
            "auth_saml_enabled": False, "auth_saml_metadata_url": "", "auth_saml_entity_id": "",
            "viewer_version": "4.7.2",
            "viewer_sha256": "d945446efd20f27cd1f376e08d8354243dda2e18c041d80b59b1996017fc1f53",
            "viewer_file": "Weasis-4.7.2-portable-x86-64.zip",
            "export_profiles": [{"id":"standaardprofiel","name":"Standaardprofiel","version":1,"is_single_export_default":True,"profile":parse_profile(profile_text),"filters":parse_filters(filters_text)}],
            "default_export_profile_id":"standaardprofiel", "raw_export_allowed_groups":[],
            "planner_shared_groups":[], "planner_query_delay_seconds":0.5,
            "profile": parse_profile(profile_text), "filters": parse_filters(filters_text),
            "secret_key": secrets.token_hex(32),
        }
        self.values = self._load()
        self.secret_key = self.values["secret_key"]

    def _load(self):
        values = deepcopy(self.defaults)
        try:
            # Windows PowerShell 5 schrijft JSON met een UTF-8-BOM wanneer
            # Set-Content -Encoding UTF8 wordt gebruikt.
            saved = json.loads(self.path.read_text(encoding="utf-8-sig"))
            for key in values:
                if key in saved: values[key] = saved[key]
            if "temp_retention_minutes" not in saved and "temp_retention_hours" in saved:
                values["temp_retention_minutes"] = max(5,int(saved["temp_retention_hours"])*60)
            if "export_profiles" not in saved:
                profile=deepcopy(saved.get("profile",values["profile"]));filters=deepcopy(saved.get("filters",values["filters"]))
                values["export_profiles"]=[{"id":"standaardprofiel","name":"Standaardprofiel","version":1,"is_single_export_default":True,"profile":profile,"filters":filters}]
                values["default_export_profile_id"]="standaardprofiel"
            self._sync_legacy(values)
            if "admin_password" in saved or "export_profiles" not in saved:
                self._write(values)
        except FileNotFoundError:
            self._write(values)
        self._sync_legacy(values)
        return values

    @staticmethod
    def _sync_legacy(values):
        profiles=values.get("export_profiles") or []
        default_id=values.get("default_export_profile_id")
        chosen=next((item for item in profiles if item.get("id")==default_id),profiles[0] if profiles else None)
        if chosen:
            values["default_export_profile_id"]=chosen["id"]
            for item in profiles:item["is_single_export_default"]=item.get("id")==chosen["id"]
            values["profile"]=deepcopy(chosen["profile"]);values["filters"]=deepcopy(chosen["filters"])

    def _write(self, values):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(values, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def snapshot(self, public=False):
        with self.lock: result = deepcopy(self.values)
        if public:
            result.pop("secret_key", None)
        return result

    def update(self, payload):
        current = self.snapshot()
        current["web_port"]=int(payload.get("web_port",current.get("web_port",8095)))
        if not 1<=current["web_port"]<=65535:raise ValueError(_("De webpoort moet tussen 1 en 65535 liggen."))
        profile_or_filters_changed="profile" in payload or "filters" in payload
        if profile_or_filters_changed:self._save_history(current)
        text_fields = ["qr_host", "qr_aet", "calling_aet", "move_aet", "ldap_server", "ldap_realm", "ldap_search_base"]
        for field in text_fields:
            value = str(payload.get(field, current[field])).strip()
            if not value: raise ValueError(_("{field} is verplicht.", field=field))
            current[field] = value.upper() if field.endswith("aet") else value
        current["ldap_enabled"] = bool(payload.get("ldap_enabled",current["ldap_enabled"]))
        current["ldap_verify_certificate"] = bool(payload.get("ldap_verify_certificate",current["ldap_verify_certificate"]))
        current["https_enabled"]=bool(payload.get("https_enabled",current.get("https_enabled",False)))
        for field in ("ldap_ca_file","https_certificate_file","https_private_key_file"):
            current[field]=str(payload.get(field,current.get(field,""))).strip()
        if current["https_enabled"] and (not Path(current["https_certificate_file"]).is_file() or not Path(current["https_private_key_file"]).is_file()):raise ValueError(_("Upload eerst een geldig HTTPS-certificaat en de bijbehorende private sleutel."))
        current["ldap_port"] = int(payload.get("ldap_port",current["ldap_port"]))
        if not 1 <= current["ldap_port"] <= 65535:raise ValueError(_("De LDAP-poort is ongeldig."))
        mode=str(payload.get("ldap_tls_mode",current["ldap_tls_mode"])).strip()
        if mode not in {"StartTLS","LDAPS"}:raise ValueError(_("Kies StartTLS of LDAPS."))
        current["ldap_tls_mode"]=mode
        admin_group=str(payload.get("ldap_admin_group",current["ldap_admin_group"])).strip()
        if not admin_group:raise ValueError(_("De AD-beheergroep is verplicht."))
        current["ldap_admin_group"]=admin_group
        groups=payload.get("ldap_allowed_groups",current["ldap_allowed_groups"])
        if not isinstance(groups,list):raise ValueError(_("De AD-toegangsgroepen zijn ongeldig."))
        clean=[]
        for group in groups:
            value=str(group).strip()
            if value and value.casefold()!=current["ldap_admin_group"].casefold() and value.casefold() not in {item.casefold() for item in clean}:clean.append(value)
        current["ldap_allowed_groups"]=clean
        for field in ("qr_port", "storage_port"):
            value = int(payload.get(field, current[field]))
            if not 1 <= value <= 65535: raise ValueError(_("DICOM-poorten moeten tussen 1 en 65535 liggen."))
            current[field] = value
        current["minimum_free_gb"] = float(payload.get("minimum_free_gb", current["minimum_free_gb"]))
        current["audit_retention_days"] = int(payload.get("audit_retention_days", current["audit_retention_days"]))
        current["temp_retention_minutes"] = int(payload.get("temp_retention_minutes", current["temp_retention_minutes"]))
        current["post_download_retention_minutes"] = int(payload.get("post_download_retention_minutes", current["post_download_retention_minutes"]))
        current["log_retention_mb"] = int(payload.get("log_retention_mb", current["log_retention_mb"]))
        current["log_retention_days"] = int(payload.get("log_retention_days", current["log_retention_days"]))
        current["max_cpu_percent"] = int(payload.get("max_cpu_percent", current["max_cpu_percent"]))
        current["min_available_memory_gb"] = float(payload.get("min_available_memory_gb", current["min_available_memory_gb"]))
        current["inter_file_delay_ms"] = int(payload.get("inter_file_delay_ms", current["inter_file_delay_ms"]))
        current["capacity_poll_seconds"] = int(payload.get("capacity_poll_seconds", current["capacity_poll_seconds"]))
        query_key=str(payload.get("batch_query_key",current["batch_query_key"])).strip()
        if query_key not in {"StudyID","AccessionNumber"}: raise ValueError(_("De batchquery moet StudyID of AccessionNumber zijn."))
        current["batch_query_key"]=query_key
        current["batch_output_path"]=str(payload.get("batch_output_path",current["batch_output_path"])).strip()
        current["batch_retention_days"]=int(payload.get("batch_retention_days",current["batch_retention_days"]))
        current["application_title"]=str(payload.get("application_title",current.get("application_title","DICOM*DICOM"))).strip() or "DICOM*DICOM"
        current["ui_language"]=str(payload.get("ui_language",current.get("ui_language","en"))).strip().lower()
        if current["ui_language"] not in {"en","nl"}: raise ValueError(_("Onbekende taal."))
        current["cfind_retry_delay_seconds"]=float(payload.get("cfind_retry_delay_seconds",current.get("cfind_retry_delay_seconds",5)))
        if current["batch_retention_days"]<1: raise ValueError(_("De batchbewaartermijn is ongeldig."))
        schedule=payload.get("batch_schedule",current["batch_schedule"])
        if not isinstance(schedule,dict): raise ValueError(_("Het batchrooster is ongeldig."))
        current["batch_schedule"]={str(day):list(value) for day,value in schedule.items() if isinstance(value,list)}
        current["batch_enabled"]=bool(payload.get("batch_enabled",current["batch_enabled"]))
        for key in ("batch_allowed_users","batch_denied_users","batch_allowed_groups"):
            value=payload.get(key,current[key])
            if not isinstance(value,list): raise ValueError(_("{key} is ongeldig.", key=key))
            current[key]=sorted({str(item).strip() for item in value if str(item).strip()},key=str.casefold)
        raw_groups=payload.get("raw_export_allowed_groups",current.get("raw_export_allowed_groups",[]))
        if not isinstance(raw_groups,list):raise ValueError(_("De AD-groepen voor onbewerkte export zijn ongeldig."))
        current["raw_export_allowed_groups"]=sorted({str(item).strip() for item in raw_groups if str(item).strip()},key=str.casefold)
        planner_groups=payload.get("planner_shared_groups",current.get("planner_shared_groups",[]))
        if not isinstance(planner_groups,list):raise ValueError(_("De AD-groepen voor gedeelde planningen zijn ongeldig."))
        current["planner_shared_groups"]=sorted({str(item).strip() for item in planner_groups if str(item).strip()},key=str.casefold)
        current["planner_query_delay_seconds"]=float(payload.get("planner_query_delay_seconds",current.get("planner_query_delay_seconds",0.5)))
        if not 0<=current["planner_query_delay_seconds"]<=30:raise ValueError(_("De pauze tussen planner-zoekopdrachten moet tussen 0 en 30 seconden liggen."))
        current["auth_saml_enabled"]=bool(payload.get("auth_saml_enabled",current["auth_saml_enabled"]))
        current["auth_saml_metadata_url"]=str(payload.get("auth_saml_metadata_url",current["auth_saml_metadata_url"])).strip()
        current["auth_saml_entity_id"]=str(payload.get("auth_saml_entity_id",current["auth_saml_entity_id"])).strip()
        if current["minimum_free_gb"] < 0 or current["audit_retention_days"] < 1 or not 5 <= current["temp_retention_minutes"] <= 1440 or not 1 <= current["post_download_retention_minutes"] <= 1440 or current["log_retention_mb"] < 1 or current["log_retention_days"] < 1 or not 0 <= current["cfind_retry_delay_seconds"] <= 300:
            raise ValueError(_("Bewaartermijnen en vrije ruimte zijn ongeldig."))
        if not 20 <= current["max_cpu_percent"] <= 90 or current["min_available_memory_gb"] < .1 or not 0 <= current["inter_file_delay_ms"] <= 2000 or not 1 <= current["capacity_poll_seconds"] <= 60:
            raise ValueError(_("De capaciteitsgrenzen zijn ongeldig."))
        if "profile" in payload or "filters" in payload:
            selected=next(item for item in current["export_profiles"] if item["id"]==current["default_export_profile_id"])
            if "profile" in payload:selected["profile"]=self._validate_profile(payload["profile"])
            if "filters" in payload:selected["filters"]=self._validate_filters(payload["filters"])
            selected["version"]=int(selected.get("version",1))+1
        for key in ("viewer_file", "viewer_version", "viewer_sha256"):
            if key in payload: current[key] = str(payload[key])
        if "application_logo" in payload:
            logo=str(payload["application_logo"] or "")
            if logo not in {"", "logo.png", "logo.jpg"}: raise ValueError(_("Ongeldig logobestand."))
            current["application_logo"]=logo
        with self.lock:
            self._sync_legacy(current);self._write(current); self.values = current
        return self.snapshot(public=True)

    def get_export_profile(self,profile_id):
        return next((deepcopy(item) for item in self.snapshot().get("export_profiles",[]) if item["id"]==profile_id),None)

    def create_export_profile(self,name,source_id=None):
        current=self.snapshot();name=str(name).strip()
        if not name or any(item["name"].casefold()==name.casefold() for item in current["export_profiles"]):raise ValueError(_("De naam is verplicht en moet uniek zijn."))
        if not source_id:raise ValueError(_("Kies een bestaand exportprofiel als basis."))
        source=self.get_export_profile(source_id)
        if not source:raise ValueError(_("Het gekozen bronprofiel bestaat niet meer."))
        item={"id":str(uuid.uuid4()),"name":name,"version":1,"is_single_export_default":False,"profile":deepcopy(source["profile"]),"filters":deepcopy(source["filters"])}
        current["export_profiles"].append(item);self._store_profiles(current);return deepcopy(item)

    def update_export_profile(self,profile_id,payload):
        with self.lock:
            current=deepcopy(self.values);item=next((x for x in current["export_profiles"] if x["id"]==profile_id),None)
            if not item:raise KeyError(profile_id)
            if not all(key in payload for key in ("name","profile","filters","expected_version")):raise ValueError(_("Naam, filters, anonimisatie en verwachte versie zijn verplicht."))
            try:expected_version=int(payload["expected_version"])
            except (TypeError,ValueError):raise ValueError(_("De verwachte profielversie is ongeldig."))
            if expected_version!=int(item.get("version",1)):raise ExportProfileVersionConflict(_("Dit exportprofiel is intussen door iemand anders gewijzigd. Herlaad het profiel voordat u verdergaat."))
            name=str(payload["name"]).strip()
            if not name or any(x["id"]!=profile_id and x["name"].casefold()==name.casefold() for x in current["export_profiles"]):raise ValueError(_("De naam is verplicht en moet uniek zijn."))
            item["name"]=name;item["profile"]=self._validate_profile(payload["profile"]);item["filters"]=self._validate_filters(payload["filters"]);item["version"]=int(item.get("version",1))+1
            self._sync_legacy(current);self._write(current);self.values=current
            return deepcopy(item)

    def rename_export_profile(self, profile_id, name):
        with self.lock:
            current=deepcopy(self.values);item=next((x for x in current["export_profiles"] if x["id"]==profile_id),None)
            if not item:raise KeyError(profile_id)
            name=str(name).strip()
            if not name or any(x["id"]!=profile_id and x["name"].casefold()==name.casefold() for x in current["export_profiles"]):raise ValueError(_("De naam is verplicht en moet uniek zijn."))
            item["name"]=name;self._sync_legacy(current);self._write(current);self.values=current;return deepcopy(item)

    def set_default_export_profile(self,profile_id):
        current=self.snapshot()
        if not any(x["id"]==profile_id for x in current["export_profiles"]):raise KeyError(profile_id)
        current["default_export_profile_id"]=profile_id;self._store_profiles(current);return self.get_export_profile(profile_id)

    def delete_export_profile(self,profile_id):
        current=self.snapshot()
        if profile_id==current["default_export_profile_id"]:raise ValueError(_("Kies eerst een ander exportprofiel voor enkele export."))
        before=len(current["export_profiles"]);current["export_profiles"]=[x for x in current["export_profiles"] if x["id"]!=profile_id]
        if len(current["export_profiles"])==before:raise KeyError(profile_id)
        self._store_profiles(current)

    def _store_profiles(self,current):
        self._sync_legacy(current)
        with self.lock:self._write(current);self.values=current

    def _save_history(self,values):
        directory=self.data_dir/"config-history";directory.mkdir(parents=True,exist_ok=True)
        stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        (directory/f"profile-filters-{stamp}.json").write_text(json.dumps({"profile":values["profile"],"filters":values["filters"]},ensure_ascii=False,indent=2),encoding="utf-8")
        for old in sorted(directory.glob("profile-filters-*.json"))[:-20]:old.unlink()

    def restore_previous(self):
        history=sorted((self.data_dir/"config-history").glob("profile-filters-*.json"),reverse=True)
        if not history:raise ValueError(_("Er is nog geen vorige profiel- of filterversie."))
        previous=json.loads(history[0].read_text(encoding="utf-8"));current=self.snapshot();self._save_history(current)
        profile=self._validate_profile(previous["profile"]);filters=self._validate_filters(previous["filters"])
        selected=next(item for item in current["export_profiles"] if item["id"]==current["default_export_profile_id"]);selected["profile"]=profile;selected["filters"]=filters;selected["version"]=int(selected.get("version",1))+1
        self._sync_legacy(current)
        with self.lock:self._write(current);self.values=current
        return self.snapshot(public=True)

    def validate_tag(self, keyword):
        return tag_for_keyword(canonical_keyword(keyword)) is not None

    @staticmethod
    def _validate_profile(profile):
        if not isinstance(profile,dict) or not isinstance(profile.get("actions"),dict):raise ValueError(_("Ongeldig anonimisatieprofiel."))
        output=deepcopy(profile);seen={}
        for action in ("update","remove","empty"):
            items=output["actions"].get(action,[])
            if not isinstance(items,list):raise ValueError(_("Ongeldige taglijst: {action}.", action=action))
            clean=[]
            for item in items:
                if not isinstance(item,dict) or not re.fullmatch(r"\([0-9A-Fa-f]{4},[0-9A-Fa-f]{4}\)",str(item.get("tag",""))):raise ValueError(_("Ongeldige DICOM-tag in {action}.", action=action))
                normalized={"keyword":str(item.get("keyword","")).strip(),"tag":str(item["tag"]).upper()}
                tag=normalized["tag"]
                if action in {"remove","empty"} and tag in PROTECTED_TAGS:raise ValueError(_("Structurele of verplichte DICOM-tag {tag} mag niet worden verwijderd of leeggemaakt.", tag=tag))
                if tag in seen and seen[tag]!=action:raise ValueError(_("DICOM-tag {tag} staat in meerdere bewerkingsgroepen.", tag=tag))
                if tag not in seen:clean.append(normalized);seen[tag]=action
            output["actions"][action]=clean
        present={item["tag"] for item in output["actions"]["update"]}
        if not REQUIRED_UPDATE_TAGS.issubset(present):raise ValueError(_("De zes verplichte vervangingsregels mogen niet worden verwijderd."))
        output["mark_deidentified"]=bool(output.get("mark_deidentified",True));output["generate_new_uids"]=bool(output.get("generate_new_uids",True));output["remove_private_tags"]=bool(output.get("remove_private_tags",True))
        return output

    @staticmethod
    def _validate_filters(filters):
        if not isinstance(filters,list) or not filters:raise ValueError(_("Minimaal één filtergroep is verplicht."))
        output=[];names=set()
        for group in filters:
            if not isinstance(group,dict):raise ValueError(_("Ongeldige filtergroep."))
            name=str(group.get("name","")).strip();logic=str(group.get("logic","AND")).upper()
            if not name or name.casefold() in names:raise ValueError(_("Filternamen moeten ingevuld en uniek zijn."))
            if logic not in {"AND","OR"}:raise ValueError(_("Ongeldige filterlogica bij {name}.", name=name))
            names.add(name.casefold());rules=[]
            for rule in group.get("rules",[]):
                keyword=canonical_keyword(rule.get("keyword",""));condition=str(rule.get("condition","")).casefold()
                if tag_for_keyword(keyword) is None:raise ValueError(_("Onbekend DICOM-keyword: {keyword}.", keyword=keyword))
                if condition not in FILTER_CONDITIONS:raise ValueError(_("Onbekende filterconditie bij {name}.", name=name))
                rules.append({"keyword":keyword,"condition":str(rule["condition"]),"index":int(rule.get("index",-1)),"value":str(rule.get("value",""))})
            if not rules:raise ValueError(_("Filtergroep {name} bevat geen regels.", name=name))
            output.append({"name":name,"enabled":bool(group.get("enabled",True)),"logic":logic,"rules":rules})
        return output
