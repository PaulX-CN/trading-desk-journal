const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync(__dirname+'/trading-desk.js','utf8');
const id='a'.repeat(24),note={id,status:'plan',version:3};
const calls=[],paths=[],panel={};
const ctx={
 journalId:id,demoNotes:new Map([[id,note]]),commandBusy:false,capturing:false,
 live:{account:{id:1}},meaningful:()=>true,confirm:()=>false,$:()=>panel,attempt:fn=>fn(),
 flushPlan:async()=>{note.version++;calls.push('save')},
 action:async(name,body)=>{
  assert.equal(panel.inert,true);assert.equal(name,'record_external');assert.equal(body.version,4);
  calls.push(name);return {day:'2026-12-15',journalId:id};
 },
 URLSearchParams,location:{assign:path=>paths.push(path)}
};
vm.createContext(ctx);
vm.runInContext(source.slice(source.indexOf('async function recordExternal'),source.indexOf("$('recordExternal').onclick")),ctx);
(async()=>{
 await ctx.recordExternal();assert.deepEqual(calls,[]);
 ctx.confirm=()=>true;await ctx.recordExternal();
 assert.deepEqual(calls,['save','record_external']);
 assert.deepEqual(paths,['/review-calendar?day=2026-12-15&trade='+id]);
 assert.equal(panel.inert,false);
 ctx.flushPlan=async()=>{throw Error('failed')};
 await assert.rejects(ctx.recordExternal(),/failed/);
 assert.equal(panel.inert,false);assert.equal(paths.length,1);
 ctx.flushPlan=async()=>{ctx.journalId='other'};
 await assert.rejects(ctx.recordExternal(),/切换/);
 assert.equal(paths.length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
