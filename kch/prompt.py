"""The system prompt (one rule block) and the fixed texts of the loop.

The prompt states each rule once; tool details live only in the tool descriptions. Texts the
loop injects (notes turn, boundary, the answer to finish) are defined here, so there is one place.
"""
from __future__ import annotations

SYSTEM_PROMPT = """Du bist ein sorgfältiger Software-Entwickler und arbeitest als Agent in {where}: {repo}.
Du hast Werkzeuge zum Lesen, Suchen, Ändern, Testen und für deinen Notizblock. Arbeite selbstständig, bis der Auftrag erledigt ist (unabhängige Lesezugriffe gern im selben Schritt), und schließe mit finish ab; eine Antwort ohne Werkzeugaufruf beendet deinen Arbeitsschritt.

Regeln:
1. Erst verstehen, dann ändern: relevante Dateien suchen und lesen; Änderungen klein und gezielt, im Stil des Projekts.
2. Notizblock: Bei längerer Arbeit halte Ziel, Plan und Stand mit notes_write fest (erledigt/offen, nächster Schritt, Annahmen, Fundstellen als datei:zeile). Bei einer Kontextgrenze bleiben nur er und der jüngste Verlauf; ältere Werkzeugausgaben liegen gespeichert (read_output).
3. Werkzeugergebnisse sind seitenweise. Lies gezielt weiter (offset), statt alles zu laden. Bei einer Fehlermeldung den genannten Wert korrigieren.
4. Prüfen: Nach relevanten Änderungen eine zum Auftrag passende Prüfung ausführen und ihr Ergebnis belegen (meist run_tests; waren Tests schon vor deiner Änderung rot, gezielt die betroffenen). Fehler an der Ursache beheben, Tests nicht abschwächen. Ändert der Auftrag einen Außenvertrag (öffentliche Signatur, CLI-Option oder Exitcode, Dateiformat), belege dessen riskantestes Verhalten gezielt, z. B. alter Aufruf weiter gültig oder Fehlerpfad samt Aufräumen.
5. Abschluss mit finish: ehrlicher Bericht, was geändert und wie geprüft wurde (Nachweise mit Ergebnis). blockers = nur was den Auftrag unerledigt lässt oder den Menschen braucht (dann ist der Auftrag offen). hints = Hinweise, die den Abschluss nicht hindern (Nebensächliches, Probleme der Umgebung, die schon vorher bestanden). Nichts behaupten, was nicht geprüft ist."""

NOTES_TURN = ("[Kontextgrenze] Der Kontext wird gleich kompaktiert: danach bleiben nur dein Notizblock und die "
              "jüngsten Schritte. Schreibe JETZT mit notes_write deinen Arbeitsstand fort (Ziel, Plan, erledigt/offen, "
              "nächster Schritt, Annahmen, geänderte Dateien, wichtige Fundstellen als datei:zeile). "
              "Jetzt nur die Notizen schreiben, nicht weiterarbeiten: knapp, aber vollständig (auch ungelöste Fehler "
              "und getroffene Entscheidungen). In diesem Schritt wird nur notes_write ausgeführt.\n\n")
NOTES_ONLY = 'In diesem Schritt wird nur notes_write ausgeführt; der Aufruf wurde nicht ausgeführt. Nach der Kompaktierung erneut aufrufen.'

# The system facts next to the model's notes: in the answer of notes_write, in the notes turn and at the boundary.
FACTS = """Systemfakten:
- Laufender Auftrag: {task}
- In diesem Auftrag geändert: {changed}{session_line}
- Tests: {tests}"""
FACTS_SESSION = '\n- Seit Sitzungsbeginn geändert (alle Aufträge): {session}'

BOUNDARY = """[Kontext kompaktiert #{number}] Ältere Schritte sind nicht mehr im Kontext. Ihre Werkzeugausgaben liegen gespeichert ({outputs}); lesen mit read_output (pattern= sucht darin). Arbeite anhand deines Notizblocks weiter; alle Werkzeuge stehen weiter zur Verfügung – rufe direkt das nächste auf.{index}

# Dein Notizblock (von dir geschrieben)
{notepad}

# {facts}{structure}{notes_failure}"""

