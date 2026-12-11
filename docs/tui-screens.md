# kch-TUI: Bildschirmabzüge (100 × 40)

Echte Terminal-Abzüge: prompt_toolkit schreibt seine Escape-Sequenzen in einen Terminal-Emulator (pyte), der Text ist das, was ein Mensch sieht (ohne Farben). Erzeugt und geprüft von `tests/test_tui_snapshots.py` (Snapshot-Tests; neu erzeugen mit `KCH_UPDATE_SNAPSHOTS=1`). Variable Werte (Zeiten, Token, Laufnamen) sind ersetzt.

Farben (Theme `dark`, auch `light`/`mono`): Akzent KIste-Rot für Marke, Eingabe-Prompt und Rahmen; Grün für `●` fertiger Werkzeuge, „Tests grün“ und Diff-Zeilen mit `+`; Rot für Fehler, Diff mit `−` und den Modus „Alles erlaubt“; Blau für „Fragen“, Violett für „Plan“; alles Nebensächliche gedämpft grau.

## Ein Auftrag: Werkzeuge, Diff, Markdown-Antwort, kompakter Bericht

```text
 kch  repo  ⎇ main  ◆ qwen38-uncensored  ⚠ ohne Sandbox                   ctx ▱▱▱▱▱▱▱▱▱▱ ~N/150k

● edit_file  calc.py  +1 −1
  ⎿ calc.py geändert.
    --- a/calc.py
    +++ b/calc.py
    @@ -1,4 +1,4 @@
     def add(a, b):
    -    return a - b
    +    return a + b

    … 1 weitere Zeilen (/trace, Bericht)
● run_tests
  ⎿ Tests grün (exit 0, N.NNs): python -m pytest -q
    Fakten: 2 passed · beim Start 2 Tests · neue Testfunktionen ±0

    Ausgabe:
    ..                                                                       [100%]
    2 passed in N.NNs
● Ergebnis
  • calc.add addiert jetzt
  • Tests grün

● finish  add repariert
── Bericht: abgeschlossen ────────────────────────────────────────────────────────────────────────
  add repariert
  Dateien
    In diesem Auftrag geändert (laut kch): 1 Datei: calc.py
    calc.py | 2 +-
    1 file changed, 1 insertion(+), 1 deletion(-)
  Tests  grün (exit 0) – 2 passed
  /report zeigt den ganzen Bericht (Endkontrolle, Notizblock, Laufdaten)
──────────────────────────────────────────────────────────────────────────────────────────────────


────────────────────────────────────────────────────────────────────────────────────────────────────
›
────────────────────────────────────────────────────────────────────────────────────────────────────
 abgeschlossen                Tests grün · ↑N ↓N  Denken xhigh   ⏵ Auto-Bearbeiten  (Shift-Tab)
 /help Befehle · Shift-Tab Modus · Strg-O Denken · Strg-J Zeile · Strg-C Abbruch · Strg-D Ende
```

## Freigabe-Dialog (git push) mit „immer in diesem Projekt“

```text
 kch  repo  ⎇ main  ◆ qwen38-uncensored  ⚠ ohne Sandbox                   ctx ▱▱▱▱▱▱▱▱▱▱ ~N/150k

──── Neue Sitzung · Profil qwen38-uncensored · qwen3.8-27b-uncensored · Lauf JJJJMMTT-hhmmss… ────

› Veröffentliche den Stand

● shell  git push origin main  läuft …
















╭─ Freigabe nötig ──────────────────────────────────────────────────╮
│ $ git push origin main                                            │
│                                                                   │
│ git push veröffentlicht Commits                                   │
│                                                                   │
│ ❯ 1. Ja, einmal                                                   │
│   2. Immer (diese Sitzung)                                        │
│   3. Immer in diesem Projekt (dauerhafte Regel)                   │
│   4. Nein (Modell arbeitet ohne weiter)                           │
│                                                                   │
│ j einmal · a Sitzung · p Projekt · n nein · Esc/Strg-C = nein     │
╰───────────────────────────────────────────────────────────────────╯
────────────────────────────────────────────────────────────────────────────────────────────────────
›
────────────────────────────────────────────────────────────────────────────────────────────────────
 ⠿ ● shell läuft … (Strg-C bricht nur diesen Schritt ab) ↑N ↓N  Denken xhigh   ⏵ Auto-Bearbeiten
 /help Befehle · Shift-Tab Modus · Strg-O Denken · Strg-J Zeile · Strg-C Abbruch · Strg-D Ende
```

## Nach Shift-Tab: Plan-Modus in der Statuszeile

```text
 kch  repo  ⎇ main  ◆ qwen38-uncensored  ⚠ ohne Sandbox                   ctx ▱▱▱▱▱▱▱▱▱▱ ~N/150k

──── Neue Sitzung · Profil qwen38-uncensored · qwen3.8-27b-uncensored · Lauf JJJJMMTT-hhmmss… ────

  · Modus: Plan






























────────────────────────────────────────────────────────────────────────────────────────────────────
›
────────────────────────────────────────────────────────────────────────────────────────────────────
 bereit                                                   ↑N ↓N  Denken xhigh   ⏸ Plan  (Shift-Tab)
 /help Befehle · Shift-Tab Modus · Strg-O Denken · Strg-J Zeile · Strg-C Abbruch · Strg-D Ende
```
