const {excursion}=require('./trading-desk-measure.js');
const assert=require('node:assert/strict');
const bars=[[150,80],[110,94],[120,95],[112,98],[140,93]].map(([high,low],i)=>({time:60*i,high,low}));
const trade={start:30000,end:255000,entry:100,exit:100,qty:2};
const long=excursion(bars,[trade],1,.5);
assert.equal(long.peak,20);assert.equal(long.possible,50);
assert.equal(long.adverse,6);assert.equal(long.worst,20);assert.equal(long.giveback,20);
assert.equal(long.peakTime,120);
const short=excursion(bars,[trade],-1,5);
assert.equal(short.peak,60);assert.equal(short.possible,200);assert.equal(short.adverse,200);
const split=excursion(bars,[{...trade,qty:1,exit:108,end:85000},{...trade,qty:1}],1,2);
assert.equal(split.peak,56);assert.equal(split.giveback,40);assert.equal(split.final,16);
const add=excursion(bars,[trade,{...trade,start:85000,entry:109,qty:1}],1,2);
assert.equal(add.peak,102);assert.equal(add.final,-18);assert.equal(add.giveback,102);
const same=excursion(bars,[{...trade,end:40000,exit:103}],1,2);
assert.equal(same.peak,12);assert.equal(same.possible,200);
const twoMin=excursion(bars,[{...trade,startWidth:120,endWidth:120}],1,.5);
assert.equal(twoMin.adverse,5);assert.equal(twoMin.peak,20);
assert.throws(()=>excursion(bars.filter(b=>b.time!==120),[trade],1,2),/缺少/);
assert.throws(()=>excursion(bars,[{...trade,start:-1}],1,2),/超出/);
assert.throws(()=>excursion(bars,[{...trade,qty:0}],1,2),/手数/);

// Exercise the actual controls with the same data path as the browser, without a broker.
const fs=require('node:fs'),vm=require('node:vm');
const fields={};
for(const [,id] of fs.readFileSync(__dirname+'/trading-desk.html','utf8').matchAll(/id="([^"]+)"/g)){
 fields[id]={value:'',setAttribute(k,v){this[k]=v},replaceChildren(...arr){this.options=arr},add(o){this.options.push(o)}};
}
fields.measureSide.value='1';fields.budget.value='250';
const ctx={URLSearchParams,DeskMock:require('./trading-desk-model.js'),
 document:{getElementById:id=>fields[id]},Option:class{constructor(text,value){Object.assign(this,{text,value})}},
 fetch:async url=>{assert.match(url,/^\/api\/desk\/measure\?contract=YMH7/);return {ok:true,json:async()=>({trades:[{contract:'MYMH7',account:'test',side:1,legs:[trade]}]})}}};
vm.runInNewContext(fs.readFileSync(__dirname+'/trading-desk-measure.js','utf8'),ctx);
(async()=>{
 let focused;
 const tool=ctx.DeskMeasure.create({market:()=>({bars:bars.map(b=>({...b,close:100})),frame:60,symbol:'MYM',chartName:'YMH7'}),refreshMarkers(){},focus:(a,b)=>focused=[a,b]});
 await tool.open();assert.equal(tool.active(),true);assert.equal(fields.measureHistory.options.length,2);
 fields.measureQty.value='2';tool.pick(0,100);tool.pick(240,100);
 assert.match(fields.measureMfe.textContent,/\$20.00 · 0.08R/);
 assert.equal(tool.markers().length,4);
 fields.measureHistory.onchange({target:{value:'0'}});
 assert.deepEqual(focused,[0,240]);assert.equal(fields.measureProduct.value,'MYM');
 assert.equal(fields.measureEntry.disabled,true);
 fields.measureReset.onclick();assert.equal(fields.measureEntry.disabled,false);
 tool.close();assert.equal(tool.active(),false);assert.equal(tool.markers().length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
