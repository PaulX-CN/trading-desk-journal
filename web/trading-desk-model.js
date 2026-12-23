/* Isolated, in-memory demo. No broker or journal writes. */
(function(root){
'use strict';
const specs={MNQ:{root:'NQ',point:2,tick:.25,base:26548.75,fee:1.5},NQ:{root:'NQ',point:20,tick:.25,base:26548.75,fee:4.5},MES:{root:'ES',point:5,tick:.25,base:7024.75,fee:1.5},ES:{root:'ES',point:50,tick:.25,base:7024.75,fee:4.5},MGC:{root:'GC',point:10,tick:.1,base:4312.5,fee:1.5},GC:{root:'GC',point:100,tick:.1,base:4312.5,fee:4.5},MYM:{root:'YM',point:.5,tick:1,base:48276,fee:1.5},YM:{root:'YM',point:5,tick:1,base:48276,fee:4.5},MCL:{root:'CL',point:100,tick:.01,base:59.26,fee:1.5},CL:{root:'CL',point:1000,tick:.01,base:59.26,fee:4.5}};
const round=(n,tick)=>Number((Math.round(n/tick)*tick).toFixed(6));
const valid=n=>Number.isFinite(n)&&n>0;
function planText(plan){return (Array.isArray(plan?.images)?plan.images:[]).filter(image=>typeof image?.url==='string'&&image.url&&typeof image.caption==='string'&&image.caption.trim()).map(image=>image.caption.trim()).join('\n\n');}
function entryGate(plan){
 if(!plan||plan.status!=='plan'||!planText(plan))return '先添加截图及说明';
 if(!['A+','A','B'].includes(plan.grade))return plan.grade?'评级低于 B，禁止开仓':'先选择评级';
 if(!(plan.entry_emotions?.length||plan.custom_emotion?.trim()||plan.emotion?.trim()))return '先记录情绪';
 if(!['有信心','一般','没信心'].includes(plan.entry_confidence)&&!['high','medium','low'].includes(plan.confidence))return '先选择信心';
 return '';
}
function entrySnapshot(plan,time){return Object.freeze({reason:planText(plan),grade:plan.grade,emotion:plan.emotion.trim(),confidence:plan.confidence,time,images:Object.freeze((plan.images||[]).map(image=>Object.freeze({url:image.url,caption:image.caption||''})))});}
function size({symbol,side,bid,ask,stop,budget,fraction=1,reserveTicks=0,maxQty=Infinity}){
 const s=specs[symbol],entry=side===1?ask:bid;
 if(!s||![1,-1].includes(side)||!valid(budget)||!valid(entry)||!valid(stop)||![1,.5].includes(fraction))return {qty:0,full:0,half:0,reason:'请填写有效止损价与风险预算'};
 if(Math.abs(round(stop,s.tick)-stop)>1e-7)return {qty:0,full:0,half:0,reason:'止损价须符合最小跳动 '+s.tick};
 const distance=(entry-stop)*side;
 if(distance<s.tick-1e-7)return {qty:0,full:0,half:0,reason:side===1?'做多止损需低于买入价':'做空止损需高于卖出价'};
 const unitRisk=(distance+reserveTicks*s.tick)*s.point+s.fee,full=Math.min(maxQty,Math.max(0,Math.floor((budget+1e-8)/unitRisk))),half=Math.floor(full/2),qty=fraction===1?full:half;
 return {qty,full,half,entry,distance,unitRisk,risk:qty*unitRisk,reason:qty?'':full?'半仓不足 1 手':'预算不足 1 手'};
}
// Gross P/L for the remaining stop quantity or this target's quantity.
function levelPnl(position,key,price,point){
 if(!position||key==='entry')return null;
 const qty=key==='stop'?position.qty:position.targets?.find(t=>t.id===key)?.qty;
 if(![price,position.entry,point,qty].every(Number.isFinite)||point<=0||qty<=0||![1,-1].includes(position.side))return null;
 return Math.round((price-position.entry)*position.side*point*qty*100)/100;
}
function tradeMarkers(fills,contractId,frame,bars){
 const times=new Set(bars.map(b=>b.time)),groups=new Map();
 for(const f of fills){
  if(!contractId||f.contractId!==contractId||!['entry','exit'].includes(f.leg)||!Number.isFinite(f.time))continue;
  const time=Math.floor(f.time/1000/frame)*frame;if(!times.has(time))continue;
  const key=[time,f.leg,f.side].join(':');
  const g=groups.get(key)||{time,leg:f.leg,side:f.side,qty:0};g.qty+=f.qty;groups.set(key,g);
 }
 return [...groups.values()].sort((a,b)=>a.time-b.time||a.leg.localeCompare(b.leg)).map(g=>({time:g.time,position:g.side===1?'belowBar':'aboveBar',shape:g.side===1?'arrowUp':'arrowDown',color:g.leg==='entry'?'#007f70':'#b66a30',text:(g.leg==='entry'?'入场':'出场')+' '+g.qty+'手'}));
}
class Desk{
 constructor(){this.position=null;this.trades=[];this.fills=[];this.sequence=0;}
 open(args){
  if(this.position)throw Error('请先管理或平掉当前模拟持仓');
  const blocked=entryGate(args.plan);if(blocked)throw Error(blocked);
  const p=size(args),s=specs[args.symbol];if(!p.qty)throw Error(p.reason);
  const targets=(args.targets||[{id:'target',price:args.target,qty:p.qty}]).map((t,i)=>({id:t.id||'target'+(i||''),price:Number(t.price),qty:Number(t.qty),filled:0,canceled:0}));
  if(!targets.length||targets.length>3||new Set(targets.map(t=>t.id)).size!==targets.length)throw Error('请设置 1–3 档不同的止盈');
  if(targets.some(t=>!valid(t.price)||Math.abs(round(t.price,s.tick)-t.price)>1e-7||(t.price-p.entry)*args.side<s.tick-1e-7))throw Error('止盈需在入场价的盈利方向，并符合最小跳动');
  if(targets.some(t=>!Number.isInteger(t.qty)||t.qty<1)||targets.reduce((n,t)=>n+t.qty,0)!==p.qty)throw Error('各档止盈手数必须为正整数，合计等于开仓手数');
  const id=++this.sequence,time=args.time||Date.now();
  this.position={id,symbol:args.symbol,side:args.side,qty:p.qty,initialQty:p.qty,entry:p.entry,stop:args.stop,initialStop:args.stop,target:targets[0].price,targets,budget:args.budget,opened:time,entrySnapshot:entrySnapshot(args.plan,time),realized:0,closedQty:0,exitValue:0,events:[{kind:'开仓',price:p.entry,qty:p.qty,time}]};
  this.fills.unshift({id:++this.sequence,tradeId:id,symbol:args.symbol,side:args.side,qty:p.qty,price:p.entry,time,kind:'开仓'});
  return this.position;
 }
 split(time=Date.now()){
  const p=this.position;if(!p||p.qty<2)throw Error('至少需要 2 手才能分仓');
  const active=p.targets.filter(t=>t.qty>0);if(active.length!==1)throw Error('当前已分仓');
  const price=active[0].price,first=Math.ceil(p.qty/2),second=p.qty-first;
  p.targets=[{id:'target',price,qty:first,filled:0,canceled:0},{id:'target2',price,qty:second,filled:0,canceled:0}];p.target=price;
  p.events.push({kind:'分仓 '+first+'＋'+second,qty:p.qty,price,time});return p;
 }
 amend(kind,price,bid,ask,time=Date.now()){
  const p=this.position,t=p?.targets.find(t=>t.id===kind&&t.qty>0);if(!p||(kind!=='stop'&&!t))throw Error('暂无此止损 / 止盈委托');
  const s=specs[p.symbol];price=round(price,s.tick);if(!valid(price))throw Error('价格无效');
  const exit=p.side===1?bid:ask;
  if(kind==='stop'){
   if((exit-price)*p.side<s.tick-1e-7)throw Error('止损已越过当前可成交价，请平仓或选择其他价位');
   const risk=Math.max(0,(p.entry-price)*p.side*s.point*p.qty)+s.fee*p.qty;
   if(risk>p.budget+1e-7)throw Error('移动后风险超过 $'+p.budget+'，未修改止损');
  }else if((price-exit)*p.side<s.tick-1e-7)throw Error('止盈需在当前可成交价的盈利方向');
  const from=kind==='stop'?p.stop:t.price;
  if(kind==='stop')p.stop=price;else {t.price=price;p.target=p.targets[0].price;}
  if(from!==price)p.events.push({kind:kind==='stop'?'移动 SL':'移动 TP'+(p.targets.indexOf(t)+1),from,price,qty:kind==='stop'?p.qty:t.qty,time});
  return p;
 }
 close(price,qty,reason='手动平仓',time=Date.now(),targetId=null){
  const p=this.position;if(!p)return null;
  if(!Number.isInteger(qty)||qty<1||qty>p.qty||!valid(price))throw Error('平仓参数无效');
  const target=targetId?p.targets.find(t=>t.id===targetId):null;
  if(targetId&&(!target||qty>target.qty))throw Error('止盈数量无效');
  const s=specs[p.symbol],net=(price-p.entry)*p.side*s.point*qty-s.fee*qty;
  p.realized+=net;p.closedQty+=qty;p.exitValue+=price*qty;p.qty-=qty;
  if(target){target.qty-=qty;target.filled+=qty;}
  else {let remaining=qty;for(const t of [...p.targets].sort((a,b)=>(b.price-a.price)*p.side)){const cut=Math.min(remaining,t.qty);t.qty-=cut;t.canceled+=cut;remaining-=cut;if(!remaining)break;}}
  p.events.push({kind:reason,price,qty,net,remaining:p.qty,time});
  this.fills.unshift({id:++this.sequence,tradeId:p.id,symbol:p.symbol,side:-p.side,qty,price,time,kind:reason});
  if(!p.qty){const trade={...p,qty:p.initialQty,exit:p.exitValue/p.initialQty,net:p.realized,closed:time,reason};this.trades.unshift(trade);this.position=null;return trade;}
  return null;
 }
 tick(bid,ask,time=Date.now()){
  const p=this.position;if(!p)return null;const price=p.side===1?bid:ask;
  if((price-p.stop)*p.side<=0)return this.close(price,p.qty,'止损 · OCO',time);
  const hit=p.targets.filter(t=>t.qty>0&&(price-t.price)*p.side>=0).sort((a,b)=>(a.price-b.price)*p.side);
  let closed=null;for(const t of hit){if(!this.position)break;closed=this.close(price,t.qty,p.targets.length===1?'止盈 · OCO':'TP'+(p.targets.indexOf(t)+1)+' 止盈',time,t.id);}
  return closed;
 }
 orders(){const p=this.position;return p?[{kind:'止损 SL',price:p.stop,qty:p.qty},...p.targets.filter(t=>t.qty>0).map((t,i)=>({kind:'止盈 TP'+(p.targets.indexOf(t)+1),price:t.price,qty:t.qty}))]:[];}
}
const api={specs,round,size,planText,entryGate,levelPnl,tradeMarkers,Desk};if(typeof module!=='undefined')module.exports=api;root.DeskMock=api;
})(typeof window!=='undefined'?window:globalThis);
