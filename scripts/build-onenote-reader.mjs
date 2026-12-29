// Builds the OneNote reader (src/onenote-reader) and collects the license notices of its crates.
// After build:backend it also places the program next to the backend, where the packaged app looks for it.
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import {spawnSync} from 'node:child_process'

const root=path.resolve(import.meta.dirname,'..')
const crate=path.join(root,'src/onenote-reader')
const cargo=process.env.CARGO??'cargo'
const cargoHome=process.env.CARGO_HOME??path.join(os.homedir(),'.cargo')
// The program must not carry paths of the build machine.
const flags=[`--remap-path-prefix=${cargoHome}=cargo`,`--remap-path-prefix=${root}=nicknotes`]
// Without this the MSVC build would need the Visual C++ runtime on the user's PC.
if(process.platform==='win32')flags.push('-C','target-feature=+crt-static')
const env={...process.env,CARGO_ENCODED_RUSTFLAGS:flags.join('\x1f')}

function run(args,options={}){
  const result=spawnSync(cargo,args,{cwd:crate,env,windowsHide:true,maxBuffer:64*1024*1024,...options})
  if(result.error)throw new Error(`Rust (cargo) is required to build the OneNote reader: ${result.error.message}`)
  if(result.status!==0)process.exit(result.status??1)
  return result.stdout
}

run(['build','--release','--locked','--target-dir',path.join(crate,'target')],{stdio:'inherit'})
const name=process.platform==='win32'?'onenote-reader.exe':'onenote-reader'
const built=path.join(crate,'target/release',name)

const rustc=spawnSync(process.env.RUSTC??'rustc',['-vV'],{cwd:crate,env,encoding:'utf8',windowsHide:true})
const host=/^host: (\S+)$/m.exec(rustc.stdout)?.[1]
if(!host)throw new Error('Cannot determine the Rust host platform.')
const metadata=JSON.parse(run(['metadata','--format-version','1','--locked','--filter-platform',host],{encoding:'utf8'}))
// Everything that ends up in the program: normal dependencies, without build and test helpers.
const nodes=new Map(metadata.resolve.nodes.map(node=>[node.id,node]))
const linked=new Set([metadata.resolve.root])
for(const id of linked)for(const dependency of nodes.get(id).deps)
  if(dependency.dep_kinds.some(kind=>kind.kind===null))linked.add(dependency.pkg)
const packages=metadata.packages.filter(item=>linked.has(item.id)&&item.id!==metadata.resolve.root)
  .sort((a,b)=>a.name.localeCompare(b.name))
const notices=['NickNotes bundled OneNote reader: Rust dependency notices\n',
  'The reader links the Rust standard library (MIT OR Apache-2.0, https://github.com/rust-lang/rust).\n']
for(const item of packages){
  notices.push(`\n--- ${item.name} ${item.version} ---\nLicense: ${item.license??'See upstream package license'}`)
  notices.push(`Source: https://crates.io/crates/${item.name}/${item.version}${item.repository?`, ${item.repository}`:''}`)
  if(item.license?.includes('MPL-2.0'))notices.push('This package is used unmodified. Its source code is available at the address above, '
    +'under the Mozilla Public License 2.0: https://www.mozilla.org/MPL/2.0/')
  const directory=path.dirname(item.manifest_path)
  const texts=fs.readdirSync(directory).filter(file=>/^(license|copying|notice|copyright|unlicense)/i.test(file)&&fs.statSync(path.join(directory,file)).isFile())
  for(const file of texts)notices.push(fs.readFileSync(path.join(directory,file),'utf8'))
  if(!texts.length&&item.authors.length)notices.push(`Authors: ${item.authors.join(', ')}`)
}
fs.mkdirSync(path.join(root,'dist'),{recursive:true})
fs.writeFileSync(path.join(root,'dist/RUST_NOTICES.txt'),notices.join('\n'))

const backend=path.join(root,'dist/backend/nicknotes-backend')
if(fs.existsSync(backend))fs.copyFileSync(built,path.join(backend,name))
console.log(`OneNote reader built (${packages.length} crates)${fs.existsSync(backend)?' and placed next to the backend':''}.`)
