import hashlib
import shutil
import zipfile
from pathlib import Path

import pydicom
from pydicom.fileset import FileSet

from .batch import safe_name
from .i18n import _


def readme_text():
    return _("""Geanonimiseerde DICOM-export
========================================

Open DICOMDIR met een geschikte DICOM-viewer.

Windows: wanneer VIEWER aanwezig is, start de meegeleverde portable viewer direct.
Een installatie is niet nodig; een ZIP-viewer moet eerst worden uitgepakt.
macOS/Linux: gebruik een door uw organisatie goedgekeurde DICOM-viewer.
Officiële Weasis-informatie: https://weasis.org/

De viewer en de geëxporteerde beelden zijn niet bedoeld als vervanging voor een
gecertificeerd diagnostisch werkstation.
""")


def export_file_name(options):
    """Readable ZIP name from the new (pseudonymised) patient ID and name only; never original PHI."""
    parts=[]
    for key in ("new_patient_id","new_patient_name"):
        value=safe_name(str((options or {}).get(key,"")),"")
        if value and value.casefold() not in {part.casefold() for part in parts}:parts.append(value)
    return ("_".join(parts) or "DICOM-export")[:150]+".zip"


def safe_extract(archive,destination):
    destination=Path(destination).resolve()
    with zipfile.ZipFile(archive) as source:
        if len(source.infolist())>50_000:raise ValueError(_("Viewerpakket bevat te veel bestanden."))
        if sum(member.file_size for member in source.infolist())>2*1024**3:raise ValueError(_("Uitgepakt viewerpakket is groter dan 2 GB."))
        for member in source.infolist():
            target=(destination/member.filename).resolve()
            if destination not in target.parents and target!=destination:raise ValueError(_("Viewerarchief bevat een onveilig pad."))
        source.extractall(destination)


def sha256(path):
    digest=hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda:stream.read(1024*1024),b""):digest.update(block)
    return digest.hexdigest()


def build_package(anonymized_files,package_dir,zip_path,viewer_archive=None,rest=None):
    package_dir=Path(package_dir);package_dir.mkdir(parents=True,exist_ok=True)
    fileset=FileSet()
    for path in anonymized_files:fileset.add(str(path))
    dicom_dir=package_dir/"DICOM";fileset.write(str(dicom_dir))
    directory=pydicom.dcmread(dicom_dir/"DICOMDIR")
    for record in directory.DirectoryRecordSequence:
        if "ReferencedFileID" not in record:continue
        parts=list(record.ReferencedFileID) if not isinstance(record.ReferencedFileID,str) else [record.ReferencedFileID]
        record.ReferencedFileID=["DICOM",*parts]
    directory.save_as(package_dir/"DICOMDIR",write_like_original=False)
    (dicom_dir/"DICOMDIR").unlink()
    (package_dir/"README.txt").write_text(readme_text(),encoding="utf-8")
    if viewer_archive:
        viewer_archive=Path(viewer_archive);viewer_dir=package_dir/"VIEWER";viewer_dir.mkdir(parents=True,exist_ok=True)
        if viewer_archive.suffix.casefold()==".zip":safe_extract(viewer_archive,viewer_dir)
        elif viewer_archive.suffix.casefold()==".msi":shutil.copy2(viewer_archive,viewer_dir/viewer_archive.name)
        else:raise ValueError(_("Viewerpakket moet een portable EXE of ZIP zijn."))
    with zipfile.ZipFile(zip_path,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=1,allowZip64=True) as archive:
        for path in package_dir.rglob("*"):
            if path.is_file():
                archive.write(path,path.relative_to(package_dir))
                if rest:rest()
    return Path(zip_path)
