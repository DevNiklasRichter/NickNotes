# Windows-Paket und Releaseweg

NickNotes wird als vollstaendiges x64-Paket fuer Windows gebaut. Auf dem Zielgeraet werden weder Node.js noch Python benoetigt. Die Installation selbst braucht keine Netzwerkverbindung. Der OneNote-Import braucht kein installiertes OneNote; sein Leser (`onenote-reader.exe`) liegt neben dem Backend.

## Entwicklerauftraege

Voraussetzungen: Windows, Node.js 24.14.x, Python 3.13, Rust (rustup; Version in `src/onenote-reader/rust-toolchain.toml`) und ein Checkout. Im Repository:

```powershell
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements-dev.txt
npm ci
npm run contracts:check
npm run icons:check
npm run check
npm run package:win
npm run verify:package
npm run smoke:desktop
```

`package:win` baut Frontend, isoliertes PyInstaller-Backend und NSIS-Installer. Das Backend wird aus `.tmp/build-venv` mit `requirements-build.txt` erstellt; die normale Entwicklerumgebung wird nicht kopiert. `stage:app` legt Desktop, fertiges Frontend, MIT-Lizenz, Metadaten und Drittanbieterhinweise bereit. Nur `electron-updater`, `semver`, `yaml` und deren aufgeloeste Laufzeitabhaengigkeiten werden zusaetzlich kopiert. `runtime-dependencies.json` und die Paketpruefung begrenzen diesen Baum. Gebuendelte Renderer-Abhaengigkeiten werden nicht nochmals aufgenommen.

Ausgaben unter `dist/installers`:

- `NickNotes-Setup-<Version>-x64.exe`: vollstaendiger Installer.
- `NickNotes-<Version>-x64.msix`: Paket fuer den Microsoft Store (siehe unten), unsigniert.
- `win-unpacked/NickNotes.exe`: direkt pruefbare Paketfassung.
- `package-manifest.json`: Dateien, Groessen und groesste Bestandteile.
- `SHA256SUMS.txt`: nach der finalen Paketierung mit `npm run release:checksums` erzeugen.

Der Installer arbeitet pro Benutzer, benoetigt keine erhoehten Rechte und laesst den Zielordner waehlen. Die NoteBase liegt in einem separat gewaehlten Benutzerordner. Die Deinstallation darf diesen Ordner nicht entfernen. Ein Update ersetzt Programmressourcen; vor einem Formatwechsel die NoteBase sichern.

## Microsoft Store (MSIX)

Am 29. November festgelegt: Verkauf und Verteilung sollen ueber den Microsoft
Store laufen. Der Store signiert das MSIX bei der Veroeffentlichung selbst; ein
eigenes Zertifikat ist dafuer nicht noetig. Der unsignierte NSIS-Installer bleibt
fuer eigene Tests und zum Weitergeben (Windows zeigt dabei die
SmartScreen-Warnung).

- `package:win` baut beide Pakete, `npm run verify:msix` prueft Identitaet,
  Versionsform, `runFullTrust`, die Startaufgabe und die Kacheln. Die CI legt das
  MSIX als Artefakt `NickNotes-Windows-store` ab; bei Versionstags werden beide
  Artefakte 90 statt 14 Tage aufbewahrt.
- `identityName`, `publisher` und `publisherDisplayName` in
  `electron-builder.yml` sind Platzhalter. Nach der Namensreservierung in Partner
  Center die Werte aus **Produktidentitaet** eintragen; das Paket wird sonst
  abgelehnt.
- Der Store verlangt eine rein numerische Version mit Revision 0 und je
  Einreichung eine hoehere Version. Aus `2.1.0-rc.8` wird `2.1.0.0`; deshalb nur
  stabile Versionen einreichen.
- Kacheln liegen unter `build/appx` und entstehen mit
  `scripts/generate-app-icon.ps1` zusammen mit dem App-Icon.
- Im Paket ist der eigene Updater aus; die App zeigt „Updates kommen ueber den
  Microsoft Store“. Der Hintergrundbetrieb nutzt die Startaufgabe
  `NickNotesService` statt `HKCU\…\Run`.
