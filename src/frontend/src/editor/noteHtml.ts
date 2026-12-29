/** Turns a note into a self-contained, printable HTML page. Reads Markdown with the parser the editor uses. */
import { GFM, parser, type InlineContext, type MarkdownConfig } from '@lezer/markdown'
import { DEFAULT_TAG_GROUP_COLOR } from '../tags/tagColorPalette'
import { findTagDefinition, type TagLookup } from '../tags/tagTypes'
import { taskStatusLabel } from '../shared/taskDomain'
import type { ParsedNoteDocument } from './noteDocument'
import {
  extractMarkdownTarget,
  getWikiLinkDisplayText,
  normalizeExternalUrl,
  normalizeMarkdownTableColumnWidths,
  normalizeWikiLinkTarget,
  parseImageSizeAttributes,
  parseMarkdownTableWidthComment,
  TODO_LINE_PATTERN,
  TODO_METADATA_PATTERN,
} from './markdownLivePreview'

type SyntaxNode = ReturnType<typeof parser.parse>['topNode']

const IMAGE = /!\[([^\]\n]*)\]\(([^)\n]+)\)((?:[ \t]*\{[^}\n]*\})*)/y
const WIKI_LINK = /\[\[([^[\]\n]+)\]\]/y
const INLINE_TAG = /\{tag:([A-Za-z0-9][A-Za-z0-9_-]*)\/([A-Za-z0-9][A-Za-z0-9_-]*)\}/y

/** NickNotes syntax that plain Markdown would split into brackets and text. */
function noteSyntax(name: string, firstChar: string, pattern: RegExp) {
  return {
    name,
    before: 'Link',
    parse(cx: InlineContext, next: number, pos: number): number {
      if (next !== firstChar.charCodeAt(0)) return -1
      const match = matchAt(pattern, cx.slice(pos, cx.end), 0)
      return match ? cx.addElement(cx.elt(name, pos, pos + match[0].length)) : -1
    },
  }
}

function matchAt(pattern: RegExp, text: string, index: number): RegExpExecArray | null {
  pattern.lastIndex = index
  return pattern.exec(text)
}

const NOTE_SYNTAX: MarkdownConfig = {
  defineNodes: ['NoteImage', 'WikiLink', 'InlineTag'],
  parseInline: [
    noteSyntax('NoteImage', '!', IMAGE),
    noteSyntax('WikiLink', '[', WIKI_LINK),
    noteSyntax('InlineTag', '{', INLINE_TAG),
  ],
}
const noteParser = parser.configure([GFM, NOTE_SYNTAX])

const HIDDEN_MARKS = new Set([
  'HeaderMark', 'EmphasisMark', 'StrikethroughMark', 'CodeMark', 'QuoteMark', 'ListMark', 'TableDelimiter', 'CodeInfo',
  'Comment', 'CommentBlock', 'ProcessingInstruction', 'ProcessingInstructionBlock', 'LinkReference',
])
const WRAPPERS: Record<string, string> = {
  Paragraph: 'p', StrongEmphasis: 'strong', Emphasis: 'em', Strikethrough: 's', Blockquote: 'blockquote', BulletList: 'ul',
  ATXHeading1: 'h1', ATXHeading2: 'h2', ATXHeading3: 'h3', ATXHeading4: 'h4', ATXHeading5: 'h5', ATXHeading6: 'h6',
  SetextHeading1: 'h1', SetextHeading2: 'h2',
}
/** Between these blocks only whitespace and markers remain; it must not end up as text. */
const BLOCK_CONTAINERS = new Set(['Document', 'Blockquote', 'BulletList', 'OrderedList', 'ListItem'])

const escapeHtml = (value: string): string =>
  value.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')

/** The editor shows every line break, so the page does too. */
const textHtml = (value: string): string => escapeHtml(value).replace(/[ \t]*\n[ \t]*/g, '<br>')

const withoutTodoMetadata = (markdown: string): string =>
  markdown
    .split(/\r?\n/)
    .map((line) => (TODO_LINE_PATTERN.test(line) ? line.replace(TODO_METADATA_PATTERN, '') : line))
    .join('\n')

