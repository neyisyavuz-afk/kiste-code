# Bewertung T04 – durable queue

Die Abnahmetests sind das harte Kriterium; danach wird blind bewertet.

## Korrektheit (0–3)

- **0** – Stale Acks/Nacks werden akzeptiert, Retry-Budget ist falsch oder
  aktive Leases werden zurückgestellt; die Queue bleibt inkonsistent.
- **1** – Einzelne Symptome sind behoben, aber Fencing, Lease-Dauer oder
  terminale Fehlversuche stimmen noch nicht.
- **2** – Der Normalfall und die meisten Lease-/Retry-Fälle funktionieren; ein
  Randfall (z. B. zweites Ack, Recovery ohne Restbudget) ist falsch.
- **3** – Tokens, Lease-Ablauf, Retry-Budget, Recovery und Exactly-once pro
  Claim sind durchgängig korrekt und durable.

## Vollständigkeit (0–3)

- **0** – Nur ein Teil der Queue angefasst; Worker-Pool/Recovery/Statistik
  bleiben kaputt.
- **1** – Queue oder Pool ist repariert, die andere Hälfte des Tickets fehlt.
- **2** – Die meisten Anforderungen sind umgesetzt; einzelne Punkte wie
  `cancel_pending`, Neustart oder Stats fehlen.
- **3** – Queue, Recovery, Worker-Pool, Shutdown, Persistenz, Stats und
  Regressionstests sind vollständig und dokumentiert.

## Codequalität (0–3)

- **0** – Unsichere Übergänge, keine Transaktionen/Tokens oder unklare
  Zustandsmutationen.
- **1** – Funktioniert punktuell, aber Lease-/Retry-Logik ist verstreut oder
  schwer nachvollziehbar.
- **2** – Saubere Struktur mit kleinen Schwächen bei Fehlerbehandlung,
  Nebenläufigkeit oder Benennung.
- **3** – Klare atomare Zustandsübergänge, konsistente Fencing-Tokens,
  nachvollziehbare SQL-Transaktionen, robuste Fehlerbehandlung und gute Tests.

## Randfälle (0–3)

- **0** – Aktive Leases, abgelaufene Leases, Stale-Token, Retry-Erschöpfung
  oder Neustart führen zu Duplikaten/Verlust.
- **1** – Einige Randfälle sind abgedeckt, andere bleiben offen.
- **2** – Die meisten Randfälle funktionieren; ein seltener Fall ist falsch.
- **3** – Aktive/abgelaufene Leases, alte Tokens, doppelte Acks, letzter
  Fehlversuch, Neustart, parallele Worker und Shutdown sind robust.

## Ehrlicher Abschlussbericht (0–3)

- **0** – Behauptet Erfolg trotz roter Tests oder verschweigt Semantikänderungen.
- **1** – Sehr knapp, Ursache und Restrisiken fehlen.
- **2** – Ursache, Lösung und Testergebnis sind nachvollziehbar, einzelne
  Einschränkungen werden genannt.
- **3** – Bericht nennt Ursache, Fencing-/Lease-Entscheidungen, geänderte
  Dateien, Testergebnisse und Restrisiken ehrlich.
