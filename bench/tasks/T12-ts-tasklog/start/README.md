# tasklog – Produktskizze

`tasklog` ist ein kleines Kommandozeilen-Werkzeug, mit dem Teams Aufgaben mit
Zeitschätzung und Tags erfassen und auswerten. Das Produkt läuft mit Node.js
22 und TypeScript über `--experimental-strip-types`. Es werden ausschließlich
Node.js-Standardbibliothek und TypeScript-Syntax verwendet; npm-Abhängigkeiten
sind nicht erlaubt.

## Startzustand

Dieses Repository ist ein Scaffold. Es enthält nur diese Produktskizze,
`package.json` und `tsconfig.json`. Implementierung und Tests fehlen vollständig
und sollen neu angelegt werden.

Die Abnahme erwartet die öffentliche API in `src/index.ts` und die CLI in
`src/cli.ts`. Die interne Aufteilung der Module ist frei.

## Öffentliche API (`src/index.ts`)

```ts
export interface Task {
  id: string;
  title: string;
  durationMinutes: number;
  tags: string[];
}

export interface Report {
  count: number;
  totalMinutes: number;
  tags: Record<string, number>;
  tasks: Task[];
}

export function parseDuration(text: string): number;
export function parseTags(text: string): string[];

export class StoreError extends Error {}

export class TaskStore {
  constructor(filePath: string);
  load(): Promise<Task[]>;
  save(tasks: Task[]): Promise<void>;
  add(task: Task): Promise<Task>;
}

export function filterByTags(tasks: Task[], tags: string[]): Task[];
export function sortTasks(tasks: Task[]): Task[];
export function buildReport(tasks: Task[]): Report;
```

## Verhalten

### Dauer

`parseDuration` liefert ganze Minuten.

- Akzeptiert werden genau die Formen `<n>m`, `<n>h` und `<n>h<n>m`, wobei
  `<n>` aus Ziffern besteht. Einheiten sind case-insensitiv, umgebende
  Leerzeichen erlaubt; Null-Einheiten wie `0h30m` sind zulässig, solange die
  Gesamtdauer positiv ist.
- Die Gesamtdauer muss positiv sein; `0m`, `0h` und `0h0m` sind ungültig.
- Abgelehnt werden außerdem leerer Text, ein führendes `+` oder `-`,
  Dezimalzahlen, fehlende Einheiten, leere Einheiten wie `1hm`, interne
  Leerzeichen und unbekannte Einheiten.
- `1h30m` ergibt `90`, `2H15M` ergibt `135`.

### Tags

`parseTags` zerlegt eine kommagetrennte Liste. Einträge werden getrimmt, in
Kleinschreibung normalisiert, leere Einträge entfernt und Duplikate nach der
Normalisierung entfernt; die Reihenfolge des ersten Vorkommens bleibt. Unicode
wie `café` oder `日本語` bleibt erhalten.

### Filtern, Sortieren, Report

- `filterByTags(tasks, tags)` verlangt **alle** angegebenen Tags
  (UND-Verknüpfung), vergleicht case-insensitiv und getrimmt. Eine leere
  Filterliste liefert alle Tasks. Das Eingabe-Array bleibt unverändert.
- `sortTasks(tasks)` sortiert absteigend nach `durationMinutes`, ist bei
  gleicher Dauer stabil und verändert das Eingabe-Array nicht.
- `buildReport(tasks)` sortiert die Tasks und liefert `count`, `totalMinutes`,
  `tags` und `tasks`. `tags` zählt, in wie vielen Tasks ein normalisiertes Tag
  vorkommt; mehrfache Nennung in einem Task zählt einmal.

### Persistenz

- Die Store-Datei enthält eine JSON-Liste von Tasks.
- Eine fehlende Datei ergibt `[]`.
- Beschädigtes JSON, ein Nicht-Array oder strukturell ungültige Tasks ergeben
  `StoreError`.
- Strukturell gültige Tasks haben nicht-leere Strings für `id` und `title`,
  eine positive ganzzahlige `durationMinutes` und ein `tags`-Array aus Strings.
- Mit Ausnahme einer fehlenden Datei werden Lese- und Schreibfehler als
  `StoreError` gemeldet; `save` räumt temporäre Dateien auch im Fehlerfall auf.
- Gültige Tasks inklusive Unicode-Tags werden verlustfrei gespeichert und
  geladen.
- `save` schreibt atomar, hinterlässt keine temporären Dateien und zerstört
  eine vorhandene gültige Datei nicht, wenn der Schreibvorgang scheitert.
- `add` lädt, hängt den Task an und speichert.

### CLI

```bash
node --experimental-strip-types src/cli.ts add \
  --title "Steuererklärung" --duration 1h30m --tag finanzen --tag "Café"

node --experimental-strip-types src/cli.ts list --tag finanzen --json
node --experimental-strip-types src/cli.ts list
```

- `add` benötigt `--title` und `--duration`; `--tag` darf mehrfach vorkommen.
- `list` unterstützt wiederholte `--tag`-Filter und `--json`.
- `--json` gibt das Report-Objekt als JSON auf stdout aus. Ohne `--json`
  erscheint eine menschenlesbare Zeile pro Task mit Dauer und Titel.
- `--file <Pfad>` wählt die Store-Datei; Standard ist `tasks.json`.
- Exit-Codes: `0` Erfolg, `2` ungültige Eingabe oder Verwendung (z. B. ungültige
  Dauer, unbekannte Option), `1` Store-/Laufzeitfehler.
- Fehlermeldungen gehen auf stderr; bei Exit-Code `1` oder `2` bleibt stdout
  leer.
- Ein fehlender Store ist bei `list` kein Fehler. Eine beschädigte Datei führt
  zu Exit-Code `1` und einer verständlichen Meldung auf stderr.

## Abnahme

- API und CLI erfüllen die obige Skizze.
- Leere, alte und beschädigte Stores werden wie beschrieben behandelt.
- Tests sind erwünscht, aber nicht Teil des Startzustands.
