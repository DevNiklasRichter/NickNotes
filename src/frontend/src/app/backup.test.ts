import { expect, test } from 'vitest'
import { backupNotice } from './backup'

const saved = { created: true, path: 'D:\\Sicherungen\\Demo.zip', files: 3, size: 10, skipped: [] as string[] }

test('a complete backup names the file', () => {
  expect(backupNotice(saved)).toEqual({ text: 'NoteBase gesichert: D:\\Sicherungen\\Demo.zip', warning: false })
})
test('unreadable files turn the notice into a warning that names one', () => {
  expect(backupNotice({ ...saved, skipped: ['a.docx'] })).toMatchObject({ warning: true, text: expect.stringContaining('eine Datei war nicht lesbar (a.docx)') })
  expect(backupNotice({ ...saved, skipped: ['a.docx', 'b.docx'] }).text).toContain('2 Dateien waren nicht lesbar (z. B. a.docx)')
})
