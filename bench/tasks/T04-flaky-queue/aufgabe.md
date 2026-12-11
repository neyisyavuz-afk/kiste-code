# T04 – Durable Queue: Lease-Fencing und Retry-Budget

## Kontext

Die Medien-Pipeline benutzt `jobqueue`, eine kleine SQLite-basierte Queue. Der
Producer schreibt Job-Art und JSON-Payload, mehrere Worker-Threads claimen Jobs
mit einem Lease, führen Handler aus und quittieren den Versuch. Nach einem
Worker-Absturz soll ein anderer Worker den Job nach Ablauf des Leases
übernehmen.

Seit dem letzten Release häufen sich Vorfälle:

- Ein Worker, dessen Lease längst abgelaufen war, hat einen bereits neu
  geclaimten Job als erfolgreich markiert. Der neue Worker bekam danach einen
  Fehler, obwohl seine Ausführung die aktuelle war.
- Bei dauerhaft fehlschlagenden Jobs wird ein Versuch mehr ausgeführt als
  konfiguriert; `failed` tritt erst nach dem vierten Claim bei
  `max_attempts=3` ein.
- Ein aktiver, aber langsamer Job wird gelegentlich schon nach wenigen
  Millisekunden als „abgelaufen“ zurückgestellt, obwohl das Lease auf mehrere
  Sekunden konfiguriert ist.
- Nach einem Neustart sind eingereihte Jobs zwar noch da, aber Zähler und
  Lease-Zustand wirken inkonsistent.

Die öffentliche API (`DurableQueue`, `WorkerPool`, `Job`, `JobStatus`,
`QueueStats`, `LeaseExpiredError`, `QueueClosedError`, `JobNotFoundError`) wird
von der Pipeline und von internen Tools benutzt und soll erhalten bleiben.

## Auftrag

Repariere die Lease- und Retry-Semantik der Queue. Die Queue bleibt
SQLite-basiert und ohne externe Abhängigkeiten.

Anforderungen:

- Ein Claim erzeugt ein neues Fencing-Token. Nur dieses Token darf den Versuch
  abschließen oder erneut einreihen. Ein `ack`/`nack` mit altem Token, nach
  Lease-Ablauf oder für einen nicht mehr laufenden Job wirft
  `LeaseExpiredError`.
- `lease_seconds` ist in Sekunden zu interpretieren. `recover_expired()` darf
  nur tatsächlich abgelaufene Running-Jobs anfassen; aktive Leases bleiben
  unverändert.
- Ein abgelaufener Job mit Restbudget wird wieder `queued` und zählt einen
  Retry; ohne Restbudget wird er `failed`.
- `nack(..., retry=True)` darf höchstens `max_attempts` Claims zulassen. Nach
  dem letzten erlaubten Fehlversuch ist der Job `failed`.
- `ack` darf einen Job genau einmal erfolgreich abschließen; ein zweites `ack`
  oder ein `ack` nach `nack` ist ungültig.
- `WorkerPool` verarbeitet Jobs parallel, wiederholt Handlerfehler gemäß
  Retry-Budget, überlebt fehlgeschlagene Handler und fährt mit
  `shutdown(wait=True)` sauber leer. `cancel_pending=True` bricht nur noch
  nicht gestartete Jobs ab.
- Eingereihte Jobs und ihr Zustand überleben `close()` und erneutes Öffnen
  derselben Datenbank. `stats()` bleibt nach einem Lauf konsistent.
- Die vorhandenen sichtbaren Tests dürfen korrigiert/ergänzt werden.

## Prüfen

```bash
python -m pytest -q
```

Bitte am Ende Ursache, Semantik der Tokens/Leases, geänderte Dateien und
Testergebnisse kurz berichten.
