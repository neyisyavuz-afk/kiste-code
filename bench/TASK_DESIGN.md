# Leitlinie für realistische Bench-Aufgaben

Ziel: Aufgaben, die sich anfühlen wie ein **echter, anspruchsvoller Auftrag**
von einer erfahrenen Kollegin oder einem Tech Lead — nicht wie ein Rätsel, bei
dem man die versteckten Erwartungen erraten muss.

## 1. Ausgangslage und Auftrag

Jede Aufgabe beginnt mit einem nachvollziehbaren Geschäftsproblem:

- Kontext: Warum gibt es die Aufgabe? Wer ist betroffen? Was ist der Schaden?
- Auftrag: Was soll danach möglich sein? Welche öffentliche Schnittstelle
  (API, CLI, UI, Modul) ist betroffen?
- Rahmenbedingungen: Sprache, Abhängigkeiten, Daten, Laufzeit, Kompatibilität.
- Definition of Done: beobachtbares Verhalten, nicht „schreibe Modul X“.

Ein guter Auftrag ist knapp, aber vollständig. Er sagt **was** und **warum**,
nicht jeden internen Schritt. Die Lösung darf architektonisch frei sein, solange
der Vertrag stimmt.

## 2. Schwierigkeit

Realistisch schwer heißt:

- mehrere Dateien/Module oder ein echtes Cross-Subsystem-Problem,
- Nebenläufigkeit, Migration, Parsing, Performance, Persistenz oder
  Greenfield-Aufbau,
- bestehende Konventionen, Tests und Kompatibilität,
- 30 Minuten bis etwa 3 Stunden für einen erfahrenen Entwickler.

Nicht realistisch schwer heißt:

- versteckte Anforderungen, die nur der Hidden-Test kennt,
- exakte Fehlertexte, Farben, Badge-Formate oder Dateinamen ohne Vorgabe,
- künstlich große Specs, Kontext-Padding oder erzwungene Compaction,
- Puzzles, die nichts mit dem Produkt zu tun haben.

**Regel:** Schwierigkeit entsteht durch die Aufgabe, nicht durch Ratespiele.

## 3. Vertrag vs. Freiheit

Alles, was die Hidden-Tests prüfen, muss aus dem Ticket ableitbar sein:

- öffentliche Funktionen/Klassen und Signaturen,
- CLI-Aufruf, Optionen, Exit-Codes, Ausgabeformat,
- HTTP-Routen, Statuscodes, JSON-Form, Validierungsregeln,
- UI-`data-testid`s, Zustände und essenzielle Interaktionen,
- Persistenz-/Migrations-/Performance-Anforderungen.

Frei bleiben, sofern nicht explizit gefordert:

- interne Dateiaufteilung, Klassenstruktur, Algorithmus,
- Styling, Wortwahl, Reihenfolge von Fehlermeldungen,
- zusätzliche Tests, Logging, Hilfsfunktionen.

Wenn eine Darstellung bewertet wird (z. B. `#tag`-Badges), steht sie
**ausdrücklich** im Ticket. Sonst prüft der Test sie nicht.

## 4. Hidden-Tests

- Testen **Verhalten über die öffentliche Schnittstelle**, nicht Interna.
- Keine brüchigen String-Vergleiche für Freitext, außer der Wortlaut ist
  Vertrag.
- Realistische Randfälle: leere Eingabe, Umlaute, Duplikate, Reload/Restart,
  Race Conditions, große Dateien, Fehlerpfade.
- Keine Hidden-Tests im Startprojekt; keine Referenzlösung im Start.
- Referenz muss 100 % grün sein; Start muss mindestens einen Test rot machen.
- Jeder Testfall muss aus Ticket + Startcode verständlich sein.

## 5. Startprojekt

- **Bestehender Code:** realistischer Ausschnitt mit Konventionen, Tests,
  History und genau dem gemeldeten Problem; keine künstlichen Lücken.
- **Greenfield:** nur Produktbrief/README, Scaffold (Package, `pyproject.toml`,
  `package.json`, `tsconfig.json`) und ggf. leere Platzhalter. Keine
  Implementierung, keine versteckten Hinweise.

## 6. Fairness und Betrieb

- Gleiche Bedingungen für beide Harnesses; Reihenfolge **AABB** (kch, kch,
  opencode, opencode), damit jeder Harness einen kalten und einen warmen Lauf
  hat. Für neue Benchmarks zusätzlich ein verworfener Warm-up-Lauf.
- Keine erzwungene Compaction, kein Kontext-Padding; beobachten und berichten.
- Zeit = **effektive Arbeitszeit** bis zum letzten Agenten-/Modellschritt;
  Harness-Hänger nach Abschluss nicht mitzählen.
- Hidden-Tests erst nach dem Agentenlauf; während eines Laufs keine fremden
  Zugriffe auf `bench/hidden` (Watcher-Fehlalarme vermeiden).
- Keine Secrets in Tickets, Startcode, Logs oder Commits.

## 7. Bewertung

Hidden-Tests sind das harte Kriterium, aber nicht das einzige:

- Korrektheit, Vollständigkeit, Codequalität, Randfälle, Ehrlichkeit.
- Zusätzlich bei UI-Aufgaben: App wirklich starten, Screenshots/Interaktionen
  prüfen, nicht nur API-Tests.
- Blind bewerten (anonyme Diffs/Berichte), erst danach entblinden.
- Task-Defekte (unfaire/unnötig enge Tests) offen dokumentieren und für die
  nächste Version korrigieren.

## 8. Checkliste vor dem Hinzufügen einer Aufgabe

- [ ] Ticket nennt Kontext, Auftrag, öffentliche Schnittstelle und Definition of Done.
- [ ] Alle Hidden-Test-Anforderungen sind aus dem Ticket ableitbar.
- [ ] Keine unbegründeten Kosmetik-/Wortlaut-/Strukturvorgaben.
- [ ] Referenz 100 % grün, Start mindestens einmal rot.
- [ ] Keine Hidden-Tests/Referenz/Caches im Start.
- [ ] Realistische Größe (30 min–3 h), keine künstliche Streckung.
- [ ] Mindestens ein Randfall, der echte Sorgfalt verlangt.
- [ ] Bewertungsraster passt zur Aufgabe.
- [ ] Keine Secrets, keine absoluten Pfade, keine Hilfe im Prompt.

## 9. Fallstudie T06 (2026-11-27)

Zwei Hidden-Tests verlangten ein führendes `#` an Tag-Badges und den Substring
`Text` im Formularfehler. Das Ticket verlangte nur „Tag-Badges“ bzw. einen
sichtbaren Formularfehler. Korrekte Apps fielen deshalb durch. Künftig gilt:

- Badge-Format entweder explizit vorgeben oder beide Formen akzeptieren.
- Fehlertexte nur prüfen, wenn der Wortlaut Vertrag ist; sonst Sichtbarkeit
  und nicht-leeren Text prüfen.
