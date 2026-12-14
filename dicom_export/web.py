import logging
import json
import csv
import io
import hashlib
import os
import secrets
import shutil
import socket
import ssl
import sqlite3
import re
import time
import sys
import threading
import uuid
from functools import wraps
from pathlib import Path

from flask import abort, g, jsonify, render_template, request, send_file, session, Response, send_from_directory
from werkzeug.utils import secure_filename
from pydicom.datadict import dictionary_description,keyword_dict
from pydicom.tag import Tag

from .dicom import echo, find_series, find_studies, find_studies_by_key
from .batch import parse_rows, write_project_overview
from . import planner as planner_logic
from . import xlsx as xlsx_writer
from .package import export_file_name, sha256
from .i18n import _, current_language, set_default_language
from .store import utc_now
from .ad_auth import authenticate_ad
from .config import ExportProfileVersionConflict, valid_local_password
from .resources import snapshot as resource_snapshot


TERMINAL={"ready","downloaded","delivered","failed","cancelled","expired"};login_attempts={}
BATCH_ERROR_STATUSES={"error","no_images","filtered_out"}
log=logging.getLogger(__name__)


def register_routes(app):
    settings=app.extensions["dicom_settings"];store=app.extensions["dicom_store"]

    def identity(): return session.get("username")

    def client_ip():return request.remote_addr or ""

    @app.after_request
    def privacy_headers(response):
        if request.path.startswith("/api/") or request.path.startswith("/settings") or request.path.startswith("/help") or request.path in {"/","/audit","/manage/exports","/manage/users"}:
            response.headers["Cache-Control"]="no-store, max-age=0"
            response.headers["Pragma"]="no-cache"
        response.headers.setdefault("X-Content-Type-Options","nosniff")
        response.headers.setdefault("Referrer-Policy","no-referrer")
        if request.is_secure:response.headers.setdefault("Strict-Transport-Security","max-age=31536000")
        request_id=getattr(g,"request_id","unknown")
        response.headers.setdefault("X-Request-ID",request_id)
        duration_ms=round((time.perf_counter()-getattr(g,"request_started",time.perf_counter()))*1000,1)
        log.info("request_complete request_id=%s method=%s path=%s status=%s duration_ms=%s client_ip=%s scheme=%s secure=%s identity=%s",
            request_id,request.method,request.path,response.status_code,duration_ms,client_ip(),request.scheme,request.is_secure,identity() or "anonymous")
        return response

    @app.before_request
    def require_identity_and_csrf():
        g.request_started=time.perf_counter();g.request_id=secrets.token_hex(6)
        if "csrf" not in session:session["csrf"]=secrets.token_urlsafe(32)
        user=identity()
        log.info("request_start request_id=%s method=%s path=%s remote_addr=%s client_ip=%s scheme=%s secure=%s identity=%s",
            g.request_id,request.method,request.path,request.remote_addr,client_ip(),request.scheme,request.is_secure,user or "anonymous")
        if request.method in {"POST","PUT","PATCH","DELETE"} and not secrets.compare_digest(request.headers.get("X-CSRF-Token",request.form.get("csrf", "")),session["csrf"]):
            log.warning("csrf_rejected request_id=%s method=%s path=%s identity=%s token_present=%s",g.request_id,request.method,request.path,user,bool(request.headers.get("X-CSRF-Token") or request.form.get("csrf")))
            if request.path.startswith("/api/"):return jsonify(error=_("CSRF-validatie mislukt. Vernieuw de pagina en probeer opnieuw.")),403
            abort(403)
        public=request.path in {"/login","/api/login","/i18n.js","/api/language"} or request.path.startswith(("/static/","/branding/"))
        if not user and not public:return render_template("login.html",csrf=session["csrf"]),401
        if user and session.get("must_change_password") and request.path not in {"/change-password","/api/change-password","/api/logout"} and not request.path.startswith("/static/"):
            return render_template("change_password.html",csrf=session["csrf"],user=user)

    @app.get("/login")
    def login_page():
        if identity(): return render_template("change_password.html",csrf=session["csrf"],user=identity()) if session.get("must_change_password") else ("",302,{"Location":"/"})
        return render_template("login.html",csrf=session["csrf"])

    @app.post("/api/login")
    def login():
        payload=request.get_json(silent=True) or {};username=str(payload.get("username","")).strip();key=client_ip();now=time.time()
        attempts=[item for item in login_attempts.get(key,[]) if item>now-300]
        if len(attempts)>=5:
            log.warning("login_rate_limited client_ip=%s username=%s",key,username);return jsonify(error=_("Te veel pogingen; probeer over vijf minuten opnieuw.")),429
        password=str(payload.get("password",""));user=None;denied=False
        if settings.snapshot().get("ldap_enabled") and (not app.testing or app.config.get("LDAP_AUTH_TESTING")):
            try:
                result=authenticate_ad(app.config["BASE_DIR"],settings.snapshot(),username,password)
                denied=bool(result and result.get("denied"));user=None if denied else result
            except Exception as exc:log.exception("ad_login_error client_ip=%s username=%s error_type=%s",key,username,type(exc).__name__)
        # Het lokale noodaccount moet beschikbaar blijven wanneer AD werkt maar
        # de gebruiker geen toegangsgroep heeft. Een denied AD-resultaat mag de
        # onafhankelijke lokale fallback dus niet blokkeren.
        if not user:user=store.authenticate_user(username,password)
        if app.testing and not user and not denied:user=store.authenticate_user(username,password)
        if not user:
            attempts.append(now);login_attempts[key]=attempts;log.warning("login_failed client_ip=%s username=%s group_denied=%s",key,username,denied);return jsonify(error=_("Aanmelden mislukt of uw AD-groep heeft geen toegang.")),401
        if user.get("auth_source")=="ldap":store.record_ad_login(user["username"],user["display_name"],user["is_admin"],user.get("groups",[]))
        session.clear();session["csrf"]=secrets.token_urlsafe(32);session["username"]=user["username"];session["display_name"]=user["display_name"];session["is_admin"]=bool(user["is_admin"]);session["must_change_password"]=bool(user["must_change_password"]);session["auth_source"]=user.get("auth_source","local");session["groups"]=user.get("groups",[])
        store.audit("LOGIN",user["username"],key,"LOGIN_SUCCEEDED",[],{"auth_source":session["auth_source"],"is_admin":bool(user["is_admin"])})
        log.info("login_succeeded client_ip=%s username=%s must_change=%s secure=%s",key,user["username"],bool(user["must_change_password"]),request.is_secure)
        return jsonify(ok=True,must_change_password=bool(user["must_change_password"]),csrf=session["csrf"])

    @app.get("/change-password")
    def change_password_page():return render_template("change_password.html",csrf=session["csrf"],user=identity())

    @app.post("/api/change-password")
    def change_password():
        password=str((request.get_json(silent=True) or {}).get("password",""))
        if not valid_local_password(password):
            return jsonify(error=_("Gebruik minimaal 12 tekens met hoofdletter, kleine letter en cijfer.")),400
        if session.get("auth_source")!="local":return jsonify(error=_("Wijzig uw AD-wachtwoord via de normale Windows-voorziening.")),400
        store.change_password(identity(),password);session["must_change_password"]=False
        log.info("password_changed client_ip=%s username=%s",client_ip(),identity());return jsonify(ok=True)

    @app.post("/api/logout")
    def logout():
        username=identity();session.clear();log.info("logout client_ip=%s username=%s",client_ip(),username);return jsonify(ok=True)

    def admin_required(fn):
        @wraps(fn)
        def wrapped(*args,**kwargs):
            if not session.get("is_admin"):
                log.warning("admin_required_rejected path=%s method=%s identity=%s auth_source=%s session_admin=%s",request.path,request.method,identity() or "anonymous",session.get("auth_source",""),session.get("is_admin",False))
                abort(403)
            return fn(*args,**kwargs)
        return wrapped

    def batch_allowed():
        if session.get("is_admin"): return True
        cfg=settings.snapshot(); user=identity() or ""
        access=store.get_user_access(user)
        if access.get("batch_export_denied"): return False
        if access.get("batch_export_access"): return True
        if user.casefold() in {str(x).casefold() for x in cfg.get("batch_denied_users",[])}: return False
        allowed_users={str(x).casefold() for x in cfg.get("batch_allowed_users",[])}
        allowed_groups={str(x).casefold() for x in cfg.get("batch_allowed_groups",[])}
        return user.casefold() in allowed_users or bool(allowed_groups & {str(x).casefold() for x in session.get("groups",[])})

    def raw_export_allowed():
        if session.get("is_admin"):return True
        cfg=settings.snapshot();access=store.get_user_access(identity() or "")
        allowed_groups={str(x).casefold() for x in cfg.get("raw_export_allowed_groups",[])}
        return bool(access.get("raw_export_access")) or bool(allowed_groups & {str(x).casefold() for x in session.get("groups",[])})

    def planner_shared_allowed():
        if session.get("is_admin"):return True
        cfg=settings.snapshot();access=store.get_user_access(identity() or "")
        allowed_groups={str(x).casefold() for x in cfg.get("planner_shared_groups",[])}
        return bool(access.get("planner_shared_access")) or bool(allowed_groups & {str(x).casefold() for x in session.get("groups",[])})

    def planner_access(plan):
        return bool(plan) and (plan["owner"].casefold()==(identity() or "").casefold() or planner_shared_allowed())

    def accessible_planner(plan_id):
        if not batch_allowed():abort(403)
        plan=store.get_planner(plan_id)
        if not plan:abort(404)
        if not planner_access(plan):abort(403)
        return plan

    @app.context_processor
    def navigation_context():
        return {"nav_user":identity(),"nav_admin":bool(session.get("is_admin")),"nav_batch":bool(identity()) and batch_allowed()}

    def selected_export_profile(profile_id=None,use_default=False):
        cfg=settings.snapshot(public=True);chosen_id=cfg.get("default_export_profile_id") if use_default else str(profile_id or "")
        profile=next((item for item in cfg.get("export_profiles",[]) if item.get("id")==chosen_id),None)
        if not profile:return None,cfg,{}
        cfg["profile"]=profile["profile"];cfg["filters"]=profile["filters"]
        metadata={"id":profile["id"],"name":profile["name"],"version":profile["version"]}
        return profile,cfg,metadata

    def owned_job(job_id):
        job=store.get_job(job_id)
        if not job:abort(404)
        if job["owner"].casefold()!=identity().casefold():abort(403)
        return job

    @app.get("/")
    def index():return render_template("index.html",user=identity(),csrf=session["csrf"],admin=bool(session.get("is_admin")),batch_access=batch_allowed())

    def localized(name):
        """help.html -> help.en.html when that translation exists for the current language."""
        stem,dot,ext=name.rpartition(".");candidate=f"{stem}.{current_language()}.{ext}"
        return candidate if (Path(app.template_folder if Path(app.template_folder).is_absolute() else Path(app.root_path)/app.template_folder)/candidate).is_file() else name

    @app.get("/help")
    def help_page():return render_template(localized("help.html"),user=identity(),csrf=session["csrf"],admin=bool(session.get("is_admin")),batch_access=batch_allowed())

    @app.get("/help/admin")
    @admin_required
    def admin_help_page():return render_template(localized("help_admin.html"),user=identity(),csrf=session["csrf"],admin=True)

    @app.get("/batch")
    def batch_page():
        if not batch_allowed(): abort(403)
        planner_id=str(request.args.get("planner","")).strip()
        if planner_id:accessible_planner(planner_id)
        return render_template("batch.html",user=identity(),csrf=session["csrf"],admin=bool(session.get("is_admin")),direct_query_key=settings.snapshot().get("batch_query_key","StudyID"),raw_export_access=raw_export_allowed(),planner_id=planner_id)

    @app.get("/api/export-profiles/options")
    def export_profile_options():
        if not batch_allowed():abort(403)
        cfg=settings.snapshot(public=True)
        return jsonify(profiles=[{"id":p["id"],"name":p["name"],"version":p["version"]} for p in cfg.get("export_profiles",[])],raw_export_access=raw_export_allowed())

    @app.get("/batch/projects")
    def batch_projects_page():
        if not batch_allowed(): abort(403)
        return render_template("batch_projects.html",user=identity(),csrf=session["csrf"],admin=bool(session.get("is_admin")))

    @app.post("/api/batch/jobs")
    def create_batch_job():
        if not batch_allowed(): abort(403)
        payload=request.get_json(silent=True) or {}
        project=str(payload.get("project_name","")).strip()
        direct_key=settings.snapshot().get("batch_query_key","StudyID");query_mode=str(payload.get("query_mode") or direct_key)
        planner_id=str(payload.get("planner_id") or "").strip();plan=accessible_planner(planner_id) if planner_id else None
        if plan and query_mode!="StudyInstanceUID":return jsonify(error=_("Een planneroverdracht moet op StudyInstanceUID zoeken.")),400
        if query_mode not in {"PatientID",direct_key} and not (plan and query_mode=="StudyInstanceUID"):return jsonify(error=_("Deze zoekmethode is niet door beheer toegestaan.")),400
        roles=payload.get("column_roles",[])
        if not isinstance(roles,list):return jsonify(error=_("De kolomindeling is ongeldig.")),400
        if any(role=="unselected" for role in roles):return jsonify(error=_("Selecteer voor iedere kolom een kolomtype of verwijder de kolom.")),400
        selected=[str(role) for role in roles if role not in {"ignore","skip"}]
        if len(selected)!=len(set(selected)):return jsonify(error=_("Elke kolombetekenis mag maar één keer worden gekozen.")),400
        expected="study_uid_current" if plan else "study_current" if direct_key=="StudyID" else "accession_current"
        if query_mode!="PatientID" and roles and expected not in roles:return jsonify(error=_("De verplichte huidige zoekkolom ontbreekt.")),400
        if query_mode=="PatientID":
            rows=payload.get("rows",[])
            if not isinstance(rows,list) or not rows:return jsonify(error=_("Voer minimaal één patiëntnummer in.")),400
            clean=[]
            for index,row in enumerate(rows,1):
                selection=row.get("selection",[]) if isinstance(row,dict) else []
                patient_id=str(row.get("query_value","")).strip() if isinstance(row,dict) else ""
                new_id=str(row.get("new_patient_id","")).strip() if isinstance(row,dict) else "";new_name=str(row.get("new_patient_name","")).strip() if isinstance(row,dict) else ""
                if not patient_id or not new_id or not new_name or not isinstance(selection,list) or not selection:return jsonify(error=_("Patiënt {index} is nog niet volledig geselecteerd.", index=index)),400
                if any(not item.get("study_uid") or not item.get("series_uid") for item in selection):return jsonify(error=_("Patiënt {index} bevat een ongeldige seriesselectie.", index=index)),400
                clean.append({"query_key":"PatientID","query_value":patient_id,"new_patient_id":new_id,"new_patient_name":new_name,"mapping":{"InstitutionName":{"desired":"ANONYMIZED"}},"selection":selection})
            rows=clean
        else:
            try: rows=parse_rows(payload.get("rows"),project,query_mode if plan else direct_key)
            except ValueError as exc: return jsonify(error=str(exc)),400
        if plan:
            problem=planner_handoff_problem(planner_id,rows)
            if problem:return jsonify(error=problem),409
        if not project:return jsonify(error=_("Een projectnaam is verplicht.")),400
        raw_export=bool(payload.get("raw_export"))
        if raw_export and not raw_export_allowed():abort(403)
        profile,snapshot,profile_meta=selected_export_profile(payload.get("export_profile_id"),use_default="export_profile_id" not in payload) if not raw_export else (None,settings.snapshot(public=True),{})
        if not raw_export and not profile:return jsonify(error=_("Kies een geldig exportprofiel.")),400
        job_id=str(uuid.uuid4());project_id=str(uuid.uuid4())
        options={"batch":True,"project_id":project_id,"query_mode":query_mode,"project_name":project,"rows":rows,"viewer":False,"delivery":"folder","raw_export":raw_export,"export_profile":profile_meta}
        job={"id":job_id,"owner":identity(),"client_ip":client_ip(),"study_ids":[],"selection":[],"options":options,"settings":snapshot}
        store.create_job(job);store.create_batch_project(project_id,project,identity(),query_mode,rows,job_id,profile_meta,raw_export)
        store.audit(job_id,identity(),client_ip(),"RAW_BATCH_QUEUED" if raw_export else "BATCH_PROFILE_SELECTED",[],{"project_id":project_id,"export_profile":profile_meta})
        if plan:
            store.mark_planner_handoff(planner_id,[row["query_value"] for row in rows],project_id,project,identity())
            store.audit("BATCH_PLANNER",identity(),client_ip(),"PLANNER_HANDOFF",[],{"plan_id":planner_id,"project_id":project_id,"studies":len(rows),"patients":len({row["new_patient_id"].casefold() for row in rows})})
        return jsonify(id=job_id,project_id=project_id,status="queued"),201

    @app.get("/api/batch/projects")
    def batch_projects():
        if not batch_allowed():abort(403)
        projects=store.list_batch_projects()
        for project in projects:
            project["can_manage"]=bool(session.get("is_admin")) or project["owner"].casefold()==identity().casefold()
            for item in project["items"]:
                payload=item.pop("payload",None) or {}
                if project["can_manage"] and item["status"] in BATCH_ERROR_STATUSES and not payload.get("selection") and payload.get("query_key")!="StudyInstanceUID":
                    item["query_value"]=str(payload.get("query_value") or payload.get("exam_id",""))
        return jsonify(projects=projects)

    @app.post("/api/batch/projects/<project_id>/items/<int:position>/query")
    def correct_batch_item_query(project_id,position):
        if not batch_allowed():abort(403)
        project=store.get_batch_project(project_id)
        if not project:abort(404)
        if not session.get("is_admin") and project["owner"].casefold()!=identity().casefold():abort(403)
        if project["status"]!="failed":return jsonify(error=_("Het onderzoeksnummer is alleen aan te passen bij een project dat is afgerond met fouten (niet tijdens de verwerking en niet na het accepteren van fouten).")),409
        item=next((entry for entry in project["items"] if int(entry["position"])==position),None)
        if not item:abort(404)
        if item["status"] not in BATCH_ERROR_STATUSES:return jsonify(error=_("Alleen regels met een fout kunnen worden gecorrigeerd.")),409
        if (item.get("payload") or {}).get("selection"):return jsonify(error=_("Deze regel is handmatig geselecteerd en heeft geen onderzoeksnummer.")),400
        if (item.get("payload") or {}).get("query_key")=="StudyInstanceUID":return jsonify(error=_("Deze regel komt uit de Batch planner en heeft geen onderzoeksnummer om te corrigeren.")),400
        value=str((request.get_json(silent=True) or {}).get("query_value","")).strip()
        if not value:return jsonify(error=_("Vul een onderzoeksnummer in.")),400
        if len(value)>16:return jsonify(error=_("Het onderzoeksnummer mag maximaal 16 tekens lang zijn.")),400
        old=store.update_batch_item_query(project_id,position,value)
        store.audit("BATCH_PROJECT",identity(),client_ip(),"BATCH_ITEM_QUERY_CORRECTED",[value],{"project_id":project_id,"position":position,"old":old,"new":value})
        return jsonify(ok=True)

    @app.post("/api/batch/projects/<project_id>/retry")
    def retry_batch_project(project_id):
        if not batch_allowed():abort(403)
        project=store.get_batch_project(project_id)
        if not project:abort(404)
        if not session.get("is_admin") and project["owner"].casefold()!=identity().casefold():abort(403)
        payload=request.get_json(silent=True) or {};only_errors=bool(payload.get("only_errors"))
        reuse_profile=only_errors and "export_profile_id" not in payload and "raw_export" not in payload
        raw_export=bool(project["raw_export"]) if reuse_profile else bool(payload.get("raw_export"))
        if raw_export and not raw_export_allowed():abort(403)
        profile,snapshot,profile_meta=selected_export_profile(project["export_profile_id"] if reuse_profile else payload.get("export_profile_id")) if not raw_export else (None,settings.snapshot(public=True),{})
        if reuse_profile and not raw_export:
            if not profile:return jsonify(error=_("Het oorspronkelijke exportprofiel van dit project bestaat niet meer. Gebruik Opnieuw uitvoeren en kies een profiel.")),400
            if int(profile["version"])!=int(project["export_profile_version"]):return jsonify(error=_("Het exportprofiel is sinds deze export gewijzigd (versie {old} → {new}). Gebruik Opnieuw uitvoeren om het hele project met de nieuwe versie te verwerken.", old=project['export_profile_version'], new=profile['version'])),409
        if not raw_export and not profile:return jsonify(error=_("Kies voor opnieuw uitvoeren een geldig exportprofiel.")),400
        selected_items=[item for item in project["items"] if not only_errors or item["status"] in {"error","no_images","filtered_out"}]
        rows=[item["payload"] for item in project["items"]];job_id=str(uuid.uuid4())
        job={"id":job_id,"owner":identity(),"client_ip":client_ip(),"study_ids":[],"selection":[],"options":{"batch":True,"project_id":project_id,"query_mode":project["query_mode"],"project_name":project["name"],"rows":rows,"viewer":False,"delivery":"folder","raw_export":raw_export,"export_profile":profile_meta},"settings":snapshot}
        for item in selected_items:store.update_batch_item(project_id,item["position"],"queued")
        store.create_job(job);store.update_batch_project(project_id,"queued",job_id=job_id);store.set_batch_project_export_profile(project_id,profile_meta,raw_export);return jsonify(id=job_id,status="queued"),201

    @app.post("/api/batch/projects/<project_id>/accept-errors")
    def accept_batch_errors(project_id):
        if not batch_allowed():abort(403)
        project=store.get_batch_project(project_id)
        if not project:abort(404)
        if not session.get("is_admin") and project["owner"].casefold()!=identity().casefold():abort(403)
        if not any(item["status"] in {"error","no_images","filtered_out"} for item in project["items"]):return jsonify(error=_("Dit project bevat geen fouten.")),409
        output=Path(project["output_path"]);write_project_overview(output,project["items"])
        store.update_batch_project(project_id,"delivered",output);store.audit("BATCH_PROJECT",identity(),client_ip(),"BATCH_ERRORS_ACCEPTED",[],{"project_id":project_id})
        return jsonify(ok=True)

    @app.delete("/api/batch/projects/<project_id>")
    def delete_batch_project(project_id):
        if not batch_allowed():abort(403)
        project=store.get_batch_project(project_id)
        if not project:abort(404)
        if not session.get("is_admin") and project["owner"].casefold()!=identity().casefold():abort(403)
        store.delete_batch_project(project_id);store.audit("BATCH_PROJECT",identity(),client_ip(),"BATCH_PROJECT_METADATA_DELETED",[],{"project_id":project_id});return jsonify(ok=True)

    # --- Batch planner -------------------------------------------------
    def planner_rows(payload):
        rows=payload.get("rows")
        if not isinstance(rows,list) or len(rows)>20000:raise ValueError(_("Plak minimaal één en maximaal 20.000 regels."))
        return planner_logic.parse_patient_rows(rows)

    def planner_pending_studies(plan_id):
        patients={p["position"]:p for p in store.planner_patients(plan_id)}
        studies=[s for s in store.planner_studies(plan_id) if s["selected"] and not s["handoff_project_id"]]
        studies.sort(key=lambda s:(s["patient_position"],s["study_date"] or "99999999",s["study_uid"]))
        return patients,studies

    def planner_pseudonym_problems(plan_id):
        patients,studies=planner_pending_studies(plan_id)
        needed=[patients[position] for position in sorted({s["patient_position"] for s in studies})]
        problems=planner_logic.pseudonym_problems(needed)
        problems+=[p for p in planner_logic.pseudonym_problems(list(patients.values()),require=False) if p not in problems]
        return problems,patients,studies

    def planner_handoff_problem(plan_id,rows):
        problems,patients,studies=planner_pseudonym_problems(plan_id)
        if problems:return _("De pseudonimisering in de Batch planner is nog niet compleet: {problems}", problems=" ".join(problems[:5]))
        by_uid={s["study_uid"]:patients[s["patient_position"]] for s in studies}
        for index,row in enumerate(rows,1):
            patient=by_uid.get(row["query_value"])
            if not patient:return _("Batchregel {index} is geen geselecteerd en nog niet overgedragen onderzoek uit deze planning.", index=index)
            if row["new_patient_id"]!=patient["desired_patient_id"] or row["new_patient_name"]!=(patient["desired_patient_name"] or patient["desired_patient_id"]):
                return _("Batchregel {index}: het gewenste patiëntnummer of de naam wijkt af van de Batch planner. Pas pseudonummers aan in de planner.", index=index)
        if len({row["query_value"] for row in rows})!=len(rows):return _("Een onderzoek komt meerdere keren voor in de overdracht.")
        return ""

    def planner_summary(plan):
        info=next((item for item in store.list_planners() if item["id"]==plan["id"]),{})
        return {**{key:plan[key] for key in ("id","name","owner","created_utc","updated_utc","updated_by")},"filter":plan["filter"],"view":plan["view"],
                "patient_counts":info.get("patient_counts",{}),"patients":info.get("patients",0),"querying":info.get("querying",0),
                "can_delete":bool(session.get("is_admin")) or plan["owner"].casefold()==identity().casefold()}

    @app.get("/batch/planner")
    def planner_list_page():
        if not batch_allowed():abort(403)
        return render_template("batch_planner_list.html",user=identity(),csrf=session["csrf"],admin=bool(session.get("is_admin")))

    @app.get("/batch/planner/<plan_id>")
    def planner_page(plan_id):
        plan=accessible_planner(plan_id)
        return render_template("batch_planner.html",user=identity(),csrf=session["csrf"],admin=bool(session.get("is_admin")),plan_id=plan["id"],plan_name=plan["name"],per_page_choices=planner_logic.PER_PAGE_CHOICES,filter_fields=planner_logic.translated(planner_logic.FILTER_FIELDS),filter_operators=planner_logic.translated(planner_logic.FILTER_OPERATORS),export_columns=planner_logic.export_column_choices())

    @app.get("/api/planner/plans")
    def planner_list():
        if not batch_allowed():abort(403)
        plans=[plan for plan in store.list_planners() if planner_access(plan)]
        for plan in plans:plan["can_delete"]=bool(session.get("is_admin")) or plan["owner"].casefold()==identity().casefold()
        return jsonify(plans=plans,shared=planner_shared_allowed())

    @app.post("/api/planner/plans")
    def planner_create():
        if not batch_allowed():abort(403)
        payload=request.get_json(silent=True) or {};name=str(payload.get("name","")).strip()
        if not name or len(name)>100:return jsonify(error=_("Geef de planning een naam van maximaal 100 tekens.")),400
        try:patients,notes=planner_rows(payload)
        except ValueError as exc:return jsonify(error=str(exc)),400
        plan_id=str(uuid.uuid4());store.create_planner(plan_id,name,identity(),patients)
        store.audit("BATCH_PLANNER",identity(),client_ip(),"PLANNER_CREATED",[],{"plan_id":plan_id,"patients":len(patients)})
        return jsonify(id=plan_id,patients=len(patients),notes=notes),201

    @app.get("/api/planner/plans/<plan_id>")
    def planner_detail(plan_id):
        return jsonify(plan=planner_summary(accessible_planner(plan_id)))

    @app.delete("/api/planner/plans/<plan_id>")
    def planner_delete(plan_id):
        plan=accessible_planner(plan_id)
        if not session.get("is_admin") and plan["owner"].casefold()!=identity().casefold():return jsonify(error=_("Alleen de eigenaar of beheer kan een planning verwijderen.")),403
        store.delete_planner(plan_id);store.audit("BATCH_PLANNER",identity(),client_ip(),"PLANNER_DELETED",[],{"plan_id":plan_id});return jsonify(ok=True)

    @app.post("/api/planner/plans/<plan_id>/patients")
    def planner_add_patients(plan_id):
        accessible_planner(plan_id)
        try:patients,notes=planner_rows(request.get_json(silent=True) or {})
        except ValueError as exc:return jsonify(error=str(exc)),400
        existing=store.planner_patients(plan_id);known={p["patient_id"].casefold():p for p in existing}
        merged=[{**known.get(p["patient_id"].casefold(),{}),**{k:v for k,v in p.items() if v}} for p in patients]
        merged_keys={p["patient_id"].casefold() for p in merged}
        problems=planner_logic.pseudonym_problems(merged+[p for p in existing if p["patient_id"].casefold() not in merged_keys],require=False)
        if problems:return jsonify(error=" ".join(problems)),400
        added,updated=store.add_planner_patients(plan_id,patients,identity())
        store.audit("BATCH_PLANNER",identity(),client_ip(),"PLANNER_PATIENTS_ADDED",[],{"plan_id":plan_id,"added":added,"updated":updated})
        return jsonify(added=added,updated=updated,notes=notes)

    @app.post("/api/planner/plans/<plan_id>/retry")
    def planner_retry(plan_id):
        accessible_planner(plan_id);return jsonify(retried=store.retry_planner_patients(plan_id,identity()))

    @app.post("/api/planner/plans/<plan_id>/listing")
    def planner_listing(plan_id):
        plan=accessible_planner(plan_id);payload=request.get_json(silent=True) or {}
        tree=planner_logic.normalize_filter(payload["filter"]) if "filter" in payload else planner_logic.normalize_filter(plan["filter"])
        view=plan["view"] if not isinstance(payload.get("view"),dict) else payload["view"]
        try:per_page=int(view.get("per_page",25))
        except (TypeError,ValueError):per_page=25
        view={"per_page":per_page if per_page in planner_logic.PER_PAGE_CHOICES else 25,"only_matches":bool(view.get("only_matches")),"only_match_studies":bool(view.get("only_match_studies")),"sort":"asc" if view.get("sort")=="asc" else "desc"}
        if payload.get("save",True) is not False and (tree!=planner_logic.normalize_filter(plan["filter"]) or view!=plan["view"]):store.save_planner_view(plan_id,tree,view,identity())
        studies=store.planner_studies(plan_id);patients=store.planner_patients(plan_id)
        try:page=int(payload.get("page",1))
        except (TypeError,ValueError):page=1
        listing=planner_logic.build_listing(patients,studies,tree,page,view["per_page"],view["only_matches"],view["sort"])
        return jsonify(listing=listing,filter=tree,view=view,suggestions=planner_logic.suggestions(studies),plan=planner_summary(store.get_planner(plan_id)))

    @app.post("/api/planner/plans/<plan_id>/selection")
    def planner_selection(plan_id):
        accessible_planner(plan_id);payload=request.get_json(silent=True) or {}
        uids=payload.get("uids",[]);positions=payload.get("review_positions",[])
        if not isinstance(uids,list) or not isinstance(positions,list) or len(uids)>10000 or len(positions)>max(planner_logic.PER_PAGE_CHOICES):
            return jsonify(error=_("Selecteren kan alleen per pagina.")),400
        changed=store.set_planner_selection(plan_id,[str(uid) for uid in uids],bool(payload.get("selected")),identity()) if uids else 0
        try:reviewed=store.set_planner_reviewed(plan_id,[int(p) for p in positions],identity()) if positions else 0
        except (TypeError,ValueError):return jsonify(error=_("Ongeldige pagina.")),400
        return jsonify(changed=changed,reviewed=reviewed)

    @app.post("/api/planner/plans/<plan_id>/reviewed")
    def planner_reviewed(plan_id):
        accessible_planner(plan_id);payload=request.get_json(silent=True) or {};positions=payload.get("positions",[])
        if not isinstance(positions,list) or len(positions)>max(planner_logic.PER_PAGE_CHOICES):return jsonify(error=_("Markeren kan alleen per pagina.")),400
        try:changed=store.set_planner_reviewed(plan_id,[int(p) for p in positions],identity(),payload.get("reviewed",True) is not False)
        except (TypeError,ValueError):return jsonify(error=_("Ongeldige pagina.")),400
        return jsonify(changed=changed)

    @app.get("/api/planner/plans/<plan_id>/export.xlsx")
    def planner_export(plan_id):
        plan=accessible_planner(plan_id)
        requested=[c.strip() for c in str(request.args.get("columns","")).split(",") if c.strip()]
        try:headers,types,rows,patient_count=planner_logic.export_rows(store.planner_patients(plan_id),store.planner_studies(plan_id),requested)
        except ValueError as error:return jsonify(error=str(error)),400
        if not rows:return jsonify(error=_("Selecteer eerst onderzoeken; er is nog niets geselecteerd.")),409
        columns=[key for key in planner_logic.EXPORT_COLUMNS if key in set(requested)]
        store.audit("BATCH_PLANNER",identity(),client_ip(),"PLANNER_EXPORTED",[],{"plan_id":plan_id,"studies":len(rows),"patients":patient_count,"columns":columns})
        safe=re.sub(r"[^A-Za-z0-9._-]+","_",plan["name"]).strip("._-") or _("planning")
        filename=f"{safe[:60]}-{_('selectie')}-{time.strftime('%Y%m%d')}.xlsx"
        data=xlsx_writer.build_xlsx(_("Selectie"),headers,rows,types)
        return Response(data,mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",headers={"Content-Disposition":f'attachment; filename="{filename}"',"Cache-Control":"no-store"})

    @app.get("/api/planner/plans/<plan_id>/pseudonyms")
    def planner_pseudonyms(plan_id):
        accessible_planner(plan_id);patients={p["position"]:p for p in store.planner_patients(plan_id)};counts={};locked=set()
        for study in store.planner_studies(plan_id):
            if study["handoff_project_id"]:locked.add(study["patient_position"])
            if study["selected"] or study["handoff_project_id"]:counts[study["patient_position"]]=counts.get(study["patient_position"],0)+1
        rows=[{"position":position,"patient_id":patients[position]["patient_id"],"desired_patient_id":patients[position]["desired_patient_id"],"desired_patient_name":patients[position]["desired_patient_name"],"studies":counts[position],"locked":position in locked} for position in sorted(counts)]
        problems,_patients,_studies=planner_pseudonym_problems(plan_id)
        return jsonify(patients=rows,problems=problems)

    @app.put("/api/planner/plans/<plan_id>/pseudonyms")
    def planner_save_pseudonyms(plan_id):
        accessible_planner(plan_id);entries=(request.get_json(silent=True) or {}).get("entries",[])
        if not isinstance(entries,list) or len(entries)>20000:return jsonify(error=_("Ongeldige invoer.")),400
        patients={p["patient_id"].casefold():p for p in store.planner_patients(plan_id)}
        locked={s["patient_position"] for s in store.planner_studies(plan_id) if s["handoff_project_id"]}
        errors=[];changes={}
        for index,entry in enumerate(entries,1):
            if not isinstance(entry,dict):return jsonify(error=_("Regel {index} is ongeldig.", index=index)),400
            patient_id=str(entry.get("patient_id","")).strip();patient=patients.get(patient_id.casefold())
            if not patient:errors.append(_("Patiëntnummer {patient_id} staat niet in deze planning.", patient_id=patient_id or _("(leeg)")));continue
            desired=str(entry.get("desired_patient_id","")).strip();name=str(entry.get("desired_patient_name","")).strip()
            if (desired,name)==(patient["desired_patient_id"],patient["desired_patient_name"]):continue
            if patient["position"] in locked:errors.append(_("Patiëntnummer {patient_id} is al (deels) overgedragen; het pseudonummer ligt vast.", patient_id=patient_id));continue
            if len(desired)>planner_logic.MAX_VALUE_LENGTH or len(name)>planner_logic.MAX_VALUE_LENGTH:errors.append(_("Patiëntnummer {patient_id}: waarde langer dan {limit} tekens.", patient_id=patient_id, limit=planner_logic.MAX_VALUE_LENGTH));continue
            changes[patient["position"]]=(desired,name);patient.update(desired_patient_id=desired,desired_patient_name=name)
        errors+=planner_logic.pseudonym_problems(list(patients.values()),require=False)
        if errors:return jsonify(error=" ".join(dict.fromkeys(errors))),400
        if changes:store.save_planner_pseudonyms(plan_id,changes,identity());store.audit("BATCH_PLANNER",identity(),client_ip(),"PLANNER_PSEUDONYMS_SAVED",[],{"plan_id":plan_id,"patients":len(changes)})
        problems,_patients,_studies=planner_pseudonym_problems(plan_id)
        return jsonify(saved=len(changes),problems=problems)

    @app.get("/api/planner/plans/<plan_id>/handoff")
    def planner_handoff(plan_id):
        plan=accessible_planner(plan_id);problems,patients,studies=planner_pseudonym_problems(plan_id)
        if not studies:return jsonify(error=_("Er zijn geen geselecteerde onderzoeken die nog niet zijn overgedragen.")),409
        if problems:return jsonify(error=_("Vul eerst de pseudonimisering in: {problems}", problems=" ".join(problems[:5])),problems=problems),409
        rows=[]
        for study in studies:
            patient=patients[study["patient_position"]]
            rows.append({"study_uid":study["study_uid"],"study_date":study["study_date"],"description":study["description"],"modalities":study["modalities"],"patient_id":patient["patient_id"],"desired_patient_id":patient["desired_patient_id"],"desired_patient_name":patient["desired_patient_name"] or patient["desired_patient_id"]})
        return jsonify(name=plan["name"],rows=rows)

    @app.get("/settings")
    def settings_page():
        return render_template("settings.html",user=identity(),csrf=session["csrf"],admin=bool(session.get("is_admin")),auth_source=session.get("auth_source","local"))

    @app.get("/settings/branding")
    @admin_required
    def branding_settings_page():
        return render_template("settings_web.html", user=identity(), csrf=session["csrf"], admin=True)

    @app.get("/settings/export-profiles")
    @admin_required
    def export_profiles_page():return render_template("export_profiles.html",user=identity(),csrf=session["csrf"],admin=True)

    @app.get("/settings/export-profiles/<profile_id>")
    @admin_required
    def export_profile_editor_page(profile_id):
        if not settings.get_export_profile(profile_id):abort(404)
        return render_template("export_profile_editor.html",user=identity(),csrf=session["csrf"],admin=True,profile_id=profile_id)

    @app.get("/settings/profile")
    @admin_required
    def profile_page():
        profile_id=request.args.get("export_profile_id") or settings.snapshot().get("default_export_profile_id")
        return "",302,{"Location":f"/settings/export-profiles/{profile_id}?tab=anonymization"}

    @app.get("/settings/filters")
    @admin_required
    def filters_page():
        profile_id=request.args.get("export_profile_id") or settings.snapshot().get("default_export_profile_id")
        return "",302,{"Location":f"/settings/export-profiles/{profile_id}?tab=filters"}

    @app.get("/manage/users")
    def manage_users_page():return "",302,{"Location":"/settings"}

    @app.get("/settings/ldap")
    def ldap_settings_page():return render_template("settings_ldap.html",user=identity(),csrf=session["csrf"],admin=bool(session.get("is_admin")))

    @app.get("/settings/dicom")
    def dicom_settings_page():return render_template("settings_dicom.html",user=identity(),csrf=session["csrf"],admin=bool(session.get("is_admin")))

    @app.get("/settings/resources")
    def resource_settings_page():return render_template("settings_resources.html",user=identity(),csrf=session["csrf"],admin=bool(session.get("is_admin")))

    @app.get("/settings/batch")
    def batch_settings_page():return render_template("settings_batch.html",user=identity(),csrf=session["csrf"],admin=bool(session.get("is_admin")))

    @app.get("/settings/viewer")
    def viewer_settings_page():return render_template("settings_viewer.html",user=identity(),csrf=session["csrf"],admin=bool(session.get("is_admin")))

    @app.get("/audit")
    def audit_page():
        return render_template("audit.html",user=identity(),csrf=session["csrf"],admin=bool(session.get("is_admin")))

    @app.get("/manage/exports")
    def manage_exports_page():
        return render_template("exports_admin.html",user=identity(),csrf=session["csrf"],admin=bool(session.get("is_admin")))

    @app.get("/api/users")
    @admin_required
    def users():return jsonify(users=store.list_users())

    @app.get("/api/users/ad-groups")
    @admin_required
    def known_ad_groups():return jsonify(groups=store.list_known_ad_groups())

    @app.post("/api/users/local-password")
    @admin_required
    def change_local_admin_password():
        password=str((request.get_json(silent=True) or {}).get("password",""))
        if not valid_local_password(password):
            return jsonify(error=_("Gebruik minimaal 12 tekens met hoofdletter, kleine letter en cijfer.")),400
        if not store.change_password("beheer",password):return jsonify(error=_("De lokale gebruiker beheer bestaat niet of is uitgeschakeld.")),404
        store.audit("USER",identity(),client_ip(),"LOCAL_ADMIN_PASSWORD_CHANGED",[],{"target":"beheer"})
        log.info("local_admin_password_changed actor=%s client_ip=%s",identity(),client_ip());return jsonify(ok=True)

    @app.post("/api/users")
    @admin_required
    def create_user():
        payload=request.get_json(silent=True) or {};username=str(payload.get("username","")).strip();display=str(payload.get("display_name","")).strip();password=str(payload.get("temporary_password",""))
        if not username or len(username)>64 or not display:return jsonify(error=_("Gebruikersnaam en weergavenaam zijn verplicht.")),400
        if not valid_local_password(password):return jsonify(error=_("Gebruik minimaal 12 tekens met hoofdletter, kleine letter en cijfer.")),400
        try:
            store.create_user(username,password,display,bool(payload.get("is_admin")))
            store.update_local_user(username,display,bool(payload.get("is_admin")),True,None,bool(payload.get("single_export_access",True)),bool(payload.get("batch_export_access",False)),bool(payload.get("batch_export_denied",False)),bool(payload.get("raw_export_access",False)),bool(payload.get("planner_shared_access",False)))
        except sqlite3.IntegrityError:return jsonify(error=_("Deze gebruikersnaam bestaat al.")),409
        store.audit("USER",identity(),client_ip(),"LOCAL_USER_CREATED",[],{"target":username,"is_admin":bool(payload.get("is_admin"))})
        log.info("local_user_created actor=%s username=%s admin=%s",identity(),username,bool(payload.get("is_admin")));return jsonify(ok=True),201

    @app.put("/api/users/<username>")
    @admin_required
    def update_local_user(username):
        payload=request.get_json(silent=True) or {};display=str(payload.get("display_name","")).strip();password=str(payload.get("password", ""))
        if not display:return jsonify(error=_("De weergavenaam is verplicht.")),400
        if password and not valid_local_password(password):
            return jsonify(error=_("Gebruik minimaal 12 tekens met hoofdletter, kleine letter en cijfer.")),400
        try:changed=store.update_local_user(username,display,bool(payload.get("is_admin")),bool(payload.get("enabled")),password or None,bool(payload.get("single_export_access",True)),bool(payload.get("batch_export_access",False)),bool(payload.get("batch_export_denied",False)),bool(payload.get("raw_export_access",False)),bool(payload.get("planner_shared_access",False)))
        except ValueError as exc:return jsonify(error=str(exc)),409
        if not changed:return jsonify(error=_("Deze lokale gebruiker bestaat niet.")),404
        store.audit("USER",identity(),client_ip(),"LOCAL_USER_UPDATED",[],{"target":username,"is_admin":bool(payload.get("is_admin")),"enabled":bool(payload.get("enabled")),"password_changed":bool(password)})
        log.info("local_user_updated actor=%s username=%s",identity(),username);return jsonify(ok=True)

    @app.delete("/api/users/<username>")
    @admin_required
    def delete_local_user(username):
        if username.casefold()==(identity() or "").casefold():return jsonify(error=_("U kunt uw eigen aangemelde account niet verwijderen.")),409
        try:changed=store.delete_local_user(username)
        except ValueError as exc:return jsonify(error=str(exc)),409
        if not changed:return jsonify(error=_("Deze lokale gebruiker bestaat niet.")),404
        store.audit("USER",identity(),client_ip(),"LOCAL_USER_DELETED",[],{"target":username})
        log.info("local_user_deleted actor=%s username=%s",identity(),username);return jsonify(ok=True)

    @app.put("/api/users/<username>/access")
    @admin_required
    def update_user_access(username):
        payload=request.get_json(silent=True) or {}
        changed=store.update_user_access(username,bool(payload.get("single_export_access",True)),bool(payload.get("batch_export_access",False)),bool(payload.get("batch_export_denied",False)),bool(payload.get("raw_export_access",False)),bool(payload.get("planner_shared_access",False)))
        if not changed:abort(404)
        store.audit("USER",identity(),client_ip(),"USER_ACCESS_UPDATED",[],{"target":username,"raw_export_access":bool(payload.get("raw_export_access",False)),"planner_shared_access":bool(payload.get("planner_shared_access",False))});return jsonify(ok=True)

    @app.post("/api/query/studies")
    def query_studies():
        patient=str((request.get_json(silent=True) or {}).get("patient_id","")).strip()
        if not patient or len(patient)>64:return jsonify(error=_("Vul een geldig patiëntnummer in.")),400
        try:return jsonify(studies=find_studies(settings.snapshot(public=True),patient))
        except Exception as exc:return jsonify(error=str(exc)),502

    @app.post("/api/query/series")
    def query_series():
        uid=str((request.get_json(silent=True) or {}).get("study_uid","")).strip()
        if not uid:return jsonify(error=_("StudyInstanceUID ontbreekt.")),400
        try:return jsonify(series=find_series(settings.snapshot(public=True),uid,app.extensions.get("dicom_receiver"),Path(app.config["DATA_DIR"])/"description-lookups"))
        except Exception as exc:return jsonify(error=str(exc)),502

    @app.get("/api/jobs")
    def jobs():
        store.dismiss_old_terminal(identity(),15)
        items=store.list_jobs(identity(),50)
        for item in items:
            if item["status"] not in TERMINAL|{"ready"}:
                item["status"]="waiting" if item["status"] in {"queued","waiting_capacity"} else "busy";item["error"]=""
        return jsonify(jobs=items)

    @app.post("/api/jobs/dismiss-terminal")
    def dismiss_terminal():return jsonify(dismissed=store.dismiss_terminal(identity()))

    @app.post("/api/jobs")
    def create_job():
        payload=request.get_json(silent=True) or {};selection=payload.get("selection",[]);options=payload.get("options",{})
        if not isinstance(selection,list) or not selection:return jsonify(error=_("Selecteer minimaal één serie.")),400
        study_ids=[str(item.get("study_id","")).strip() for item in selection]
        if any(not value for value in study_ids) or len(set(study_ids))!=len(set(item.get("study_uid") for item in selection)):
            return jsonify(error=_("Elk geselecteerd onderzoek moet één uniek onderzoeksnummer hebben.")),400
        for item in selection:
            if not item.get("study_uid") or not item.get("series_uid"):return jsonify(error=_("Ongeldige seriesselectie.")),400
        for field in ("new_patient_id","new_patient_name"):
            value=str(options.get(field,"")).strip()
            if not value or len(value)>64:return jsonify(error=_("Nieuwe patiënt-ID en patiëntnaam zijn verplicht en maximaal 64 tekens.")),400
            options[field]=value
        options["viewer"]=bool(options.get("viewer"));options["delivery"]="zip"
        profile,snapshot,profile_meta=selected_export_profile(use_default=True)
        if not profile:return jsonify(error=_("Er is geen standaard-exportprofiel ingesteld.")),409
        options["export_profile"]=profile_meta;options["file_name"]=export_file_name(options);job_id=str(uuid.uuid4())
        job={"id":job_id,"owner":identity(),"client_ip":client_ip(),"study_ids":sorted(set(study_ids)),"selection":selection,"options":options,"settings":snapshot}
        store.create_job(job);return jsonify(id=job_id,status="queued",file_name=options["file_name"]),201

    @app.get("/api/jobs/<job_id>")
    def job_status(job_id):return jsonify(job=owned_job(job_id))

    @app.delete("/api/jobs/<job_id>")
    def cancel_job(job_id):
        job=owned_job(job_id)
        if job["status"] in TERMINAL:return jsonify(error=_("Deze export is al afgerond.")),409
        if job["status"]=="queued":
            store.update_job(job_id,status="cancelled",finished_utc=utc_now(),progress=100)
            store.audit(job_id,job["owner"],job["client_ip"],"CANCELLED",job["study_ids"],{})
            store.redact_job(job_id,job["options"].get("viewer",False),job["options"].get("delivery","zip"))
        else:store.update_job(job_id,status="cancel_requested",error=_("Annuleren aangevraagd."))
        store.hide_job(job_id,identity())
        return jsonify(ok=True)

    @app.post("/api/jobs/<job_id>/dismiss")
    def dismiss_job(job_id):
        owned_job(job_id)
        if not store.dismiss_job(job_id,identity()):return jsonify(error=_("Alleen afgeronde meldingen kunnen worden verwijderd.")),409
        return jsonify(ok=True)

    @app.get("/api/jobs/<job_id>/download")
    def job_download(job_id):
        job=owned_job(job_id)
        if job["status"] not in {"ready","downloaded"} or not Path(job["result_path"]).is_file():abort(404)
        result_path=Path(job["result_path"]);retention=int(job["settings"].get("post_download_retention_minutes",5))
        store.update_job(job_id,status="downloaded",finished_utc=utc_now(),progress=100)
        store.audit(job_id,job["owner"],job["client_ip"],"DOWNLOAD_STARTED",job["study_ids"],{"delete_after_minutes":retention})
        log.info("download_started job_id=%s owner=%s delete_after_minutes=%s",job_id,job["owner"],retention)
        return send_file(result_path,as_attachment=True,download_name=result_path.name,conditional=True)

    @app.post("/api/jobs/<job_id>/complete")
    def complete_job(job_id):
        job=owned_job(job_id)
        if job["status"]!="ready":return jsonify(error=_("Deze export kan niet als opgeslagen worden bevestigd.")),409
        jobs_root=(Path(app.config["DATA_DIR"])/"jobs").resolve()
        task_root=(jobs_root/job_id).resolve()
        if task_root.parent!=jobs_root:abort(400)
        shutil.rmtree(task_root,ignore_errors=False)
        store.update_job(job_id,status="delivered",finished_utc=utc_now(),result_path="",error="",progress=100)
        store.audit(job_id,job["owner"],job["client_ip"],"DELIVERED_AND_PURGED",job["study_ids"],{"delivery":job["options"].get("delivery","zip")})
        store.redact_job(job_id,job["options"].get("viewer",False),job["options"].get("delivery","zip"))
        return jsonify(ok=True)

    @app.get("/api/settings")
    @admin_required
    def get_settings():
        current=settings.snapshot(public=True)
        return jsonify(settings=current,server_ip=socket.gethostbyname(socket.gethostname()),web_port=current["web_port"],csrf=session["csrf"])

    @app.post("/api/settings/logo")
    @admin_required
    def upload_logo():
        upload=request.files.get("logo")
        if not upload or not upload.filename:return jsonify(error=_("Kies een PNG- of JPG-logo.")),400
        suffix=Path(secure_filename(upload.filename)).suffix.lower()
        if suffix not in {".png",".jpg",".jpeg"}:return jsonify(error=_("Alleen PNG en JPG zijn toegestaan.")),400
        target=Path(app.config["DATA_DIR"])/"branding";target.mkdir(parents=True,exist_ok=True)
        for old in target.glob("logo.*"):old.unlink(missing_ok=True)
        destination=target/("logo.jpg" if suffix in {".jpg",".jpeg"} else "logo.png");upload.save(destination)
        settings.update({"application_logo":destination.name})
        store.audit("SETTINGS",identity(),client_ip(),"APPLICATION_LOGO_UPDATED",[],{"filename":destination.name})
        return jsonify(ok=True,logo_url="/branding/"+destination.name)

    @app.delete("/api/settings/logo")
    @admin_required
    def delete_logo():
        branding=Path(app.config["DATA_DIR"])/"branding"
        for path in branding.glob("logo.*"):path.unlink(missing_ok=True)
        settings.update({"application_logo":""});store.audit("SETTINGS",identity(),client_ip(),"APPLICATION_LOGO_DELETED",[],{})
        return jsonify(ok=True)

    @app.get("/branding/<filename>")
    def branding_file(filename):
        if filename not in {"logo.png","logo.jpg"}:abort(404)
        return send_from_directory(Path(app.config["DATA_DIR"])/"branding",filename)

    @app.get("/api/settings/dicom-tags")
    @admin_required
    def dicom_tags():
        tags=[]
        for keyword,value in keyword_dict.items():
            tag=Tag(value);formatted=f"({tag.group:04X},{tag.element:04X})"
            tags.append({"keyword":keyword,"tag":formatted,"description":dictionary_description(tag)})
        return jsonify(tags=sorted(tags,key=lambda item:item["keyword"].casefold()))

    @app.get("/api/export-profiles")
    @admin_required
    def list_export_profiles():
        cfg=settings.snapshot(public=True)
        return jsonify(profiles=[{"id":p["id"],"name":p["name"],"version":p["version"],"is_single_export_default":p["id"]==cfg["default_export_profile_id"],"filter_count":len(p["filters"]),"rule_count":sum(len(g.get("rules",[])) for g in p["filters"]),"anonymization_action_count":sum(len(p["profile"].get("actions",{}).get(action,[])) for action in ("update","remove","empty"))} for p in cfg["export_profiles"]])

    @app.get("/api/export-profiles/<profile_id>")
    @admin_required
    def get_export_profile(profile_id):
        item=settings.get_export_profile(profile_id)
        if not item:abort(404)
        return jsonify(profile=item)

    @app.post("/api/export-profiles")
    @admin_required
    def create_export_profile():
        payload=request.get_json(silent=True) or {}
        try:item=settings.create_export_profile(payload.get("name",""),payload.get("source_id"));store.audit("SETTINGS",identity(),client_ip(),"EXPORT_PROFILE_CREATED",[],{"id":item["id"],"name":item["name"]});return jsonify(profile=item),201
        except (ValueError,TypeError) as exc:return jsonify(error=str(exc)),400

    @app.put("/api/export-profiles/<profile_id>")
    @admin_required
    def update_export_profile(profile_id):
        try:item=settings.update_export_profile(profile_id,request.get_json(silent=True) or {});store.audit("SETTINGS",identity(),client_ip(),"EXPORT_PROFILE_UPDATED",[],{"id":item["id"],"name":item["name"],"version":item["version"]});return jsonify(profile=item)
        except KeyError:abort(404)
        except ExportProfileVersionConflict as exc:return jsonify(error=str(exc)),409
        except (ValueError,TypeError) as exc:return jsonify(error=str(exc)),400

    @app.put("/api/export-profiles/<profile_id>/name")
    @admin_required
    def rename_export_profile(profile_id):
        try:
            item=settings.rename_export_profile(profile_id,(request.get_json(silent=True) or {}).get("name",""));store.audit("SETTINGS",identity(),client_ip(),"EXPORT_PROFILE_RENAMED",[],{"id":profile_id,"name":item["name"]});return jsonify(profile=item)
        except KeyError:abort(404)
        except (ValueError,TypeError) as exc:return jsonify(error=str(exc)),400

    @app.put("/api/export-profiles/<profile_id>/default")
    @admin_required
    def default_export_profile(profile_id):
        try:item=settings.set_default_export_profile(profile_id);store.audit("SETTINGS",identity(),client_ip(),"EXPORT_PROFILE_DEFAULT_CHANGED",[],{"id":item["id"],"name":item["name"]});return jsonify(profile=item)
        except KeyError:abort(404)

    @app.delete("/api/export-profiles/<profile_id>")
    @admin_required
    def delete_export_profile(profile_id):
        try:settings.delete_export_profile(profile_id);store.audit("SETTINGS",identity(),client_ip(),"EXPORT_PROFILE_DELETED",[],{"id":profile_id});return jsonify(ok=True)
        except KeyError:abort(404)
        except ValueError as exc:return jsonify(error=str(exc)),409

    @app.put("/api/settings")
    @admin_required
    def put_settings():
        try:
            result=settings.update(request.get_json(silent=True) or {})
            set_default_language(result.get("ui_language","en"))
            store.audit("SETTINGS",identity(),client_ip(),"SETTINGS_UPDATED",[],{"profile_version":result["profile"].get("version")})
            return jsonify(settings=result,restart_required=True)
        except (ValueError,TypeError) as exc:return jsonify(error=str(exc)),400

    @app.post("/api/system/restart")
    @admin_required
    def restart_application():
        if app.testing:return jsonify(ok=True,restarting=False)
        def restart():
            time.sleep(1.25)
            os.execv(sys.executable,[sys.executable,*sys.argv])
        threading.Thread(target=restart,name="application-restart",daemon=True).start()
        return jsonify(ok=True,restarting=True)

    @app.post("/api/settings/restore")
    @admin_required
    def restore_settings():
        try:
            result=settings.restore_previous();store.audit("SETTINGS",identity(),client_ip(),"SETTINGS_RESTORED",[],{"profile_version":result["profile"].get("version")});return jsonify(settings=result)
        except (ValueError,TypeError) as exc:return jsonify(error=str(exc)),400

    @app.post("/api/settings/echo")
    @admin_required
    def settings_echo():
        try:
            values=settings.snapshot(public=True);payload=request.get_json(silent=True) or {}
            for field in ("qr_host","qr_aet","calling_aet"):
                value=str(payload.get(field,values[field])).strip()
                if not value:raise ValueError(_("{field} is verplicht.", field=field))
                if field.endswith("aet"):
                    value=value.upper()
                    if len(value)>16:raise ValueError(_("DICOM AE-titles mogen maximaal 16 tekens bevatten."))
                values[field]=value
            values["qr_port"]=int(payload.get("qr_port",values["qr_port"]))
            if not 1<=values["qr_port"]<=65535:raise ValueError(_("De Q/R-poort moet tussen 1 en 65535 liggen."))
            return jsonify(ok=echo(values))
        except (ValueError,TypeError) as exc:return jsonify(ok=False,error=str(exc)),400
        except Exception as exc:return jsonify(ok=False,error=str(exc)),502

    @app.post("/api/settings/viewer")
    @admin_required
    def upload_viewer():
        file=request.files.get("viewer");version=request.form.get("version","").strip()
        if not file or Path(file.filename).suffix.casefold() not in {".zip",".exe"} or not version:return jsonify(error=_("Kies een portable EXE of ZIP en vul de versie in.")),400
        name=secure_filename(file.filename);directory=app.config["DATA_DIR"]/"viewer";directory.mkdir(parents=True,exist_ok=True);target=directory/name;file.save(target)
        values=settings.snapshot();values.update({"viewer_file":name,"viewer_version":version,"viewer_sha256":sha256(target)})
        settings.update(values);store.audit("VIEWER",identity(),client_ip(),"VIEWER_UPDATED",[],{"version":version,"sha256":values["viewer_sha256"]});return jsonify(ok=True,sha256=values["viewer_sha256"])

    def certificate_details(path):
        path=Path(path) if path else None
        if not path or not path.is_file():return {"installed":False}
        raw=path.read_bytes();fingerprint=hashlib.sha256(raw).hexdigest().upper()
        result={"installed":True,"filename":path.name,"sha256":fingerprint}
        try:
            decoded=ssl._ssl._test_decode_cert(str(path));result.update(subject=dict(x[0] for x in decoded.get("subject",[])).get("commonName",""),expires=decoded.get("notAfter",""))
        except (ValueError,ssl.SSLError):pass
        return result

    @app.get("/api/settings/certificates")
    @admin_required
    def certificates_status():
        cfg=settings.snapshot()
        return jsonify(https_enabled=bool(cfg.get("https_enabled")),https=certificate_details(cfg.get("https_certificate_file")),ldap_ca=certificate_details(cfg.get("ldap_ca_file")))

    @app.post("/api/settings/certificates/https")
    @admin_required
    def upload_https_certificate():
        certificate=request.files.get("certificate");private_key=request.files.get("private_key")
        if not certificate or not private_key:return jsonify(error=_("Kies een PEM-certificaat en de bijbehorende PEM-private sleutel.")),400
        cert_data=certificate.read(5*1024*1024+1);key_data=private_key.read(5*1024*1024+1)
        if len(cert_data)>5*1024*1024 or len(key_data)>5*1024*1024:return jsonify(error=_("Certificaatbestanden mogen maximaal 5 MB zijn.")),400
        directory=Path(app.config["DATA_DIR"])/"certificates";directory.mkdir(parents=True,exist_ok=True);cert_tmp=directory/"https-cert.upload";key_tmp=directory/"https-key.upload"
        cert_tmp.write_bytes(cert_data);key_tmp.write_bytes(key_data)
        try:
            context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(cert_tmp,key_tmp)
        except (ssl.SSLError,OSError) as exc:
            cert_tmp.unlink(missing_ok=True);key_tmp.unlink(missing_ok=True);return jsonify(error=_("Certificaat en private sleutel zijn ongeldig of horen niet bij elkaar: {error}", error=exc)),400
        cert_target=directory/"https-cert.pem";key_target=directory/"https-key.pem";os.replace(cert_tmp,cert_target);os.replace(key_tmp,key_target);os.chmod(key_target,0o600)
        settings.update({"https_certificate_file":str(cert_target),"https_private_key_file":str(key_target)})
        store.audit("CERTIFICATE",identity(),client_ip(),"HTTPS_CERTIFICATE_UPDATED",[],{"sha256":hashlib.sha256(cert_data).hexdigest()});return jsonify(ok=True,certificate=certificate_details(cert_target),restart_required=True)

    @app.post("/api/settings/certificates/ldap-ca")
    @admin_required
    def upload_ldap_ca():
        uploaded=request.files.get("certificate")
        if not uploaded:return jsonify(error=_("Kies een CA-certificaat in PEM-, CER- of CRT-formaat.")),400
        raw=uploaded.read(5*1024*1024+1)
        if len(raw)>5*1024*1024:return jsonify(error=_("Het CA-certificaat mag maximaal 5 MB zijn.")),400
        try:
            if b"-----BEGIN CERTIFICATE-----" in raw:der=ssl.PEM_cert_to_DER_cert(raw.decode("ascii"))
            else:der=raw
            pem=ssl.DER_cert_to_PEM_cert(der).encode("ascii")
            context=ssl.create_default_context();context.load_verify_locations(cadata=pem.decode("ascii"))
        except (ValueError,UnicodeError,ssl.SSLError) as exc:return jsonify(error=_("Ongeldig CA-certificaat: {error}", error=exc)),400
        directory=Path(app.config["DATA_DIR"])/"certificates";directory.mkdir(parents=True,exist_ok=True);target=directory/"ldap-ca.cer";target.write_bytes(der)
        settings.update({"ldap_ca_file":str(target)});store.audit("CERTIFICATE",identity(),client_ip(),"LDAP_CA_UPDATED",[],{"sha256":hashlib.sha256(der).hexdigest()});return jsonify(ok=True,certificate=certificate_details(target))

    @app.get("/api/audit")
    @admin_required
    def audit():
        filters={key:request.args.get(key,"").strip() for key in ("owner","study_id","event_type","date_from","date_to","delivery","viewer")}
        return jsonify(events=store.list_audit(min(int(request.args.get("limit",500)),5000),filters))

    @app.get("/api/audit.csv")
    @admin_required
    def audit_csv():
        filters={key:request.args.get(key,"").strip() for key in ("owner","study_id","event_type","date_from","date_to","delivery","viewer")};events=store.list_audit(5000,filters)
        stream=io.StringIO();writer=csv.writer(stream,delimiter=";");writer.writerow([_("Tijd"),_("Gebruiker"),_("Client-IP"),_("Onderzoeksnummers"),_("Event"),_("Details")])
        for event in events:writer.writerow([event["event_utc"],event["owner"],event["client_ip"],", ".join(event["study_ids"]),event["event_type"],json.dumps(event["details"],ensure_ascii=False)])
        return Response("\ufeff"+stream.getvalue(),mimetype="text/csv",headers={"Content-Disposition":"attachment; filename=audit-dicom-export.csv"})

    @app.get("/api/admin/jobs")
    @admin_required
    def admin_jobs():return jsonify(jobs=store.list_jobs(None,500,include_dismissed=True))

    @app.get("/api/admin/health")
    @admin_required
    def admin_health():return jsonify(health=resource_snapshot(app.config["DATA_DIR"]))