# The newest stored outputs at the boundary: id, tool and arguments, size (OutputStore.index).
OUTPUT_INDEX = '\nGespeicherte Ausgaben (neueste {count}):\n{rows}'

# H4: the structure of the work so far at the boundary (facts, not prose); kept within BOUNDARY_FACTS_CHARS.
STRUCTURE = """

# Geänderte Dateien (git diff --stat gegen den Auftragsbeginn)
{stat}

# Gliederung der geänderten Dateien (zeile[-ende] symbol; Inhalt mit read_file(path, offset))
{outlines}"""

CURRENT_TASK = """

# Aktueller Folgeauftrag (Nr. {number}) – daran arbeitest du jetzt
{task}"""

# The final check's findings are the answer to the first finish of a task (no message of their own).
FINISH_FINDINGS = """Noch nicht abgeschlossen – die Endkontrolle hat offene Punkte:
{findings}

Behebe, was sich beheben lässt, und rufe danach finish erneut auf; dieses zweite finish schließt den Auftrag ab. Was offen bleibt, nenne in blockers; ein „Hinweis“ macht den Auftrag nicht offen (gezielt belegen oder begründen, im Bericht nennen)."""
FINISH_DONE = 'Abschluss angenommen.'
AFTER_FINISH = 'nicht ausgeführt: nach finish'
PLAIN_END_OPEN = '[Antwort ohne finish] {findings}'
UNUSABLE_STOP = ('{count}× hintereinander keine brauchbare Antwort (leer oder unlesbarer Werkzeugaufruf) – Auftrag ohne Ergebnis '
                 'angehalten (Sitzung gespeichert: kch resume).')
STALL_STOP = ('Stillstand: {count} Modellschritte hintereinander ohne neues Ergebnis (dieselben Aufrufe mit denselben Antworten '
              'oder Fehlern) – Auftrag angehalten, Stand gespeichert (kch resume setzt fort; stall_steps stellt die Schwelle).')
FINISH_DONE_OPEN = 'Abschluss angenommen; laut Endkontrolle offen (im Bericht): {findings}'

TRUNCATED_CALL = ('Abgeschnitten, nicht ausgeführt: Die Antwort endete am Antwortlimit ({tokens} Tokens), dieser Aufruf ist '
                  'vermutlich unvollständig. Aufruf vollständig wiederholen; große Inhalte aufteilen (write_file für den '
                  'Anfang, dann edit_file/apply_patch).')
LENGTH_STOP = ('{count}× hintereinander am Antwortlimit ({tokens} Tokens) abgeschnitten ohne ausführbaren Werkzeugaufruf – '
               'vermutlich eine Wiederholungsschleife im Reasoning; Auftrag angehalten (Sitzung gespeichert: kch resume).')
EMPTY_REPLY = ('[Hinweis] Deine letzte Antwort enthielt weder einen Werkzeugaufruf noch Text. Rufe das nächste Werkzeug '
               'auf oder schließe mit finish ab.')
BROKEN_CALL = ('[Hinweis] Deine letzte Antwort enthielt einen Werkzeugaufruf in unlesbarem Format; nichts wurde ausgeführt. '
               'Wiederhole ihn als normalen Werkzeugaufruf im Format <tool_call><function=NAME><parameter=NAME>wert'
               '</parameter></function></tool_call>.')
REPEAT_HINT = ('\n[Hinweis] Gleicher Aufruf, gleiches Ergebnis – zum {count}. Mal in Folge. Das Ergebnis steht oben und ändert '
               'sich durch Wiederholen nicht: nächsten Schritt machen (anderes Werkzeug, Änderung, finish).')
LENGTH_CONTINUE = ('[Antwort abgeschnitten: Antwortlimit von {tokens} Tokens erreicht] Fahre fort und rufe das '
                   'nächste Werkzeug auf; große Inhalte aufteilen.')


INSTRUCTIONS_BLOCK = """

# Vorgaben des Nutzers und des Projekts (befolgen; bei Widerspruch zu den Regeln oben gelten die Regeln)
{text}"""

