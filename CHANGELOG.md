# Changelog

## 2.1.1 - 2026-12-14

- Fix: the login page showed a broken-image box for the logo. The logo is now reachable before signing in, an uploaded logo is actually stored in the settings, and a logo whose file is missing is no longer shown.

## 2.1.0 - 2026-12-14

- New: **Batch planner** (menu *Batch planner*). Paste a column of patient IDs; the application retrieves all studies per patient in the background with C-FIND (metadata only: date, modality, description, study and accession number, number of series/images; no images and no patient names).
- Filtering with an AND/OR filter tree (groups combined with AND, conditions within a group with OR; commas also count as OR) on modality, description, study and accession number with *equals*, *contains*, *does not contain* and *starts with*, plus a date range. Sorting by date and a choice of 10 to 250 patients per page.
- Selecting works per page only (per study, per patient or all matches on the page). Each page is marked as *reviewed*, so it is visible which pages still need to be looked at.
- Everything is saved immediately, so a plan can be worked through over several days. Patient IDs can be added later and failed queries retried.
- *Pseudonymisation* step: per patient a required, unique desired patient ID and an optional name, filled in per cell or with *Import from Excel* (same column choice as for the patient IDs, matched on the current patient ID). All studies of a patient get the same ID; it is fixed after transfer.
- *To batch* opens the batch page with the selected studies (searched by StudyInstanceUID). Transferred studies are labelled *In batch* and no longer count in a next transfer. The existing batch modes are unchanged.
- *Download Excel* in the planner: an .xlsx file with one row per selected (or already transferred) study. The columns are selectable (patient ID, desired patient ID and name, study date, modality, description, study and accession number, StudyInstanceUID, counts, batch project). Patient IDs stay text (leading zeros are kept). The file is identifiable; every download is audited as `PLANNER_EXPORTED` (without patient IDs).
- New *Planner sharing* right (per user and per AD group): view and work on colleagues' plans. Without this right a user only sees their own plans; only the owner or an administrator can delete a plan.
- Plans without changes are deleted automatically after the configured retention period for batch data. Audit events: `PLANNER_CREATED`, `PLANNER_PATIENTS_ADDED`, `PLANNER_PSEUDONYMS_SAVED`, `PLANNER_HANDOFF`, `PLANNER_EXPORTED`, `PLANNER_DELETED`, `PLANNER_EXPIRED` (without patient IDs).

## 2.0.1 - 2026-12-09

- In a batch project that completed with errors, the study number of each failed row can be corrected (*Correct number* button), for example after a typo. *Retry failed studies* then runs that row again with the new number, in the same project and with the same new PatientID and folder name.
- Only the owner or an administrator can correct a number, and not while the project is running or after the errors were accepted. Every correction is recorded in the audit log with the old and the new number.

## 2.0.0 - 2026-12-02

- Bilingual user interface (Dutch/English). Every user can switch language with the language selector in the top bar; the choice is remembered per browser.
- Administrators set the default language under *Web settings* (`ui_language`); the default is English. It also applies to reports created in the background.
- Single export ZIPs get a readable name based on the new patient ID and/or new patient name instead of a random code. Original patient details never appear in the file name.
- Step 2 of the single export: studies can be sorted by date and filtered on study number, modality, date and description, with wildcards (`*`, `?`) and multiple filters combined. Selected studies hidden by a filter stay selected and show a warning.
- Documentation in English and Dutch: `README.md`/`README.nl.md`, `DEPLOYMENT.md`/`DEPLOYMENT.nl.md`, `README.txt`/`LEESMIJ.txt`, and a `README.txt` next to each `LEESMIJ.txt` under `losse-tools/`. The help pages exist in both languages; script messages are in English (script names are unchanged).

## 1.1.3 - 2026-12-02

- The ZIP of a single export is now named after the new patient ID and/or new patient name (e.g. `STUDIE-1234_STUDIE_ONDERZOEK.zip`) instead of a random code. Original patient details never appear in the file name.
- The message after starting and *My exports* show the same name (without `.zip`).
- Step 2 of the single export: studies can be sorted by date (newest first by default) and filtered on study number, modality, date and description, with wildcards (`*`, `?`) and multiple filters at once.
- Study dates are shown in Dutch notation (dd-mm-yyyy).
- Selected studies that are hidden by a filter stay selected and give a warning in step 2 and in the summary.

## 1.1.2 - 2026-10-14

- The sign-in page now shows the configured application title and logo instead of the fixed text "DICOM · DICOM".

## 1.1.1 - 2026-10-14

- *Retry failed studies* uses the batch project's export profile again; previously an export profile was wrongly requested.
- If the profile has since been changed or deleted, the retry is refused with a clear message, so that one project is not processed with different anonymisation rules.

## 1.1.0-batch - 2026-09-08

- First batch wizard with Excel pasting, column check and serial job processing.
- Batch output is stored as individual DICOM files per project and new PatientID.
- Batch query uses the configurable StudyID or AccessionNumber key.
- DICOM UIDs and study identifiers are regenerated and structurally validated.
- Batch settings, weekly schedule and prepared SAML configuration added.
- Batch input supports complete tables and additional separate Excel columns.
- Dutch user terminology, hidden data preview and safe project sequence numbers added.
- Manual batch selection by patient ID added; administrators also choose study number or accession number for automatic batches.
- Batch processing now uses the same filters and capacity monitoring as single export.
- Persistent batch project overview with a brief status per study row added.
- Batch projects are visible to all batch users and can be run again by the owner or an administrator.
- Manual deletion only removes project metadata; DICOM output is left untouched.

Local configuration, user data, logs, exports and certificates do not belong in this repository.