- Das unsignierte MSIX laesst sich nicht direkt installieren. Zum Testen
  entweder bei eingeschaltetem Windows-Entwicklermodus den entpackten
  MSIX-Inhalt mit `Add-AppxPackage -Register <Ordner>\AppxManifest.xml`
  registrieren oder das MSIX mit einem nur lokal vertrauten Testzertifikat
  signieren, dessen Antragsteller dem `publisher` entspricht. Vor der Einreichung das Windows App Certification Kit (Windows SDK)
  auf das Paket anwenden.

Am 29.11. mit registriertem Paket geprueft: Start von App und Dienst (beide mit
Paketidentitaet), Abfragen und Schalten der Startaufgabe. Noch offen: Start des
Dienstes bei der Anmeldung, Store-Update bei laufendem Dienst, OneNote-Import.

Die Startaufgabe sehen nur Prozesse mit Paketidentitaet. Programme ausserhalb des
Paketordners, die die App startet (etwa Windows PowerShell), haben keine; deshalb
schaltet das gepackte Backend die Aufgabe (`--startup-task`).

Wer vom NSIS-Installer auf das Store-Paket wechselt, behaelt NoteBase, App-Profil
und MCP-Freigaben: Vorhandene Dateien unter `%APPDATA%`/`%LOCALAPPDATA%` nutzt das
Paket an Ort und Stelle, nur neu angelegte Dateien landen im Paketordner. Beide
Fassungen nicht gleichzeitig betreiben, sie wuerden denselben Port belegen.

Fuer die Einreichung ausserhalb des Codes noetig: Entwicklerkonto in Partner
Center (fuer kostenpflichtigen Verkauf laut Microsoft ein Firmenkonto; die
Kontoart ist spaeter nicht aenderbar), Steuer- und Auszahlungsprofil,
Namensreservierung, Produkttyp „MSIX“, Beschreibung, Screenshots (nur
`examples/demo-notebase`), Datenschutzerklaerung als URL, Supportkontakt,
Altersfreigabe-Fragebogen, Preis und Maerkte sowie eine Begruendung fuer
`runFullTrust` (Electron-Desktop-App mit lokalem Dienst).

## Pfade und Betrieb

- Ressourcen: `process.resourcesPath/backend`; Frontend und Desktopcode liegen im ASAR-Paket.
- App-Profil und lokale MCP-Freigaben: Benutzerprofil von NickNotes, standardmaessig `%APPDATA%\NickNotes`.
- NoteBase: vom Benutzer gewaehlter Ort; keine Schreibvorgaenge in den Installationsordner.
- Tests: `NICKNOTES_USER_DATA` und `NICKNOTES_PORT` fuer ein isoliertes Profil und einen eigenen Port.
- Ein App-Prozess und ein NickNotes-Dienst pro Benutzerprofil. Ohne Hintergrundbetrieb endet der Dienst mit der App; mit Hintergrundbetrieb startet er per `HKCU\…\Run` (Store-Paket: Startaufgabe) mit Windows. Installer und Deinstallation beenden ihn; die Deinstallation entfernt den Autostart. Fremde Prozesse auf einem belegten Port werden nicht beendet.

Der Renderer verwendet `nicknotes://app`, eine Content-Security-Policy, Context Isolation und eine schmale IPC-Bridge. Das Backend bindet ausschliesslich Loopback. Der interne App-Schluessel wird beim Start erzeugt und nicht in URLs oder der NoteBase gespeichert.

## Datenformat und Rueckweg

Formatversion 2 entfernt die alten Assistant-/Provider-Einstellungen und konsolidiert Tagdefinitionen in `.system/tag_groups.json`. Vorherige Konfigurationen und Migrationsnachweise bleiben lokal in `.system/migrations`. Widerspruechliche Definitionsquellen brechen vor inhaltlichen Aenderungen ab. Veraltete Projektionen werden neu aufgebaut. Aeltere Programmfassungen verstehen die neue Todo-Historie nicht vollstaendig; ein Downgrade ist deshalb kein unterstuetzter Rueckweg. Fuer einen Rueckweg die gesicherte NoteBase mit der passenden Programmfassung verwenden.

Unterbrochene Quelldateiaktionen stehen geraetelokal unter `%LOCALAPPDATA%/NickNotes/notebases/<NoteBase>/recovery`. Die App bietet in **Einstellungen → Allgemein** Wiederherstellung oder bewusstes Beibehalten an. Vor einer Wiederherstellung wird der aktuelle Stand erneut gesichert. Ein Index kann daraus neu aufgebaut werden; er ist kein Ersatz fuer eine Datensicherung.

