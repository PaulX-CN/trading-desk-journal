/* Read-only chart measurements. Fill timestamps are milliseconds, bars are seconds. */
(function(root){
'use strict';
const minute=t=>Math.floor(t/60000)*60;
function excursion(bars,legs,side,point){
 if(!legs.length||![1,-1].includes(side)||!(Number.isFinite(point)&&point>0))throw Error('请选择交易方向和合约');
 const events=[];
 for(const l of legs){
  if(!Number.isSafeInteger(l.qty)||l.qty<1||!Number.isFinite(l.entry)||l.entry<=0||
     !Number.isFinite(l.start)||!Number.isFinite(l.end)||l.start>l.end||!(Number.isFinite(l.exit)&&l.exit>0))throw Error('请核对时间、成交价和手数');
  events.push({ms:l.start,price:l.entry,qty:l.qty},{ms:l.end,price:l.exit,qty:-l.qty});
 }
 events.sort((a,b)=>a.ms-b.ms||b.qty-a.qty);
 const start=minute(events[0].ms),end=minute(events.at(-1).ms);
 if(!bars.length||start<bars[0].time||end>bars.at(-1).time)throw Error('持仓超出图表行情范围');
 let index=bars.findIndex(b=>b.time===start),cursor=0,qty=0,cash=0;
 const result={start,end,peak:0,possible:0,adverse:0,worst:0,peakTime:null,possibleTime:null};
 // Full minutes have known exposure. A fill minute's high/low might have
 // occurred outside the holding period or with a different number of contracts.
 function observe(price,t,uncertain){
  const value=(cash+qty*price)*point*side;
  if(value>result.possible){result.possible=value;result.possibleTime=t}
  if(!uncertain&&value>result.peak){result.peak=value;result.peakTime=t}
  result.worst=Math.max(result.worst,-value);
  if(!uncertain)result.adverse=Math.max(result.adverse,-value);
 }
 for(let t=start;t<=end;t+=60){
  const b=bars[index++];
  if(b?.time!==t||!Number.isFinite(b.high)||!Number.isFinite(b.low)||b.low<=0||b.high<b.low)throw Error('持仓期间缺少 1 分钟行情，无法完整测算');
  const boundary=minute(events[cursor].ms)===t;
  // A manual chart click selects a whole candle, including on higher timeframes.
  const uncertain=boundary||t<start+(legs[0].startWidth||0)||t>end-(legs[0].endWidth||0);
  const extremes=()=>{if(qty){observe(b.high,t,uncertain);observe(b.low,t,uncertain)}};
  extremes();
  while(cursor<events.length&&minute(events[cursor].ms)===t){
   const event=events[cursor++];
   cash-=event.qty*event.price;qty+=event.qty;
   observe(event.price,t,false);
   extremes();
  }
 }
 result.final=cash*side*point;
 // Count only profits that were given back. A subsequent loss is separate.
 result.giveback=Math.max(0,result.peak-Math.max(0,result.final));
 result.maxGiveback=Math.max(0,result.possible-Math.max(0,result.final));
 return result;
}
if(typeof module!=='undefined'){module.exports={excursion};return}

function create({market,refreshMarkers,focus}){
 const $=id=>document.getElementById(id),panel=$('measurePanel'),toggle=$('measureToggle');
 const specs=root.DeskMock.specs,usd=new Intl.NumberFormat('en-US',{style:'currency',currency:'USD'});
 const stamp=new Intl.DateTimeFormat('en-GB',{timeZone:'America/New_York',month:'2-digit',day:'2-digit',hourCycle:'h23',hour:'2-digit',minute:'2-digit'});
 const time=t=>stamp.format(t*1000).replace(/^(\d+)\/(\d+),? /,'$2/$1 ');
 let selected=null,first=null,last=null,marks=[],contract='',request=0,choices=[],signature='';
 const active=()=>!panel.hidden;
 const fields=['measureSide','measureProduct','measureQty','measureEntry','measureExit'];
 function draw(){
  const {bars,frame}=market(),budget=Number($('measureRisk').value);
  const amount=value=>usd.format(value)+(budget>0?' · '+(value/budget).toFixed(2)+'R':'');
  const range=(a,b)=>amount(a)+(b-a>.005?' – '+amount(b):'');
  const hint=$('measureHint');
  marks=[];
  for(const id of ['measureMfe','measureMae','measureBack','measurePnl'])$(id).textContent='—';
  $('measureExit').disabled=!!selected||!last;
  $('measureEnd').textContent=last?time(last.time):(first&&bars.length?time(bars.at(-1).time):'至最新');
  $('measureStart').textContent=first?time(first.time):'点选入场';
  $('measurePnlTitle').textContent=last?'离场盈亏':'最新盈亏';
  if(!first){hint.textContent='点击图表选入场，再点离场 · 纽约时间';return}
  const end=last||{time:bars.at(-1)?.time,width:60};
  const side=Number($('measureSide').value),point=specs[$('measureProduct').value]?.point;
  function mark(t,text,above,color){
   marks.push({time:Math.floor(t/frame)*frame,position:above?'aboveBar':'belowBar',shape:'circle',text,color});
  }
  mark(first.time,'测入',side<0,'#466eb2');
  if(last)mark(last.time,'测出',side>0,'#566678');
  try{
   const legs=selected?.legs||[{start:first.time*1000,end:(end.time+end.width)*1000-1,
    startWidth:first.width,endWidth:last?last.width:0,qty:Number($('measureQty').value),
    entry:Number($('measureEntry').value),exit:last?Number($('measureExit').value):bars.at(-1)?.close}];
   const r=excursion(bars,legs,side,point);
   $('measureMfe').textContent=range(r.peak,r.possible);
   $('measureMae').textContent=range(r.adverse,r.worst);
   $('measureBack').textContent=range(r.giveback,r.maxGiveback);
   $('measurePnl').textContent=amount(r.final);
   if(r.peakTime!=null)mark(r.peakTime,'峰值',side>0,'#00765d');
   if(r.possible-r.peak>.005)mark(r.possibleTime,'可能峰值',side>0,'#966221');
   hint.textContent=(last?'':'点击离场 · ')+(selected?'按成交明细':'按固定手数')+' · '+contract+' 行情估算，未扣费'+
    (r.possible-r.peak>.005||r.worst-r.adverse>.005?' · 区间含成交 K 线内可能的极值':'');
  }catch(e){hint.textContent=e.message}
 }
 function update(){draw();refreshMarkers()}
 function reset(){
  selected=first=last=null;signature='';
  $('measureHistory').value='';
  fields.forEach(id=>$(id).disabled=false);
  $('measureEntry').value=$('measureExit').value='';
  $('measureQty').value='1';$('measureProduct').value=market().symbol;
  update();
 }
 function close(){
  if(!active())return;
  request++;panel.hidden=true;toggle.setAttribute('aria-pressed','false');marks=[];refreshMarkers();
 }
 async function open(){
  const {bars,chartName,symbol}=market();
  if(!bars.length||!chartName)return;
  contract=chartName;panel.hidden=false;toggle.setAttribute('aria-pressed','true');
  const products=Object.keys(specs).filter(s=>specs[s].root===specs[symbol].root);
  $('measureProduct').replaceChildren(...products.map(s=>new Option(s,s)));
  $('measureRisk').value=$('budget').value;
  const history=$('measureHistory'),seq=++request;
  history.replaceChildren(new Option('手动选点',''));choices=[];reset();
  try{
   const params=new URLSearchParams({contract,start:bars[0].time,end:bars.at(-1).time+60});
   const response=await fetch('/api/desk/measure?'+params),data=await response.json();
   if(seq!==request)return;
   if(!response.ok)throw Error();
   choices=data.trades;
   choices.forEach((r,i)=>{
    const t=Math.min(...r.legs.map(l=>l.start));
    history.add(new Option(time(t/1000)+' · '+r.contract+' '+(r.side===1?'多':'空')+' · '+r.account,String(i)));
   });
   history.options[0].textContent=choices.length?'手动选点 / 选成交':'手动选点 · 无同月成交';
  }catch{if(seq===request)history.options[0].textContent='手动选点 · 成交读取失败'}
 }
 $('measureHistory').onchange=e=>{
  if(!e.target.value){reset();return}
  selected=choices[Number(e.target.value)];
  const {legs,side}=selected,total=legs.reduce((sum,l)=>sum+l.qty,0);
  first={time:minute(Math.min(...legs.map(l=>l.start)))};
  last={time:minute(Math.max(...legs.map(l=>l.end)))};
  $('measureSide').value=side;
  $('measureProduct').value=selected.contract.replace(/[FGHJKMNQUVXZ]\d+$/,'');
  $('measureQty').value=total;
  for(const key of ['entry','exit'])$(key==='entry'?'measureEntry':'measureExit').value=Number((legs.reduce((sum,l)=>sum+l.qty*l[key],0)/total).toFixed(4));
  fields.forEach(id=>$(id).disabled=true);
  update();focus(first.time,last.time);
 };
 function pick(t,price){
  if(!active())return false;
  if(selected||last||!Number.isFinite(t)||!Number.isFinite(price)||price<=0)return true;
  const {bars,frame}=market(),width=Math.min(frame,bars.at(-1).time+60-t);
  if(first&&t<first.time){$('measureHint').textContent='离场不能早于入场';return true}
  if(!first){first={time:t,width};$('measureEntry').value=price}
  else{last={time:t,width};$('measureExit').value=price}
  update();return true;
 }
 function markers(){
  if(!active())return [];
  const {bars,frame,chartName}=market();
  if(chartName!==contract||!bars.length){close();return []}
  const b=bars.at(-1),key=[frame,b.time,b.high,b.low,b.close,bars.length].join('/');
  if(key!==signature){signature=key;draw()}
  return marks;
 }
 $('measureReset').onclick=reset;$('measureClose').onclick=close;
 for(const id of [...fields,'measureRisk'])$(id).oninput=update;
 return {active,open,close,pick,markers};
}
root.DeskMeasure={create};
})(globalThis);
