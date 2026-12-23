const assert=require('node:assert/strict');
const {Desk,size,specs}=require('./trading-desk-model.js');
const approvedPlan={status:'plan',reason:'回踩支撑后入场',emotion:'平静',confidence:'medium',grade:'B',images:[{url:'data:image/png;base64,test',caption:'回踩支撑后入场'}]};
const base={plan:approvedPlan,symbol:'MNQ',side:1,bid:26548.75,ask:26549,stop:26530,target:26587,budget:250,time:1};
let q=size(base);assert.equal(q.full,6);assert.equal(q.half,3);assert(q.risk<=250);assert.equal(size({...base,fraction:.5}).qty,3);
assert.equal(size({...base,symbol:'NQ'}).qty,0);
assert.equal(size({...base,stop:26560}).qty,0);
assert.equal(size({...base,budget:NaN}).qty,0);
assert.equal(size({...base,stop:26530.1}).qty,0);
assert.equal(size({...base,budget:40,fraction:.5}).qty,0);
const short={...base,side:-1,stop:26570,target:26506.25};assert(size(short).qty>0);
let d=new Desk();d.open(base);assert.equal(d.orders().length,2);assert.throws(()=>d.open(base));assert.throws(()=>d.amend('stop',26500,base.bid,base.ask),/超过/);assert.equal(d.position.stop,26530);
d.close(26560,1,'减仓');assert.equal(d.orders()[0].qty,5);assert.equal(d.orders()[1].qty,5);
d.amend('stop',26549,26560,26560.25);assert.equal(d.position.stop,26549);assert.throws(()=>d.amend('target',26540,26560,26560.25));
d.tick(26588,26588.25,2);assert.equal(d.position,null);assert.equal(d.orders().length,0);assert.equal(d.trades.length,1);assert.equal(d.trades[0].reason,'止盈 · OCO');d.tick(26500,26500.25,3);assert.equal(d.trades.length,1);
d=new Desk();d.open(short);d.tick(26570,26570.25,4);assert.equal(d.trades[0].reason,'止损 · OCO');assert.equal(d.orders().length,0);
// Market gaps fill at the available quote rather than inventing a guaranteed stop fill.
d=new Desk();d.open(base);d.tick(26520,26520.25,5);assert.equal(d.trades[0].exit,26520);assert(d.trades[0].net < -250);
for(const symbol of Object.keys(specs)){const s=specs[symbol],entry=s.base+s.tick;const q=size({symbol,side:1,bid:s.base,ask:entry,stop:s.base-10*s.tick,budget:250});assert(q.risk<=250+1e-6);assert(Number.isInteger(q.qty));}
console.log('Trading desk: sizing, fee allowance, half size, wrong-side blocking, brackets, amendments, partial close and OCO passed.');
// Multi-target brackets conserve remaining quantities and one journal trade ID.
const split={...base,targets:[{id:'target',price:26560,qty:3},{id:'target2',price:26570,qty:2},{id:'target3',price:26580,qty:1}]};
d=new Desk();d.open(split);const tradeId=d.position.id;assert.equal(d.orders().length,4);
assert.throws(()=>new Desk().open({...split,targets:[{price:26560,qty:5}]}),/合计/);
d.tick(26560,26560.25,10);assert.equal(d.position.qty,3);assert.equal(d.orders()[0].qty,3);assert.equal(d.position.targets[0].filled,3);assert.equal(d.trades.length,0);
d.amend('target2',26575,26560,26560.25,11);assert.equal(d.position.events.at(-1).kind,'移动 TP2');
d.close(26562,1,'减仓',12);assert.equal(d.position.qty,2);assert.equal(d.position.targets[2].qty,0);assert.equal(d.orders().slice(1).reduce((n,t)=>n+t.qty,0),2);
d.tick(26530,26530.25,13);assert.equal(d.position,null);assert.equal(d.trades[0].id,tradeId);assert.equal(d.orders().length,0);assert.equal(d.trades[0].qty,6);assert(d.trades[0].events.some(e=>e.kind==='TP1 止盈'));
d=new Desk();d.open(split);d.tick(26590,26590.25,14);assert.equal(d.trades.length,1);assert.equal(d.trades[0].closedQty,6);assert.equal(d.fills.filter(f=>f.tradeId===d.trades[0].id).length,4);
d=new Desk();d.open({...split,side:-1,stop:26560,targets:[{id:'target',price:26540,qty:5},{id:'target2',price:26530,qty:5}]});d.tick(26529.75,26530,15);assert.equal(d.position,null);assert.equal(d.trades[0].qty,10);
console.log('Multi-target: allocations, partial TP, residual stop, amendments, manual reduction, gaps and shorts passed.');
// Split is a post-entry operation, without a new execution or journal trade.
d=new Desk();d.open(base);const beforeSplit={id:d.position.id,entry:d.position.entry,qty:d.position.qty,stop:d.position.stop,fills:d.fills.length};d.split(20);assert.equal(d.position.id,beforeSplit.id);assert.equal(d.fills.length,beforeSplit.fills);assert.deepEqual(d.position.targets.map(t=>t.qty),[3,3]);assert(d.position.targets.every(t=>t.price===base.target));assert.equal(d.position.stop,beforeSplit.stop);assert.throws(()=>d.split(21),/已分仓/);d.amend('target2',26600,base.bid,base.ask,22);d.tick(26587,26587.25,23);assert.equal(d.position.qty,3);assert.equal(d.orders()[0].qty,3);d.tick(26530,26530.25,24);assert.equal(d.position,null);assert.equal(d.trades[0].id,beforeSplit.id);
d=new Desk();d.open({...base,budget:200});assert.equal(d.position.qty,5);d.split(25);assert.deepEqual(d.position.targets.map(t=>t.qty),[3,2]);
d=new Desk();d.open({...base,budget:40});assert.equal(d.position.qty,1);assert.throws(()=>d.split(),/至少需要 2 手/);
console.log('Post-entry split passed: even/odd sizes, one-lot block, same trade ID, no artificial fills, remaining stop and separate TP.');

