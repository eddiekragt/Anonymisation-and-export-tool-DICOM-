# Offline deployment on Windows Server 2022

**English** | [Nederlands](DEPLOYMENT.nl.md)

The application does not use IIS. Waitress listens directly on all
network interfaces using the configured `web_port`. HTTP is the default; under **Access &
integrations** an administrator can upload a PEM server certificate and PEM private key and enable
HTTPS. The application handles sign-in through the local
SQLite database.

Extract the ZIP to a fixed writable folder. Create `data`, copy
`settings.example.json` to `data/settings.json`, set `web_port` if needed and run `INSTALLATIE.bat` as
administrator. This checks the offline Python runtime and the Weasis checksum and
creates an inbound firewall rule for the configured web port, for the domain profile only.
No Windows roles, IIS modules or internet downloads are installed or performed.

During a new installation the installer asks twice, with hidden input, for a strong
password for the local emergency account `beheer`. The password is not stored in a
file, command line or log. On an upgrade, existing accounts
and passwords are not changed. New accounts are created via `/settings`.

The retention period after download can be configured via `/settings`. The background task
removes the ZIP after that period and keeps only the limited audit record.

The application writes rotating logs to `data\logs\application.log`. Sign-in result,
client IP, HTTP/HTTPS status, request ID and cause of error are logged without
passwords, session tokens or patient content. The installer writes a separate
`data\logs\installatie-*.log`.

For connection problems, check `Get-NetTCPConnection -LocalPort <web_port> -State Listen`,
the firewall rule and `data\logs\application.log`. Also register the configured
DICOM AE title, the fixed server IP and the DICOM receiving port in the PACS.

After changing `web_port`, stop the application and run the installer again to
create the firewall rule for the new port.

The default user interface language is stored in `ui_language` (`en` or `nl`,
default `en`) and can be changed by an administrator under **Web settings**. Users
can switch themselves with the language selector at the top.