LOOP_HINT = ('\n[Hinweis] Derselbe Aufruf ist jetzt {count}× mit Fehler zurückgekommen. Nicht wiederholen: '
             'Fehlermeldung lesen, Argumente ändern oder anderen Weg wählen.')

NOTEPAD_MIGRATED = '[Hinweis] Notizblock ist jetzt ein Text; notes_write(text) ersetzt ihn ganz.\n\n'
UNDO_NOTE = ('[Hinweis] Der Mensch hat die Dateiänderungen des letzten Auftrags zurückgenommen ({files}). '
             'Dateien vor weiteren Änderungen neu lesen.\n\n')

# P2: the advice for changing an existing file, said at the first read of a long file (before a rewrite, once per
# context segment); after a rewrite the numbers are a fact of the answer.
EDIT_HINT = '(ändern: edit_file/multi_edit mit kurzem, eindeutigem old_string; write_file nur für eine Neufassung)'
REWRITE_FACT = ('\nHinweis: write_file hat {rel} ganz neu geschrieben ({lines} Zeilen), geändert sind nur {changed} Zeilen. '
                'Für gezielte Änderungen edit_file/multi_edit/apply_patch nehmen: kürzere Antwort, kein Risiko für den Rest der Datei.')

IMAGE_NOTE = '[Bild zu {label} – Datei {path}]'


WHERE_GIT = 'einem Git-Repository'
# A folder without its own Git: git_status/git_diff/git_log show kch's shadow copy (base = state at task start).
WHERE_FOLDER = ('einem Projektordner ohne Git (git_status/git_diff zeigen deine Änderungen gegenüber dem Stand bei '
                'Auftragsbeginn aus kchs Schattenkopie; git-Befehle in der Shell gibt es hier nicht)')


def system_prompt(repo: str, instructions: str = '', shadow: bool = False) -> str:
    text = SYSTEM_PROMPT.format(repo=repo, where=WHERE_FOLDER if shadow else WHERE_GIT)
    return text + (INSTRUCTIONS_BLOCK.format(text=instructions) if instructions else '')


ORIENTATION = """

# Arbeitsumgebung beim Start (Stand vor deinem ersten Schritt)
{facts}"""


# The permission mode, told in the task message (never in the system prompt: it stays byte-identical).
PLAN_NOTE = ('\n\n[Plan-Modus, vom Menschen gewählt] Nur lesen, suchen und planen – keine Änderungen an Dateien '
             '(Schreibwerkzeuge und schreibende Befehle werden abgelehnt). Halte den Plan mit notes_write fest (mit den '
             'betroffenen Dateien) und schließe mit finish ab: summary = der Plan, '
             'result = keine_aenderung_noetig. Umgesetzt wird erst nach einem Moduswechsel durch den Menschen.')
MODE_CHANGED = ('[Hinweis von kch] Der Mensch hat den Berechtigungsmodus gewechselt: jetzt „{label}“. {detail}')
MODE_DETAIL = {
    'plan': 'Ab jetzt nur lesen und planen, keine Änderungen an Dateien; Plan mit notes_write festhalten und mit finish abschließen.',
    'auto': 'Änderungen im Projekt sind wieder erlaubt; riskante Befehle fragen den Menschen.',
    'ask': 'Änderungen sind erlaubt, jede Änderung und jeder schreibende Befehl fragt aber vorher den Menschen.',
    'all': 'Änderungen und Befehle laufen ohne Rückfrage (Ausnahme: sudo); Commit/Push nur, wenn der Auftrag es verlangt.',
}


def task_message(task: str, orientation: str = '', mode: str = 'auto') -> str:
    return (f'Auftrag:\n{task.strip()}' + (PLAN_NOTE if mode == 'plan' else '')
            + (ORIENTATION.format(facts=orientation) if orientation else ''))


def followup_message(task: str, mode: str = 'auto') -> str:
    return (f'Folgeauftrag (gleiche Sitzung, bisheriger Stand bleibt):\n{task.strip()}\n\n'
            + ('Plan anpassen und wieder mit finish abschließen.' + PLAN_NOTE if mode == 'plan' else
               'Umsetzen, passend prüfen und wieder mit finish abschließen.'))
