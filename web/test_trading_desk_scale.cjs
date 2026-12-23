const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync(__dirname+'/trading-desk.js','utf8');
let removed=[],automatic=false,handles=2,restored;
let closed=false;
const ctx={measurement:{close(){closed=true}},bars:[{close:26000}],aggregated:[{time:1000},{time:1120},{time:1240}],frame:120,pendingTimeView:null,barStamp:'old',levels:{stop:25900},frozen:{minValue:25000,maxValue:27000},lastAuto:{minValue:25000,maxValue:27000},priceLines:new Map([['stop','old-stop'],['target','old-target']]),
 $:()=>({replaceChildren(){handles=0}}),candles:{removePriceLine(x){removed.push(x)},setData(data){assert.equal(data.length,0)}},volume:{setData(data){assert.equal(data.length,0)}},fillMarkers:{setMarkers(data){assert.equal(data.length,0)}},chart:{timeScale(){return {getVisibleLogicalRange(){return {from:.25,to:3.25}},setVisibleLogicalRange(r){restored=r}}},priceScale(id){assert.equal(id,'right');return {applyOptions(o){automatic=o.autoScale}}}}};
vm.createContext(ctx);
vm.runInContext(source.slice(source.indexOf('function resetMarketChart'),source.indexOf('async function poll')),ctx);
ctx.resetMarketChart();assert.ok(closed);
assert.equal(automatic,true);assert.equal(ctx.frozen,null);assert.equal(ctx.lastAuto,null);
assert.equal(ctx.bars.length,0);assert.equal(ctx.aggregated.length,0);assert.equal(ctx.barStamp,'');
assert.equal(Object.keys(ctx.levels).length,0);assert.equal(ctx.priceLines.size,0);assert.equal(handles,0);
assert.deepEqual(removed,['old-stop','old-target']);
assert.equal(ctx.restoreMarketTimeRange(),false); // Keep the viewport while data is still loading.
assert.ok(ctx.pendingTimeView);
ctx.aggregated=[760,880,1000,1120,1240].map(time=>({time}));
assert.equal(ctx.restoreMarketTimeRange(),true);
assert.equal(restored.from,2.25);assert.equal(restored.to,5.25); // Same timestamps, spacing and right padding despite extra history.
assert.equal(ctx.pendingTimeView,null);assert.equal(ctx.restoreMarketTimeRange(),false);
assert.ok(source.includes('if(accountChanged||contractChanged)resetMarketChart();'));
console.log('Instrument switch clears old price ranges and overlays, and restores vertical autoscaling.');
