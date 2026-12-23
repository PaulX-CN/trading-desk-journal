const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync(__dirname+'/trading-desk.js','utf8');
const lines=new Map(),removed=[];
const ctx=vm.createContext({
 live:{plan:null},desk:{position:null},drag:null,priceLines:lines,
 spec:()=>({tick:.25}),bid:()=>100,ask:()=>100.25,
 candles:{createPriceLine(options){return {options,applyOptions(o){this.options=o}}},removePriceLine(line){removed.push(line)}}
});
vm.runInContext(source.slice(source.indexOf('function updateLevelLines'),source.indexOf('function drawLevels')),ctx);
const guides=values=>({...ctx.rGuides(values)});
assert.deepEqual(guides({}),{});
assert.deepEqual(guides({stop:95}),{'1R':105.5,'2R':110.75});
assert.deepEqual(guides({stop:105}),{'1R':95,'2R':90});
ctx.drag={kind:'stop'};
assert.deepEqual(guides({stop:96}),{'1R':104.5,'2R':108.75});
ctx.drag=null;
const values=Object.freeze({entry:100.25,stop:95,target:110.75});
ctx.desk.position={id:'first',managed:true,side:1,entry:100.25,qty:3};
ctx.live.plan={id:'first',initialStop:95,entry_bracket:{entry:100.25}};
ctx.updateLevelLines(values);
assert.equal(lines.size,4);
assert.equal(lines.get('1R').options.price,105.5);
assert.equal(lines.get('1R').options.title,'1R');
assert.equal(lines.get('target').options.title,'2R');
assert.equal(lines.has('2R'),false);
const line=lines.get('1R');
ctx.desk.position.qty=1;
ctx.updateLevelLines({...values,stop:100.25,target:111});
assert.equal(lines.get('1R'),line);
assert.equal(line.options.price,105.5);
assert.equal(lines.get('2R').options.price,110.75);
assert.equal(lines.get('target').options.title,'');
ctx.updateLevelLines({...values,target2:105.5});
assert.equal(lines.get('target2').options.title,'1R');
assert.ok(removed.includes(line));
ctx.live.plan.addition={phase:'done',filledQty:2,entry:101.125,stop:98};
assert.deepEqual(guides({...values,stop:101}),{'1R':104.25,'2R':107.5});
ctx.live.plan={id:'short',initialStop:105};
ctx.desk.position={id:'short',side:-1,entry:100.125,managed:true};
assert.deepEqual(guides({stop:101}),{'1R':95.25,'2R':90.25});
ctx.live.plan.id='other';
assert.deepEqual(guides({stop:101}),{});
ctx.desk.position=null;
ctx.updateLevelLines({});
assert.equal(lines.size,0);
console.log('R guides: preview, live, drag, reduce, add, tick rounding, TP/limit overlap and cleanup passed.');
