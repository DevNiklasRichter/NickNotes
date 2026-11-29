import {execFile} from 'node:child_process'
import path from 'node:path'

// MSIX ignores registry Run entries; the package declares a startup task (build/appx-extensions.xml) instead.
// Electron has no WinRT access, so Windows PowerShell 5.1 (WinRT projection built in) runs inside the package
// context of the app and reads or switches the task.
export const STARTUP_TASK_ID='NickNotesService'

const SCRIPT=String.raw`
param([string]$TaskId,[string]$Action)
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask=[System.WindowsRuntimeSystemExtensions].GetMethods()|Where-Object{$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation${'`'}1'}|Select-Object -First 1
function Wait-Operation($operation,[Type]$type){$task=$asTask.MakeGenericMethod($type).Invoke($null,@($operation));[void]$task.Wait(15000);$task.Result}
$null=[Windows.ApplicationModel.StartupTask,Windows.ApplicationModel,ContentType=WindowsRuntime]
$task=Wait-Operation ([Windows.ApplicationModel.StartupTask]::GetAsync($TaskId)) ([Windows.ApplicationModel.StartupTask])
if($Action -eq 'enable'){$state=Wait-Operation ($task.RequestEnableAsync()) ([Windows.ApplicationModel.StartupTaskState])}
elseif($Action -eq 'disable'){$task.Disable();$state=$task.State}
else{$state=$task.State}
[Console]::Out.Write([string]$state)
`

/** Maps a WinRT StartupTaskState to what the settings show; only the user or a policy can lift a block. */
export function startupTaskState(raw){
  const value=String(raw??'').trim()
  if(value==='Enabled'||value==='EnabledByPolicy')return {enabled:true,blocked:value==='EnabledByPolicy'?'policy':null}
  if(value==='DisabledByUser')return {enabled:false,blocked:'user'}
  if(value==='DisabledByPolicy')return {enabled:false,blocked:'policy'}
  if(value==='Disabled')return {enabled:false,blocked:null}
  throw new Error(`Unbekannter Autostart-Zustand: ${value||'(leer)'}`)
}

export function createStartupTask({taskId=STARTUP_TASK_ID,run=runPowerShell}={}){
  const call=async action=>startupTaskState(await run(['-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-Command',`& {${SCRIPT}} -TaskId '${taskId}' -Action '${action}'`]))
  return {state:()=>call('state'),enable:()=>call('enable'),disable:()=>call('disable')}
}

function runPowerShell(args){
  const executable=path.join(process.env.SystemRoot||'C:\\Windows','System32','WindowsPowerShell','v1.0','powershell.exe')
  return new Promise((resolve,reject)=>execFile(executable,args,{windowsHide:true,timeout:20000},(error,stdout,stderr)=>{
    if(error)reject(new Error(String(stderr||error.message).trim()))
    else resolve(stdout)
  }))
}
