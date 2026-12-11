# Greenfield: tasklog-CLI bauen

**Projekt:** `tasklog` (TypeScript/Node, Greenfield)  
**Typ:** Produktimplementierung  
**Aufwand:** ca. 2–3 Stunden

## Ausgangslage

Das Startprojekt enthält nur die Produktskizze, `package.json` und
`tsconfig.json`. Es gibt noch keinen Quellcode. Baue das Produkt aus der Skizze
in `README.md` vollständig auf.

## Auftrag

Implementiere die öffentliche API in `src/index.ts` und die CLI in
`src/cli.ts` so, dass die in der Produktskizze beschriebenen Funktionen und
Randfälle erfüllt sind. Die interne Modulaufteilung ist frei.

Kernfunktionen:

- Dauer-Parsing für `45m`, `2h`, `1h30m` inklusive Validierung,
- Tag-Normalisierung, UND-Filter und stabile Sortierung,
- Report-Objekt mit `count`, `totalMinutes`, `tags` und sortierten `tasks`,
- robuste JSON-Persistenz mit `StoreError`, atomarem Schreiben und
  Legacy-/Leerdatei-Verhalten,
- CLI mit `add`, `list`, `--tag`, `--json`, `--file` und den geforderten
  Exit-Codes.

Es dürfen keine npm-Abhängigkeiten hinzugefügt werden. Node.js 22 mit
`--experimental-strip-types` ist die Laufzeitumgebung. TypeScript-Features, die
eine Code-Generierung benötigen (Enums, Namespaces, Decorators), sind zu
vermeiden.

## Abnahmekriterien

- Die in `README.md` beschriebene API ist importierbar und verhält sich wie
  dokumentiert.
- Die CLI funktioniert ohne Installation und liefert maschinenlesbares JSON.
- Fehlende, leere und beschädigte Stores werden korrekt behandelt.
- Die Implementierung ist nachvollziehbar strukturiert und enthält eigene
  Tests.
