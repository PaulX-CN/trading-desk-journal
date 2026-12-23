const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync(__dirname+'/trading-desk.js','utf8');
const section=(a,b)=>source.slice(source.indexOf(a),source.indexOf(b,source.indexOf(a)));
const note={id:'plan',version:1,status:'plan',symbol:'MNQ',images:[],grade:'B'};
const fields={stopLoss:{value:'25000'},budget:{value:'250'}};
const calls=[],sizes=[],frames=[];
let tick,period,timers=0;
const ctx={
 M:require('./trading-desk-model.js'),$:id=>fields[id]??={},
 document:{querySelector:()=>({classList:{toggle(){}}})},
 request:path=>new Promise((resolve,reject)=>calls.push({path,resolve,reject})),
 setInterval(fn,ms){tick=fn;period=ms},setTimeout(){return ++timers},clearTimeout(){},
 requestAnimationFrame(fn){return frames.push(fn)},dragPreview(){},
 notifyProtectiveFills(){},acceptPlan(){},renderAccounts(){},
 render(){sizes.push(ctx.plan(1).full);ctx.scheduleSave()},
 demoNotes:new Map([[note.id,note]]),journalId:note.id,drag:null,bars:[],desk:{},
 symbol:'MNQ',fraction:1,
};
vm.createContext(ctx);
vm.runInContext([
 section('let live={}','function toast'),
 section('function meaningful','const planFields'),
 section('async function poll','function renderAccounts'),
 section('function ticketActive','function resetTicket'),
 section('const DESK_POLL_MS','})();')
].join('\n'),ctx);
const quote=price=>({quote:{bestBid:price-.25,bestAsk:price}});
(async()=>{
 assert.ok(period>0&&period<=500);
 assert.equal(calls.length,1);
 calls[0].resolve(quote(25020));
 await new Promise(setImmediate);
 const next=tick();
 assert.equal(calls.length,2);
 calls[1].resolve(quote(25025));await next;
 assert.deepEqual(sizes,[5,4]);
 assert.equal(timers,1,'refresh must not postpone a pending save');
 note.grade='A';ctx.scheduleSave();assert.equal(timers,2);
 const slow=tick();await tick();assert.equal(calls.length,3);
 const forced=ctx.poll(true);calls[3].resolve(quote(25020));await forced;
 await tick();assert.equal(calls.length,4);
 calls[2].reject(Error('stale'));await slow;
 assert.equal(vm.runInContext('live.blocked',ctx),undefined);
 ctx.drag={raf:0};
 const moving=tick();calls[4].resolve(quote(25025));await moving;
 assert.equal(frames.length,1);assert.equal(ctx.plan(1).full,4);
 assert.ok(calls.every(c=>c.path.startsWith('/api/desk/state?')));
})().catch(e=>{console.error(e);process.exitCode=1});
