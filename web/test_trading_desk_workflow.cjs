const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const M=require('./trading-desk-model.js');
const source=fs.readFileSync(__dirname+'/trading-desk.js','utf8');
const fields=fs.readFileSync(__dirname+'/journal-mindset.html','utf8');
for(const page of ['trading-desk.html','trade-journal.html'])assert.ok(fs.readFileSync(__dirname+'/'+page,'utf8').includes('__JOURNAL_MINDSET__'));
for(const text of ['平静','FOMO','焦虑','犹豫','兴奋','想扳回亏损','有信心','一般','没信心'])assert.ok(fields.includes(text));
const note={id:'a'.repeat(24),status:'plan',version:1,images:[{url:'data:image/png;base64,first',caption:'支撑'}],grade:'B',entry_emotions:['平静'],entry_confidence:'有信心',custom_emotion:'',ticket:{stop:95}};
assert.equal(M.entryGate(note),'');assert.match(M.entryGate({...note,grade:'C'}),/禁止/);assert.match(M.entryGate({...note,entry_confidence:''}),/信心/);
const controls=new Map(),$=id=>{if(!controls.has(id))controls.set(id,{textContent:''});return controls.get(id)};
let complete,calls=0;
const ctx={console,structuredClone,$,demoNotes:new Map([[note.id,note]]),journalId:note.id,saveFlight:null,saveTimer:null,lastSaved:'',hydrating:false,commandBusy:false,setTimeout:()=>1,clearTimeout(){},toast(){},request:async(path,body)=>{calls++;assert.equal(path,'/api/desk/plan');return new Promise(resolve=>{complete=()=>resolve({...body,version:body.version+1,images:body.images.map(i=>({url:'/images/a.png',name:'a.png',caption:i.caption.trim()}))})})}};
vm.createContext(ctx);vm.runInContext(source.slice(source.indexOf('function meaningful'),source.indexOf('function acceptPlan')),ctx);
(async()=>{
 const saved=ctx.persistPlan();await new Promise(setImmediate);note.images[0].caption='保存途中补充';note.custom_emotion='专注';complete();await saved;
 assert.equal(note.images[0].caption,'保存途中补充');assert.equal(note.custom_emotion,'专注');assert.equal(note.images[0].url,'/images/a.png');assert.equal(note.version,2);assert.notEqual(ctx.fingerprint(ctx.payload()),ctx.lastSaved);
 const second=ctx.persistPlan();await new Promise(setImmediate);complete();await second;
 assert.equal(calls,2);assert.equal(note.version,3);assert.equal(ctx.fingerprint(ctx.payload()),ctx.lastSaved);assert.equal($('planSaved').textContent,'已保存');
 // Only a caption changes during upload: it must remain dirty, even without a second changed field.
 note.images[0].caption='保存前';const third=ctx.persistPlan();await new Promise(setImmediate);note.images[0].caption='保存后';complete();await third;
 assert.notEqual(ctx.fingerprint(ctx.payload()),ctx.lastSaved);
 // Backend trims whitespace; successful saves must not cause a retry loop before ordering.
 note.images[0].caption=' 保存后\n';const flushed=ctx.flushPlan();await new Promise(setImmediate);complete();await flushed;
 assert.equal(calls,4);assert.equal(ctx.fingerprint(ctx.payload()),ctx.lastSaved);
 await ctx.flushPlan();assert.equal(calls,4);
 // Empty drafts need no Journal write when switching accounts or scratching.
 ctx.demoNotes.set(note.id,{id:note.id,status:'plan',version:0,images:[],ticket:{stop:''}});
 await ctx.flushPlan();assert.equal(calls,4);
 // Real persistence failures still stop the order path instead of dropping the plan.
 ctx.demoNotes.set(note.id,note);note.custom_emotion='更新';ctx.request=async()=>{throw Error('保存失败')};
 await assert.rejects(ctx.flushPlan(),/保存失败/);
 // Broker metadata can advance the Journal without changing any editable fields.
 ctx.live={account:{id:1}};ctx.journalImages=()=>{};
 let remote={...JSON.parse(ctx.lastSaved),version:note.version+1,status:note.status},writes=0;
 ctx.request=async(path,body)=>{if(path==='/api/desk/state')return {account:{id:1},plan:remote};writes++;if(body.version!==remote.version)throw Error('Journal 已在其他页面修改，请刷新后继续');return {...body,version:body.version+1};};
 await ctx.flushPlan();assert.equal(writes,2);assert.equal(note.custom_emotion,'更新');assert.equal(ctx.fingerprint(ctx.payload()),ctx.lastSaved);
 // An independent remote edit merges with the local caption; neither side is discarded.
 remote={...JSON.parse(ctx.lastSaved),version:note.version+1,grade:'A'};note.images[0].caption='新的说明';
 await ctx.flushPlan();assert.equal(note.grade,'A');assert.equal(note.images[0].caption,'新的说明');
 remote={...JSON.parse(ctx.lastSaved),version:note.version+1,grade:'B'};note.grade='A+';
 await assert.rejects(ctx.flushPlan(),/评级在另一处也有修改/);assert.equal(note.grade,'A+');
 vm.runInContext(source.slice(source.indexOf('function acceptPlan'),source.indexOf('async function poll')),ctx);
 ctx.acceptPlan({...remote,version:0,status:'plan'});assert.equal(note.grade,'A+');assert.notEqual(note.version,0);
 assert.ok(!source.includes('desk.open('));assert.ok(!source.includes('seedTrades();'));assert.ok(source.includes("action('open'"));assert.ok(source.includes('await flushPlan()'));
 console.log('Unified Journal fields, entry gate, asynchronous autosave and durable image normalization passed.');
})().catch(e=>{console.error(e);process.exitCode=1});
