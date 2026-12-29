import fs from 'node:fs'
import path from 'node:path'
import {createRequire} from 'node:module'
import {DESKTOP_DEPENDENCIES} from './desktop-dependencies.mjs'
/** Validate the explicit runtime tree; the normal collector packs it without installing/rebuilding. */
export default async function beforePack({packager}) {
 const appDir=packager.info.appDir
 const pkg=JSON.parse(fs.readFileSync(path.join(appDir,'package.json'),'utf8'))
 if(Object.keys(pkg.dependencies??{}).sort().join(',')!==[...DESKTOP_DEPENDENCIES].sort().join(','))throw new Error('Unexpected desktop runtime dependencies')
 for(const name of DESKTOP_DEPENDENCIES)if(!fs.existsSync(path.join(appDir,'node_modules',name,'package.json')))throw new Error('Missing staged runtime dependency: '+name)
 await prepareWindowsKits(packager)
}

// electron-builder unpacks its Windows SDK tools below "win-codesign@<version>". makeappx cannot resolve its
// side-by-side assemblies under a path containing "@" ("Side-by-Side-Konfiguration ungueltig"), so the MSIX
// step gets a checksum-verified copy of the same bundle under .tmp instead.
async function prepareWindowsKits(packager) {
 if(process.platform!=='win32'||process.env.ELECTRON_BUILDER_WINDOWS_KITS_PATH)return
 const require=createRequire(import.meta.url)
 const {getWindowsKitsBundle}=require('app-builder-lib/out/toolsets/windows.js')
 const {Arch}=require('builder-util')
 const bundle=await getWindowsKitsBundle({winCodeSign:packager.config.toolsets?.winCodeSign,arch:Arch.x64})
 const target=path.resolve(import.meta.dirname,'..','.tmp','windows-kits','x64')
 fs.rmSync(target,{recursive:true,force:true})
 fs.cpSync(bundle.kit,target,{recursive:true})
 process.env.ELECTRON_BUILDER_WINDOWS_KITS_PATH=target
}
