"""Batch planner: patient lists, study metadata via C-FIND, filtering and pseudonyms."""
import datetime
import logging
import re
import threading
import time
from collections import Counter

from .dicom import find_patient_studies
from .i18n import _, translate

log = logging.getLogger(__name__)

MAX_VALUE_LENGTH = 64
PER_PAGE_CHOICES = (10, 25, 50, 100, 250)
FILTER_FIELDS = {"modality": "Modaliteit", "description": "Beschrijving", "study_id": "Onderzoeksnummer", "accession": "Accessionnummer"}
FILTER_OPERATORS = {"equals": "is gelijk aan", "contains": "bevat", "not_contains": "bevat niet", "starts_with": "begint met"}
MAX_GROUPS = 20
MAX_CONDITIONS = 30
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Excel export of the selection: key -> (header, cell type, on by default). Order is fixed.
EXPORT_COLUMNS = {
    "patient_id": ("Patiëntnummer", "text", True),
    "desired_patient_id": ("Gewenst patiëntnummer", "text", True),
    "desired_patient_name": ("Gewenste patiëntnaam", "text", True),
    "study_date": ("Onderzoeksdatum", "date", True),
    "modality": ("Modaliteit", "text", True),
    "description": ("Beschrijving", "text", True),
    "study_id": ("Onderzoeksnummer", "text", True),
    "accession": ("Accessionnummer", "text", True),
    "study_uid": ("StudyInstanceUID", "text", False),
    "series_count": ("Aantal series", "int", False),
    "instance_count": ("Aantal beelden", "int", False),
    "batch_project": ("Batchproject", "text", True),
}


def _label_keys():
    """Translation keys for the label dicts above (translated lazily with translate())."""
    return (_("Modaliteit"), _("Beschrijving"), _("Onderzoeksnummer"), _("Accessionnummer"),
            _("is gelijk aan"), _("bevat"), _("bevat niet"), _("begint met"),
            _("Patiëntnummer"), _("Gewenst patiëntnummer"), _("Gewenste patiëntnaam"), _("Onderzoeksdatum"),
            _("StudyInstanceUID"), _("Aantal series"), _("Aantal beelden"), _("Batchproject"))


def translated(labels):
    """``{key: label}`` with every label in the current language."""
    return {key: translate(label) for key, label in labels.items()}


def export_column_choices():
    """``[[key, label, on_by_default], ...]`` for the Excel download dialog."""
    return [[key, translate(label), default] for key, (label, _kind, default) in EXPORT_COLUMNS.items()]


def parse_patient_rows(rows):
    """Validate pasted planner rows and merge duplicate patient numbers.

    Every row is a dict with ``patient_id`` and optional ``desired_patient_id`` and
    ``desired_patient_name``. Returns ``(patients, notes)``; raises ValueError for
    errors that must block the import.
    """
    if not isinstance(rows, list) or not rows: raise ValueError(_("Plak minimaal één patiëntnummer."))
    merged = {}; order = []; errors = []; duplicates = 0
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict): raise ValueError(_("Regel {index} is ongeldig.", index=index))
        patient_id = str(row.get("patient_id", "")).strip()
        desired_id = str(row.get("desired_patient_id", "")).strip()
        desired_name = str(row.get("desired_patient_name", "")).strip()
        if not patient_id:
            if desired_id or desired_name: errors.append(_("Regel {index}: het huidige patiëntnummer ontbreekt.", index=index))
            continue
        if len(patient_id) > MAX_VALUE_LENGTH: errors.append(_("Regel {index}: patiëntnummer is langer dan {limit} tekens.", index=index, limit=MAX_VALUE_LENGTH))
        if len(desired_id) > MAX_VALUE_LENGTH: errors.append(_("Regel {index}: gewenst patiëntnummer is langer dan {limit} tekens.", index=index, limit=MAX_VALUE_LENGTH))
        if len(desired_name) > MAX_VALUE_LENGTH: errors.append(_("Regel {index}: gewenste patiëntnaam is langer dan {limit} tekens.", index=index, limit=MAX_VALUE_LENGTH))
        key = patient_id.casefold()
        if key in merged:
            duplicates += 1; existing = merged[key]
            for field, value in (("desired_patient_id", desired_id), ("desired_patient_name", desired_name)):
                if value and existing[field] and existing[field] != value:
                    errors.append(_("Patiëntnummer {patient_id} komt meerdere keren voor met verschillende gewenste waarden.", patient_id=patient_id))
                elif value: existing[field] = value
            continue
        merged[key] = {"patient_id": patient_id, "desired_patient_id": desired_id, "desired_patient_name": desired_name}; order.append(key)
    if errors: raise ValueError(" ".join(dict.fromkeys(errors)))
    if not order: raise ValueError(_("De invoer bevat geen patiëntnummers."))
    patients = [merged[key] for key in order]
    problems = pseudonym_problems(patients, require=False)
    if problems: raise ValueError(" ".join(problems))
    notes = [_("{count} dubbele patiëntnummer(s) samengevoegd.", count=duplicates)] if duplicates else []
    return patients, notes


