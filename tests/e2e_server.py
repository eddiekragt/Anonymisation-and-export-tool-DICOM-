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
# Batch planner: 30 patients with already fetched study metadata (no PACS needed).
store.create_planner("browser-plan","Browserplanning","beheer",[{"patient_id":f"PAT{i:02d}"} for i in range(1,31)])
for position in range(1,31):
    store.save_planner_result("browser-plan",position,"done","",[
        {"StudyInstanceUID":f"{position}.1","StudyID":f"S{position}A","AccessionNumber":"","StudyDate":"20250110","StudyDescription":"Mammografie punctie" if position%2 else "Mammografie screening","ModalitiesInStudy":"MG","NumberOfStudyRelatedSeries":"2","NumberOfStudyRelatedInstances":"8"},
        {"StudyInstanceUID":f"{position}.2","StudyID":f"S{position}B","AccessionNumber":"","StudyDate":"20240305","StudyDescription":"CT Thorax","ModalitiesInStudy":"CT\\SR","NumberOfStudyRelatedSeries":"3","NumberOfStudyRelatedInstances":"300"}])
serve(app,host="127.0.0.1",port=8175,threads=2)
