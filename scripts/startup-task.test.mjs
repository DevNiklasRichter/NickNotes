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

test('the backend helper is asked for the action and answers with its exit code',async()=>{
  const calls=[]
  const exits=[10,12,10,11]
  const task=createStartupTask({executable:'backend.exe',run:async(executable,args)=>{calls.push([executable,...args]);return {code:exits[calls.length-1],message:''}}})
  assert.equal((await task.state()).enabled,false)
  assert.equal((await task.enable()).enabled,true)
  await task.disable()
  assert.deepEqual(await task.state(),{enabled:false,blocked:'user'})
  assert.deepEqual(calls.slice(0,3),[['backend.exe','--startup-task','state'],['backend.exe','--startup-task','enable'],['backend.exe','--startup-task','disable']])
})

test('helper failures surface its message',async()=>{
  const task=createStartupTask({executable:'backend.exe',run:async()=>({code:2,message:'Element nicht gefunden'})})
  await assert.rejects(task.state(),/Autostart nicht erreichbar: Element nicht gefunden/)
  const silent=createStartupTask({executable:'backend.exe',run:async()=>({code:2,message:''})})
  await assert.rejects(silent.state(),/Code 2/)
})