// The order boundary enforces planning even if a UI handler is called directly.
for(const plan of [undefined,{}, {...approvedPlan,status:'scratch'}, {...approvedPlan,images:[]}, {...approvedPlan,images:[{url:'image',caption:'  '}]}, {...approvedPlan,grade:''}, {...approvedPlan,grade:'C'}, {...approvedPlan,grade:'D'}, {...approvedPlan,emotion:' '}, {...approvedPlan,confidence:''}]){
 const blocked=new Desk();assert.throws(()=>blocked.open({...base,plan}));assert.equal(blocked.position,null);assert.equal(blocked.fills.length,0);assert.equal(blocked.trades.length,0);assert.equal(blocked.sequence,0);
}
for(const grade of ['A+','A','B']){const desk=new Desk();desk.open({...base,plan:{...approvedPlan,grade}});assert.equal(desk.position.entrySnapshot.grade,grade);}
const editable={...approvedPlan,images:[{url:'original',caption:approvedPlan.reason}]};d=new Desk();d.open({...base,plan:editable});const captured=d.position.entrySnapshot;editable.reason='changed';editable.grade='C';editable.emotion='FOMO';editable.confidence='low';editable.images[0].caption='after';editable.images.length=0;
assert.equal(captured.reason,approvedPlan.reason);assert.equal(captured.grade,'B');assert.equal(captured.emotion,'平静');assert.equal(captured.confidence,'medium');assert.equal(captured.images[0].caption,approvedPlan.reason);assert(Object.isFrozen(captured));assert(Object.isFrozen(captured.images[0]));d.close(base.bid,d.position.qty,'平仓');assert.equal(d.trades[0].entrySnapshot,captured);
console.log('Entry gate passed: missing screenshots/captions, C/below and incomplete state rejected with no fills; A+/A/B accepted; immutable entry context survives exits.');
// Live labels use the execution contract multiplier and each remaining bracket quantity.
const {levelPnl,tradeMarkers}=require('./trading-desk-model.js');
const holding={entry:100,side:1,qty:3,targets:[{id:'target',qty:2},{id:'target2',qty:1}]};
assert.equal(levelPnl(holding,'stop',95,2),-30);
assert.equal(levelPnl(holding,'stop',102,2),12);
assert.equal(levelPnl(holding,'stop',100,2),0);
assert.equal(levelPnl(holding,'target',110,2),40);
assert.equal(levelPnl(holding,'target2',115,2),30);
assert.equal(levelPnl({...holding,side:-1},'target2',90,5),50);
assert.equal(levelPnl({...holding,side:-1},'stop',105,5),-75);
assert.equal(levelPnl({...holding,qty:1},'stop',95,2),-10);
assert.equal(levelPnl(null,'stop',95,2),null);
const fills=[{contractId:'mnq',leg:'entry',side:1,time:125000,qty:1},{contractId:'mnq',leg:'entry',side:1,time:130000,qty:2},{contractId:'mnq',leg:'exit',side:-1,time:245000,qty:1},{contractId:'mes',leg:'entry',side:1,time:125000,qty:4},{contractId:'mnq',leg:'exit',side:-1,time:900000,qty:1}];
const marks=tradeMarkers(fills,'mnq',120,[{time:120},{time:240}]);
assert.deepEqual(marks.map(m=>[m.time,m.text,m.shape]),[[120,'入场 3手','arrowUp'],[240,'出场 1手','arrowDown']]);
assert.deepEqual(tradeMarkers(fills,'mnq',120,[]),[]);
console.log('Live bracket P/L and actual fill markers passed.');
