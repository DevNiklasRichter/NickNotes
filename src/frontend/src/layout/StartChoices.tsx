import { LucideNamedIcon } from '../icons/lucideCatalog'

export type CreateNoteBaseIntent = 'empty' | 'import' | 'example'

const CHOICES: Array<{ intent: CreateNoteBaseIntent; icon: string; title: string; text: string }> = [
  { intent: 'empty', icon: 'FilePlus', title: 'Leer anfangen', text: 'Eine neue, leere NoteBase für deine Notizen.' },
  { intent: 'import', icon: 'Download', title: 'Notizen importieren', text: 'Aus Obsidian, Notion, Evernote, OneNote und mehr.' },
  { intent: 'example', icon: 'Compass', title: 'Beispiel ansehen', text: 'Eine kleine NoteBase zum Ausprobieren.' },
]

/** The three ways into NickNotes, shown until a NoteBase has been opened on this device. */
export function StartChoices({ disabled, onChoose, onOpenExisting }: { disabled: boolean; onChoose: (intent: CreateNoteBaseIntent) => void; onOpenExisting: () => void }) {
  return (
    <>
      <p>Deine Notizen liegen als normale Dateien in einem Ordner auf deinem Rechner. Diesen Ordner nennt NickNotes „NoteBase“. Wie möchtest du anfangen?</p>
      <div className="start-choices">
        {CHOICES.map((choice) => (
          <button key={choice.intent} type="button" className="start-choice" disabled={disabled} onClick={() => onChoose(choice.intent)}>
            <LucideNamedIcon name={choice.icon} size={20} />
            <strong>{choice.title}</strong>
            <small>{choice.text}</small>
          </button>
        ))}
      </div>
      <div className="start-existing">
        <span>Du hast schon eine NoteBase?</span>
        <button type="button" disabled={disabled} onClick={onOpenExisting}>NoteBase öffnen</button>
      </div>
    </>
  )
}
