import { expect, test } from 'vitest'
import { buildTagLookup } from '../tags/tagTypes'
import { parseNoteDocument } from './noteDocument'
import { buildNotePage, noteImageSources, renderNoteHtml } from './noteHtml'

const tagLookup = buildTagLookup([{ id: 'projekt', displayName: 'Projekt', color: '#aa3300', tags: [{ id: 'alpha', displayName: 'Alpha' }] }] as never)
const html = (markdown: string, images: Record<string, string> = {}) =>
  renderNoteHtml(markdown, { tagLookup, images: new Map(Object.entries(images)) })

test('headings, emphasis, quotes and rules', () => {
  expect(html('## Plan *A*\n\n**fett** und ~~weg~~ und `a < b`')).toBe('<h2>Plan <em>A</em></h2><p><strong>fett</strong> und <s>weg</s> und <code>a &lt; b</code></p>')
  expect(html('> Zeile 1\n> Zeile 2')).toBe('<blockquote><p>Zeile 1<br>Zeile 2</p></blockquote>')
  expect(html('Titel\n===\n\n---')).toBe('<h1>Titel</h1><hr>')
})
test('line breaks stay visible as in the editor', () => {
  expect(html('eins\nzwei  \ndrei\n\nvier')).toBe('<p>eins<br>zwei<br>drei</p><p>vier</p>')
})
test('nested and numbered lists', () => {
  expect(html('- a\n  - b\n- c')).toBe('<ul><li><p>a</p><ul><li><p>b</p></li></ul></li><li><p>c</p></li></ul>')
  expect(html('3. drei\n4. vier')).toBe('<ol start="3"><li><p>drei</p></li><li><p>vier</p></li></ol>')
})
test('to-dos lose their internal id and keep their state', () => {
  const result = html('- [x] Fertig <!-- nn:todo created=2026-01-01T00:00:00Z completed=2026-01-02T00:00:00Z --> ^nn-todo_abc\n- [ ] Offen')
  expect(result).toContain('<span class="box done">✓</span> Fertig</p>')
  expect(result).toContain('<span class="box"></span> Offen</p>')
  expect(result).not.toContain('nn')
})
test('wiki links, tags and plain brackets', () => {
  expect(html('Siehe [[Ordner/Ziel]] und [[Ziel|dort]]')).toBe('<p>Siehe <span class="wikilink">Ziel</span> und <span class="wikilink">dort</span></p>')
  expect(html('{tag:projekt/alpha}')).toBe('<p><span class="tag" style="border-color:#aa3300">Alpha</span></p>')
  expect(html('{tag:neu/unbekannt}')).toContain('>unbekannt</span>')
  expect(html('ein [Hinweis] bleibt')).toBe('<p>ein [Hinweis] bleibt</p>')
  expect(html('`[[kein Link]]`')).toBe('<p><code>[[kein Link]]</code></p>')
})
test('only web and mail links stay links', () => {
  expect(html('[Seite](https://example.org/a?b=1&c=2 "Titel")')).toBe('<p><a href="https://example.org/a?b=1&amp;c=2">Seite</a></p>')
  expect(html('https://example.org')).toBe('<p><a href="https://example.org">https://example.org</a></p>')
  expect(html('[x][Ziel]\n\n[ziel]: https://example.org')).toBe('<p><a href="https://example.org">x</a></p>')
  expect(html('[x](javascript:alert(1))')).not.toContain('<a')
  expect(html('[x](file:///C:/geheim.txt)')).toBe('<p>x</p>')
})
test('raw HTML from a note never becomes markup', () => {
  const result = html('<script>alert(1)</script>\n\nText <img src=x onerror=alert(1)> a<br>b <!-- intern -->')
  expect(result).not.toMatch(/<script|<img|intern/)
  expect(result).toContain('a<br>b')
  expect(html('![" onload="x](a.png)', { 'a.png': 'data:image/png;base64,AA' })).toContain('alt="&quot; onload=&quot;x"')
})
test('images are embedded with their size, missing ones are named', () => {
  const note = 'Bild ![Skizze](.media/meine skizze.png){width=300 height=200} Ende\n\n`![nein](code.png)`'
  expect(noteImageSources(note)).toEqual(['.media/meine skizze.png'])
  expect(html(note, { '.media/meine skizze.png': 'data:image/png;base64,AA' })).toContain('<img src="data:image/png;base64,AA" alt="Skizze" style="width:300px"> Ende')
  expect(html(note)).toContain('[Bild nicht verfügbar: Skizze]')
  expect(html('![a](x.png)', { 'x.png': 'data:text/html,<b>' })).toContain('nicht verfügbar')
})
test('code blocks keep their text and indentation', () => {
  expect(html('```js\nif (a) {\n  b()\n}\n\nende\n```')).toBe('<pre><code>if (a) {\n  b()\n}\n\nende</code></pre>')
})
test('tables keep empty cells, alignment, widths and breaks', () => {
  const result = html('<!-- nicknotes-table-widths: 25.0%, 75.0% -->\n| A | B |\n| --- | ---: |\n|  | 1<br>2 |\n| x \\| y |  |')
  expect(result).toContain('<table class="sized"><colgroup><col style="width:25.0%"><col style="width:75.0%"></colgroup>')
  expect(result).toContain('<tr><td></td><td style="text-align:right">1<br>2</td></tr>')
  expect(result).toContain('<tr><td>x | y</td><td style="text-align:right"></td></tr>')
  expect(result).not.toContain('nicknotes-table')
})
test('the page has an escaped title and names status and due date of tasks', () => {
  const page = (source: string) => buildNotePage(parseNoteDocument(source, 'Notiz'), { tagLookup, images: new Map() })
  const task = page('---\ntitle: A & B\ntype: task\nstatus: in_progress\ndue_date: 2027-01-12\n---\n\nText')
  expect(task).toContain('<h1 class="title">A &amp; B</h1><p class="meta">Task · In Arbeit · fällig am 12. Januar 2027</p><p>Text</p>')
  expect(page('# Plan\n\nText')).not.toContain('class="meta"')
  expect(page('# Plan\n\nText').match(/Plan<\/h1>/g)).toHaveLength(1)
})
