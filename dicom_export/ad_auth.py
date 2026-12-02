import json
import logging
import subprocess
from pathlib import Path


log = logging.getLogger(__name__)


def authenticate_ad(base_dir, settings, username, password):
    """Authenticate through the proven Windows LDAP helper; never persist credentials."""
    script = Path(base_dir) / "LDAP-AUTH.ps1"
    request = {
        "server": settings["ldap_server"], "port": settings["ldap_port"],
        "tlsMode": settings["ldap_tls_mode"], "verifyCertificate": settings["ldap_verify_certificate"],
        "realm": settings["ldap_realm"], "searchBase": settings["ldap_search_base"],
        "username": username, "password": password,
        "caCertificatePath": settings.get("ldap_ca_file", ""),
    }
    startup = None
    flags = 0
    if hasattr(subprocess, "STARTUPINFO"):
        startup = subprocess.STARTUPINFO();startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    process = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        input=json.dumps(request, ensure_ascii=False).encode("utf-8"), capture_output=True, timeout=40,
        startupinfo=startup, creationflags=flags,
    )
    output = process.stdout.decode("utf-8-sig",errors="replace").strip()
    try:
        result = json.loads(output)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"LDAP-helper gaf geen geldig resultaat (exit={process.returncode}).") from exc
    if not result.get("ok"):
        raise RuntimeError(f"LDAP-helper: {result.get('errorType','onbekend')} - {result.get('error','aanmelden mislukt')}")
    group_names = {str(value).strip().casefold() for value in result.get("groupNames", []) if str(value).strip()}
    group_dns = {str(value).strip().casefold() for value in result.get("groupDns", []) if str(value).strip()}

    def aliases(value):
        text=str(value or "").strip().casefold()
        if not text:return set()
        result={text}
        if "\\" in text:result.add(text.rsplit("\\",1)[-1])
        if text.startswith("cn="):
            result.add(text[3:].split(",",1)[0].strip())
        return result

    def member_of(group):
        wanted=aliases(group)
        available=set().union(*(aliases(value) for value in result.get("groupNames",[])),*(aliases(value) for value in result.get("groupDns",[])))
        return bool(wanted & available)

    admin_group = settings.get("ldap_admin_group", "DICOM-EXPORT-BEHEER")
    is_admin = member_of(admin_group)
    allowed = settings.get("ldap_allowed_groups", [])
    permitted = is_admin or any(member_of(group) for group in allowed)
    log.info("ad_authorization username=%s configured_admin_group=%s direct_groups=%s total_groups=%s permitted=%s admin=%s",
             result.get("username"), admin_group, result.get("directGroupCount", 0), len(group_names), permitted, is_admin)
    if not permitted:
        return {"denied": True, "username": result.get("username", username)}
    return {"username": result.get("username", username), "display_name": result.get("displayName") or username,
            "is_admin": is_admin, "must_change_password": False, "auth_source": "ldap",
            "groups": sorted({str(value).strip() for value in result.get("groupNames", []) if str(value).strip()},key=str.casefold),
            "group_dns": sorted({str(value).strip() for value in result.get("groupDns", []) if str(value).strip()},key=str.casefold)}
