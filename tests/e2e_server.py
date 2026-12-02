import os
import tempfile
import sys
os.environ.setdefault("DICOM_EXPORT_LANGUAGE","nl")
from pathlib import Path
from waitress import serve
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from dicom_export import create_app

temporary=tempfile.TemporaryDirectory()
app=create_app({"TESTING":True,"DATA_DIR":Path(temporary.name),"SECRET_KEY":"browser-test"})
store=app.extensions["dicom_store"]
store.ensure_bootstrap_user("BrowserAdmin1234")
batch_row={"query_key":"StudyID","query_value":"TEST-1","new_patient_id":"P1","new_patient_name":"P1","mapping":{}}
store.create_batch_project("browser-project","Browserproject","beheer","StudyID",[batch_row],"",{},False)
serve(app,host="127.0.0.1",port=8175,threads=2)
