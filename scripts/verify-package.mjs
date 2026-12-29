import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'
import crypto from 'node:crypto'
import {spawnSync} from 'node:child_process'
import {listPackage,extractFile} from '@electron/asar'
import {readFuses} from './electron-fuses.mjs'
const root=path.resolve(import.meta.dirname,'..')
const base=path.join(root,'dist/installers/win-unpacked')
const asar=path.join(base,'resources/app.asar')
const files=listPackage(asar).map(file=>file.replaceAll('\\','/').replace(/^\//,''))
const runtime=JSON.parse(extractFile(asar,'runtime-dependencies.json').toString())
const roots=new Set(['desktop','frontend','package.json','THIRD_PARTY_NOTICES.txt','LICENSE','runtime-dependencies.json','node_modules'])
for(const file of files){
 assert.ok(roots.has(file.split('/')[0]),`Unexpected app payload: ${file}`)
 assert.ok(!/notebase|\.venv|(^|\/)(tests?|__tests__|\.git|\.github)(\/|$)/i.test(file),`Private/development payload: ${file}`)
 if(file.startsWith('node_modules/'))assert.ok(runtime.some(pkg=>file===pkg.path||file.startsWith(pkg.path+'/')||pkg.path.startsWith(file+'/')),`Unexpected runtime package: ${file}`)
}
for(const pkg of runtime){
 assert.match(pkg.path,/^node_modules\//);assert.ok(!pkg.path.includes('..'))
 const metadata=JSON.parse(extractFile(asar,path.join(...pkg.path.split('/'),'package.json')).toString())
 assert.equal(metadata.name,pkg.name);assert.equal(metadata.version,pkg.version)
}
assert.ok(runtime.some(pkg=>pkg.name==='electron-updater'))
assert.ok(files.includes('desktop/main.mjs'));assert.ok(files.includes('frontend/index.html'));assert.ok(files.includes('THIRD_PARTY_NOTICES.txt'))
const symlinks=[]
function walk(folder){return fs.readdirSync(folder,{withFileTypes:true}).flatMap(entry=>{
 const file=path.join(folder,entry.name)
 if(entry.isSymbolicLink()){
  const resolved=fs.realpathSync(file)
  assert.ok(resolved.startsWith(path.resolve(base)+path.sep),`Package symlink escapes its payload: ${file}`)
  symlinks.push({path:path.relative(base,file).replaceAll('\\','/'),target:fs.readlinkSync(file)})
  return []
 }
 return entry.isDirectory()?walk(file):[file]
})}
const installed=walk(base).map(file=>({path:path.relative(base,file).replaceAll('\\','/'),bytes:fs.statSync(file).size,sha256:crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex')}))
for(const file of installed)assert.ok(!/(^|\/)(\.venv|__pycache__|tests)(\/|$)|asterion/i.test(file.path),`Unexpected installed file: ${file.path}`)
assert.ok(installed.some(file=>file.path==='resources/backend/nicknotes-backend.exe'))
// Without arguments the reader only prints its usage: proves that it is there and starts.
const reader=spawnSync(path.join(base,'resources/backend/onenote-reader.exe'),[],{encoding:'utf8',windowsHide:true,timeout:30000})
assert.match(reader.stderr??'',/usage: onenote-reader/,'The OneNote reader is missing or does not start.')
// Must match electronFuses in electron-builder.yml; Electron only reads them from the executable.
const fuses=readFuses(path.join(base,'NickNotes.exe'))
for(const [name,expected] of Object.entries({runAsNode:false,enableNodeOptionsEnvironmentVariable:false,enableNodeCliInspectArguments:false,onlyLoadAppFromAsar:true,enableEmbeddedAsarIntegrityValidation:true}))
 assert.equal(fuses[name],expected,`Electron fuse ${name} must be ${expected}`)
assert.ok(!installed.some(file=>file.path.endsWith('-smoke.exe')),'Leftover smoke executable in the package folder.')
const manifest={platform:process.platform,arch:process.arch,version:JSON.parse(fs.readFileSync(path.join(root,'package.json'),'utf8')).version,fileCount:installed.length,installedBytes:installed.reduce((sum,file)=>sum+file.bytes,0),asarFiles:files.length,largestFiles:[...installed].sort((a,b)=>b.bytes-a.bytes).slice(0,12),files:installed}
const installer=path.join(root,'dist/installers',`NickNotes-Setup-${manifest.version}-x64.exe`)
manifest.symlinks=symlinks
manifest.installerBytes=!process.argv.includes('--runtime-only')&&fs.existsSync(installer)?fs.statSync(installer).size:null
manifest.budgets={installerBytes:200*1024*1024,installedBytes:500*1024*1024}
manifest.budgetWarnings=[]
for(const [metric,budget] of Object.entries(manifest.budgets))if(manifest[metric]>budget)manifest.budgetWarnings.push(`${metric}: ${manifest[metric]} exceeds investigation threshold ${budget}`)
for(const warning of manifest.budgetWarnings)console.warn(warning)
fs.writeFileSync(path.join(root,'dist/installers/package-manifest.json'),JSON.stringify(manifest,null,2))
console.log(JSON.stringify({version:manifest.version,fileCount:manifest.fileCount,installedBytes:manifest.installedBytes,installerBytes:manifest.installerBytes,asarFiles:manifest.asarFiles,budgetWarnings:manifest.budgetWarnings}))
