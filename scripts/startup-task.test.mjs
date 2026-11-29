import {test} from 'node:test'
import assert from 'node:assert/strict'
import {createStartupTask,startupTaskState} from '../src/desktop/startup-task.mjs'

test('startup task states map to on, off and blocked',()=>{
  assert.deepEqual(startupTaskState('Enabled\r\n'),{enabled:true,blocked:null})
  assert.deepEqual(startupTaskState('Disabled'),{enabled:false,blocked:null})
  assert.deepEqual(startupTaskState('DisabledByUser'),{enabled:false,blocked:'user'})
  assert.deepEqual(startupTaskState('DisabledByPolicy'),{enabled:false,blocked:'policy'})
  assert.deepEqual(startupTaskState('EnabledByPolicy'),{enabled:true,blocked:'policy'})
  assert.throws(()=>startupTaskState(''),/Autostart-Zustand/)
})

test('each call names the declared task and the requested action',async()=>{
  const calls=[]
  const task=createStartupTask({run:async args=>{calls.push(args.at(-1));return calls.length===2?'Enabled':'Disabled'}})
  assert.equal((await task.state()).enabled,false)
  assert.equal((await task.enable()).enabled,true)
  await task.disable()
  assert.match(calls[0],/-TaskId 'NickNotesService' -Action 'state'$/)
  assert.match(calls[1],/-Action 'enable'$/)
  assert.match(calls[2],/-Action 'disable'$/)
  assert.ok(calls[0].includes('IAsyncOperation`1'))
})
