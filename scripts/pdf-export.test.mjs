import test from 'node:test'
import assert from 'node:assert/strict'
import path from 'node:path'
import {createPdfExport,pdfErrorMessage,pdfFileName} from '../src/desktop/pdf-export.mjs'

function setup({target={canceled:false,filePath:'out.pdf'},print=async()=>Buffer.from('%PDF'),writeFile=async()=>{}}={}){
  const log={windows:[],dialogs:[],written:[],served:null}
  let serve
  const session={fromPartition:name=>{assert.ok(!name.startsWith('persist:'));return {protocol:{handle:(_scheme,handler)=>{serve=handler}}}}}
  class BrowserWindow{
    constructor(options){
      this.options=options;this.destroyed=false;log.windows.push(this)
      this.webContents={setWindowOpenHandler(){},printToPDF:print}
    }
    async loadURL(url){this.url=url;log.served=serve({url});log.html=await log.served.text()}
    isDestroyed(){return this.destroyed}
    destroy(){this.destroyed=true}
  }
  const run=createPdfExport({BrowserWindow,session,parent:()=>null,defaultFolder:()=>'docs',
    dialog:{showSaveDialog:async(_parent,options)=>{log.dialogs.push(options);return target}},
    writeFile:async(file,data)=>{log.written.push([file,String(data)]);await writeFile(file,data)}})
  return {run,log,serveAgain:url=>serve({url})}
}

test('file names stay valid on Windows',()=>{
  assert.equal(pdfFileName('Plan: Q1/Q2?'),'Plan Q1 Q2.pdf')
  assert.equal(pdfFileName('Übersicht …'),'Übersicht ….pdf')
  assert.equal(pdfFileName('Ende.'),'Ende.pdf')
  assert.equal(pdfFileName('con'),'_con.pdf')
  assert.equal(pdfFileName('  '),'Notiz.pdf')
})
test('prints without scripts or network and keeps nothing afterwards',async()=>{
  const {run,log,serveAgain}=setup()
  assert.deepEqual(await run({title:'Plan',html:'<p>Hallo</p>'}),{status:'saved',path:'out.pdf'})
  assert.equal(log.dialogs[0].defaultPath,path.join('docs','Plan.pdf'))
  assert.equal(log.html,'<p>Hallo</p>')
  assert.match(log.served.headers.get('Content-Security-Policy'),/default-src 'none'/)
  const [win]=log.windows
  assert.equal(win.options.webPreferences.javascript,false);assert.equal(win.options.webPreferences.sandbox,true)
  assert.equal(win.options.webPreferences.preload,undefined);assert.ok(win.destroyed)
  assert.deepEqual(log.written,[['out.pdf','%PDF']])
  assert.equal(serveAgain(win.url).status,404)
})
test('cancelling opens no window and writes nothing',async()=>{
  const {run,log}=setup({target:{canceled:true,filePath:''}})
  assert.deepEqual(await run({title:'Plan',html:'<p></p>'}),{status:'canceled'})
  assert.equal(log.windows.length+log.written.length,0)
})
test('a failed print never touches the chosen file',async()=>{
  const {run,log}=setup({print:async()=>{throw new Error('print')}})
  assert.equal((await run({title:'Plan',html:'<p></p>'})).status,'error')
  assert.equal(log.written.length,0);assert.ok(log.windows[0].destroyed)
})
test('an open PDF gets a plain explanation',async()=>{
  const {run}=setup({writeFile:async()=>{throw Object.assign(new Error('busy'),{code:'EBUSY'})}})
  assert.match((await run({title:'Plan',html:'<p></p>'})).message,/anderen Programm geöffnet/)
  assert.doesNotMatch(pdfErrorMessage(new Error('x')),/anderen Programm/)
})
test('missing content is refused before asking for a file',async()=>{
  const {run,log}=setup()
  assert.equal((await run({title:'Plan'})).status,'error');assert.equal(log.dialogs.length,0)
})
