"""A small invented NoteBase for the first look; its dates follow the day it is created."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path

from .file_io import atomic_write_text
from .markdown_io import dump_markdown

START_NOTE = 'Start hier.md'

_TAG_GROUPS = {'version': 1, 'groups': [
    {'id': 'projekt', 'displayName': 'Projekte', 'color': '#2e6f40', 'tags': [{'id': 'gartenfest', 'displayName': 'Gartenfest'}]},
    {'id': 'thema', 'displayName': 'Themen', 'color': '#6f4e37', 'tags': [{'id': 'rezept', 'displayName': 'Rezepte'}]},
]}

_START = """Diese kleine NoteBase zeigt, wie NickNotes funktioniert. Alles darin ist erfunden. Probiere aus, was du möchtest.

## Ausprobieren

- [ ] Ein Kästchen anklicken und damit ein To-do abhaken
- [ ] Den Link [[Gartenfest]] anklicken
- [ ] Links auf **Tasks** klicken: Dort stehen Aufgaben mit Termin
- [ ] Links auf **Wissensgraph** klicken: Dort siehst du, wie die Notizen zusammenhängen
- [ ] Unten in der **Schnellerfassung** einen Gedanken eintippen und senden; er landet in der Tagesnotiz

## Gut zu wissen

- Jede Notiz ist eine normale Textdatei in diesem Ordner.
- `[[` verlinkt eine Notiz, `#` setzt einen Tag, `@morgen` macht in der Schnellerfassung einen Task.
- Strg+O findet jede Notiz, Strg+P jeden Befehl.

## Und dann?

Unter **Datei → NoteBase erstellen …** legst du deine eigene NoteBase an. Notizen aus anderen Programmen holst du unter **Einstellungen → Import**. Dieses Beispiel kannst du danach löschen.
"""

_PARTY = """Wir feiern am **{party}** im Garten. {{tag:projekt/gartenfest}}

## Stand

| Was | Wer | Kosten |
| --- | --- | ---: |
| Getränke | Nachbarn | 60 € |
| Grillgut | wir | 85 € |
| Pavillon | Verein | 0 € |

## Offen

- [ ] Lichterkette testen
- [ ] Musikliste zusammenstellen
- [x] Termin mit den Nachbarn abstimmen

## Dazu gehört

- [[Kartoffelsalat]] für das Buffet
- Tasks: [[Einladungen verschicken]], [[Pavillon ausleihen]] und [[Getränke bestellen]]
"""

_SALAD = """Reicht für acht Personen. {tag:thema/rezept}

## Zutaten

- 1,5 kg festkochende Kartoffeln
- 1 Zwiebel
- 250 ml Gemüsebrühe
- Essig, Öl, Senf, Schnittlauch

## So geht es

1. Kartoffeln kochen, pellen und in Scheiben schneiden.
2. Heiße Brühe mit Essig, Senf und Zwiebel verrühren und darübergießen.
3. Eine Stunde ziehen lassen, dann Öl und Schnittlauch dazugeben.

> Schmeckt am nächsten Tag noch besser.

Gebraucht für: [[Gartenfest]]
"""


def write_example(root: Path, now: datetime) -> None:
    """Fill a new, still empty NoteBase folder. Opening it afterwards builds every projection."""
    stamp = now.isoformat(timespec='seconds')
    today = now.date()

    def write(folder: str, slug: str, title: str, body: str, tags: list[str], **fields: object) -> None:
        key = f'n_beispiel_{slug}'
        meta = {'id': key, 'node_id': key, 'title': title, 'type': 'note', 'created_at': stamp, 'updated_at': stamp, 'tags': tags, 'related': [], **fields}
        atomic_write_text(root / folder / f'{title}.md', dump_markdown(meta, f'# {title}\n\n{body}'))

    def task(slug: str, title: str, days: int, priority: str, body: str) -> None:
        due = (today + timedelta(days=days)).isoformat()
        write('tasks', slug, title, f'{body}\n\nGehört zu [[Gartenfest]].\n', ['projekt:gartenfest'], type='task', status='open', priority=priority, due_date=due)

    atomic_write_text(root / '.system' / 'tag_groups.json', json.dumps(_TAG_GROUPS, indent=2, ensure_ascii=False))
    write('', 'start', 'Start hier', _START, [])
    write('Projekte', 'gartenfest', 'Gartenfest', _PARTY.format(party=(today + timedelta(days=14)).strftime('%d.%m.%Y')), ['projekt:gartenfest'])
    write('Rezepte', 'kartoffelsalat', 'Kartoffelsalat', _SALAD, ['thema:rezept'])
    task('einladungen', 'Einladungen verschicken', 1, 'high', 'Kurze Nachricht mit Datum, Uhrzeit und der Frage, wer etwas mitbringt.')
    task('pavillon', 'Pavillon ausleihen', 5, 'medium', 'Beim Verein nachfragen, ob der Pavillon frei ist.')
    task('getraenke', 'Getränke bestellen', 9, 'low', 'Wasser, Saft und eine Kiste Bier.')
