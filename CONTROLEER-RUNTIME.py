from dicom_export import create_app

import flask
import pydicom
import pynetdicom
import waitress
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory


with TemporaryDirectory() as directory:
    app = create_app({"DATA_DIR": Path(directory)})
print("Windows runtime and application import: OK")
print(f"Flask {version('flask')}")
print(f"pydicom {pydicom.__version__}")
print(f"pynetdicom {pynetdicom.__version__}")