def pseudonym_problems(patients, require=True):
    """Return readable problems: missing (when required), too long or duplicate desired patient numbers."""
    problems = []; seen = {}
    for patient in patients:
        desired = str(patient.get("desired_patient_id") or "").strip()
        name = str(patient.get("desired_patient_name") or "").strip()
        if not desired:
            if require: problems.append(_("Patiëntnummer {patient_id}: gewenst patiëntnummer ontbreekt.", patient_id=patient["patient_id"]))
            continue
        if len(desired) > MAX_VALUE_LENGTH or len(name) > MAX_VALUE_LENGTH:
            problems.append(_("Patiëntnummer {patient_id}: gewenste waarde is langer dan {limit} tekens.", patient_id=patient["patient_id"], limit=MAX_VALUE_LENGTH))
        key = desired.casefold()
        if key in seen and seen[key] != patient["patient_id"]:
            problems.append(_("Gewenst patiëntnummer {desired} is gekozen voor meerdere patiënten.", desired=desired))
        seen.setdefault(key, patient["patient_id"])
    return list(dict.fromkeys(problems))


def normalize_filter(raw):
    """Whitelist the filter tree: AND between groups, OR between the conditions of one group."""
    raw = raw if isinstance(raw, dict) else {}
    groups = []
    for group in (raw.get("groups") or [])[:MAX_GROUPS]:
        conditions = []
        for condition in ((group or {}).get("conditions") or [])[:MAX_CONDITIONS] if isinstance(group, dict) else []:
            if not isinstance(condition, dict): continue
            field = str(condition.get("field", "")); op = str(condition.get("op", ""))
            if field not in FILTER_FIELDS or op not in FILTER_OPERATORS: continue
            conditions.append({"field": field, "op": op, "value": str(condition.get("value", ""))[:500]})
        groups.append({"conditions": conditions})
    result = {"groups": groups}
    for key in ("date_from", "date_to"):
        value = str(raw.get(key) or "").strip()
        result[key] = value if DATE_PATTERN.match(value) else ""
    return result


def _terms(value):
    return [term.strip().casefold() for term in str(value).split(",") if term.strip()]


def _field_values(study, field):
    if field == "modality":
        return [part.strip().casefold() for part in re.split(r"[\\,/ ]+", study.get("modalities") or "") if part.strip()]
    return [str(study.get({"description": "description", "study_id": "study_id", "accession": "accession"}[field]) or "").strip().casefold()]


def condition_matches(study, condition):
    terms = _terms(condition["value"])
    if not terms: return None
    values = _field_values(study, condition["field"]); op = condition["op"]
    if op == "equals": return any(value == term for value in values for term in terms)
    if op == "starts_with": return any(value.startswith(term) for value in values for term in terms)
    found = any(term in value for value in values for term in terms)
    return not found if op == "not_contains" else found


def study_matches(study, tree):
    date = str(study.get("study_date") or "")
    if tree.get("date_from") or tree.get("date_to"):
        if not re.fullmatch(r"\d{8}", date): return False
        iso = f"{date[0:4]}-{date[4:6]}-{date[6:8]}"
        if tree.get("date_from") and iso < tree["date_from"]: return False
        if tree.get("date_to") and iso > tree["date_to"]: return False
    for group in tree.get("groups", []):
        results = [result for result in (condition_matches(study, condition) for condition in group["conditions"]) if result is not None]
        if results and not any(results): return False
    return True


def filter_active(tree):
    return bool(tree.get("date_from") or tree.get("date_to") or any(_terms(c["value"]) for g in tree.get("groups", []) for c in g["conditions"]))


def suggestions(studies, limit=300):
    modalities = sorted({value.upper() for study in studies for value in _field_values(study, "modality")})
    descriptions = [value for value, _count in Counter(str(study.get("description") or "").strip() for study in studies if study.get("description")).most_common(limit)]
    return {"modality": modalities, "description": sorted(descriptions, key=str.casefold)}


