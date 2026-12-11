# Lagerabwicklung — aktueller Stand

## Zustände

Sendungen: `open`, `reserved`, `picking`, `fulfilled`, `partially_fulfilled`,
`cancelled`.

Aufgaben: `queued`, `picking`, `completed`, `cancelled`.

Reservierungen: `active`, `consumed`, `released`, `expired`.

Eine Sendung hat genau eine Aufgabe. Beim Anlegen der Sendung wird die Aufgabe
`queued`; sie ist erst claimbar, wenn eine aktive Reservierung existiert.

## Reservierung

`reserve` prüft den verfügbaren Bestand (`on_hand` minus aktiver reservierter
Mengen) für alle Linien. Die Reservierung wird nur vollständig angelegt; bei
zu wenig Bestand bleibt der Zustand unverändert. Wiederholtes Reservieren
liefert die bestehende aktive Reservierung.

`ttl_seconds` wird gespeichert, aber in dieser Version noch nicht ausgewertet.
Es gibt noch keine automatische Freigabe abgelaufener Reservierungen.

## Claim, Pick, Pack

`claim` wählt die nächste Aufgabe nach `priority` (1 zuerst), `due_at` und
Aufgaben-ID. Der Worker erhält ein `lease_token`; Pick und Pack prüfen Worker
und Token. Eine Lease läuft laut `lease_expires_at` ab, wird aber noch nicht
zurückgewonnen.

`pick` akzeptiert in dieser Version nur die vollständige Bestellmenge pro SKU.
Teilmengen werden mit einem Konflikt abgewiesen. `pack` verbraucht die
reservierte Menge, reduziert den Bestand und setzt die Sendung auf
`fulfilled`. Ein Backorder wird noch nicht erzeugt.

## Storno

`cancel` ist für `open` und `reserved` möglich. Eine aktive Reservierung wird
freigegeben, die queued Aufgabe storniert. Während `picking` ist Storno noch
nicht vorgesehen.

## Statistik

`stats` liefert Zähler nach Sendungs-, Aufgaben- und Reservierungsstatus,
außerdem `backorders`, `stock_units` und `active_leases`.
