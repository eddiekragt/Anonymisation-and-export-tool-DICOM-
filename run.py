from dicom_export import create_app
from pathlib import Path

from dicom_export.runtime import configure_logging, run_services


if __name__ == "__main__":
    configure_logging(Path(__file__).resolve().parent / "data")
    app = create_app()
    run_services(app)