export type NoteHtmlOptions = {
  tagLookup: TagLookup
  /** Image source as written in the note -> data URL. Missing entries print a short note instead. */
  images: ReadonlyMap<string, string>
}

export function noteImageSources(markdown: string): string[] {
  const text = withoutTodoMetadata(markdown)
  const sources = new Set<string>()
  noteParser.parse(text).iterate({
    enter: (node) => {
      if (node.name !== 'NoteImage') return
      const match = matchAt(IMAGE, text, node.from)
      const source = match ? extractMarkdownTarget(match[2]) : ''
      if (source) sources.add(source)
    },
  })
  return [...sources]
}

export function renderNoteHtml(markdown: string, { tagLookup, images }: NoteHtmlOptions): string {
  const text = withoutTodoMetadata(markdown)
  const raw = (node: { from: number; to: number }) => text.slice(node.from, node.to)
  const references = new Map<string, string>()
  const tree = noteParser.parse(text)
  tree.iterate({
    enter: (node) => {
      if (node.name !== 'LinkReference') return
      const label = node.node.getChild('LinkLabel')
      const url = node.node.getChild('URL')
      if (label && url) references.set(raw(label).toLowerCase(), raw(url))
    },
  })
  return renderNode(tree.topNode)

  function renderChildren(parent: SyntaxNode): string {
    const block = BLOCK_CONTAINERS.has(parent.name)
    let html = ''
    let cursor = parent.from
    let tableWidths: number[] | null = null
    for (let child = parent.firstChild; child; child = child.nextSibling) {
      if (!block) html += textHtml(text.slice(cursor, child.from))
      if (child.name === 'Table') html += renderTable(child, tableWidths)
      else html += renderNode(child)
      tableWidths = child.name === 'CommentBlock' ? parseMarkdownTableWidthComment(raw(child)) : null
      cursor = child.to
    }
    return block ? html : html + textHtml(text.slice(cursor, parent.to))
  }

  function renderNode(node: SyntaxNode): string {
    if (HIDDEN_MARKS.has(node.name)) return ''
    const wrapper = WRAPPERS[node.name]
    if (wrapper) return `<${wrapper}>${renderChildren(node).replace(/^(?:\s|<br>)+|(?:\s|<br>)+$|(?<=<br>) +/g, '')}</${wrapper}>`
    switch (node.name) {
      case 'Document':
        return renderChildren(node)
      case 'OrderedList': {
        const start = Number.parseInt(raw(node), 10)
        return `<ol${start !== 1 && Number.isFinite(start) ? ` start="${start}"` : ''}>${renderChildren(node)}</ol>`
      }
      case 'ListItem':
        return `<li${node.getChild('Task') ? ' class="todo"' : ''}>${renderChildren(node)}</li>`
      case 'Task':
        return `<p>${renderChildren(node)}</p>`
      case 'TaskMarker':
        return /x/i.test(raw(node)) ? '<span class="box done">✓</span>' : '<span class="box"></span>'
      case 'HorizontalRule':
        return '<hr>'
      case 'HardBreak':
        return '<br>'
      case 'Escape':
        return escapeHtml(raw(node).slice(1))
      case 'Entity':
        return /^&(?:#\d+|#x[\da-f]+|[a-z\d]+);$/i.test(raw(node)) ? raw(node) : escapeHtml(raw(node))
      case 'InlineCode': {
        const marks = node.getChildren('CodeMark')
        const code = text.slice(marks[0]?.to ?? node.from, marks.at(-1)?.from ?? node.to)
        return `<code>${escapeHtml(code.replace(/\n/g, ' '))}</code>`
      }
      case 'FencedCode':
      case 'CodeBlock':
        return `<pre><code>${escapeHtml(node.getChildren('CodeText').map(raw).join(''))}</code></pre>`
      case 'HTMLTag':
        return /^<br\s*\/?>$/i.test(raw(node)) ? '<br>' : escapeHtml(raw(node))
      case 'HTMLBlock':
        return `<p>${textHtml(raw(node))}</p>`
      case 'Link':
        return renderLink(node)
      case 'Autolink': {
        const url = node.getChild('URL')
        return url ? anchor(raw(url), escapeHtml(raw(url))) : escapeHtml(raw(node))
      }
      case 'URL':
        return anchor(raw(node), escapeHtml(raw(node)))
      case 'NoteImage':
        return renderImage(raw(node))
      case 'WikiLink': {
        const target = raw(node).slice(2, -2)
        return `<span class="wikilink">${escapeHtml(getWikiLinkDisplayText(target, normalizeWikiLinkTarget(target)))}</span>`
      }
      case 'InlineTag':
        return renderTag(raw(node))
      default:
        return node.firstChild ? renderChildren(node) : textHtml(raw(node))
    }
  }

  function anchor(url: string, label: string): string {
    const target = /^[^\s@/:]+@[^\s@/]+$/.test(url) ? `mailto:${url}` : normalizeExternalUrl(url)
    // Links into the local file system would only break, or reveal paths, on another computer.
    return target && !/^file:/i.test(target) ? `<a href="${escapeHtml(target)}">${label}</a>` : label
  }

  function renderLink(node: SyntaxNode): string {
    const marks = node.getChildren('LinkMark')
    const label = node.getChild('LinkLabel')
    const url = node.getChild('URL')
    const target = url ? extractMarkdownTarget(raw(url)) : references.get(raw(label && label.to - label.from > 2 ? label : { from: node.from, to: marks[1]?.to ?? node.to }).toLowerCase())
    if (!target || !marks[1]) return textHtml(raw(node)) // plain [brackets]
    let inner = ''
    let cursor = marks[0].to
    for (let child = marks[0].nextSibling; child && child.from < marks[1].from; child = child.nextSibling) {
      inner += textHtml(text.slice(cursor, child.from)) + renderNode(child)
      cursor = child.to
    }
    return anchor(target, inner + textHtml(text.slice(cursor, marks[1].from)))
  }

  function renderImage(markup: string): string {
    const match = matchAt(IMAGE, markup, 0)
    const alt = match?.[1].trim() ?? ''
    const data = match ? images.get(extractMarkdownTarget(match[2])) : undefined
    if (!data || !/^data:image\//i.test(data)) return `<span class="missing">[Bild nicht verfügbar${alt ? `: ${escapeHtml(alt)}` : ''}]</span>`
    const { width, height } = parseImageSizeAttributes(match?.[3])
    // One side is enough: the other follows, also when a wide image is reduced to the page width.
    const size = width ? ` style="width:${width}px"` : height ? ` style="height:${height}px"` : ''
    return `<img src="${escapeHtml(data)}" alt="${escapeHtml(alt)}"${size}>`
  }

  function renderTag(markup: string): string {
    const [groupId, tagId] = markup.slice(5, -1).toLowerCase().split('/')
    const found = findTagDefinition(tagLookup, groupId, tagId)
    const color = /^#[\da-f]{3,8}$/i.test(found?.group.color ?? '') ? found?.group.color : DEFAULT_TAG_GROUP_COLOR
    return `<span class="tag" style="border-color:${color}">${escapeHtml(found?.tag.displayName ?? tagId)}</span>`
  }

  function renderTable(table: SyntaxNode, rawWidths: number[] | null): string {
    const header = table.getChild('TableHeader')
    const columns = header?.getChildren('TableCell').length ?? 0
    const delimiter = table.getChildren('TableDelimiter').map(raw).find((value) => value.includes('-')) ?? ''
    const aligns = delimiter.trim().replace(/^\||\|$/g, '').split('|').map((cell) => {
      const mark = cell.trim()
      return mark.endsWith(':') ? (mark.startsWith(':') ? 'center' : 'right') : ''
    })
    const row = (node: SyntaxNode, tag: 'th' | 'td') => {
      const cells = rowCells(node)
      return `<tr>${Array.from({ length: Math.max(columns, cells.length) }, (_, index) =>
        `<${tag}${aligns[index] ? ` style="text-align:${aligns[index]}"` : ''}>${cells[index] ?? ''}</${tag}>`).join('')}</tr>`
    }
    const widths = rawWidths && columns
      ? `<colgroup>${normalizeMarkdownTableColumnWidths(rawWidths, columns).map((width) => `<col style="width:${width.toFixed(1)}%">`).join('')}</colgroup>`
      : ''
    return `<table${widths ? ' class="sized"' : ''}>${widths}${header ? `<thead>${row(header, 'th')}</thead>` : ''}<tbody>${table.getChildren('TableRow').map((node) => row(node, 'td')).join('')}</tbody></table>`
  }

  /** Empty cells have no node of their own, so cells are counted by their separators. */
  function rowCells(row: SyntaxNode): string[] {
    const cells: string[] = []
    let current = ''
    for (let child = row.firstChild; child; child = child.nextSibling) {
      if (child.name === 'TableCell') current = renderChildren(child).trim()
      else if (child.name === 'TableDelimiter') {
        if (child.from > row.from || current) cells.push(current)
        current = ''
      }
    }
    if (current) cells.push(current)
    return cells
  }
}

const PRINT_STYLES = `
*{box-sizing:border-box}
body{margin:0;color:#1c1c1c;background:#fff;font:10.5pt/1.5 "Segoe UI",system-ui,sans-serif;overflow-wrap:break-word}
h1,h2,h3,h4,h5,h6{margin:1.3em 0 .4em;line-height:1.25;font-weight:600;break-after:avoid}
h1{font-size:16pt}h2{font-size:13.5pt}h3{font-size:12pt}h4,h5,h6{font-size:10.5pt}
.title{margin:0 0 .5em;font-size:20pt}.meta{margin:-.4em 0 1.4em;color:#666;font-size:9.5pt}
p{margin:0 0 .7em;orphans:2;widows:2}
ul,ol{margin:0 0 .7em;padding-left:1.7em}li{margin:.15em 0}li>p{margin:0}li>ul,li>ol{margin:.15em 0}
li.todo{list-style:none;position:relative}
.box{position:absolute;left:-1.6em;top:.25em;width:1em;height:1em;border:1px solid #777;border-radius:2px;font-size:9pt;line-height:.95em;text-align:center}
blockquote{margin:0 0 .7em;padding:.1em 0 .1em 1em;border-left:3px solid #ccc;color:#555}blockquote>:last-child{margin-bottom:0}
code{font:.92em Consolas,monospace;background:#f3f3f3;border-radius:3px;padding:.1em .3em}
pre{margin:0 0 .8em;padding:.7em .9em;background:#f3f3f3;border-radius:4px;white-space:pre-wrap;line-height:1.4}pre code{padding:0;background:none}
a{color:#1a56a8;text-decoration:underline}.wikilink{font-weight:500}
.tag{display:inline-block;padding:0 .5em;border:1px solid;border-radius:1em;font-size:.86em;line-height:1.4}
.missing{color:#888;font-style:italic}
img{max-width:100%;max-height:235mm;object-fit:contain;break-inside:avoid;vertical-align:top}
table{width:100%;margin:0 0 .9em;border-collapse:collapse}table.sized{table-layout:fixed}
th,td{padding:.35em .55em;border:1px solid #ccc;text-align:left;vertical-align:top}th{background:#f3f3f3;font-weight:600}tr{break-inside:avoid}
hr{margin:1.2em 0;border:0;border-top:1px solid #ccc}
`

export function buildNotePage(document: ParsedNoteDocument, options: NoteHtmlOptions): string {
  const { title, type, status, due_date: due } = document.frontmatter
  const dueDay = /^\d{4}-\d{2}-\d{2}$/.test(due)
    ? new Intl.DateTimeFormat('de-DE', { dateStyle: 'long' }).format(new Date(`${due}T12:00:00`))
    : ''
  const meta = type === 'task' ? `<p class="meta">${escapeHtml(['Task', taskStatusLabel(status), dueDay && `fällig am ${dueDay}`].filter(Boolean).join(' · '))}</p>` : ''
  return `<!doctype html><html lang="de"><head><meta charset="utf-8"><title>${escapeHtml(title)}</title><style>${PRINT_STYLES}</style></head><body>` +
    `${title ? `<h1 class="title">${escapeHtml(title)}</h1>` : ''}${meta}${renderNoteHtml(document.body, options)}</body></html>`
}
