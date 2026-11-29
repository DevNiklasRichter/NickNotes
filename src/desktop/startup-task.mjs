import {execFile} from 'node:child_process'

// MSIX ignores registry Run entries; the package declares a startup task (build/appx-extensions.xml) instead.
// Electron has no WinRT access, and child processes outside the package folder (e.g. Windows PowerShell) lose
// the package identity Windows requires to see the task. The backend executable lies inside the package, so it
// reads and switches the task (src/backend/startup_task.py) and answers with its exit code.
export const STARTUP_TASK_ID='NickNotesService'
const EXIT_STATE_BASE=10
const STATES=['Disabled','DisabledByUser','Enabled','DisabledByPolicy','EnabledByPolicy']

/** Maps a WinRT StartupTaskState to what the settings show; only the user or a policy can lift a block. */
export function startupTaskState(raw){
  const value=String(raw??'').trim()
  if(value==='Enabled'||value==='EnabledByPolicy')return {enabled:true,blocked:value==='EnabledByPolicy'?'policy':null}
  if(value==='DisabledByUser')return {enabled:false,blocked:'user'}
  if(value==='DisabledByPolicy')return {enabled:false,blocked:'policy'}
  if(value==='Disabled')return {enabled:false,blocked:null}
  throw new Error(`Unbekannter Autostart-Zustand: ${value||'(leer)'}`)
}

/** `executable` is the packaged backend; `run` resolves its exit code (injectable for tests). */
export function createStartupTask({executable,run=runHelper}={}){
  const call=async action=>{
    const {code,message}=await run(executable,['--startup-task',action])
    const state=STATES[code-EXIT_STATE_BASE]
    if(!state)throw new Error(`Autostart nicht erreichbar${message?`: ${message}`:` (Code ${code})`}`)
    return startupTaskState(state)
  }
  return {state:()=>call('state'),enable:()=>call('enable'),disable:()=>call('disable')}
}

function runHelper(executable,args){
  return new Promise(resolve=>execFile(executable,args,{windowsHide:true,timeout:20000},(error,_stdout,stderr)=>
    resolve({code:error?(typeof error.code==='number'?error.code:-1):0,message:String(stderr||(error&&typeof error.code!=='number'?error.message:'')).trim()})))
}