Alte lokal gespeicherte Assistant-Schluessel werden nicht mehr gelesen. Falls eine
Vorversion `%APPDATA%\NickNotes\assistant-secrets.json` angelegt hat, ist diese
NickNotes-eigene Datei obsolet und kann aus dem Profil geloescht werden. Der
Kandidat liest oder loescht keine fremden Provider-Zugangsdaten und veraendert
keine Benutzer-Umgebungsvariablen. Bei einem frueher bewusst abweichend gesetzten
Secret-Store-Pfad liegt die alte Datei am damals gewaehlten Ort.

## Noch auszufuehrende VM-Abnahme

Die Installer-Abnahme uebernimmt der Benutzer. Weitere Installationsversuche oder
zusaetzliche Betriebssystemberechtigungen werden hier nicht benoetigt. Das
Testergebnis ist vor einer oeffentlichen Freigabe nachzutragen.

Die folgenden Schritte gehoeren zur Freigabe; sie wurden hier nicht als erledigt
verbucht. Fuer jede Zeile Betriebssystem, Paketversion, Ergebnis und Auffaelligkeiten
festhalten. Nur synthetische Inhalte verwenden.

| Schritt | Erwartetes Ergebnis |
| --- | --- |
| Installer und synthetische alte NoteBase in frische Windows-VM kopieren, Netzwerk trennen | Vollstaendige Installation ohne Node, Python, npm oder pip; Zielordner pro Benutzer waehlbar |
| App starten, NoteBase anlegen/oeffnen, Notiz/Task/Todo mit Tags erzeugen, Suche und Graph verwenden | Lokale Kernablaeufe funktionieren offline; Dateien liegen ausserhalb der Installation |
| Erststart der frischen Installation und Neustart messen | Zeit bis Fenster, nutzbarer Schnellerfassung und Backend getrennt festhalten; starke lokale Schwankungen vor Freigabe bewerten |
| Zwei externe Bearbeitungen und einen veralteten Editor-Save ausloesen | Externe Aenderung erscheint; Dirty-Draft bleibt erhalten; keine stille Ueberschreibung |
| Freigabe erstellen, Client verbinden und widerrufen | Nur freigegebene NoteBase zugaenglich, Schreiben braucht Schreibrecht, Widerruf greift sofort |
| App beenden; Vorgaengerversion installieren und auf Kandidaten aktualisieren, falls vorhanden | Ressourcen werden ersetzt; synthetische NoteBase und Migrationssicherungen bleiben erhalten |
| Port durch eigenen Testlistener belegen; App starten und wieder beenden | Kontrollierte Fehlermeldung; fremder Testlistener bleibt aktiv; kein verwaister eigener Backendprozess |
| Kandidaten deinstallieren | Programm entfernt, separat gewaehlte NoteBase mit unveraenderten Quelldateien erhalten |

Bei den lokalen Pakettests unterstuetzt `npm run smoke:desktop -- <EXE-Pfad>` auch
eine abweichende Paket-EXE. Dieser Entwickler-Testtreiber ist kein Bestandteil des
Installers und ersetzt die manuelle Abnahme auf dem Zielgeraet nicht.

## Freigabe vor einem oeffentlichen Download

Der normale Kandidat ist **nicht signiert**, besitzt App-ID `local.nicknotes.desktop` und steht unter MIT. Die Updatefunktion ist implementiert, in unsignierten Testpaketen aber deaktiviert. Drittanbieterhinweise sind enthalten. Die Signierung uebernimmt der Benutzer auf einem anderen Laptop; hier wird keine Identitaet eingerichtet und keine Signierung ausgefuehrt.

Noch erforderlich sind das signierte Endpaket vom Release-Laptop, die manuelle Installer-Abnahme und die ausdrueckliche Veroeffentlichung. Die Lizenzentscheidung MIT ist erfolgt. Private Signaturschluessel gehoeren nicht ins Repository. Installer, App und Backend werden auf gueltige zeitgestempelte Signaturen desselben erwarteten Herausgebers geprueft; Pruefsummen entstehen danach fuer genau diese Bytes.

