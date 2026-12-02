# DICOM Anonymisation Export

**English** | [Nederlands](README.nl.md)

Sign-in uses LDAP/AD without SSO. DICOM-EXPORT-BEHEER is the default
administrator group; the administrator and access groups can be configured under Settings. The
local account `beheer` and any additional local accounts remain available as emergency access.
Authorised AD users and their most recently observed groups are registered automatically
in the local administration overview; AD passwords are not stored.
The administration area is split into separate pages for LDAP/certificate,
DICOM Q/R, capacity/retention, viewer, profile and filters.

Offline Flask/Waitress application for patient-oriented DICOM Query/Retrieve,
filtering, anonymisation, DICOMDIR and export with an optional offline viewer.

## Language

The user interface is bilingual (Dutch and English). Each user chooses a language
with the language selector at the top; the choice is remembered per browser.
The administrator sets the default language under **Web settings** (`ui_language`,
default `en`). It applies to users who have not made a choice and to reports created
in the background. The Dutch texts are the source; English translations are in
`dicom_export/i18n/`. The documentation is available in both languages
(`README.md`/`README.nl.md`, `DEPLOYMENT.md`/`DEPLOYMENT.nl.md`, `README.txt`/`LEESMIJ.txt`).

Script and file names (such as `INSTALLATIE.bat` and `START.bat`) are Dutch and are
kept unchanged; their messages are in English.

## Single export

- Step 2 shows the patient's studies, sorted by date by default (newest first).
  Studies can be filtered on study number, modality, date (dd-mm-yyyy) and
  description, with wildcards (`*`, `?`); multiple filters are combined.
  Selected studies that are hidden by a filter stay selected and trigger a warning.
- The ZIP is named after the new patient ID and/or new patient name; original
  patient details never appear in the file name.

## Setting the initial web port

1. Extract the complete package and create the `data` folder.
2. Copy `settings.example.json` to `data/settings.json`.
3. Change `web_port` in that file; valid values are `1` to `65535`.
4. Run `INSTALLATIE.bat` as administrator.
5. Start with `START.bat` and open the URL shown by the script.

On a new installation the installer asks twice, with hidden input, for a strong
password for the local emergency account `beheer`. An upgrade keeps existing
accounts and passwords. There is no fixed or documented default password.

The default port is `8095`. After changing the port later, stop the application and
run `INSTALLATIE.bat` again so that the firewall is updated.
`data/settings.json` is the only operational source for the web port.

## Development start

```bash
python run.py
```

Waitress listens on `0.0.0.0` using `web_port` from `data/settings.json`. Access is via LDAP/AD or an active local fallback account.

## Testing

```bash
python -m unittest discover -s tests
npm install
npx playwright install chromium
npm run test:e2e
```

Playwright and Chromium are development dependencies only and are not
copied into the offline Windows production package. On a Linux version that is not yet
officially supported, the test browser may temporarily need
`PLAYWRIGHT_HOST_PLATFORM_OVERRIDE=ubuntu24.04-x64`.

## Adding or changing texts

Dutch text in the source is also the translation key; the English text lives in
`dicom_export/i18n/en.json`.

- Python: `_("Dutch text")`, with values `_("… {name} …", name=value)`
- Templates: `{{ _('Dutch text') }}` (add `|safe` when the text contains markup)
- JavaScript: `T('Dutch text')` or `T('… {name} …', {name: value})` — always a literal string
- Help pages have a separate English template (`help.en.html`, `help_admin.en.html`).

`python tools/i18n_check.py` lists every text without an English translation;
`tests/test_i18n.py` and `tests/browser/english.spec.js` fail when Dutch text is
left on an English page.

## Important

- This project does not perform pixel redaction or OCR.
- It blocks known burned-in annotations through the supplied filters and scans
  text metadata for the original patient ID and the original name.
- Clinical acceptance with representative PACS data remains mandatory.
- Every export is offered as a ZIP. After the download the user confirms
  **Download successful, delete study**. Cancelled,
  failed and expired tasks are cleaned up as well. Only the limited audit remains.
- See `DEPLOYMENT.md` for offline installation and HTTP access on the fixed server IP.
- The capacity controller processes one task at a time, runs at low Windows priority,
  measures CPU and free memory during the task and waits automatically under high load.
- Single exports always take priority. A batch pauses at a safe checkpoint
  and is resumed automatically after the single exports, within the configured schedule.
- The batch retention period only removes project and task metadata; DICOM output in the
  configured batch folder is never deleted automatically.
- Weasis 4.7.2 Windows x64 is included as an installation-free portable ZIP. The ZIP
  contains `Weasis.exe`, the Java runtime and all application files from the official
  MSI. The pinned SHA-256 is
  `d945446efd20f27cd1f376e08d8354243dda2e18c041d80b59b1996017fc1f53`.
