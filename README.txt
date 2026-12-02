DICOM ANONYMISATION EXPORT - OFFLINE WINDOWS SERVER 2022
(Nederlandse versie: LEESMIJ.txt)

INSTALLATION
1. Extract the complete ZIP, for example to C:\DICOM-Anonimiseringsexport.
2. Create data and copy settings.example.json to data\settings.json.
   Adjust web_port in that file if needed (1 to 65535; default 8095).
3. Run INSTALLATIE.bat as administrator. The installer checks the package,
   creates the firewall rule and, when the user database is empty, asks twice
   with hidden input for a strong password for the local account beheer.
4. Start the application with START.bat and open the URL that is shown.
5. Sign in as beheer with the password chosen during installation, or as a
   member of the default AD administrator group DICOM-EXPORT-BEHEER.

The script names (INSTALLATIE.bat, START.bat, STOP.bat, ...) are Dutch and are
kept unchanged; their messages are in English.

LDAP/AD SIGN-IN (NO SSO)
Users sign in with their AD username and password. The application binds
via StartTLS to ldap.example.invalid and does not store the password. The
proven memberOf method from the separate group test is used: direct groups
are read and parent groups are then followed one by one.

The AD administrator group defaults to DICOM-EXPORT-BEHEER and can be changed
on /settings. An administrator also determines there which other groups have
access. The local account beheer remains available as emergency access during an
LDAP outage. After a successful group check the application automatically
registers the AD user with name, role, most recently observed groups and last
sign-in. This overview is shown directly on the administration page /settings.

ADMINISTRATION PAGES
/settings opens with AD administrator/access groups and registered users. A
local user can be clicked to change name, role, status and password.
Administrators can also add extra local fallback accounts; these work
independently of AD and do not have to change their password at first sign-in.

LDAP connection and certificate, Q/R and DICOM, retention and server load,
viewer administration, anonymisation profile and filters each have their own
administration page and are shown as buttons at the top. Only saving the DICOM
settings restarts the application automatically. The last active local
administrator account cannot be disabled or demoted.

On /settings the administrator sets how many minutes a ZIP remains available
after the first download. Every new download restarts this period. After that
the ZIP and temporary task data are deleted automatically.

LANGUAGE
The user interface is available in Dutch and English. Each user switches with
the language selector at the top; the choice is remembered per browser. The
administrator sets the default language under Web settings (English by default).

SINGLE EXPORT
In step 2 studies can be sorted by date and filtered on study number, modality,
date (dd-mm-yyyy) and description, with the wildcards * and ?. Selected studies
that are hidden by a filter stay selected with a warning. The ZIP is named after
the new patient ID and/or new patient name.

OPERATION
Waitress listens directly on 0.0.0.0 using web_port from data\settings.json. IIS,
ARR, URL Rewrite and Windows Authentication are not used or installed. Local users
are stored with hashed passwords in data\exports.sqlite3; AD passwords are not stored.

LOGS
- data\logs\application.log: application, sign-in attempts, protocol and request IDs.
- data\logs\installatie-*.log: package and firewall installation.
Passwords, session tokens and patient data are not written to these logs.

If there are problems, check whether START.bat is still running, whether the
configured web port is listening and whether the port-specific firewall rule
"DICOM Anonimiseringsexport TCP <port>" is active. START.bat checks whether
Python keeps running and whether /login responds. A startup error is recorded in
data\logs\start-stderr.log and data\logs\application.log. After an older
installation, run INSTALLATIE.bat again; it only removes the old site binding
named "DICOM Anonimiseringsexport", so that TCP 8075 becomes free.
