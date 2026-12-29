const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('nicknotes', {
  startupTheme: process.argv.find(value=>value.startsWith('--nicknotes-theme='))?.split('=')[1] || 'light',
  startupMark: (event) => ipcRenderer.send('startup:mark',event),
  defaultNoteBaseFolder: () => ipcRenderer.invoke('app:defaultNoteBaseFolder'),
  selectDirectory: () => ipcRenderer.invoke('dialog:selectDirectory'),
  selectImportSources: (kind) => ipcRenderer.invoke('dialog:selectImportSources', kind),
  exportPdf: (payload) => ipcRenderer.invoke('note:exportPdf', payload),
  getBackendUrl: () => ipcRenderer.invoke('backend:url'),
  getBackendToken: () => ipcRenderer.invoke('backend:token'),
  getBackendStatus: () => ipcRenderer.invoke('backend:status'),
  getBackgroundService: () => ipcRenderer.invoke('service:background'),
  setBackgroundService: (enabled) => ipcRenderer.invoke('service:set-background', Boolean(enabled)),
  readCaptureDraft: () => ipcRenderer.invoke('capture:draft-read'),
  writeCaptureDraft: (text) => ipcRenderer.invoke('capture:draft-write',text),
  getDesktopSettings: () => ipcRenderer.invoke('desktop:settings'),
  setDesktopSettings: (patch) => ipcRenderer.invoke('desktop:set-settings', patch),
  onAppCommand: (handler) => {
    const listener=(_event,command)=>handler(command)
    ipcRenderer.on('app:command',listener)
    return()=>ipcRenderer.removeListener('app:command',listener)
  },
  quickCapture: {
    readDraft: () => ipcRenderer.invoke('quick-capture:draft-read'),
    writeDraft: (text) => ipcRenderer.invoke('quick-capture:draft-write', text),
    hide: () => ipcRenderer.invoke('quick-capture:hide'),
    onShown: (handler) => {
      const listener=(_event,payload)=>handler(payload)
      ipcRenderer.on('quick-capture:shown',listener)
      return()=>ipcRenderer.removeListener('quick-capture:shown',listener)
    },
  },
  getUpdateState: () => ipcRenderer.invoke('updates:state'),
  checkForUpdates: () => ipcRenderer.invoke('updates:check'),
  downloadUpdate: () => ipcRenderer.invoke('updates:download'),
  installUpdate: () => ipcRenderer.invoke('updates:install'),
  onUpdateState: (handler) => {
    const listener=(_event,state)=>handler(state)
    ipcRenderer.on('updates:state',listener)
    return()=>ipcRenderer.removeListener('updates:state',listener)
  },
  onBackendStatus: (handler) => {
    const listener=(_event,status)=>handler(status)
    ipcRenderer.on('backend:status-changed',listener)
    return()=>ipcRenderer.removeListener('backend:status-changed',listener)
  },
  windowAction: (action) => ipcRenderer.invoke('window:action', action),
  editText: (action) => ipcRenderer.invoke('editor:action', action),
  openExternalUrl: (url) => ipcRenderer.invoke('shell:openExternal', url),
  showMediaFile: (source) => ipcRenderer.invoke('shell:showMediaFile', source),
  openPathInFileExplorer: (path) => ipcRenderer.invoke('shell:openPathInFileExplorer', path),
  setWindowTheme: (theme) => ipcRenderer.invoke('window:set-theme', theme),
  setUnsavedChanges: (hasUnsavedChanges) => ipcRenderer.send('app:set-unsaved', Boolean(hasUnsavedChanges)),
  setCloseGuardReady: (ready) => ipcRenderer.send('app:close-guard-ready',Boolean(ready)),
  onRequestCloseState: (handler) => {
    const listener=(_event,payload)=>handler(payload.requestId)
    ipcRenderer.on('app:request-close-state',listener)
    return()=>ipcRenderer.removeListener('app:request-close-state',listener)
  },
  respondCloseState: (requestId,hasUnsavedChanges) => ipcRenderer.send('app:close-state-result',{requestId,hasUnsavedChanges:Boolean(hasUnsavedChanges)}),
  onRequestSaveBeforeClose: (handler) => {
    if (typeof handler !== 'function') {
      return () => {}
    }
    const listener = (_event,payload) => {
      handler(payload.requestId)
    }
    ipcRenderer.on('app:request-save-before-close', listener)
    return () => {
      ipcRenderer.removeListener('app:request-save-before-close', listener)
    }
  },
  respondSaveBeforeClose: (requestId,ok) => ipcRenderer.send('app:save-before-close-result', { requestId,ok: Boolean(ok) }),
})
