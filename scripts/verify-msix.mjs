// Checks the Store package (MSIX) built by package:win: identity, full-trust entry, startup task and payload.
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'
import {execFileSync} from 'node:child_process'
const root=path.resolve(import.meta.dirname,'..')
const version=JSON.parse(fs.readFileSync(path.join(root,'package.json'),'utf8')).version
const msix=process.argv[2]??path.join(root,'dist/installers',`NickNotes-${version}-x64.msix`)
assert.ok(fs.existsSync(msix),`MSIX package missing: ${msix}`)
// bsdtar from Windows reads ZIP containers; the MSIX is one.
const tar=path.join(process.env.SystemRoot||'C:\\Windows','System32','tar.exe')
const entries=execFileSync(tar,['-tf',msix],{encoding:'utf8',maxBuffer:64*1024*1024}).split(/\r?\n/).filter(Boolean).map(entry=>decodeURIComponent(entry))
const manifest=execFileSync(tar,['-xOf',msix,'AppxManifest.xml'],{encoding:'utf8'})
const attribute=(element,name)=>manifest.match(new RegExp(`<${element}\\b[^>]*\\s${name}="([^"]*)"`))?.[1]
const [major,minor,patch]=version.split(/[.-]/).map(Number)
assert.equal(attribute('Identity','Version'),`${major}.${minor}.${patch}.0`,'The Store requires a numeric version with revision 0.')
assert.equal(attribute('Identity','ProcessorArchitecture'),'x64')
assert.equal(attribute('Application','Executable'),'app\\NickNotes.exe')
assert.equal(attribute('Application','EntryPoint'),'Windows.FullTrustApplication')
assert.match(manifest,/<rescap:Capability Name="runFullTrust"\s*\/>/)
assert.equal(attribute('desktop:Extension','Category'),'windows.startupTask')
const startup=attribute('desktop:Extension','Executable')
assert.equal(attribute('desktop:StartupTask','TaskId'),'NickNotesService')
assert.equal(attribute('desktop:StartupTask','Enabled'),'false','The background service starts only after the user switches it on.')
for(const file of ['app/NickNotes.exe',startup.replaceAll('\\','/'),'app/resources/app.asar','app/resources/backend/onenote-reader.exe','assets/StoreLogo.png','assets/Square44x44Logo.png','assets/Square150x150Logo.png','assets/Wide310x150Logo.png'])
  assert.ok(entries.includes(file),`MSIX payload lacks ${file}`)
assert.ok(!entries.some(entry=>/(^|\/)(\.venv|__pycache__|tests)(\/|$)|notebase/i.test(entry)),'Development or private payload in MSIX.')
console.log(JSON.stringify({msix:path.basename(msix),bytes:fs.statSync(msix).size,entries:entries.length,identity:attribute('Identity','Name'),publisher:attribute('Identity','Publisher'),version:attribute('Identity','Version')}))
