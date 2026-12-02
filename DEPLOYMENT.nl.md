# Offline deployment op Windows Server 2022

[English](DEPLOYMENT.md) | **Nederlands**

De toepassing gebruikt geen IIS. Waitress luistert rechtstreeks op alle
netwerkinterfaces via de ingestelde `web_port`. HTTP is standaard; beheer kan onder **Toegang &
koppelingen** een PEM-servercertificaat en PEM-private sleutel uploaden en HTTPS
inschakelen. De applicatie verzorgt de login via de lokale
SQLite-database.

Pak de ZIP uit naar een vaste beschrijfbare map. Maak `data` aan, kopieer
`settings.example.json` naar `data/settings.json`, stel eventueel `web_port` in en voer `INSTALLATIE.bat` als
administrator uit. Dit controleert de offline Python-runtime en Weasis-checksum en
maakt een inkomende firewallregel voor de ingestelde webpoort, uitsluitend voor het domeinprofiel.
Er worden geen Windows-rollen, IIS-modules of internetdownloads uitgevoerd.

Tijdens een nieuwe installatie vraagt de installer tweemaal verborgen om een sterk
wachtwoord voor het lokale noodaccount `beheer`. Het wachtwoord wordt niet in een
bestand, commandoregel of log opgeslagen. Bij een upgrade worden bestaande accounts
en wachtwoorden niet gewijzigd. Nieuwe accounts worden via `/settings` gemaakt.

De bewaartermijn na downloaden is via `/settings` instelbaar. De achtergrondtaak
verwijdert de ZIP na die termijn en behoudt alleen de beperkte auditregistratie.

De applicatie schrijft roterende logs naar `data\logs\application.log`. Loginresultaat,
client-IP, HTTP/HTTPS-status, request-ID en foutoorzaak worden gelogd zonder
wachtwoorden, sessietokens of patiëntinhoud. De installer schrijft een aparte
`data\logs\installatie-*.log`.

Controleer bij verbindingsproblemen `Get-NetTCPConnection -LocalPort <web_port> -State Listen`,
de firewallregel en `data\logs\application.log`. Registreer daarnaast de ingestelde
DICOM AE-title, het vaste server-IP en de DICOM-ontvangstpoort in het PACS.

Stop de toepassing en voer na wijziging van `web_port` de installer opnieuw uit om
de firewallregel voor de nieuwe poort te maken.

De standaardtaal van de gebruikersinterface staat in `ui_language` (`en` of `nl`,
standaard `en`) en is door beheer te wijzigen onder **Webinstellingen**. Gebruikers
kunnen zelf wisselen via de taalkeuze bovenin.
