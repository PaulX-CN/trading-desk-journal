const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync(__dirname+'/trading-desk.js','utf8');
const fields={stopLoss:{value:95},budget:{value:250},target:{value:0},target2:{value:0}},note={};
const ctx={targetR:1,tpKeys:['target','target2'],ticketActive:()=>true,direction:()=>1,ask:()=>100,bid:()=>99.75,snap:n=>Math.round(n*4)/4,$:id=>fields[id],tpPrice:id=>fields[id],tpQty:()=>({textContent:'3'}),commandBusy:false,drag:null,demoNotes:new Map([['p',note]]),journalId:'p',fraction:.5,manualAllocation:false,scheduleSave(){}};
vm.createContext(ctx);
vm.runInContext(source.slice(source.indexOf('function updateTarget()'),source.indexOf('function validTarget(')),ctx);
vm.runInContext(source.slice(source.indexOf('function saveTicket()'),source.indexOf('function loadTicket(')),ctx);
ctx.updateTarget();assert.equal(fields.target.value,105);
ctx.ask=()=>102;ctx.updateTarget();assert.equal(fields.target.value,109);
ctx.saveTicket();assert.equal(note.ticket.targetR,1);assert.equal(note.ticket.targets[0].price,''); // Don't persist every quote movement.
ctx.targetR=0;fields.target.value=111;ctx.ask=()=>103;ctx.updateTarget();assert.equal(fields.target.value,111);
ctx.saveTicket();assert.equal(note.ticket.targets[0].price,111);
ctx.targetR=2;ctx.ask=()=>NaN;ctx.updateTarget();assert.equal(fields.target.value,111);
assert.ok(source.includes('fraction,targetR:targetR||0}'));
console.log('R preview tracks quotes, manual TP stays fixed, order sends explicit R mode, and live previews do not churn persistence.');