Die [Windows-CI](../.github/workflows/windows.yml) baut und prueft Kandidaten. Main-Pushes veroeffentlichen nichts. Ein stabiler Versionstag erzeugt nach allen Pruefungen einen Release-Entwurf ohne Downloadassets; die signierten Enddateien werden spaeter vom Release-Laptop angehaengt. Die Actions sind auf feste offizielle Commits gepinnt. Die Nachweise vom 8. November beschreiben den damaligen Stand.

Eine frische Windows-VM muss vor der oeffentlichen Freigabe noch Installation ohne Entwicklertools, Offlinebetrieb, Upgrade einer synthetischen aelteren NoteBase und Deinstallation pruefen. Windows Sandbox ist auf dem Entwicklungsrechner nicht verfuegbar. Die lokale Paketabnahme ersetzt diesen Nachweis nicht. Linux/macOS benoetigen eigene Plattformabnahmen.

## Kontrollierter oeffentlicher Releaseablauf

Am 9. November festgelegt: Quellcode und Downloads sollen im selben oeffentlichen
GitHub-Repository liegen. Die Sichtbarkeit wurde hier nicht umgestellt. Die
folgenden Schritte sind implementiert beziehungsweise als bewusst manuelle
Abnahme/Signierung gekennzeichnet. Es wurde noch kein stabiler Tag oder
oeffentlicher Release erstellt.

1. Stabile Version in Paket und Lockfile setzen, Aenderungen und bekannte Grenzen
   dokumentieren. Ein Release-Tag wie `v2.1.0` muss exakt zur Paketversion und zum
   geprueften Commit passen. Ein normaler Push nach `main` bleibt Kandidaten-CI.
2. CI prueft und baut den Kandidaten aus diesem Stand und erzeugt erst nach
   Erfolg einen leeren **GitHub-Release-Entwurf**. Schreibrechte besitzt nur der
   Entwurfsjob. Die unsignierten CI-Installer bleiben Actions-Artefakte.
3. Auf dem anderen Laptop denselben sauberen Tag auschecken, mit vorhandener
   Identitaet `package:release` ausfuehren, Paket-Smoke und Signaturen pruefen,
   Manifest und Pruefsummen erstellen. `release:draft` prueft die Assets und den
   erfolgreichen Tag-CI-Lauf, bevor Installer, `latest.yml`, Blockmap, Manifest,
   Pruefsummen und Lizenzhinweise an den Entwurf angehaengt werden. Es wird dabei
   keine Signieridentitaet im CI oder beim Endbenutzer hinterlegt.
4. Installer-/Upgradeabnahme und Release Notes pruefen, dann bewusst in GitHub
   veroeffentlichen und den stabilen Release als Latest verwenden. RCs als Pre-Release kennzeichnen; stabile Clients erhalten
   ausschliesslich veroeffentlichte stabile Versionen. Nach Veroeffentlichung
   Assets nicht unter derselben Version austauschen; Korrektur mit neuer Version.
5. Oeffentlichen Download und Update von einer installierten Vorgaengerversion
   auf einem sauberen Windows-System pruefen. Eine erste Version muss den
   Update-Client bereits enthalten, damit spaetere Updates angeboten werden.

