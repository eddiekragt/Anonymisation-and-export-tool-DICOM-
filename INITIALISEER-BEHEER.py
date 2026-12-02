"""Initialise the local emergency administrator account (one-off)."""
import getpass
from pathlib import Path

from dicom_export.config import valid_local_password
from dicom_export.store import ExportStore


def main():
    store = ExportStore(Path(__file__).resolve().parent / "data" / "exports.sqlite3")
    if store.has_users():
        print("Users already exist; existing accounts and passwords have been kept.")
        return
    password = getpass.getpass("New password for local account 'beheer': ")
    confirmation = getpass.getpass("Repeat the new password: ")
    if password != confirmation:
        raise SystemExit("The passwords entered do not match.")
    if not valid_local_password(password):
        raise SystemExit("Use at least 12 characters including an uppercase letter, a lowercase letter and a digit.")
    if not store.ensure_bootstrap_user(password):
        raise SystemExit("The local administrator account could not be created.")
    print("The local emergency administrator account has been created.")


if __name__ == "__main__":
    main()
