/**
 * Prints one prepared note to a PDF file. The renderer supplies finished HTML with embedded images; it is shown
 * in a hidden window without scripts, preload or network access and handed to Chromium's PDF writer.
 */
import path from 'node:path'

const PARTITION='nicknotes-pdf' // no "persist:" prefix: nothing of the note is cached on disk
const CSP="default-src 'none'; img-src data:; style-src 'unsafe-inline'"
const MAX_HTML_LENGTH=200_000_000
const FOOTER='<div style="width:100%;padding:0 18mm;font:8px Segoe UI,sans-serif;color:#777;text-align:right"><span class="pageNumber"></span> / <span class="totalPages"></span></div>'

export function pdfFileName(title){
  const clean=String(title??'').replace(/[<>:"/\\|?*\p{Cc}]/gu,' ').replace(/\s+/g,' ').trim().slice(0,120).replace(/[. ]+$/,'')
  if(!clean)return 'Notiz.pdf'
  return (/^(con|prn|aux|nul|com\d|lpt\d)(\.|$)/i.test(clean)?'_':'')+clean+'.pdf'
}

export function pdfErrorMessage(error){
  if(['EBUSY','EPERM','EACCES'].includes(error?.code))return 'Die PDF-Datei konnte nicht geschrieben werden. Ist sie noch in einem anderen Programm geöffnet oder der Ordner schreibgeschützt?'
  if(error?.code==='ENOSPC')return 'Die PDF-Datei konnte nicht geschrieben werden: Der Datenträger ist voll.'
  return 'Das PDF konnte nicht erstellt werden.'
}

export function createPdfExport({BrowserWindow,session,dialog,writeFile,defaultFolder,parent}){
  const pages=new Map()
  let printSession=null
  let nextPage=1

  function preparedSession(){
    if(printSession)return printSession
    printSession=session.fromPartition(PARTITION)
    printSession.protocol.handle('nicknotes',request=>{
      const html=pages.get(new URL(request.url).pathname)
      if(html===undefined)return new Response('Not found',{status:404})
      return new Response(html,{headers:{'Content-Type':'text/html; charset=utf-8','Content-Security-Policy':CSP}})
    })
    return printSession
  }

  async function render(html){
    const page=`/${nextPage++}`
    const win=new BrowserWindow({show:false,webPreferences:{session:preparedSession(),sandbox:true,contextIsolation:true,nodeIntegration:false,javascript:false}})
    pages.set(page,html)
    try{
      win.webContents.setWindowOpenHandler(()=>({action:'deny'}))
      await win.loadURL('nicknotes://print'+page) // resolves after the load event, so embedded images are ready
      return await win.webContents.printToPDF({
        pageSize:'A4',printBackground:true,generateTaggedPDF:true,generateDocumentOutline:true,
        margins:{top:0.7,bottom:0.8,left:0.71,right:0.71}, // inches
        displayHeaderFooter:true,headerTemplate:'<span></span>',footerTemplate:FOOTER,
      })
    }finally{
      pages.delete(page)
      if(!win.isDestroyed())win.destroy()
    }
  }

  return async function exportPdf(payload){
    const html=payload?.html
    if(typeof html!=='string'||!html||html.length>MAX_HTML_LENGTH)return {status:'error',message:'Diese Notiz ist zu groß für ein PDF.'}
    const target=await dialog.showSaveDialog(parent(),{
      title:'Als PDF exportieren',defaultPath:path.join(defaultFolder(),pdfFileName(payload.title)),
      filters:[{name:'PDF-Datei',extensions:['pdf']}],
    })
    if(target.canceled||!target.filePath)return {status:'canceled'}
    try{
      // Print first: a failure must never leave an existing file empty.
      const pdf=await render(html)
      await writeFile(target.filePath,pdf)
      return {status:'saved',path:target.filePath}
    }catch(error){
      console.error('[pdf-export] Export fehlgeschlagen:',String(error))
      return {status:'error',message:pdfErrorMessage(error)}
    }
  }
}
