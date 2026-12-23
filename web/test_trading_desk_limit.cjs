const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync(__dirname+'/trading-desk.js','utf8');
const html=fs.readFileSync(__dirname+'/trading-desk.html','utf8');
const nodes={},calls=[];
function $(id){
 assert.ok(html.includes('id="'+id+'"'));
 return nodes[id]??={dataset:{},value:'',replaceChildren(...options){this.options=options;this.value=options[0].value}};
}
const ctx=vm.createContext({$,Option:class{constructor(text,value){Object.assign(this,{text,value})}},
 live:{},desk:{position:null},commandBusy:false,spec:()=>({tick:.25}),fmt:String,
 toast:()=>{},attempt:fn=>fn(),action:(kind,data)=>calls.push({kind,...data}),render:()=>ctx.renderLimit()});
vm.runInContext(source.slice(source.indexOf('function renderLimit()'),source.indexOf('function renderAddition()')),ctx);
vm.runInContext(source.slice(source.indexOf('function commitLevel('),source.indexOf('function render(){')),ctx);
vm.runInContext(source.slice(source.indexOf("$('limitPrice').oninput="),source.indexOf("$('flatten').onclick=")),ctx);
ctx.renderLimit();assert.equal($('limitRow').hidden,true);
const p=ctx.desk.position={managed:true,id:'a',target:110,targets:[{id:'target',price:110,qty:8}],targetVersion:'a1',limitChoices:[]};
ctx.renderLimit();assert.equal($('limitRow').hidden,true);
p.limitChoices=[{qty:3,orderId:11},{qty:5,orderId:12}];
ctx.renderLimit();assert.equal($('limitRow').hidden,false);
$('limitSize').value='12';$('limitPrice').value='104.25';$('limitPrice').oninput();
ctx.renderLimit();assert.equal($('limitPrice').value,'104.25');assert.equal($('setLimit').disabled,false);
$('setLimit').onclick();
assert.deepEqual(calls[0],{kind:'amend',level:'target2',price:104.25,orderId:12,size:5,targetVersion:'a1',restore:false});
p.targetVersion='a2';p.targets=[{id:'target',qty:3,price:110},{id:'target2',qty:5,price:104.25}];p.limitChoices.shift();
ctx.renderLimit();assert.equal($('limitSize').disabled,true);assert.equal($('restoreLimit').hidden,false);
ctx.commitLevel('target2',105);assert.equal(calls[1].price,105);assert.equal(calls[1].orderId,12);
$('restoreLimit').onclick();assert.equal(calls[2].price,110);assert.equal(calls[2].restore,true);
p.targetVersion='a3';ctx.submitLimit(107);assert.equal(calls.length,3);
ctx.desk.position=null;ctx.renderLimit();assert.equal($('limitRow').hidden,true);assert.equal($('limitPrice').value,'');

vm.runInContext(source.slice(source.indexOf('function renderProtection('),source.indexOf('function renderLimit()')),ctx);
ctx.renderProtection({qty:1,slQty:2,tpQty:2});
assert.equal($('protectionWarning').hidden,false);
assert.match($('protectionWarning').textContent,/持仓 1 手 · TP 2 手 · SL 2 手/);
ctx.renderProtection({qty:1,slQty:1,tpQty:1});
assert.equal($('protectionWarning').hidden,true);
ctx.renderProtection(null);
assert.equal($('protectionWarning').hidden,true);
