// Reads and flips Electron fuses in a built executable (fuse wire v1: sentinel, version, length, one byte per fuse).
// electron-builder sets the fuses from electron-builder.yml; this module only checks them and lets the packaged
// smoke test re-enable the inspector on a throwaway copy, because Playwright drives Electron through it.
import fs from 'node:fs'

const SENTINEL=Buffer.from('dL7pKGdnNz796PbbjQWNKmHXBZaB9tsX')
const STATES={48:false,49:true,114:'removed'}
// Order of FuseV1Options in @electron/fuses.
export const FUSES=['runAsNode','enableCookieEncryption','enableNodeOptionsEnvironmentVariable','enableNodeCliInspectArguments',
  'enableEmbeddedAsarIntegrityValidation','onlyLoadAppFromAsar','loadBrowserProcessSpecificV8Snapshot','grantFileProtocolExtraPrivileges']

function locate(binary){
  const start=binary.indexOf(SENTINEL)
  if(start<0||binary.lastIndexOf(SENTINEL)!==start)throw new Error('Electron fuse wire not found exactly once.')
  const wire=start+SENTINEL.length
  if(binary[wire]!==1)throw new Error(`Unsupported fuse wire version ${binary[wire]}.`)
  return {offset:wire+2,length:binary[wire+1]}
}

export function readFuses(file){
  const binary=fs.readFileSync(file),{offset,length}=locate(binary)
  return Object.fromEntries(FUSES.slice(0,length).map((name,index)=>[name,STATES[binary[offset+index]]??'unknown']))
}

export function writeFuse(file,name,enabled){
  const binary=fs.readFileSync(file),{offset,length}=locate(binary),index=FUSES.indexOf(name)
  if(index<0||index>=length)throw new Error(`Unknown fuse: ${name}`)
  binary[offset+index]=enabled?49:48
  fs.writeFileSync(file,binary)
}
