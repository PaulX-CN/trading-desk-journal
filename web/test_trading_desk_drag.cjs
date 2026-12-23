const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync(__dirname+'/trading-desk.js','utf8');
const block=source.slice(source.indexOf('function updateLevelLines'),source.indexOf('function commitLevel'));
const controls=new Map(),handles=new Map(),frames=new Map(),commits=[];let frameId=0,creates=0;
function element(){return {value:'',style:{},dataset:{},hidden:false,clientHeight:600,classList:{toggle(){},remove(){}},setAttribute(){},addEventListener(){},setPointerCapture(id){this.capture=id},hasPointerCapture(id){return this.capture===id},releasePointerCapture(){this.capture=null}}}
function $(id){if(!controls.has(id))controls.set(id,element());return controls.get(id)}
$('stopLoss').value='900';$('takeProfit').value='1053';$('budget').value='250';
$('deskChart').getBoundingClientRect=()=>({top:10});
$('priceHandles').querySelectorAll=()=>[...handles.values()];$('priceHandles').querySelector=s=>handles.get(s.includes('stop')?'stop':'target');$('priceHandles').append=b=>handles.set(b.dataset.level,b);
const ctx={console,$,tpKeys:['target'],tpPrice:()=>$('takeProfit'),targetLabel:k=>k==='stop'?'SL':'TP',drawZones(){},drag:null,frozen:null,lastAuto:{minValue:600,maxValue:1200},levels:{entry:951,stop:900,target:1053},priceLines:new Map(),symbol:'MNQ',fraction:1,targetR:2,desk:{position:{entry:951,stop:900,target:1053,side:1,qty:2,budget:250}},spec:()=>({point:2,fee:1.5,tick:.25}),bid:()=>950,ask:()=>951,snap:x=>Math.round(x*4)/4,fmt:String,money:n=>'$'+n,M:require('./trading-desk-model.js'),document:{createElement:element,addEventListener(){},removeEventListener(){}},window:{addEventListener(){},removeEventListener(){}},requestAnimationFrame:fn=>{const id=++frameId;frames.set(id,fn);return id},cancelAnimationFrame:id=>frames.delete(id),chart:{applyOptions(){}},candles:{priceToCoordinate:p=>1200-p,coordinateToPrice:y=>1200-y,createPriceLine:o=>{creates++;return {options:o,applyOptions(o){this.options=o}}},removePriceLine(){}},buildLevels(){ctx.levels={entry:951,stop:ctx.desk.position.stop,target:ctx.desk.position.target}},commitLevel(kind,price){commits.push([kind,price]);ctx.desk.position[kind]=price;ctx.render()},render(){ctx.buildLevels();$('stopLoss').value=ctx.desk.position.stop;$('takeProfit').value=ctx.desk.position.target;ctx.updateLevelLines(ctx.levels);ctx.placeHandles()}};
vm.createContext(ctx);vm.runInContext(source.slice(source.indexOf("function levelLabel"),source.indexOf("function updateFillMarkers"))+block,ctx);ctx.render();const button=handles.get('stop');
const event=y=>({button:0,currentTarget:button,pointerId:7,clientY:y,preventDefault(){},stopPropagation(){}});
const flush=()=>{const pending=[...frames.values()];frames.clear();for(const f of pending)f()};
ctx.startDrag(event(318)); // Grab 8px below the center; don't jump on pointer down.
assert.equal(ctx.drag.price,900);assert.equal(ctx.priceLines.get('stop').options.price,900);
button.onpointermove(event(308));button.onpointermove(event(298));assert.equal(frames.size,1);flush();
assert.equal(ctx.priceLines.get('stop').options.price,920);assert.equal(ctx.priceLines.get('stop').options.title,'');assert.ok(handles.get('stop').textContent.includes('$-124'));assert.equal($('stopLoss').value,920);assert.equal(ctx.desk.position.stop,900);assert.equal(commits.length,0);assert.equal(creates,3);
button.onpointerup(event(293));assert.equal(ctx.desk.position.stop,925);assert.equal(commits.length,1);assert.equal(ctx.drag,null);assert.equal(ctx.frozen,null);
ctx.startDrag(event(293));button.onpointermove(event(303));flush();button.onpointercancel(event(303));assert.equal(ctx.desk.position.stop,925);assert.equal(ctx.priceLines.get('stop').options.price,925);assert.equal(commits.length,1);assert.equal(frames.size,0);
// Pending callbacks cannot overwrite rollback after Escape.
ctx.startDrag(event(293));button.onpointermove(event(350));ctx.cancelDragKey({key:'Escape',preventDefault(){}});flush();assert.equal(ctx.priceLines.get('stop').options.price,925);assert.equal(ctx.drag,null);
console.log('Drag preview passed: line + price before release, one paint per frame, grab offset, final pointer position, cancel/Escape rollback, no line recreation.');
