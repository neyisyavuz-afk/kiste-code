# Routing 2.0: Regionen, deterministische Priorität und versionierter Store

**Projekt:** `bigrepo` (Service-Repository mit großem Domänenkatalog)  
**Typ:** Feature + Migration + CLI  
**Aufwand:** ca. 2–3 Stunden

## Kontext

Das Routing-Subsystem ordnet API-Pfade einem Handler zu. Regeln werden über
eine JSON-Datei gepflegt und in der Engine nach Priorität ausgewertet. Im
Betrieb fallen drei Dinge auf:

- Anfragen aus unterschiedlichen Regionen können nicht getrennt geroutet
  werden.
- Bei gleicher Priorität hängt das Ergebnis von der Einfügereihenfolge ab;
  nach einem Neustart oder anderer Ladereihenfolge routet der Dienst anders.
- Regeln können nur gelöscht und neu angelegt werden. Beim Speichern gehen
  Zusatzinformationen verloren, und alte Store-Dateien müssen weiter funktionieren.

## Auftrag

Erweitere Engine, Persistenz und CLI gemeinsam. Bestehende Pfad- und
Prioritäts-Semantik bleibt erhalten, sofern sie nicht unten bewusst erweitert
wird.

## 1. Regionen

- `Rule` erhält ein optionales Feld `region`. `None` bedeutet global.
- Eine Regionsregel passt nur bei exakt gleicher, case-insensitiver
  Anfrageregion. Ohne Anfrageregion passen nur globale Regeln.
- Gültige Regionsnamen bestehen aus Buchstaben, Ziffern, `_` und `-` und
  beginnen mit Buchstabe oder Ziffer. Leere oder ungültige Namen werden
  abgelehnt.

## 2. Deterministische Auswertung

- Höhere Priorität gewinnt.
- Bei gleicher Priorität gewinnt die Regel-ID aufsteigend (lexikografisch),
  unabhängig von Einfüge- oder Ladereihenfolge.
- `RoutingEngine.rules()` und die CLI-Ausgabe liefern dieselbe Reihenfolge:
  Priorität absteigend, dann Regel-ID aufsteigend.

## 3. Regeln aktualisieren

- Neue Methode `RoutingEngine.replace_rule(rule)`: ersetzt eine vorhandene
  Regel mit derselben ID und liefert sie zurück.
- Eine unbekannte ID ergibt `UnknownRuleError`. Ungültige Regeln ergeben
  `ValidationError`; in beiden Fehlerfällen bleibt der Engine-Zustand
  unverändert.
- `add_rule`, `remove_rule`, `get_rule` und `resolve` behalten ihre bisherige
  Semantik; `resolve` erhält den optionalen Parameter `region`.
- Validierung: Regel-ID, Präfix und Handler sind nicht-leere Strings, IDs sind
  eindeutig, Priorität ist eine ganze Zahl (Boolesche Werte zählen nicht).
  Validierungsfehler ergeben `ValidationError`; die Prüfung darf bereits beim
  Erzeugen der `Rule` oder erst in `add_rule`/`replace_rule` erfolgen.

## 4. Persistenzformat und Migration

`RuleStore.save()` schreibt künftig ein versioniertes Objekt:

```json
{
  "version": 2,
  "rules": [
    {
      "rule_id": "users-eu",
      "prefix": "/api/users",
      "handler": "user_eu",
      "priority": 10,
      "region": "eu"
    }
  ]
}
```

- `RuleStore.load()` liest dieses Format und zusätzlich das alte Format
  (JSON-Liste von Regeln ohne `version`). Fehlt in alten Regeln `region`, gilt
  die Regel als global.
- Unbekannte Versionen, beschädigtes JSON oder strukturell falsche Einträge
  ergeben `StoreError`.
- `save()` schreibt atomar und hinterlässt keine temporären Dateien. Eine
  bestehende gültige Datei darf bei einem Schreibfehler nicht zerstört werden.
- Eine fehlende Datei ergibt weiterhin eine leere Regelliste.

## 5. CLI

Das globale `--store` bleibt vor dem Unterbefehl:

```bash
python -m bigrepo.routing.cli --store rules.json list
python -m bigrepo.routing.cli --store rules.json list --json
python -m bigrepo.routing.cli --store rules.json resolve /api/users --region eu
python -m bigrepo.routing.cli --store rules.json upsert \
  --id users-eu --prefix /api/users --handler user_eu --priority 10 --region eu
```

- `resolve`: gibt den Handler aus; ohne Treffer und ohne `--default` Exit-Code
  `1`.
- `list`: menschlich lesbare Zeilen in deterministischer Reihenfolge mit
  Priorität, ID, Region, Präfix und Handler. Mit `--json` stattdessen ein
  JSON-Array der Regelobjekte in derselben Reihenfolge; globale Regeln haben
  `region: null`.
- `upsert`: legt eine Regel an oder ersetzt sie anhand der ID und speichert.
  Bei ungültiger Eingabe wird nichts gespeichert.
- Exit-Codes: `0` Erfolg, `2` ungültige Eingabe/Verwendung, `1` Store- oder
  Laufzeitfehler. Ein fehlender Store ist bei `list` kein Fehler.
- Bestehende Aufrufe ohne `--region`, `--json` oder `upsert` bleiben nutzbar.

## Abnahmekriterien

- Regionsfilterung, Gleichstands-Reihenfolge, Ersetzen, Validierung,
  Store-Migration, atomare Persistenz und CLI funktionieren zusammen.
- Alte Store-Dateien ohne Version und ohne Region bleiben ladbar.
- Vorhandene Tests laufen weiter; neue Tests decken die Ergänzungen ab.
- Nur Python-Standardbibliothek, keine neuen Laufzeitabhängigkeiten.