def build_listing(patients, studies, tree, page=1, per_page=25, only_matches=False, sort="desc"):
    """Group studies per patient, mark matches and paginate on patients (paste order)."""
    by_patient = {}
    for study in studies:
        item = dict(study); item["matched"] = study_matches(study, tree)
        by_patient.setdefault(int(study["patient_position"]), []).append(item)
    reverse = sort != "asc"
    entries = []
    for patient in patients:
        rows = by_patient.get(int(patient["position"]), [])
        dated = sorted([row for row in rows if row.get("study_date")], key=lambda row: (row["study_date"], row.get("description") or ""), reverse=reverse)
        rows = dated + [row for row in rows if not row.get("study_date")]
        matches = sum(1 for row in rows if row["matched"])
        entries.append({**patient, "studies": rows, "matches": matches})
    active = filter_active(tree)
    visible = [entry for entry in entries if entry["matches"]] if only_matches else entries
    per_page = per_page if per_page in PER_PAGE_CHOICES else 25
    pages = max(1, -(-len(visible) // per_page)); page = min(max(1, int(page)), pages)
    unreviewed_pages = [number for number in range(1, pages + 1) if not all(entry["reviewed"] for entry in visible[(number - 1) * per_page:number * per_page])] if visible else []
    selected = [study for study in studies if study["selected"] and not study["handoff_project_id"]]
    return {
        "patients": visible[(page - 1) * per_page:page * per_page],
        "page": page, "pages": pages, "per_page": per_page,
        "total_patients": len(patients), "visible_patients": len(visible),
        "patients_with_matches": sum(1 for entry in entries if entry["matches"]),
        "matching_studies": sum(entry["matches"] for entry in entries), "total_studies": len(studies),
        "selected_studies": len(selected), "selected_patients": len({study["patient_position"] for study in selected}),
        "handed_off_studies": sum(1 for study in studies if study["handoff_project_id"]),
        "unreviewed_pages": unreviewed_pages, "filter_active": active,
    }


class PlannerWorker:
    """Background C-FIND per pending patient; only metadata, never images."""

    def __init__(self, store, settings_manager, finder=None):
        self.store = store; self.settings_manager = settings_manager; self.finder = finder or find_patient_studies
        self.stop_event = threading.Event(); self.thread = None

    def start(self):
        self.store.reset_planner_orphans()
        self.thread = threading.Thread(target=self.run, name="planner-worker", daemon=True); self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread: self.thread.join(timeout=10)

    def run(self):
        while not self.stop_event.is_set():
            try:
                if not self.process_next(): self.stop_event.wait(2)
            except Exception:
                log.exception("planner_worker_error"); self.stop_event.wait(5)

    def process_next(self):
        claimed = self.store.claim_planner_patient()
        if not claimed: return False
        plan_id, position, patient_id = claimed
        settings = self.settings_manager.snapshot(public=True)
        retry_delay = max(0.0, float(settings.get("cfind_retry_delay_seconds", 5)))
        last_error = None; found = None
        for attempt in range(3):
            try:
                found = self.finder(settings, patient_id); break
            except Exception as exc:
                last_error = exc; log.warning("planner_cfind_retry plan_id=%s position=%s attempt=%s error=%s", plan_id, position, attempt + 1, exc)
                if attempt < 2 and self.stop_event.wait(retry_delay): return True
        if found is None:
            self.store.save_planner_result(plan_id, position, "error", _("Ophalen mislukt: {error}", error=last_error), [])
        elif not found:
            self.store.save_planner_result(plan_id, position, "empty", _("Geen onderzoeken gevonden."), [])
        else:
            self.store.save_planner_result(plan_id, position, "done", "", found)
        delay = max(0.0, float(settings.get("planner_query_delay_seconds", 0.5)))
        if delay: self.stop_event.wait(delay)
        return True


def _export_date(raw):
    raw = str(raw or "")
    if re.fullmatch(r"\d{8}", raw):
        try: return datetime.date(int(raw[:4]), int(raw[4:6]), int(raw[6:8]))
        except ValueError: pass
    return raw


def export_rows(patients, studies, columns):
    """Rows for the Excel export: selected (or already handed-off) studies only.

    Patients keep their paste order; studies within a patient go oldest first.
    Returns ``(headers, types, rows, patient_count)``.
    """
    columns = [key for key in EXPORT_COLUMNS if key in set(columns)]
    if not columns: raise ValueError(_("Kies minimaal één kolom."))
    by_position = {p["position"]: p for p in patients}
    chosen = [s for s in studies if (s["selected"] or s["handoff_project_id"]) and s["patient_position"] in by_position]
    chosen.sort(key=lambda s: (s["patient_position"], s["study_date"] or "99999999", s["study_uid"]))
    rows = []
    for study in chosen:
        patient = by_position[study["patient_position"]]
        desired_id = patient["desired_patient_id"] or ""
        values = {
            "patient_id": patient["patient_id"], "desired_patient_id": desired_id,
            "desired_patient_name": patient["desired_patient_name"] or desired_id,
            "study_date": _export_date(study["study_date"]),
            "modality": ", ".join(part.strip() for part in re.split(r"[\\,/ ]+", str(study["modalities"] or "")) if part.strip()),
            "description": study["description"], "study_id": study["study_id"], "accession": study["accession"],
            "study_uid": study["study_uid"], "series_count": study["series_count"], "instance_count": study["instance_count"],
            "batch_project": study["handoff_project_name"] or "",
        }
        rows.append([values[key] for key in columns])
    headers = [translate(EXPORT_COLUMNS[key][0]) for key in columns]
    types = [EXPORT_COLUMNS[key][1] for key in columns]
    return headers, types, rows, len({s["patient_position"] for s in chosen})