GitHub unterstuetzt [Release-Entwuerfe und deren ausdrueckliche Veroeffentlichung](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository).
Die eingesetzte Builder-Hauptversion bietet NSIS-Updates ueber
[`electron-updater` und Update-Metadaten](https://www.electron.build/v26/docs/features/auto-update/).

## Updateverhalten

Die Pruefung laeuft im Electron-Hauptprozess, nur fuer signierte Releasepakete.
Es gibt eine automatische Pruefung 30 Sekunden nach Backend-Bereitschaft und
danach alle vier Stunden sowie einen manuellen
Befehl **Nach Updates suchen**, sichtbare Versions-/Fortschritts-/Fehlermeldungen
sowie **Herunterladen** und **Jetzt neu starten und installieren**. Keine
Installationsunterbrechung ohne Zustimmung; offline bleibt die App benutzbar.
Pre-Releases und Downgrades werden fuer den stabilen Kanal ausgeschlossen.

Der Neustart muss den vorhandenen Schutz fuer Notiz- und Einstellungsentwuerfe
nutzen. Erst nach erfolgreicher Schliessfreigabe duerfen Backend und App beendet
und der Installer gestartet werden. Abbrechen, Speicherfehler oder Timeout
muessen auch den Update-Neustart abbrechen. Signaturpruefung fuer den erwarteten
Herausgeber konfigurieren und den Fehlerfall testen.

`stage:app` liefert den explizit aufgeloesten Desktop-Laufzeitbaum mit; der
Pakettest prueft Namen und Versionen gegen das Laufzeitmanifest.

MIT-Lizenz, Paketmetadaten, Anwender-README, Changelog, Support-/Fehlermeldeweg,
Sicherheitskontakt und eigenes App-/Installer-Icon sind enthalten. Vor der
oeffentlichen Umschaltung im Repository Private Vulnerability Reporting
aktivieren und die Windows-CI als Mergepflicht einrichten; diese Einstellungen
wurden hier nicht umgestellt. Signierung ist keine Zusage, dass Windows niemals
Warnungen anzeigt.

## Release Notes

`CHANGELOG.md` ist die einzige Quelle fuer Release Notes. Jede in der App
bemerkbare Aenderung bekommt im selben PR eine verstaendliche Zeile unter
`[Unreleased]` (Neu, Verbessert, Behoben, Wichtig beim Umstieg). Commit-Nachrichten
bleiben technisch und englisch; sie sind keine Release Notes.

Daraus entstehen drei Ansichten derselben Texte:

- der GitHub-Release (Body = Abschnitt der Version; alles nach `---` ist
  Downloadinformation und erscheint nicht in der App),
- der Update-Dialog vor dem Download (Release-Body der angebotenen Version),
- **Hilfe → Was ist neu** nach dem Update (im Paket gebuendelter Abschnitt).

Eine neue Version vorbereiten:

```powershell
npm run release:prepare -- 2.1.0
git switch -c release/2.1.0; git commit -am "release: 2.1.0"   # PR, gruene CI, Merge
git switch main; git pull; git tag v2.1.0; git push origin v2.1.0
```

Der Tag startet die Release-CI, die alles erneut prueft und den Entwurf anlegt.
Versionen folgen SemVer: Fehlerbehebungen erhoehen die dritte Stelle, neue
Funktionen die zweite, ein Formatwechsel der NoteBase die erste. Testfassungen
heissen `x.y.z-rc.n` und werden stabilen Clients nie angeboten.

## Repository und Signierung

Ein einziges oeffentliches Repository mit Quellcode und Releases ist fuer ein
MIT-Projekt der uebliche Weg. Ein privates Entwicklungs- plus oeffentliches
Release-Repository lohnt sich nur bei nicht oeffentlichem Quellcode; es verdoppelt
Pflege und Updatepfad. Kostenlose Open-Source-Signierung setzt ohnehin ein
oeffentliches Repository voraus. Vor der Umstellung: Verlauf auf Geheimnisse und
persoenliche Daten pruefen, GitHub Secret Scanning und Private Vulnerability
Reporting einschalten, `main` per Ruleset schuetzen (PR + gruene Windows-CI).

Der Updater erwartet Releases unter `DevNiklasRichter/NickNotes`; solange das
Repository privat ist, findet er keine Updates.

Signierwege fuer eine Einzelperson (Stand November 2026):

| Weg | Kosten | Herausgeber im Zertifikat | Wo signiert wird |
| --- | --- | --- | --- |
| Certum „Open Source Code Signing in the Cloud“ | etwa 50 EUR/Jahr | „Open Source Developer, <Name>“ | Laptop mit SimplySign Desktop; das Zertifikat erscheint im Windows-Zertifikatspeicher |
| SignPath Foundation | kostenlos | „SignPath Foundation“ | GitHub Actions; jede Signatur wird manuell freigegeben |
| Azure Artifact Signing | etwa 10 USD/Monat | eigener Name | nur fuer Einzelpersonen aus USA/Kanada, fuer Deutschland nicht verfuegbar |

Entscheidung (14. November 2026): **SignPath Foundation**, kostenlos. Herausgeber
im Installer ist dann „SignPath Foundation“, nicht der eigene Name. Daraus folgt:

1. Signiert wird in GitHub Actions, nicht mehr auf einem Laptop. Die Release-CI
   baut, schickt die Dateien an SignPath, ein Freigabeberechtigter bestaetigt die
   Signatur, die CI haengt die signierten Dateien an den Entwurf. Der
   Laptop-Ablauf unten bleibt nur als Rueckfallweg mit eigenem Zertifikat.
2. Voraussetzungen fuer die Aufnahme: oeffentliches Repository, ein bereits
   veroeffentlichter (unsignierter) Release, MFA fuer GitHub und SignPath, ein
   Abschnitt „Code signing policy“ in README mit Rollen und Datenschutzhinweis
   (Updatepruefung gegen GitHub).
3. `NICKNOTES_PUBLISHER_NAME` wird „SignPath Foundation“. Der Updater akzeptiert
   genau einen Herausgeber; diesen Wert vor dem ersten stabilen Release festlegen.
4. Der erste oeffentliche Release ist deshalb unsigniert (Pre-Release ohne
   Auto-Update); erst danach folgt die Aufnahme bei SignPath und der erste
   signierte stabile Release.

Stand der Vorbereitung (15. November 2026):

- Das Repository ist oeffentlich; Private Vulnerability Reporting, Secret Scanning,
  Push Protection, CodeQL und das Ruleset fuer `main` (PR + Windows-CI `quality`)
  sind aktiv.
- Der Abschnitt „Code signing policy“ und der Datenschutzhinweis stehen im README.
  Der SignPath-Pflichthinweis wird erst nach der Aufnahme ergaenzt.
- Testkandidaten (`v2.1.0-rc.N`) werden von der CI gebaut, bekommen aber keinen
  Release-Entwurf; der unsignierte Installer wird von Hand an einen Pre-Release
  angehaengt (`gh release create <Tag> --prerelease`). Stabile Tags (`v2.1.0`)
  erzeugen weiter den Entwurf.
- Noch offen: MFA fuer GitHub und SignPath, der Antrag bei SignPath, danach die
  Signatur-Action in der Release-CI (braucht Projekt- und Organisations-ID von
  SignPath, die erst nach der Aufnahme vorliegen) und gegebenenfalls ein Schalter,
  der die automatische Updatepruefung abschaltet.

Kein Zertifikat beseitigt SmartScreen-Hinweise sofort; die Reputation waechst mit
Downloads.

## Uebergabe an den Signier-Laptop

Dieser Abschnitt ist eine Anleitung fuer spaeter; er wurde hier nicht ausgefuehrt.
Vorher stabile Paket-/Lockversion setzen, Changelog um genau diese Version
ergaenzen, auf `main` pruefen/committen und den passenden `v<Version>`-Tag pushen.
Die CI muss bestanden und den leeren Entwurf angelegt haben.

Auf dem anderen Windows-Laptop denselben Tag sauber auschecken, die dokumentierten
Node-/Python-Buildvoraussetzungen installieren und die vorhandene Signieridentitaet
entsprechend electron-builder konfigurieren. Beispielsweise liest der Builder
`WIN_CSC_LINK`/`WIN_CSC_KEY_PASSWORD`; fuer ein vorhandenes Windows-Zertifikat kann
optional `NICKNOTES_CERTIFICATE_SUBJECT_NAME` gesetzt werden. Keine Schluessel oder
Passwoerter in Dateien dieses Repositories speichern. GitHub CLI (`gh`) wird zum
Anhaengen benoetigt; dessen Anmeldung verbleibt auf dem Laptop.

```powershell
$env:NICKNOTES_PUBLISHER_NAME = 'Exakter Common Name des eigenen Zertifikats'
npm ci
npm run package:release
npm run verify:package
npm run smoke:desktop
npm run release:checksums
npm run release:verify
npm run release:draft
```

`package:release` verweigert RC-Versionen, fehlende Notes, einen schmutzigen oder
nicht zum Tag passenden Checkout und fehlende Herausgeberkonfiguration. Der
Release-Builder erzwingt die Signierung; der Backend-EXE ausserhalb von ASAR wird
ausdruecklich einbezogen. Update-Metadaten entstehen aus dem signierten Installer.
`release:verify` liest nur: korrekte Versionen, Update-Hash, Paketlizenz,
Herausgeberkonfiguration, Windows-Signaturen und vollstaendige SHA256-Liste.
`release:draft` haengt nur an unveroeffentlichte Entwuerfe an; es veroeffentlicht
nichts. Nach manueller Abnahme den fertigen Entwurf in GitHub bewusst publizieren.
