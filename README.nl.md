# DICOM Anonimiseringsexport

[English](README.md) | **Nederlands**

Aanmelding gebruikt LDAP/AD zonder SSO. DICOM-EXPORT-BEHEER is de standaard
beheergroep; de beheer- en toegangsgroepen zijn configureerbaar op Instellingen. Het
lokale account beheer en eventueel extra lokale accounts blijven als noodtoegang beschikbaar.
Geautoriseerde AD-gebruikers en hun laatst waargenomen groepen worden automatisch
in het lokale beheeroverzicht geregistreerd; AD-wachtwoorden worden niet bewaard.
De beheeromgeving is verdeeld over afzonderlijke pagina's voor LDAP/certificaat,
DICOM Q/R, capaciteit/bewaring, viewer, profiel en filters.

Offline Flask/Waitress-applicatie voor patiëntgerichte DICOM Query/Retrieve,
filtering, anonimisering, DICOMDIR en export met een optionele offline viewer.

## Taal

De gebruikersinterface is tweetalig (Nederlands en Engels). Iedere gebruiker kiest
zelf een taal via de taalkeuze bovenin; die keuze wordt per browser onthouden.
De beheerder stelt onder **Webinstellingen** de standaardtaal in (`ui_language`,
standaard `en`). Die geldt voor gebruikers zonder eigen keuze en voor rapporten die
op de achtergrond worden gemaakt. De Nederlandse teksten zijn de bron; Engelse
vertalingen staan in `dicom_export/i18n/`. De documentatie bestaat in beide talen
(`README.md`/`README.nl.md`, `DEPLOYMENT.md`/`DEPLOYMENT.nl.md`, `README.txt`/`LEESMIJ.txt`).

## Enkele export

- Stap 2 toont de onderzoeken van de patiënt, standaard gesorteerd op datum (nieuwste
  eerst). Er kan worden gefilterd op onderzoeksnummer, modaliteit, datum (dd-mm-jjjj)
  en beschrijving, met wildcards (`*`, `?`); meerdere filters worden gecombineerd.
  Geselecteerde onderzoeken die door een filter verborgen zijn, blijven geselecteerd
  en geven een waarschuwing.
- De ZIP heet naar de nieuwe patiënt-ID en/of nieuwe patiëntnaam; originele
  patiëntgegevens komen nooit in de bestandsnaam.

## Initiële webpoort instellen

1. Pak het pakket volledig uit en maak de map `data` aan.
2. Kopieer `settings.example.json` naar `data/settings.json`.
3. Wijzig daarin `web_port`; geldig is `1` tot en met `65535`.
4. Voer `INSTALLATIE.bat` als administrator uit.
5. Start met `START.bat` en open de URL die het script toont.

Bij een nieuwe installatie vraagt de installer tweemaal verborgen om een sterk
wachtwoord voor het lokale noodaccount `beheer`. Een upgrade behoudt bestaande
accounts en wachtwoorden. Er bestaat geen vast of gedocumenteerd standaardwachtwoord.

Standaard is de poort `8095`. Stop de toepassing en voer na een latere
poortwijziging `INSTALLATIE.bat` opnieuw uit, zodat de firewall wordt bijgewerkt.
`data/settings.json` is de enige operationele bron voor de webpoort.

## Ontwikkelstart

```bash
python run.py
```

Waitress luistert op `0.0.0.0` via `web_port` uit `data/settings.json`. Toegang verloopt via LDAP/AD of een actief lokaal terugvalaccount.

## Testen

```bash
python -m unittest discover -s tests
npm install
npx playwright install chromium
npm run test:e2e
```

Playwright en Chromium zijn uitsluitend ontwikkelafhankelijkheden en worden niet
naar het offline Windows-productiepakket gekopieerd. Op een nog niet officieel
ondersteunde Linux-versie kan voor de testbrowser tijdelijk
`PLAYWRIGHT_HOST_PLATFORM_OVERRIDE=ubuntu24.04-x64` nodig zijn.

## Teksten toevoegen of wijzigen

De Nederlandse tekst in de broncode is ook de vertaalsleutel; de Engelse tekst staat in
`dicom_export/i18n/en.json`.

- Python: `_("Nederlandse tekst")`, met waarden `_("… {naam} …", naam=waarde)`
- Templates: `{{ _('Nederlandse tekst') }}` (met `|safe` als de tekst opmaak bevat)
- JavaScript: `T('Nederlandse tekst')` of `T('… {naam} …', {naam: waarde})` — altijd een letterlijke tekst
- De helppagina's hebben een aparte Engelse template (`help.en.html`, `help_admin.en.html`).

`python tools/i18n_check.py` toont elke tekst zonder Engelse vertaling;
`tests/test_i18n.py` en `tests/browser/english.spec.js` falen als er Nederlands op een
Engelse pagina achterblijft.

## Belangrijk

- Dit project voert geen pixelredactie of OCR uit.
- Het blokkeert bekende ingebakken annotaties via de aangeleverde filters en scant
  tekstmetadata op het oorspronkelijke patiëntnummer en de oorspronkelijke naam.
- Klinische acceptatie met representatieve PACS-data blijft verplicht.
- Elke export wordt als ZIP aangeboden. Na de download bevestigt de gebruiker
  **Download gelukt en onderzoek wissen**. Geannuleerde,
  mislukte en verlopen taken worden eveneens opgeruimd. Alleen de beperkte audit blijft.
- Zie `DEPLOYMENT.nl.md` voor offline installatie en HTTP-toegang op het vaste server-IP.
- De capaciteitsregelaar verwerkt één taak tegelijk, draait met lage Windows-prioriteit,
  meet CPU en vrij geheugen gedurende de taak en wacht automatisch bij hoge belasting.
- Enkele exports krijgen altijd voorrang. Een batch pauzeert op een veilig controlepunt
  en wordt na de enkele exports automatisch hervat binnen het ingestelde rooster.
- De batchbewaartermijn verwijdert alleen project- en taakmetadata; DICOM-uitvoer in de
  ingestelde batchmap wordt nooit automatisch verwijderd.
- Weasis 4.7.2 Windows x64 is als installatievrije portable ZIP opgenomen. De ZIP
  bevat `Weasis.exe`, de Java-runtime en alle applicatiebestanden uit de officiële
  MSI. De vastgepinde SHA-256 is
  `d945446efd20f27cd1f376e08d8354243dda2e18c041d80b59b1996017fc1f53`.
