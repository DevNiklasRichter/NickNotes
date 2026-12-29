import { buildNotePage, noteImageSources } from '../editor/noteHtml'
import type { ParsedNoteDocument } from '../editor/noteDocument'
import { buildTagLookup, type TagGroupDefinition } from '../tags/tagTypes'
import { authenticatedFetch } from './apiClient'

function toDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result))
    reader.onerror = () => reject(reader.error)
    reader.readAsDataURL(blob)
  })
}

export type PdfExportResult = { path: string; missingImages: number }

/** Exports what the editor shows, including unsaved changes. Returns null when the file dialog was cancelled. */
export async function exportNotePdf(
  note: { path: string; document: ParsedNoteDocument },
  { backendUrl, tagGroups }: { backendUrl: string; tagGroups: TagGroupDefinition[] },
): Promise<PdfExportResult | null> {
  const exportPdf = window.nicknotes?.exportPdf
  if (!exportPdf) throw new Error('Der PDF-Export ist nur in der Desktop-App verfügbar.')
  const sources = noteImageSources(note.document.body)
  const images = new Map<string, string>()
  await Promise.all(sources.map(async (source) => {
    try {
      const query = new URLSearchParams({ path: note.path, source })
      const response = await authenticatedFetch(`${backendUrl.replace(/\/+$/, '')}/notes/media/content?${query}`)
      images.set(source, await toDataUrl(await response.blob()))
    } catch { /* The page names the missing image; the caller reports how many are missing. */ }
  }))
  const result = await exportPdf({
    title: note.document.frontmatter.title,
    html: buildNotePage(note.document, { tagLookup: buildTagLookup(tagGroups), images }),
  })
  if (result.status === 'error') throw new Error(result.message)
  return result.status === 'saved' ? { path: result.path, missingImages: sources.length - images.size } : null
}
