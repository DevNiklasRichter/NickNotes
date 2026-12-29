import fs from 'node:fs'
import path from 'node:path'

const notFound = {allowed: false, code: 'path_not_found', message: 'Der Anhang wurde nicht gefunden.'}
const outside = {allowed: false, code: 'outside_media', message: 'Nur Anhänge dieser NoteBase können angezeigt werden.'}

/** Resolves a link target like `/.media/Note/file.pdf` to a file inside `.media/` of the open NoteBase. */
export function resolveMediaFile(noteBasePath, source) {
  if (!noteBasePath || typeof source !== 'string' || !source.startsWith('/.media/') || source.includes('\0')) return outside
  let relative = source
  try { relative = decodeURIComponent(source) } catch { /* a literal percent sign in the file name */ }
  try {
    const mediaRoot = fs.realpathSync.native(path.join(noteBasePath, '.media'))
    // realpath also follows links and junctions, so they cannot lead out of the folder.
    const target = fs.realpathSync.native(path.join(noteBasePath, relative))
    const inside = path.relative(mediaRoot, target)
    if (!inside || inside === '..' || inside.startsWith(`..${path.sep}`) || path.isAbsolute(inside)) return outside
    return fs.statSync(target).isFile() ? {allowed: true, path: target} : notFound
  } catch {
    return notFound
  }
}
