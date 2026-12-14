import logging
import socket
import ssl
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from waitress import serve

from .dicom import StorageReceiver
from .jobs import ExportWorker
from .planner import PlannerWorker
from .resources import lower_process_priority
from .i18n import _


log = logging.getLogger(__name__)


def configure_logging(data_dir):
    log_dir = Path(data_dir) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(process)d %(threadName)s %(name)s %(message)s"
    )
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not any(getattr(handler, "baseFilename", None) for handler in root.handlers):
        file_handler = RotatingFileHandler(
            log_dir / "application.log", maxBytes=10 * 1024 * 1024,
            backupCount=10, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    if not any(isinstance(handler, logging.StreamHandler) and not getattr(handler, "baseFilename", None) for handler in root.handlers):
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        root.addHandler(console_handler)
    logging.captureWarnings(True)
    log.info("logging_ready directory=%s", log_dir)

def cleanup_logs(data_dir, max_mb=100, max_days=30):
    log_dir=Path(data_dir)/"logs"; now=time.time(); files=sorted(log_dir.glob("application.log*"),key=lambda p:p.stat().st_mtime,reverse=True)
    total=0
    for path in files:
        try:
            age_days=(now-path.stat().st_mtime)/86400; size=path.stat().st_size
            if path.name != "application.log" and (age_days >= max_days or total+size > max_mb*1024*1024):
                path.unlink(); continue
            total += size
        except OSError: pass


def run_services(app):
    configure_logging(app.config["DATA_DIR"])
    settings=app.extensions["dicom_settings"].snapshot(public=True)
    cleanup_logs(app.config["DATA_DIR"], settings.get("log_retention_mb",100), settings.get("log_retention_days",30))
    web_port=int(settings["web_port"])
    scheme="https" if settings.get("https_enabled") else "http"
    log.info("service_start web_bind=%s://0.0.0.0:%s authentication=%s emergency_local_account=enabled data_dir=%s",scheme,web_port,
             "ldap_ad" if settings.get("ldap_enabled") else "local_database",app.config["DATA_DIR"])
    lower_process_priority()
    log.info("dicom_configuration storage_port=%s calling_aet=%s move_aet=%s qr_host=%s qr_port=%s",settings.get("storage_port"),settings.get("calling_aet"),settings.get("move_aet"),settings.get("qr_host"),settings.get("qr_port"))
    receiver=StorageReceiver(settings);receiver.start()
    log.info("dicom_receiver_started port=%s",settings.get("storage_port"))
    worker=ExportWorker(app.extensions["dicom_store"],receiver,app.config["DATA_DIR"],app.extensions["dicom_settings"]);worker.start()
    log.info("export_worker_started")
    planner=PlannerWorker(app.extensions["dicom_store"],app.extensions["dicom_settings"]);planner.start()
    log.info("planner_worker_started")
    app.extensions["dicom_receiver"]=receiver;app.extensions["dicom_worker"]=worker
    try:
        if settings.get("https_enabled"):
            cert=Path(settings.get("https_certificate_file", ""));key=Path(settings.get("https_private_key_file", ""))
            if not cert.is_file() or not key.is_file():raise RuntimeError(_("HTTPS is actief, maar het certificaat of de private sleutel ontbreekt."))
            context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.minimum_version=ssl.TLSVersion.TLSv1_2;context.load_cert_chain(cert,key)
            listener=socket.socket(socket.AF_INET,socket.SOCK_STREAM);listener.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);listener.bind(("0.0.0.0",web_port));listener.listen(1024)
            secure_listener=context.wrap_socket(listener,server_side=True);serve(app,sockets=[secure_listener],threads=4,url_scheme="https")
        else:serve(app,host="0.0.0.0",port=web_port,threads=4,url_scheme="http")
    finally:
        log.info("service_stop_requested")
        planner.stop();worker.stop();receiver.stop()
        log.info("services_stopped")
