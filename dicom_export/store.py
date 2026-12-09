import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import password_hash, password_matches
from .i18n import _


def utc_now(): return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ExportStore:
    def __init__(self, path):
        self.path = Path(path); self.path.parent.mkdir(parents=True, exist_ok=True); self.initialize()

    @contextmanager
    def connect(self):
        con = sqlite3.connect(self.path, timeout=15); con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=15000")
        try:
            yield con;con.commit()
        except Exception:
            con.rollback();raise
        finally:con.close()

    def initialize(self):
        with self.connect() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript("""
            CREATE TABLE IF NOT EXISTS export_jobs (
              id TEXT PRIMARY KEY, owner TEXT NOT NULL, client_ip TEXT NOT NULL,
              created_utc TEXT NOT NULL, started_utc TEXT, finished_utc TEXT,
              status TEXT NOT NULL, progress INTEGER NOT NULL DEFAULT 0,
              study_ids_json TEXT NOT NULL, selection_json TEXT NOT NULL,
              options_json TEXT NOT NULL, settings_json TEXT NOT NULL,
              result_path TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
              received_count INTEGER NOT NULL DEFAULT 0, exported_count INTEGER NOT NULL DEFAULT 0,
              filtered_count INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_jobs_owner_created ON export_jobs(owner, created_utc DESC);
            CREATE TABLE IF NOT EXISTS audit_log (
              id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL, owner TEXT NOT NULL,
              client_ip TEXT NOT NULL, event_utc TEXT NOT NULL, event_type TEXT NOT NULL,
              study_ids_json TEXT NOT NULL, details_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_audit_event ON audit_log(event_utc DESC);
            CREATE TABLE IF NOT EXISTS users (
              username TEXT PRIMARY KEY COLLATE NOCASE,
              password_hash TEXT NOT NULL,
              display_name TEXT NOT NULL,
              is_admin INTEGER NOT NULL DEFAULT 0,
              must_change_password INTEGER NOT NULL DEFAULT 1,
              enabled INTEGER NOT NULL DEFAULT 1,
              created_utc TEXT NOT NULL,
              last_login_utc TEXT
            );
            CREATE TABLE IF NOT EXISTS batch_projects (
              id TEXT PRIMARY KEY, name TEXT NOT NULL, owner TEXT NOT NULL,
              created_utc TEXT NOT NULL, updated_utc TEXT NOT NULL,
              query_mode TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
              output_path TEXT NOT NULL DEFAULT '', last_job_id TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_batch_projects_created ON batch_projects(created_utc DESC);
            CREATE TABLE IF NOT EXISTS batch_project_items (
              id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL,
              position INTEGER NOT NULL, payload_json TEXT NOT NULL,
              status TEXT NOT NULL DEFAULT 'queued', message TEXT NOT NULL DEFAULT '',
              object_count INTEGER NOT NULL DEFAULT 0, output_path TEXT NOT NULL DEFAULT '',
              FOREIGN KEY(project_id) REFERENCES batch_projects(id) ON DELETE CASCADE,
              UNIQUE(project_id,position)
            );
            """)
            columns={row[1] for row in con.execute("PRAGMA table_info(export_jobs)")}
            if "dismissed" not in columns:con.execute("ALTER TABLE export_jobs ADD COLUMN dismissed INTEGER NOT NULL DEFAULT 0")
            if "job_type" not in columns:
                con.execute("ALTER TABLE export_jobs ADD COLUMN job_type TEXT NOT NULL DEFAULT 'single'")
                con.execute("UPDATE export_jobs SET job_type='batch' WHERE options_json LIKE '%\"batch\": true%'")
            user_columns={row[1] for row in con.execute("PRAGMA table_info(users)")}
            if "auth_source" not in user_columns:con.execute("ALTER TABLE users ADD COLUMN auth_source TEXT NOT NULL DEFAULT 'local'")
            if "groups_json" not in user_columns:con.execute("ALTER TABLE users ADD COLUMN groups_json TEXT NOT NULL DEFAULT '[]'")
            if "single_export_access" not in user_columns:con.execute("ALTER TABLE users ADD COLUMN single_export_access INTEGER NOT NULL DEFAULT 1")
            if "batch_export_access" not in user_columns:con.execute("ALTER TABLE users ADD COLUMN batch_export_access INTEGER NOT NULL DEFAULT 0")
            if "batch_export_denied" not in user_columns:con.execute("ALTER TABLE users ADD COLUMN batch_export_denied INTEGER NOT NULL DEFAULT 0")
            if "raw_export_access" not in user_columns:con.execute("ALTER TABLE users ADD COLUMN raw_export_access INTEGER NOT NULL DEFAULT 0")
            project_columns={row[1] for row in con.execute("PRAGMA table_info(batch_projects)")}
            if "export_profile_id" not in project_columns:con.execute("ALTER TABLE batch_projects ADD COLUMN export_profile_id TEXT NOT NULL DEFAULT ''")
            if "export_profile_name" not in project_columns:con.execute("ALTER TABLE batch_projects ADD COLUMN export_profile_name TEXT NOT NULL DEFAULT ''")
            if "export_profile_version" not in project_columns:con.execute("ALTER TABLE batch_projects ADD COLUMN export_profile_version INTEGER NOT NULL DEFAULT 0")
            if "raw_export" not in project_columns:con.execute("ALTER TABLE batch_projects ADD COLUMN raw_export INTEGER NOT NULL DEFAULT 0")
            item_columns={row[1] for row in con.execute("PRAGMA table_info(batch_project_items)")}
            if "detail_json" not in item_columns:con.execute("ALTER TABLE batch_project_items ADD COLUMN detail_json TEXT NOT NULL DEFAULT '{}'")

    def ensure_bootstrap_user(self, password=None):
        with self.connect() as con:
            if con.execute("SELECT 1 FROM users LIMIT 1").fetchone() or password is None:
                return False
            con.execute("INSERT INTO users(username,password_hash,display_name,is_admin,must_change_password,enabled,created_utc) VALUES(?,?,?,?,?,?,?)",
                        ("beheer",password_hash(password),"Beheerder",1,0,1,utc_now()))
        return True

    def has_users(self):
        with self.connect() as con:
            return bool(con.execute("SELECT 1 FROM users LIMIT 1").fetchone())

    def authenticate_user(self, username, password):
        with self.connect() as con: row=con.execute("SELECT * FROM users WHERE username=? AND enabled=1",(username,)).fetchone()
        if not row or not password_matches(password,row["password_hash"]): return None
        with self.connect() as con: con.execute("UPDATE users SET last_login_utc=? WHERE username=?",(utc_now(),row["username"]))
        return {key:row[key] for key in ("username","display_name","is_admin","must_change_password")}

    def change_password(self, username, password):
        with self.connect() as con:
            changed=con.execute("UPDATE users SET password_hash=?,must_change_password=0 WHERE username=? AND enabled=1",(password_hash(password),username)).rowcount
        return bool(changed)

    def create_user(self, username, password, display_name, is_admin=False):
        with self.connect() as con:
            con.execute("INSERT INTO users(username,password_hash,display_name,is_admin,must_change_password,enabled,created_utc,auth_source,groups_json,single_export_access,batch_export_access,batch_export_denied) VALUES(?,?,?,?,0,1,?,'local','[]',1,?,0)",
                        (username,password_hash(password),display_name,int(bool(is_admin)),utc_now(),int(bool(is_admin))))

    def update_local_user(self, username, display_name, is_admin, enabled, password=None, single_export_access=True, batch_export_access=False, batch_export_denied=False, raw_export_access=False):
        with self.connect() as con:
            row=con.execute("SELECT username,auth_source,is_admin,enabled FROM users WHERE username=?",(username,)).fetchone()
            if not row or row["auth_source"]!="local":return False
            active_admins=con.execute("SELECT COUNT(*) FROM users WHERE auth_source='local' AND is_admin=1 AND enabled=1").fetchone()[0]
            if row["is_admin"] and row["enabled"] and active_admins<=1 and (not is_admin or not enabled):
                raise ValueError(_("Het laatste actieve lokale beheeraccount kan niet worden uitgeschakeld of gedegradeerd."))
            values=[display_name,int(bool(is_admin)),int(bool(enabled))];sql="UPDATE users SET display_name=?,is_admin=?,enabled=?"
            if password is not None:sql+=",password_hash=?,must_change_password=0";values.append(password_hash(password))
            sql+=",single_export_access=?,batch_export_access=?,batch_export_denied=?,raw_export_access=? WHERE username=?";values.extend([int(bool(single_export_access)),int(bool(batch_export_access)),int(bool(batch_export_denied)),int(bool(raw_export_access)),username]);con.execute(sql,values)
        return True

    def delete_local_user(self,username):
        with self.connect() as con:
            row=con.execute("SELECT auth_source,is_admin,enabled FROM users WHERE username=?",(username,)).fetchone()
            if not row:return False
            if row["auth_source"]!="local":raise ValueError(_("AD-gebruikers kunnen niet lokaal worden verwijderd."))
            if row["is_admin"] and row["enabled"]:
                active_admins=con.execute("SELECT COUNT(*) FROM users WHERE auth_source='local' AND is_admin=1 AND enabled=1").fetchone()[0]
                if active_admins<=1:raise ValueError(_("Het laatste actieve lokale beheeraccount kan niet worden verwijderd."))
            con.execute("DELETE FROM users WHERE username=?",(username,))
        return True

    def list_users(self):
        with self.connect() as con: rows=con.execute("SELECT username,display_name,is_admin,must_change_password,enabled,created_utc,last_login_utc,auth_source,groups_json,single_export_access,batch_export_access,batch_export_denied,raw_export_access FROM users ORDER BY username").fetchall()
        result=[]
        for row in rows:
            item=dict(row);item["groups"]=json.loads(item.pop("groups_json") or "[]");result.append(item)
        return result

    def record_ad_login(self, username, display_name, is_admin, groups):
        now=utc_now();groups_json=json.dumps(sorted(set(groups),key=str.casefold),ensure_ascii=False)
        with self.connect() as con:
            con.execute("""INSERT INTO users(username,password_hash,display_name,is_admin,must_change_password,enabled,created_utc,last_login_utc,auth_source,groups_json)
                VALUES(?,?,?,?,0,1,?,?, 'ldap',?)
                ON CONFLICT(username) DO UPDATE SET display_name=excluded.display_name,is_admin=excluded.is_admin,
                enabled=1,last_login_utc=excluded.last_login_utc,auth_source='ldap',groups_json=excluded.groups_json""",
                (username,"!AD!",display_name,int(bool(is_admin)),now,now,groups_json))

    def list_known_ad_groups(self):
        with self.connect() as con:rows=con.execute("SELECT groups_json FROM users WHERE auth_source='ldap'").fetchall()
        groups=set()
        for row in rows:
            try:groups.update(str(value) for value in json.loads(row["groups_json"]) if str(value).strip())
            except (ValueError,TypeError):pass
        return sorted(groups,key=str.casefold)

    def get_user_access(self, username):
        with self.connect() as con:
            row=con.execute("SELECT single_export_access,batch_export_access,batch_export_denied,raw_export_access FROM users WHERE username=? AND enabled=1",(username,)).fetchone()
        return dict(row) if row else {"single_export_access":True,"batch_export_access":False,"batch_export_denied":False,"raw_export_access":False}

    def update_user_access(self,username,single_export_access=True,batch_export_access=False,batch_export_denied=False,raw_export_access=False):
        with self.connect() as con:return bool(con.execute("UPDATE users SET single_export_access=?,batch_export_access=?,batch_export_denied=?,raw_export_access=? WHERE username=?",(int(bool(single_export_access)),int(bool(batch_export_access)),int(bool(batch_export_denied)),int(bool(raw_export_access)),username)).rowcount)

    def create_job(self, job):
        with self.connect() as con:
            con.execute("""INSERT INTO export_jobs
            (id,owner,client_ip,created_utc,status,study_ids_json,selection_json,options_json,settings_json,job_type)
            VALUES(?,?,?,?,?,?,?,?,?,?)""", (job["id"],job["owner"],job["client_ip"],utc_now(),"queued",
            json.dumps(job["study_ids"]),json.dumps(job["selection"]),json.dumps(job["options"]),json.dumps(job["settings"]),"batch" if job["options"].get("batch") else "single"))
        self.audit(job["id"], job["owner"], job["client_ip"], "QUEUED", job["study_ids"], {})

    def create_batch_project(self, project_id, name, owner, query_mode, rows, job_id, export_profile=None, raw_export=False):
        now=utc_now()
        with self.connect() as con:
            profile=export_profile or {}
            con.execute("INSERT INTO batch_projects(id,name,owner,created_utc,updated_utc,query_mode,status,last_job_id,export_profile_id,export_profile_name,export_profile_version,raw_export) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",(project_id,name,owner,now,now,query_mode,"queued",job_id,profile.get("id",""),profile.get("name","Onbewerkt exporteren" if raw_export else ""),int(profile.get("version",0)),int(bool(raw_export))))
            con.executemany("INSERT INTO batch_project_items(project_id,position,payload_json,status) VALUES(?,?,?,'queued')",[(project_id,index,json.dumps(row)) for index,row in enumerate(rows,1)])

    def update_batch_project(self, project_id, status=None, output_path=None, job_id=None):
        values={"updated_utc":utc_now()}
        if status is not None:values["status"]=status
        if output_path is not None:values["output_path"]=str(output_path)
        if job_id is not None:values["last_job_id"]=job_id
        with self.connect() as con:con.execute(f"UPDATE batch_projects SET {','.join(key+'=?' for key in values)} WHERE id=?",(*values.values(),project_id))

    def set_batch_project_export_profile(self,project_id,profile=None,raw_export=False):
        profile=profile or {}
        with self.connect() as con:con.execute("UPDATE batch_projects SET export_profile_id=?,export_profile_name=?,export_profile_version=?,raw_export=?,updated_utc=? WHERE id=?",(profile.get("id",""),profile.get("name","Onbewerkt exporteren" if raw_export else ""),int(profile.get("version",0)),int(bool(raw_export)),utc_now(),project_id))

    def update_batch_item(self, project_id, position, status, message="", object_count=0, output_path="", detail=None):
        with self.connect() as con:
            con.execute("UPDATE batch_project_items SET status=?,message=?,object_count=?,output_path=?,detail_json=? WHERE project_id=? AND position=?",(status,message,int(object_count),str(output_path),json.dumps(detail or {},ensure_ascii=False),project_id,int(position)))

    def update_batch_item_query(self, project_id, position, query_value):
        with self.connect() as con:
            row=con.execute("SELECT payload_json FROM batch_project_items WHERE project_id=? AND position=?",(project_id,int(position))).fetchone()
            if not row:return None
            payload=json.loads(row["payload_json"]);old=str(payload.get("query_value") or payload.get("exam_id",""))
            payload.pop("exam_id",None);payload["query_value"]=query_value
            con.execute("UPDATE batch_project_items SET payload_json=?,status='error',message=?,object_count=0,output_path='',detail_json='{}' WHERE project_id=? AND position=?",(json.dumps(payload),_("Onderzoeksnummer gecorrigeerd (was {old}), nog niet opnieuw uitgevoerd.",old=old),project_id,int(position)))
            con.execute("UPDATE batch_projects SET updated_utc=? WHERE id=?",(utc_now(),project_id))
        return old

    def list_batch_projects(self):
        with self.connect() as con:
            projects=con.execute("SELECT * FROM batch_projects ORDER BY created_utc DESC").fetchall()
            items=con.execute("SELECT * FROM batch_project_items ORDER BY project_id,position").fetchall()
        grouped={}
        for row in items:
            item=dict(row);item["payload"]=json.loads(item.pop("payload_json"));item["detail"]=json.loads(item.pop("detail_json") or "{}");grouped.setdefault(item["project_id"],[]).append(item)
        return [{**dict(row),"items":grouped.get(row["id"],[])} for row in projects]

    def get_batch_project(self, project_id):
        return next((item for item in self.list_batch_projects() if item["id"]==project_id),None)

    def delete_batch_project(self, project_id):
        with self.connect() as con:
            con.execute("DELETE FROM batch_project_items WHERE project_id=?",(project_id,));return con.execute("DELETE FROM batch_projects WHERE id=?",(project_id,)).rowcount

    def audit(self, job_id, owner, client_ip, event_type, study_ids, details):
        with self.connect() as con:
            con.execute("INSERT INTO audit_log(job_id,owner,client_ip,event_utc,event_type,study_ids_json,details_json) VALUES(?,?,?,?,?,?,?)",
                        (job_id,owner,client_ip,utc_now(),event_type,json.dumps(study_ids),json.dumps(details)))

    def update_job(self, job_id, **values):
        if not values: return
        allowed={"status","progress","started_utc","finished_utc","result_path","error","received_count","exported_count","filtered_count"}
        clean={k:v for k,v in values.items() if k in allowed}
        with self.connect() as con:
            con.execute(f"UPDATE export_jobs SET {','.join(k+'=?' for k in clean)} WHERE id=?", (*clean.values(),job_id))

    def redact_job(self, job_id, viewer=False, delivery="zip"):
        """Remove transient task payload while retaining non-PHI status counters."""
        with self.connect() as con:
            con.execute("""UPDATE export_jobs
                SET selection_json='[]', options_json=?, settings_json='{}', result_path=''
                WHERE id=?""",(json.dumps({"viewer":bool(viewer),"delivery":delivery}),job_id))

    def claim_next(self, batch_runnable=True):
        with self.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            row=con.execute("""SELECT * FROM export_jobs
                WHERE (job_type='single' AND status='queued')
                   OR (job_type='batch' AND (status='queued'
                       OR (?=1 AND status IN ('paused_for_single','waiting_schedule','waiting_disk'))))
                ORDER BY CASE WHEN job_type='single' THEN 0 ELSE 1 END, created_utc LIMIT 1""",(int(bool(batch_runnable)),)).fetchone()
            if row: con.execute("UPDATE export_jobs SET status='starting',started_utc=? WHERE id=?",(utc_now(),row["id"]))
        return self.decode(row) if row else None

    def has_waiting_single(self):
        with self.connect() as con:return bool(con.execute("SELECT 1 FROM export_jobs WHERE job_type='single' AND status='queued' LIMIT 1").fetchone())

    def pause_batch(self,job_id,project_id,item_position=None):
        with self.connect() as con:
            con.execute("UPDATE export_jobs SET status='paused_for_single',error=? WHERE id=? AND job_type='batch'",(_("Gepauzeerd voor enkele export."),job_id))
            if project_id:con.execute("UPDATE batch_projects SET status='paused_for_single',updated_utc=? WHERE id=?",(utc_now(),project_id))
            if project_id and item_position is not None:con.execute("UPDATE batch_project_items SET status='queued',message=? WHERE project_id=? AND position=?",(_("Wacht op hervatting"),project_id,int(item_position)))

    def wait_batch(self,job_id,project_id,status,message,item_position=None):
        if status not in {"waiting_schedule","waiting_disk"}:raise ValueError(_("Ongeldige batchwachtstatus."))
        with self.connect() as con:
            con.execute("UPDATE export_jobs SET status=?,error=? WHERE id=? AND job_type='batch'",(status,message,job_id))
            if project_id:con.execute("UPDATE batch_projects SET status=?,updated_utc=? WHERE id=?",(status,utc_now(),project_id))
            if project_id and item_position is not None:con.execute("UPDATE batch_project_items SET status='queued',message=? WHERE project_id=? AND position=?",(message,project_id,int(item_position)))

    def completed_batch_positions(self,project_id):
        if not project_id:return set()
        with self.connect() as con:rows=con.execute("SELECT position FROM batch_project_items WHERE project_id=? AND status IN ('success','error','no_images','filtered_out')",(project_id,)).fetchall()
        return {int(row["position"]) for row in rows}

    def get_job(self, job_id):
        with self.connect() as con: row=con.execute("SELECT * FROM export_jobs WHERE id=?",(job_id,)).fetchone()
        return self.decode(row) if row else None

    def list_jobs(self, owner=None, limit=100, include_dismissed=False):
        with self.connect() as con:
            hidden="" if include_dismissed else " AND dismissed=0"
            if owner: rows=con.execute(f"SELECT * FROM export_jobs WHERE owner=?{hidden} ORDER BY created_utc DESC LIMIT ?",(owner,limit)).fetchall()
            else: rows=con.execute(f"SELECT * FROM export_jobs WHERE 1=1{hidden} ORDER BY created_utc DESC LIMIT ?",(limit,)).fetchall()
        return [self.decode(row) for row in rows]

    def dismiss_job(self,job_id,owner=None):
        query="UPDATE export_jobs SET dismissed=1 WHERE id=? AND status IN ('delivered','failed','cancelled','expired')";params=[job_id]
        if owner:query+=" AND owner=?";params.append(owner)
        with self.connect() as con:return con.execute(query,params).rowcount

    def hide_job(self,job_id,owner):
        with self.connect() as con:return con.execute("UPDATE export_jobs SET dismissed=1 WHERE id=? AND owner=?",(job_id,owner)).rowcount

    def dismiss_terminal(self,owner):
        with self.connect() as con:return con.execute("UPDATE export_jobs SET dismissed=1 WHERE owner=? AND status IN ('delivered','failed','cancelled','expired')",(owner,)).rowcount

    def dismiss_old_terminal(self,owner,minutes=15):
        cutoff=(datetime.now(timezone.utc)-timedelta(minutes=minutes)).isoformat(timespec="seconds")
        with self.connect() as con:return con.execute("UPDATE export_jobs SET dismissed=1 WHERE owner=? AND dismissed=0 AND status IN ('delivered','failed','cancelled','expired') AND finished_utc < ?",(owner,cutoff)).rowcount

    @staticmethod
    def decode(row):
        value=dict(row)
        for key in ("study_ids_json","selection_json","options_json","settings_json"):
            value[key[:-5]]=json.loads(value.pop(key))
        return value

    def list_audit(self, limit=1000,filters=None):
        filters=filters or {};where=[];params=[]
        for field,column in (("owner","owner"),("event_type","event_type")):
            if filters.get(field):where.append(f"{column} LIKE ?");params.append(f"%{filters[field]}%")
        if filters.get("study_id"):where.append("study_ids_json LIKE ?");params.append(f"%{filters['study_id']}%")
        if filters.get("delivery"):where.append("details_json LIKE ?");params.append(f'%"delivery": "{filters["delivery"]}"%')
        if filters.get("viewer") in {"true","false"}:where.append("details_json LIKE ?");params.append(f'%"viewer": {filters["viewer"]}%')
        if filters.get("date_from"):where.append("event_utc >= ?");params.append(filters["date_from"])
        if filters.get("date_to"):where.append("event_utc <= ?");params.append(filters["date_to"]+"T23:59:59+00:00")
        sql="SELECT * FROM audit_log"+(" WHERE "+" AND ".join(where) if where else "")+" ORDER BY event_utc DESC LIMIT ?";params.append(limit)
        with self.connect() as con: rows=con.execute(sql,params).fetchall()
        result=[]
        for row in rows:
            value=dict(row); value["study_ids"]=json.loads(value.pop("study_ids_json")); value["details"]=json.loads(value.pop("details_json")); result.append(value)
        return result

    def cleanup_audit(self, days):
        cutoff=(datetime.now(timezone.utc)-timedelta(days=days)).isoformat(timespec="seconds")
        with self.connect() as con: return con.execute("DELETE FROM audit_log WHERE event_utc < ?",(cutoff,)).rowcount

    def reset_orphans(self):
        with self.connect() as con:
            changed=con.execute("UPDATE export_jobs SET status='queued',started_utc=NULL,error='' WHERE status IN ('starting','retrieving','filtering','anonymizing','packaging','waiting_capacity','paused_for_single')").rowcount
            con.execute("UPDATE batch_projects SET status='queued',updated_utc=? WHERE status IN ('running','paused_for_single')",(utc_now(),))
            con.execute("UPDATE batch_project_items SET status='queued',message=? WHERE status='running'",(_("Herstart na onderbreking"),))
            return changed

    def cleanup_batch_metadata(self,days):
        cutoff=(datetime.now(timezone.utc)-timedelta(days=max(1,int(days)))).isoformat(timespec="seconds")
        with self.connect() as con:
            rows=con.execute("SELECT id,last_job_id FROM batch_projects WHERE updated_utc < ? AND status IN ('delivered','failed')",(cutoff,)).fetchall()
            for row in rows:
                con.execute("DELETE FROM batch_project_items WHERE project_id=?",(row["id"],))
                con.execute("DELETE FROM batch_projects WHERE id=?",(row["id"],))
                con.execute("""UPDATE export_jobs SET dismissed=1,selection_json='[]',options_json='{}',settings_json='{}',result_path=''
                    WHERE id=? OR (job_type='batch' AND json_extract(options_json,'$.project_id')=?)""",(row["last_job_id"],row["id"]))
            return [dict(row) for row in rows]
