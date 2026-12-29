import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import {resolveMediaFile} from '../src/desktop/media-path.mjs'

test('only files inside .media of the NoteBase can be shown', t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'nicknotes-media-'))
  t.after(() => fs.rmSync(root, {recursive: true, force: true}))
  const base = path.join(root, 'base')
  const outsideDir = path.join(root, 'outside')
  fs.mkdirSync(path.join(base, '.media', 'Note'), {recursive: true})
  fs.mkdirSync(outsideDir)
  fs.writeFileSync(path.join(base, '.media', 'Note', 'a b.pdf'), 'x')
  fs.writeFileSync(path.join(base, 'note.md'), 'x')
  fs.writeFileSync(path.join(outsideDir, 'secret.txt'), 'x')
  fs.symlinkSync(outsideDir, path.join(base, '.media', 'link'), 'junction')

  for (const source of ['/.media/Note/a b.pdf', '/.media/Note/a%20b.pdf']) {
    const result = resolveMediaFile(base, source)
    assert.equal(result.allowed, true, source)
    assert.equal(path.basename(result.path), 'a b.pdf')
  }
  for (const source of ['/.media/../note.md', '/.media/%2e%2e/note.md', '/.media/link/secret.txt', '/.media/Note',
    '/.media/', '/note.md', '.media/Note/a b.pdf', 'C:\\Windows\\notepad.exe', '/.media/Note/missing.pdf', null]) {
    assert.equal(resolveMediaFile(base, source).allowed, false, String(source))
  }
  assert.equal(resolveMediaFile('', '/.media/Note/a b.pdf').allowed, false)
})
