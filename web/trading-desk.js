(()=>{'use strict';
const M=window.DeskMock,$=id=>document.getElementById(id),money=n=>!Number.isFinite(n)?'—':(n<0?'−':'')+'$'+Math.abs(n).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}),fmt=n=>Number.isFinite(n)?n.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}):'—';
const clock=t=>new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',hourCycle:'h23',hour:'2-digit',minute:'2-digit',second:'2-digit'}).format(new Date(t));
let demoNotes=new Map(),journalId=null,draftSequence=0,manualAllocation=false,lastPositionId=null,capturing=false;
let desk={position:null,trades:[],fills:[]},symbol='MNQ',frame=120,fraction=1,targetR=2,table='trades',playing=false,picking=false,drag=null,chart,candles,volume,fillMarkers,bars=[],aggregated=[],priceLines=new Map(),levels={},frozen=null,lastAuto=null,pendingTimeView=null,seed=23,toastTimer;
let measurement;
let live={},commandBusy=false,saveFlight=null,saveTimer,localRevision=0,lastSaved='',activePolls=0,barStamp='',hydrating=false,pollSequence=0,lastAppliedPoll=0;
const spec=()=>M.specs[symbol],snap=n=>M.round(n,spec().tick),last=()=>bars.at(-1),bid=()=>Number(live.quote?.bestBid)||NaN,ask=()=>Number(live.quote?.bestAsk)||NaN,now=()=>Date.now();
function toast(message){$('deskToast').textContent=message;$('deskToast').hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('deskToast').hidden=true,4500)}
async function request(path,body){const response=await fetch(path,{method:body?'POST':'GET',headers:body?{'Content-Type':'application/json','X-Coach-Token':document.querySelector('meta[name=coach-token]').content}:{},body:body?JSON.stringify(body):undefined});const data=await response.json();if(!response.ok)throw Error(data.error||'请求失败');return data;}
async function attempt(fn){if(commandBusy)return;commandBusy=true;render();try{await fn();await poll(true)}catch(e){toast(e.message);await poll(true)}finally{commandBusy=false;render()}}
async function action(action,extra={}){const result=await request('/api/desk/action',{requestId:crypto.randomUUID(),action,planId:journalId,accountId:live.account?.id??null,...extra});if(result.message)toast(result.message);return result;}
function meaningful(note){return note&&(note.version||note.images?.length||note.grade||note.entry_emotions?.length||note.custom_emotion||note.entry_confidence);}
function payload(){const n=demoNotes.get(journalId);if(!n)return null;return {id:n.id,version:n.version||0,status:n.status,images:n.images||[],grade:n.grade||'',entry_emotions:n.entry_emotions||[],entry_confidence:n.entry_confidence||'',custom_emotion:n.custom_emotion||'',notes:n.notes||'',ticket:n.ticket||{}};}
function fingerprint(body){if(!body)return '';const {version,...data}=body;const stable=x=>Array.isArray(x)?x.map(stable):x&&typeof x==='object'?Object.fromEntries(Object.keys(x).sort().map(k=>[k,stable(x[k])])):x;return JSON.stringify(stable(data));}
// Quote renders must not restart the 500 ms debounce for the same draft.
let pendingSaveFingerprint='';
function scheduleSave(){if(hydrating||commandBusy||!meaningful(demoNotes.get(journalId)))return;const f=fingerprint(payload());if(f===lastSaved||f===pendingSaveFingerprint)return;pendingSaveFingerprint=f;$('planSaved').textContent='未保存';clearTimeout(saveTimer);saveTimer=setTimeout(()=>persistPlan().catch(e=>{$('planSaved').textContent='保存失败';toast(e.message)}),500);}
const planFields=['images','grade','entry_emotions','entry_confidence','custom_emotion','notes','ticket'];
function samePlanField(key,a,b){
 const clean=x=>Array.isArray(x)?x.map(clean):x&&typeof x==='object'?Object.fromEntries(Object.keys(x).sort().map(k=>[k,clean(x[k])])):typeof x==='string'?x.trim():x;
 const value=x=>key==='images'?(x||[]).map(i=>({file:i.name||i.url,caption:i.caption||''})):x??(key==='entry_emotions'?[]:key==='ticket'?{}:'');
 return JSON.stringify(clean(value(a)))===JSON.stringify(clean(value(b)));
}
function mergePlanFields(base,local,remote){
 const merged={...local},labels={images:'截图或说明',grade:'评级',entry_emotions:'情绪',entry_confidence:'信心',custom_emotion:'其他情绪',notes:'记录',ticket:'止损止盈设置'};
 for(const key of planFields){
  if(samePlanField(key,local[key],base[key]))merged[key]=structuredClone(remote[key]);
  else if(!samePlanField(key,remote[key],base[key])&&!samePlanField(key,local[key],remote[key]))throw Error(labels[key]+'在另一处也有修改；当前草稿已保留，请核对两处内容');
 }
 return merged;
}
async function savePlanSnapshot(body,baseline){
 for(let retry=0;;retry++){
  try{return {result:await request('/api/desk/plan',body),submitted:body};}
  catch(e){
   if(retry>=2||!/(Journal 已在其他页面修改|记录已在其他页面更新)/.test(e.message))throw e;
   const state=await request('/api/desk/state'),remote=state.plan,n=demoNotes.get(body.id);
   if(journalId!==body.id||!n||state.account?.id!==live.account?.id||remote?.id!==body.id||!['plan','execution'].includes(remote.status))throw Error('当前交易已变化，草稿已保留');
   const before=structuredClone(body),merged=mergePlanFields(baseline,body,remote);
   // Incorporate server changes only where the user has not edited again during this request.
   let imagesChanged=false;
   for(const key of planFields)if(!samePlanField(key,merged[key],before[key])&&samePlanField(key,n[key],before[key])){n[key]=structuredClone(merged[key]);if(key==='images')imagesChanged=true;}
   if(imagesChanged)journalImages();
   n.version=remote.version;n.status=remote.status;
   body={...merged,version:remote.version,status:remote.status};baseline=remote;
  }
 }
}
async function persistPlan(){clearTimeout(saveTimer);pendingSaveFingerprint='';while(saveFlight)await saveFlight;const current=demoNotes.get(journalId);if(!meaningful(current))return;const body=structuredClone(payload()),sent=fingerprint(body),imageRefs=current.images.slice();if(sent===lastSaved)return;
 saveFlight=(async()=>{const {result,submitted}=await savePlanSnapshot(body,lastSaved?JSON.parse(lastSaved):{});const n=demoNotes.get(body.id);if(!n)return;if(result.journalId!==n.journalId){
   n.journalId=result.journalId;n.linkedCount=result.linkedCount;n.version=result.version;
   if(n.notes===submitted.notes)n.notes=result.notes||'';
   submitted.notes=result.notes||'';
 }else n.version=Math.max(n.version||0,result.version);
 // Keep edits made while the save was in flight, while replacing uploaded URLs with durable names.
 for(let i=0;i<submitted.images.length;i++){const previous=submitted.images[i],saved=result.images[i],local=n.images.find(x=>x.url===previous.url)||imageRefs.find(x=>x.url===previous.url);if(n.images.includes(local)&&saved){local.url=saved.url;local.name=saved.name;}}
 // Acknowledge the submitted snapshot, not server-normalized captions or newer local edits.
 const stable={...submitted,images:submitted.images.map((item,i)=>({...item,url:result.images[i].url,name:result.images[i].name}))};
 if(journalId===body.id){lastSaved=fingerprint(stable);if(fingerprint(payload())===lastSaved)$('planSaved').textContent='已保存';else scheduleSave();}})().finally(()=>saveFlight=null);
 await saveFlight;
}
async function flushPlan(){for(let i=0;i<5;i++){await persistPlan();if(!meaningful(demoNotes.get(journalId))||fingerprint(payload())===lastSaved)return;}throw Error('记录持续发生变化，请停止编辑后重试');}
function acceptPlan(p){
 if(!p)return;
 const previous=demoNotes.get(journalId),changed=journalId!==p.id;
 const dirty=previous&&fingerprint(payload())!==lastSaved;
 const sameReview=previous&&(previous.journalId||previous.id)===(p.journalId||p.id);
 if(!changed&&sameReview&&p.version<previous.version)return;
 if(changed||(!dirty&&!saveFlight&&(!sameReview||p.version!==previous?.version))){
  const continued=changed&&previous&&p.status==='plan'&&p.setupSource===(previous.journalId||previous.id);
  const baseline=continued&&dirty&&lastSaved?JSON.parse(lastSaved):null;
  journalId=p.id;demoNotes.set(p.id,p);
  if(changed){resetTicket();loadTicket(p)}
  lastSaved=fingerprint(payload());
  // A fill can arrive between a keystroke and autosave. Carry only annotation edits.
  if(baseline)for(const key of planFields){
   if(key!=='ticket'&&!samePlanField(key,previous[key],baseline[key]))p[key]=previous[key];
  }
  journalImages();
  $('planSaved').textContent=p.version?'已保存':'';
 }else if(previous){
  previous.status=p.status;previous.tradeId=['execution','closed'].includes(p.status)?p.id:null;
  previous.snapshot=p.snapshot;previous.linkedCount=p.linkedCount;
 }
 const n=demoNotes.get(p.id);if(n&&p.status==='execution')n.tradeId=p.id;
}
function resetMarketChart(){
 measurement?.close();
 const view=chart?.timeScale().getVisibleLogicalRange();
 if(view&&aggregated.length){const index=Math.max(0,Math.min(aggregated.length-1,Math.floor(view.to)));pendingTimeView={anchor:aggregated[index].time,offset:view.to-index,width:view.to-view.from};}
 bars=[];aggregated=[];barStamp='';levels={};frozen=null;lastAuto=null;
 for(const line of priceLines.values())candles?.removePriceLine(line);
 priceLines.clear();$('priceHandles').replaceChildren();
 candles?.setData([]);volume?.setData([]);fillMarkers?.setMarkers([]);
 chart?.priceScale('right').applyOptions({autoScale:true});
}
function restoreMarketTimeRange(){
 if(!pendingTimeView||!aggregated.length)return false;
 const {anchor,offset,width}=pendingTimeView;let lo=0,hi=aggregated.length;
 while(lo<hi){const mid=(lo+hi)>>1;if(aggregated[mid].time<anchor)lo=mid+1;else hi=mid;}
 let index;
 if(lo===0)index=(anchor-aggregated[0].time)/frame;
 else if(lo===aggregated.length)index=lo-1+(anchor-aggregated[lo-1].time)/frame;
 else index=lo-1+(anchor-aggregated[lo-1].time)/(aggregated[lo].time-aggregated[lo-1].time);
 const to=index+offset;chart.timeScale().setVisibleLogicalRange({from:to-width,to});pendingTimeView=null;return true;
}
async function poll(force=false){
 if(live.offline&&!force)return;
 if(activePolls&&!force)return;
 activePolls++;
 const sequence=++pollSequence;
 try{
 const state=await request('/api/desk/state?barsStamp='+encodeURIComponent(barStamp));
 if(sequence<lastAppliedPoll)return;
 lastAppliedPoll=sequence;
 notifyProtectiveFills(state);
 const accountChanged=live.account?.id!==state.account?.id,contractChanged=live.contract?.id!==state.contract?.id;
 if(drag){
  if(accountChanged||contractChanged)return;
  live={...live,quote:state.quote,blocked:state.blocked};
  if(!desk.position&&!drag.raf)drag.raf=requestAnimationFrame(dragPreview);
  return;
 }
 hydrating=true;
 if(accountChanged||contractChanged)resetMarketChart();live=state;desk={position:state.position,trades:state.trades||[],fills:state.fills||[]};
 if(state.contract){const next=productName(state.contract.name);for(const c of state.contracts){const name=productName(c.name);if(M.specs[name])Object.assign(M.specs[name],{tick:c.tickSize,point:c.tickValue/c.tickSize});}const switched=symbol!==next;symbol=next;if(switched)resetTicket();
 const options=(state.contracts||[]).filter(c=>M.specs[productName(c.name)]?.root===spec().root).sort((a,b)=>productName(a.name).startsWith('M')?-1:1);const signature=options.map(c=>c.id).join();if($('contract').dataset.options!==signature){$('contract').replaceChildren(...options.map(c=>new Option(c.name,c.id)));$('contract').dataset.options=signature;}$('contract').value=state.contract.id;
 $('chartPair').textContent='图表 '+(state.chartContract?.name||state.contract.name)+' · 下单 '+state.contract.name;$('watermarkSymbol').textContent=state.chartContract?.name||symbol;
 }
 acceptPlan(state.plan);
 let redraw=false,fit=false;
 if(state.bars){fit=!bars.length||bars[0]?.time!==state.bars[0]?.time&&barStamp==='';bars=state.bars;barStamp=String(state.barsStamp);redraw=!!bars.length;}
 if(!state.bars&&state.barTail?.length&&bars.length){for(const b of state.barTail){const i=bars.findIndex(x=>x.time===b.time);if(i>=0)bars[i]=b;else if(b.time>bars.at(-1).time)bars.push(b);}redraw=true;}
 const quote=state.chartQuote||{},price=Number(quote.lastPrice),t=Date.parse(quote.timestamp||quote.lastUpdated)/1000;
 if(bars.length&&Number.isFinite(price)&&price>0&&Number.isFinite(t)){const b=bars.at(-1);if(Math.floor(t/60)*60===b.time&&b.close!==price){bars[bars.length-1]={...b,close:price,high:Math.max(b.high,price),low:Math.min(b.low,price)};redraw=true;}}
 if(redraw)chartData(fit);
 if(state.offline){
  $('contract').replaceChildren(new Option('未连接',''));
  $('chartPair').textContent='TopstepX 未连接';
  document.querySelector('.execution-workspace').inert=true;
 }
 renderAccounts();$('connectionState').textContent=state.account?(state.account.simulated?'TopstepX · 模拟账户':'TopstepX · 实盘账户'):state.offline?'离线模式':'连接中';document.querySelector('.demo-badge').classList.toggle('connected',!state.blocked);hydrating=false;render();
 }catch(e){
  if(sequence<lastAppliedPoll)return;
  lastAppliedPoll=sequence;
  live.blocked=e.message;$('connectionState').textContent='连接中断';render();
 }finally{hydrating=false;activePolls--;}
}
function renderAccounts(){
 const select=$('accountSelect'),accounts=live.accounts||[],snapshots=live.accountSnapshots||[],signature=JSON.stringify([accounts.map(a=>[a.id,a.name,a.simulated,a.canTrade]),snapshots.map(s=>[s.id,s.positions,s.error])]);
 if(select.dataset.options!==signature){const options=accounts.map(a=>{const summary=snapshots.find(s=>s.id===a.id),qty=summary?.positions?.reduce((n,p)=>n+p.size,0)||0;const option=new Option(a.name+' · '+(a.simulated?'模拟':'实盘')+(qty?' · 持仓 '+qty+' 手':'')+(summary?.error?' · 同步异常':''),String(a.id));option.disabled=!a.canTrade;return option});if(!live.account){const prompt=new Option('选择账户','');prompt.disabled=true;options.unshift(prompt)}select.replaceChildren(...options);select.dataset.options=signature}
 select.value=live.account?String(live.account.id):'';select.disabled=commandBusy||!!live.accountSwitchBlocked;select.title=live.accountSwitchBlocked?'委托正在提交或核对，暂不能切换账户':'';
}
const fillAlerts=new window.DeskSounds.FillAlerts();
const fillSounds=new window.DeskSounds.Sounds({AudioContext:window.AudioContext||window.webkitAudioContext,onChange:renderSound});
try{fillSounds.enabled=localStorage.getItem('desk.fillSound')!=='off';}catch(e){}
function renderSound(){const button=$('fillSound'),ready=fillSounds.enabled&&fillSounds.ready;button.textContent=ready?'🔊':fillSounds.enabled?'🔈':'🔇';button.title=ready?'成交语音已开启 · 点击静音':fillSounds.enabled?'点击开启成交语音':'成交语音已关闭 · 点击开启';button.setAttribute('aria-label',button.title);button.setAttribute('aria-pressed',String(ready));}
function unlockSound(event){if(event.target.closest?.('#fillSound'))return;fillSounds.unlock();}
document.addEventListener('pointerdown',unlockSound,{passive:true});document.addEventListener('keydown',unlockSound);
$('fillSound').onclick=async()=>{if(fillSounds.enabled&&fillSounds.ready)fillSounds.mute();else{fillSounds.enabled=true;await fillSounds.unlock();fillSounds.play('preview');}try{localStorage.setItem('desk.fillSound',fillSounds.enabled?'on':'off');}catch(e){}renderSound();};
function notifyProtectiveFills(state){const notices=fillAlerts.consume(state.protectionFills);if(!notices.length)return;const kinds=new Set(notices.map(f=>f.kind));for(const kind of kinds)fillSounds.play(kind);toast(notices.map(f=>f.symbol+' · '+f.kind+' 成交 · '+f.qty+' 手').join(' / '));}
renderSound();
function productName(name){return name.replace(/[FGHJKMNQUVXZ]\d{1,4}$/,'');}
function aggregate(){const result=[];for(const b of bars){const t=Math.floor(b.time/frame)*frame;let a=result[result.length-1];if(!a||a.time!==t){a={...b,time:t};result.push(a)}else{a.high=Math.max(a.high,b.high);a.low=Math.min(a.low,b.low);a.close=b.close;a.volume+=b.volume}}return result;}
function chartData(fit=false){const previousCount=aggregated.length;aggregated=aggregate();if(!aggregated.length)return;const visible=chart.timeScale().getVisibleLogicalRange();candles.setData(aggregated.map(({volume,...b})=>b));volume.setData(aggregated.map(b=>({time:b.time,value:b.volume,color:b.close>=b.open?'#00a77a30':'#ed3d6130'})));const restored=restoreMarketTimeRange();if(!restored&&fit)chart.timeScale().fitContent();else if(!restored&&visible){const shift=visible.to>=previousCount-1?Math.max(0,aggregated.length-previousCount):0;chart.timeScale().setVisibleLogicalRange({from:visible.from+shift,to:visible.to+shift});}updateFillMarkers();}
function ticketActive(){const n=demoNotes.get(journalId);return !!n&&n.status==='plan'&&!n.tradeId&&n.symbol===symbol;}
function plan(side){if(!ticketActive()||!Number($('stopLoss').value))return {qty:0,full:0,half:0,reason:''};return M.size({symbol,side,bid:bid(),ask:ask(),stop:Number($('stopLoss').value),budget:Number($('budget').value),fraction,reserveTicks:1,maxQty:20})}
function resetTicket(){picking=false;manualAllocation=false;fraction=1;targetR=2;$('pickStop').classList.remove('selected');$('stopLoss').value='';for(const key of tpKeys){tpPrice(key).value='';tpQty(key).textContent=''}levels={};$('chartHint').textContent='';}
function saveTicket(){if(commandBusy||!ticketActive()||drag)return;demoNotes.get(journalId).ticket={budget:$('budget').value,stop:$('stopLoss').value,fraction,targetR,manualAllocation,targets:tpKeys.map(id=>({id,price:targetR?'':tpPrice(id).value,qty:''}))};scheduleSave();}
function loadTicket(note){resetTicket();if(note.status!=='plan'||!note.ticket?.targets)return;const t=note.ticket;$('budget').value=t.budget||250;$('stopLoss').value=t.stop;fraction=t.fraction;targetR=t.targetR;manualAllocation=t.manualAllocation;for(const target of t.targets){tpPrice(target.id).value=target.price;tpQty(target.id).textContent=target.qty}}
function direction(){return Number($('stopLoss').value)<ask()?1:-1}
const tpKeys=['target','target2'];
const tpPrice=key=>$('takeProfit'+(key==='target'?'':key.slice(6)));
const tpQty=key=>$('targetQty'+(key==='target'?'':key.slice(6)));
function activeTargets(){return desk.position?desk.position.targets.filter(t=>t.qty>0):!ticketActive()||!Number($('stopLoss').value)?[]:[{id:'target',price:Number($('takeProfit').value),qty:plan(direction()).qty||0}];}
function targetLabel(key){if(key==='entry')return '入场';if(key==='stop')return 'SL';const target=activeTargets().find(t=>t.id===key);return (key==='target2'?'减仓':'TP')+(target?' · '+target.qty+' 手':'');}
function levelLabel(key,price){const value=M.levelPnl(desk.position,key,price,spec().point);return targetLabel(key)+(value==null?'':' · '+(value>0?'+':'')+money(value));}
function updateFillMarkers(){
 if(!fillMarkers)return;
 const marks=M.tradeMarkers(desk.fills,live.contract?.id,frame,aggregated);
 if(measurement?.active())marks.push(...measurement.markers());
 fillMarkers.setMarkers(marks.sort((a,b)=>a.time-b.time));
}
function syncTargets(){
 const p=desk.position,qty=p?p.qty:plan(direction()).qty||0;
 tpKeys.forEach((key,i)=>{const t=p?.targets.find(t=>t.id===key);document.querySelector('[data-tp-row="'+key+'"]').hidden=p?!t||!t.qty:i>0;tpPrice(key).disabled=!!p||!ticketActive();tpPrice(key).step=spec().tick;tpQty(key).textContent=p?(t?.qty||''):qty||'';if(p&&t)tpPrice(key).value=t.price;});
 $('splitPosition').disabled=!p||!p.canSplit||p.targets.filter(t=>t.qty>0).length!==1;
}
function updateTarget(){if(!ticketActive()||!Number($('stopLoss').value)){for(const key of tpKeys)tpPrice(key).value='';return}if(targetR){const side=direction(),entry=side===1?ask():bid();if(!Number.isFinite(entry)||entry<=0)return;const distance=Math.abs(entry-Number($('stopLoss').value));tpKeys.forEach((key,i)=>tpPrice(key).value=snap(entry+side*distance*(targetR+i)))}}
function validTarget(side){const targets=activeTargets(),qty=desk.position?.qty||plan(side).qty;return targets.length>0&&targets.every(t=>t.price>0&&(t.price-(side===1?ask():bid()))*side>=spec().tick-1e-7&&Math.abs(snap(t.price)-t.price)<1e-7&&Number.isInteger(t.qty)&&t.qty>0)&&targets.reduce((n,t)=>n+t.qty,0)===qty;}
function buildLevels(){const p=desk.position;if(!p&&(!ticketActive()||!Number($('stopLoss').value))){levels={};return}levels=p?{entry:p.entry,stop:p.stop}:{stop:Number($('stopLoss').value)};for(const t of activeTargets())levels[t.id]=t.price;for(const key of Object.keys(levels))if(!Number.isFinite(levels[key])||levels[key]<=0)delete levels[key];}
// Keep chart primitives alive; only change their prices during a drag.
function updateLevelLines(values){
 const colors={entry:'#80939f',stop:'#ed3d61',target:'#00a77a','1R':'#456fba','2R':'#7056b3'};
 // Reference levels exist only in the chart. Keep them out of order handles and tickets.
 const prices={...values},titles={entry:'入场'};
 for(const [label,price] of Object.entries(rGuides(values))){
  const match=Object.keys(prices).find(key=>Math.abs(prices[key]-price)<1e-7);
  if(match)titles[match]=[titles[match],label].filter(Boolean).join(' · ');
  else{prices[label]=price;titles[label]=label}
 }
 for(const [key,line] of priceLines)if(!(key in prices)){candles.removePriceLine(line);priceLines.delete(key)}
 for(const [key,value] of Object.entries(prices)){
  const guide=key==='1R'||key==='2R';
  const options={price:value,color:colors[key]||colors.target,lineWidth:drag?.kind===key?2:1,lineStyle:guide?1:drag?.kind===key?0:2,axisLabelVisible:true,title:titles[key]||''};
  if(priceLines.has(key))priceLines.get(key).applyOptions(options);else priceLines.set(key,candles.createPriceLine(options));
 }
}
function rGuides(values){
 const p=desk.position,tick=spec().tick;
 let entry,side,stop;
 if(p){
  if(!p.managed||!p.id||live.plan?.id!==p.id)return {};
  const plan=live.plan,add=plan.addition?.phase==='done'?plan.addition:plan.lastAddition;
  // Match the broker bracket's price basis. A new fill can reset it, a dragged SL cannot.
  const added=add?.phase==='done'&&add.filledQty>0;
  entry=added?(add.entry??p.entry):(plan.entry_bracket?.entry??p.entry);
  stop=added?add.stop:plan.initialStop;
  side=p.side;
 }else{
  stop=values.stop;
  if(!stop)return {};
  side=stop<ask()?1:-1;
  entry=side===1?ask():bid();
 }
 const distance=(entry-stop)*side;
 if(![entry,stop,tick,distance].every(v=>Number.isFinite(v)&&v>0))return {};
 const prices={};
 for(const r of [1,2]){
  // Like r_target(), round away from the weighted fill, which may be between ticks.
  const raw=(entry+side*r*distance)/tick;
  const ticks=side===1?Math.ceil(raw-1e-8):Math.floor(raw+1e-8);
  if(ticks>0)prices[r+'R']=Number((ticks*tick).toFixed(10));
 }
 return prices;
}
function drawLevels(){if(!candles)return;buildLevels();updateLevelLines(levels);placeHandles();requestAnimationFrame(()=>{placeHandles()});}
function placeHandles(){
 if(!candles)return;const box=$('priceHandles'),h=box.clientHeight,values=drag?.preview||levels;
 for(const stale of box.querySelectorAll('[data-level]'))if(!(stale.dataset.level in values))stale.remove();
 for(const kind of Object.keys(values).filter(k=>k!=='entry')){
  let button=box.querySelector('[data-level="'+kind+'"]');
  if(!button){button=document.createElement('button');button.type='button';button.className='drag-level '+(kind==='stop'?'stop':'target');button.dataset.level=kind;button.setAttribute('aria-label',kind==='stop'?'拖动止损价':'拖动 '+targetLabel(kind));button.addEventListener('pointerdown',startDrag);button.addEventListener('keydown',e=>{if(['ArrowUp','ArrowDown'].includes(e.key)&&!drag){e.preventDefault();commitLevel(kind,snap(levels[kind]+(e.key==='ArrowUp'?1:-1)*spec().tick));}});box.append(button)}
  const price=values[kind],y=candles.priceToCoordinate(price);
  button.hidden=y==null||y<0||y>h||!Number.isFinite(price);
  button.style.left=kind==='target2'?'8px':'auto';button.style.right=kind==='target2'?'auto':'7%';button.style.top='0px';button.style.transform='translate3d(0,'+(y-12)+'px,0)';
  button.classList.toggle('dragging',drag?.kind===kind);button.setAttribute('aria-label',kind==='stop'?'拖动止损价':'拖动 '+targetLabel(kind));
  button.textContent=levelLabel(kind,price)+'  '+fmt(price)+'  ⋮⋮';
 }
}
function dragPreview(){
 if(!drag)return;drag.raf=0;
 const y=Math.max(1,Math.min(drag.height-1,drag.clientY-drag.top-drag.grabOffset));
 const price=candles.coordinateToPrice(y);if(price==null)return;
 drag.price=snap(price);const preview={...levels,[drag.kind]:drag.price},p=desk.position;
 const side=p?.side||(preview.stop<ask()?1:-1),entry=p?.entry||(side===1?ask():bid()),s=spec();
 if(!p&&drag.kind==='stop'&&targetR)for(const [i,key]of tpKeys.entries())if(key in preview)preview[key]=snap(entry+side*Math.abs(entry-preview.stop)*(targetR+i));
 drag.preview=preview;updateLevelLines(preview);placeHandles();
 // Only the small ticket preview changes. Actual position and journal are committed on release.
 const sizing=p?{qty:p.qty,distance:(entry-preview.stop)*side,risk:Math.max(0,(entry-preview.stop)*side*s.point*p.qty)+s.fee*p.qty}:M.size({symbol,side,bid:bid(),ask:ask(),stop:preview.stop,budget:Number($('budget').value),fraction,reserveTicks:1,maxQty:20});
 $('stopLoss').value=preview.stop;for(const key of tpKeys)if(key in preview)tpPrice(key).value=preview[key];
 if(!p){$('fullSize').textContent=sizing.full?sizing.full+' 手':'—';$('halfSize').textContent=sizing.half?sizing.half+' 手':'—';$('sizingDirection').textContent=sizing.qty?(side===1?'做多':'做空')+' · '+sizing.qty+' 手':''}
 const over=p&&sizing.risk>p.budget+1e-7;
 $('chartHint').textContent=targetLabel(drag.kind)+' '+fmt(drag.price)+(over?' · 超出限额':'');
 $('chartHint').classList.toggle('drag-invalid',!!over);
}
function finishDrag(commit,event){
 if(!drag||event&&event.pointerId!==drag.pointerId)return;
 if(commit&&event){drag.clientY=event.clientY;cancelAnimationFrame(drag.raf);dragPreview()}
 const d=drag;cancelAnimationFrame(d.raf);drag=null;frozen=null;
 d.button.onpointermove=d.button.onpointerup=d.button.onpointercancel=d.button.onlostpointercapture=null;
 if(d.button.hasPointerCapture(d.pointerId))d.button.releasePointerCapture(d.pointerId);
 document.removeEventListener('keydown',cancelDragKey);window.removeEventListener('blur',cancelDragBlur);
 chart.applyOptions({handleScroll:true,handleScale:true});
 $('stopLoss').value=d.originalStop;$('takeProfit').value=d.originalTarget;for(const [key,value]of Object.entries(d.originalTargets))tpPrice(key).value=value;
 $('chartHint').textContent='';$('chartHint').classList.remove('drag-invalid');
 if(commit)commitLevel(d.kind,d.price);else render();
}
function cancelDragKey(e){if(e.key==='Escape'){e.preventDefault();finishDrag(false)}}
function cancelDragBlur(){finishDrag(false)}
function startDrag(e){
 if(e.button!==0||drag)return;e.preventDefault();e.stopPropagation();
 const button=e.currentTarget,kind=button.dataset.level,rect=$('deskChart').getBoundingClientRect(),y=candles.priceToCoordinate(levels[kind]);if(y==null)return;
 drag={kind,price:levels[kind],preview:{...levels},button,pointerId:e.pointerId,clientY:e.clientY,top:rect.top,height:$('priceHandles').clientHeight,grabOffset:e.clientY-rect.top-y,raf:0,originalStop:$('stopLoss').value,originalTarget:$('takeProfit').value,originalTargets:Object.fromEntries(tpKeys.map(key=>[key,tpPrice(key).value]))};
 frozen=lastAuto?{...lastAuto}:null;button.setPointerCapture(e.pointerId);
 chart.applyOptions({handleScroll:false,handleScale:false});
 $('buyOrder').disabled=$('sellOrder').disabled=true;
 document.addEventListener('keydown',cancelDragKey);window.addEventListener('blur',cancelDragBlur);
 button.onpointermove=ev=>{if(!drag||ev.pointerId!==drag.pointerId)return;drag.clientY=ev.clientY;if(!drag.raf)drag.raf=requestAnimationFrame(dragPreview)};
 button.onpointerup=ev=>finishDrag(true,ev);
 button.onpointercancel=ev=>finishDrag(false,ev);
 button.onlostpointercapture=ev=>finishDrag(false,ev);
 dragPreview();
}
function commitLevel(kind,price){if(desk.position){
 if(kind==='target2')return submitLimit(price);
 const targetVersion=kind==='target'?desk.position.targetVersion:undefined;
 attempt(async()=>{await action('amend',{level:kind,price,targetVersion});toast('委托修改已提交')})}else{(kind==='stop'?$('stopLoss'):tpPrice(kind)).value=price;if(kind==='stop')updateTarget();else targetR=0;render();}}
function render(){renderAccounts();$('measureToggle').disabled=!bars.length||!live.contract||!measurement;const s=spec(),p=desk.position;if(!p&&!drag&&targetR&&ticketActive())updateTarget();if(p){$('stopLoss').value=p.stop;$('takeProfit').value=p.target;$('budget').value=p.budget}syncTargets();const side=p?.side||direction(),sizing=p?{qty:p.qty,full:p.initialQty,half:Math.floor(p.initialQty/2),entry:p.entry,distance:(p.entry-p.stop)*p.side,risk:Math.max(0,(p.entry-p.stop)*p.side*s.point*p.qty)+s.fee*p.qty}:plan(side);$('lastPrice').textContent=fmt(Number(live.chartQuote?.lastPrice));$('priceChange').textContent=live.chartContract?.name||'';$('marketClock').textContent=clock(now())+' ET';$('watermarkSymbol').textContent=live.chartContract?.name||symbol;
 $('contractValue').textContent=symbol+' · $'+s.point+'/点';$('fullSize').textContent=sizing.full?sizing.full+' 手':'—';$('halfSize').textContent=sizing.half?sizing.half+' 手':'—';$('sizingDirection').textContent=sizing.qty?(side===1?'做多':'做空')+' · '+sizing.qty+' 手':'';
 for(const [name,d]of [['buy',1],['sell',-1]]){const q=plan(d),blocked=M.entryGate(demoNotes.get(journalId));$(name+'Order').disabled=commandBusy||live.busy||!!live.blocked||!!p||!!blocked||!q.qty||!validTarget(d);$(name+'Price').textContent=fmt(d===1?ask():bid())+(q.qty?' · '+q.qty+' 手':'');$(name+'Order').title=p?'当前已有持仓':live.blocked||blocked||q.reason||(q.qty&&!validTarget(d)?'检查止盈价':'');}
 const net=Number.isFinite(live.dayRealized)?live.dayRealized:desk.trades.reduce((n,t)=>n+t.net,0)+(p?.realized||0);$('dayPnl').textContent=money(net);$('dayPnl').className=net>=0?'positive':'negative';$('positionBrief').textContent=p?(p.side===1?'多 ':'空 ')+p.qty+' 手':'空仓';$('holdingTitle').textContent=p?symbol+' · '+(p.side===1?'多 ':'空 ')+p.qty+' 手':'当前无持仓';const floating=p?((p.side===1?bid():ask())-p.entry)*p.side*s.point*p.qty:0;$('floatingPnl').textContent=p?money(floating):'—';$('floatingPnl').className=floating>=0?'positive':'negative';$('holdingDetails').textContent=p?'入场 '+fmt(p.entry)+' · SL '+fmt(p.stop)+' · '+p.targets.filter(t=>t.qty>0).map(t=>targetLabel(t.id)+' '+fmt(t.price)).join(' / ')+' · 实际风险 '+(p.actualRisk==null?'待核对':money(p.actualRisk)):'';$('positionActions').hidden=!p;$('flatten').disabled=!p;$('flatten').hidden=!p;document.querySelector('.order-panel').classList.toggle('has-position',!!p);document.querySelector('label[for=stopLoss]').textContent='止损价';
 $('stopLoss').disabled=!!p||!ticketActive();$('takeProfit').disabled=!!p||!ticketActive();$('budget').disabled=!!p;$('pickStop').disabled=!!p||!ticketActive();$('contract').disabled=commandBusy||!!live.accountSwitchBlocked;document.querySelectorAll('[data-root]').forEach(b=>{b.disabled=commandBusy||!!live.accountSwitchBlocked;b.classList.toggle('selected',b.dataset.root===s.root)});document.querySelectorAll('[data-fraction]').forEach(b=>{b.disabled=!!p||!ticketActive();b.classList.toggle('selected',Number(b.dataset.fraction)===fraction)});document.querySelectorAll('[data-target]').forEach(b=>{b.disabled=!!p||!ticketActive();b.classList.toggle('selected',Number(b.dataset.target)===targetR)});
 const gate=M.entryGate(demoNotes.get(journalId));$('entryGate').textContent=commandBusy?'委托处理中…':live.error||live.blocked||(p?(p.managed?'':'保护委托待核对'):ticketActive()?(gate||'已就绪'):'');$('entryGate').classList.toggle('ready',!gate);saveTicket();if(!ticketActive())scheduleSave();drawLevels();updateFillMarkers();renderTable();journalFacts();document.querySelectorAll('#splitPosition,#reducePosition,#moveBreakeven').forEach(b=>b.disabled=commandBusy||live.busy||!p?.managed||b.id==='splitPosition'&&(!p.canSplit||p.targets.length!==1)||b.id==='reducePosition'&&!p?.canReduceOne);$('flatten').disabled=commandBusy||live.busy||!p;$('splitPosition').title=p&&!p.canSplit?'当前整单 OCO 暂不支持拆分':'';$('reduceMode').disabled=$('reduceQty').disabled=commandBusy||!p?.canReduceOne;$('reduceQty').hidden=$('reduceMode').value!=='custom';$('reduceQty').max=p?.reduceMax??Math.max(0,(p?.qty||0)-1);const reduction=reductionSize();$('reducePosition').textContent='市价减 '+reduction+' 手';$('reducePosition').disabled||=!Number.isInteger(reduction)||reduction<1||reduction>(p?.reduceMax??Math.max(0,(p?.qty||0)-1));$('reducePosition').title=p?.targets.length>1?'请先撤回限价减仓':'';renderProtection(p);renderAddition();renderLimit();}
function renderProtection(p){
 const box=$('protectionWarning');
 if(!box)return;
 const tp=p?.tpQty??p?.targets?.reduce((n,t)=>n+t.qty,0),sl=p?.slQty;
 const mismatch=p&&(sl!=null&&sl!==p.qty||tp!=null&&tp!==p.qty&&p.id!=='external');
 const message=mismatch?'保护数量异常 · 持仓 '+p.qty+' 手 · TP '+tp+' 手 · SL '+(sl==null?'待核对':sl+' 手')+'。请立即在 TopstepX 核对，勿重复减仓。':'';
 if(box.textContent!==message)box.textContent=message;
 box.hidden=!message;
}
function renderLimit(){
 const p=desk.position,row=$('limitRow'),choices=p?.limitChoices||[],pick=$('limitSize'),input=$('limitPrice');
 row.hidden=!choices.length;
 if(row.hidden){delete row.dataset.key;input.value='';return}
 const active=p.targets.find(t=>t.id==='target2'),locked=commandBusy||live.busy||!!live.blocked||!p.managed;
 const key=p.id+'|'+p.targetVersion;
 if(row.dataset.key!==key){
  row.dataset.key=key;
  pick.replaceChildren(...choices.map(c=>new Option(c.qty+' 手',String(c.orderId))));
  input.step=spec().tick;input.value=active?.price??'';
 }
 pick.disabled=locked||choices.length===1;
 input.disabled=locked;
 $('restoreLimit').hidden=!active;
 $('restoreLimit').disabled=locked;
 const price=Number(input.value);
 $('setLimit').textContent=active?'改价':'限价减仓';
 $('setLimit').disabled=locked||!(price>0)||price===active?.price;
}
function submitLimit(price,restore=false){
 const p=desk.position,choice=p?.limitChoices?.find(x=>String(x.orderId)===$('limitSize').value);
 if(!choice||$('limitRow').dataset.key!==p.id+'|'+p.targetVersion){render();return toast('委托已变化，请核对持仓')}
 const data={level:'target2',price,size:choice.qty,orderId:choice.orderId,targetVersion:p.targetVersion,restore};
 return attempt(async()=>{await action('amend',data);toast(restore?'已恢复主止盈价':'限价减仓 · '+choice.qty+' 手 @ '+fmt(price))});
}
function renderAddition(){const p=desk.position,a=p?.addition,button=$('addPosition');button.hidden=!p;button.disabled=commandBusy||live.busy||!!live.blocked||!p?.managed||!(a?.qty>0);button.textContent=a?.qty>0?(a.refillVersion?'加回 ':'补到满仓 · +')+a.qty+' 手':a?.reason==='本笔已补仓'?'已补仓':a?.reason==='已恢复原手数'?'已恢复原手数':p?.initialQty>p?.qty?'暂不可加回':'补到满仓';button.title=a?.reason||live.blocked||'';}
function renderTable(){const rows=table==='trades'?[...(desk.position?[desk.position]:[]),...desk.trades]:desk.fills;const headings=table==='trades'?['开平时间 · ET','合约','方向 / 手数','入场 → 离场','净盈亏','最大浮盈','评级','Journal']:['时间 · ET','合约','操作','手数','成交价'];$('tradeTableHead').innerHTML='<tr>'+headings.map(x=>'<th>'+x+'</th>').join('')+'</tr>';$('tradeTableBody').replaceChildren();for(const row of rows){let cells;const open=row===desk.position;if(table==='trades')cells=[clock(row.opened)+' → '+(open?'持仓中':clock(row.closed)),row.symbol,(row.side===1?'做多':'做空')+' · '+row.qty+' 手',fmt(row.entry)+' → '+(open?'—':fmt(row.exit)),open?'持仓中':money(row.net),row.planned_tp?'按计划 TP':row.mfe?'≈ '+money(row.mfe.amount):'—',row.entrySnapshot?.grade||'—'];else cells=[clock(row.time),row.symbol,row.kind,row.qty+' 手',fmt(row.price)];const tr=document.createElement('tr');tr.classList.toggle('selected-trade',row.id===demoNotes.get(journalId)?.tradeId);cells.forEach((text,i)=>{const td=document.createElement('td');td.textContent=text;if(table==='trades'&&i===4&&!open)td.className=row.net>=0?'positive':'negative';tr.append(td)});if(table==='trades'){const td=document.createElement('td'),button=document.createElement('button');button.className='journal-row-button';button.textContent='查看';button.onclick=()=>openJournal(row.id);td.append(button);tr.append(td)}$('tradeTableBody').append(tr)}$('tableEmpty').hidden=!!rows.length;$('tableEmpty').textContent='暂无成交';$('tradeCount').textContent=desk.trades.length+(desk.position?1:0);$('fillCount').textContent=desk.fills.length;$('completedCount').textContent=desk.trades.length;$('winRate').textContent=desk.trades.length?Math.round(desk.trades.filter(t=>t.net>0).length/desk.trades.length*100)+'%':'—';}
function selectedTrade(){const note=demoNotes.get(journalId);return desk.position?.id===note?.tradeId?desk.position:desk.trades.find(t=>t.id===note?.tradeId);}
function journalFacts(){
 const note=demoNotes.get(journalId),p=selectedTrade();if(!note)return;
 const snapshot=p?.entrySnapshot,assessment=note;
 $('customEmotion').value=assessment.custom_emotion||'';$('entryConfidence').value=assessment.entry_confidence||'';for(const input of document.querySelectorAll('[name=entryEmotion]'))input.checked=(assessment.entry_emotions||[]).includes(input.value);const locked=commandBusy||live.busy;document.querySelectorAll('[data-grade]').forEach(b=>{b.setAttribute('aria-pressed',String(b.dataset.grade===assessment.grade));b.disabled=locked});
 $('entrySnapshot').hidden=!snapshot;if(snapshot&&$('entrySnapshot').dataset.tradeId!==String(p.id)){$('entrySnapshot').dataset.tradeId=p.id;$('snapshotText').textContent=snapshot.reason+'\n'+snapshot.grade+' · '+[...(snapshot.entry_emotions||[]),snapshot.custom_emotion,snapshot.entry_confidence].filter(Boolean).join(' · ');$('snapshotImages').replaceChildren(...snapshot.images.map(item=>{const img=document.createElement('img');img.src=item.url;img.alt=item.caption||'开仓截图';return img}));}
 const state=note.tradeId?'Execution':note.setupSource?'沿用计划':'Plan';
 $('demoJournalTitle').textContent=note.symbol;
 $('journalStage').textContent=state+(p?(p.closed?' · 已平仓':' · 持仓中'):'');
 $('demoJournalFacts').textContent=p?clock(p.opened)+' · '+fmt(p.entry)+(p.closed?' → '+fmt(p.exit)+' · '+money(p.net):' · 剩余 '+p.qty+' 手'):'';
 $('recordExternal').hidden=!!note.tradeId||note.status!=='plan';
 $('recordExternal').disabled=commandBusy||live.busy||!meaningful(note);
 $('scratchPlan').title=note.setupSource?'结束当前计划，保留已记录的复盘':'放弃当前计划';
 $('scratchPlan').hidden=!!note.tradeId;$('scratchPlan').disabled=commandBusy||live.busy||note.status!=='plan';
 const events=p?.events||[],signature=JSON.stringify(events);if($('operationTimeline').dataset.stamp!==signature){$('operationTimeline').dataset.stamp=signature;$('operationTimeline').replaceChildren(...events.map(e=>{const line=document.createElement('div');line.textContent=clock(e.time)+' '+e.kind+' · '+(e.from?fmt(e.from)+' → ':'')+fmt(e.price)+' · '+e.qty+' 手';return line}));}
}
function ensureOpportunity(){if(!ticketActive())throw Error('请先填写当前计划');return demoNotes.get(journalId);}
function openJournal(id){
 const trade=desk.position?.id===id?desk.position:desk.trades.find(t=>t.id===id);if(!trade)return;
 const note=[...demoNotes.values()].find(n=>n.tradeId===id),snapshot=trade.entrySnapshot;
 $('historyTitle').textContent=trade.symbol+' · '+(trade.side===1?'多':'空')+' '+(trade.initialQty||trade.qty)+' 手';
 $('historyFacts').textContent=clock(trade.opened)+' · '+fmt(trade.entry)+(trade.closed?' → '+fmt(trade.exit)+' · '+money(trade.net):' · 持仓中');
 const body=$('historyBody');body.replaceChildren();
 const add=(title,text)=>{if(!text)return;const section=document.createElement('section'),heading=document.createElement('h3'),content=document.createElement('p');heading.textContent=title;content.textContent=text;section.append(heading,content);body.append(section)};
 if(snapshot){add('开仓计划',snapshot.reason);add('开仓状态',snapshot.grade+' · '+[...(snapshot.entry_emotions||[]),snapshot.custom_emotion,snapshot.entry_confidence].filter(Boolean).join(' · '));}
 if(note?.reason&&note.reason!==snapshot?.reason)add('后续记录',note.reason);
 const images=[...(snapshot?.images||[])];for(const img of note?.images||[])if(!images.some(existing=>existing.url===img.url))images.push(img);
 if(images.length){const gallery=document.createElement('div');gallery.className='history-images';for(const item of images){const figure=document.createElement('figure'),img=document.createElement('img'),caption=document.createElement('figcaption');img.src=item.url;img.alt=item.caption||'交易截图';caption.textContent=item.caption||'';figure.append(img,caption);gallery.append(figure)}body.append(gallery)}
 add('操作轨迹',(trade.events||[]).map(e=>clock(e.time)+' '+e.kind+' · '+fmt(e.price)+' · '+e.qty+' 手').join('\n'));
 $('historyJournalLink').href='/review-calendar?day='+(trade.journalDay||new Intl.DateTimeFormat('en-CA',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(trade.opened)))+'&trade='+encodeURIComponent(trade.journalId||trade.id);$('tradeHistory').showModal();
}

async function addImages(files){const note=demoNotes.get(journalId);if(!note)return;for(const file of files){if(!file.type.startsWith('image/')||file.size>8*1024*1024||note.images.length>=12){toast('每笔最多 12 张图片，每次不超过 8 MB');continue}const url=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result);reader.onerror=reject;reader.readAsDataURL(file)});note.images.push({url,caption:''});}journalImages();render();scheduleSave();}
function journalImages(){const list=$('demoImageList');list.replaceChildren();for(const item of demoNotes.get(journalId)?.images||[]){const figure=document.createElement('figure'),img=document.createElement('img'),caption=document.createElement('textarea'),remove=document.createElement('button');img.src=item.url;img.alt='本笔截图';caption.placeholder='截图说明';caption.setAttribute('aria-label','截图说明');caption.rows=4;caption.value=item.caption;caption.oninput=()=>{item.caption=caption.value;const note=demoNotes.get(journalId);note.reason=M.planText(note);render()};remove.textContent='×';remove.setAttribute('aria-label','移除截图');remove.onclick=()=>{const n=demoNotes.get(journalId);n.images=n.images.filter(x=>x!==item);if(!n.tradeId&&item.url.startsWith('blob:'))URL.revokeObjectURL(item.url);n.reason=M.planText(n);journalImages();render()};figure.append(img,caption,remove);list.append(figure)}}
async function captureImage(){
 const note=demoNotes.get(journalId);if(!note||capturing)return;capturing=true;$('captureImage').disabled=true;
 try{const response=await fetch('/api/journal/screenshot',{method:'POST',headers:{'X-Coach-Token':document.querySelector('meta[name=coach-token]').content}});const result=await response.json();if(!response.ok)throw Error(result.error||'截图失败');if(result.cancelled)return;if([...demoNotes.values()].includes(note)){note.images.push({url:'data:'+result.type+';base64,'+result.data,caption:''});if(demoNotes.get(journalId)===note){journalImages();scheduleSave();}}}
 catch(error){toast(error.message)}finally{capturing=false;$('captureImage').disabled=false;}
}
function screenshotShortcut(e){if(e.defaultPrevented||e.isComposing||e.repeat||!e.metaKey||!e.shiftKey||e.ctrlKey||e.altKey||e.key.toLowerCase()!=='s'||$('deskSettings').open||$('tradeHistory').open||drag)return;e.preventDefault();captureImage();}
function initChart(){const L=window.LightweightCharts;if(!L)throw Error('图表库未加载');chart=L.createChart($('deskChart'),{autoSize:true,layout:{background:{type:'solid',color:'#ffffff'},textColor:'#7b8b99',fontSize:11},grid:{vertLines:{visible:false},horzLines:{color:'#f2f5f6'}},rightPriceScale:{borderColor:'#e9eef1',scaleMargins:{top:.12,bottom:.19}},timeScale:{timeVisible:true,secondsVisible:false,borderColor:'#e9eef1',rightOffset:6,tickMarkFormatter:t=>clock(Number(t)*1000).slice(0,5)},localization:{timeFormatter:t=>clock(t*1000).slice(0,5)},crosshair:{mode:0}});candles=chart.addSeries(L.CandlestickSeries,{upColor:'#00a77a',downColor:'#ed3d61',wickUpColor:'#00a77a',wickDownColor:'#ed3d61',borderVisible:false,priceFormat:{type:'price',precision:2,minMove:spec().tick},autoscaleInfoProvider:base=>{const info=base();if(!info)return info;if(frozen)return {...info,priceRange:frozen};const prices=Object.values({...levels,...rGuides(levels)}).filter(p=>p>bid()*.8&&p<bid()*1.2);lastAuto={minValue:Math.min(info.priceRange.minValue,...prices),maxValue:Math.max(info.priceRange.maxValue,...prices)};return {...info,priceRange:lastAuto};}});fillMarkers=L.createSeriesMarkers(candles,[]);volume=chart.addSeries(L.HistogramSeries,{priceScaleId:'volume',priceFormat:{type:'volume'},lastValueVisible:false,priceLineVisible:false});volume.priceScale().applyOptions({visible:false,scaleMargins:{top:.88,bottom:0}});chart.subscribeCrosshairMove(p=>{if(drag)return;placeHandles()});chart.subscribeClick(p=>{
 if(measurement?.active()){
  const value=p.point&&candles.coordinateToPrice(p.point.y);
  if(value!=null)measurement.pick(p.time,snap(value));
  return;
 }
 if(!picking||!p.point)return;const value=candles.coordinateToPrice(p.point.y);if(value!=null){picking=false;$('pickStop').classList.remove('selected');$('chartHint').textContent='';commitLevel('stop',snap(value))}});chart.timeScale().subscribeVisibleLogicalRangeChange(()=>requestAnimationFrame(()=>{placeHandles()}));new ResizeObserver(()=>requestAnimationFrame(()=>{placeHandles()})).observe($('deskChart'));}
function reductionSize(){return $('reduceMode').value==='half'?Math.floor((desk.position?.qty||0)/2):$('reduceMode').value==='custom'?Number($('reduceQty').value):1}
async function setContract(id){await attempt(async()=>{await flushPlan();await action('select',{contractId:id});bars=[];barStamp='';});}
try{initChart()}catch(e){$('chartError').hidden=false;$('chartError').textContent=e.message;return;}
$('stopLoss').oninput=()=>{updateTarget();render()};$('takeProfit').oninput=()=>{targetR=0;render()};$('budget').oninput=render;tpKeys.forEach(key=>{tpPrice(key).oninput=()=>{targetR=0;render()};});
measurement=window.DeskMeasure?.create({
 market:()=>({bars,frame,symbol,chartName:live.chartContract?.name||live.contract?.name}),
 refreshMarkers:updateFillMarkers,
 focus:(start,end)=>{
  const from=aggregated.findIndex(b=>b.time===Math.floor(start/frame)*frame);
  const to=aggregated.findIndex(b=>b.time===Math.floor(end/frame)*frame);
  if(from>=0&&to>=from)chart.timeScale().setVisibleLogicalRange({from:from-12,to:to+12});
 }
});
$('measureToggle').onclick=()=>{
 if(measurement.active()){measurement.close();return}
 if(drag)return;
 picking=false;$('pickStop').classList.remove('selected');$('chartHint').textContent='';
 measurement.open();
};
$('pickStop').onclick=()=>{measurement?.close();picking=!picking;$('pickStop').classList.toggle('selected',picking);$('chartHint').textContent=picking?'SL':''};
document.querySelectorAll('[data-fraction]').forEach(b=>b.onclick=()=>{fraction=Number(b.dataset.fraction);render()});document.querySelectorAll('[data-target]').forEach(b=>b.onclick=()=>{targetR=Number(b.dataset.target);updateTarget();render()});
for(const [name,side]of [['buy',1],['sell',-1]])$(name+'Order').onclick=()=>attempt(async()=>{ensureOpportunity();await flushPlan();await action('open',{side,stop:Number($('stopLoss').value),target:Number($('takeProfit').value),budget:Number($('budget').value),fraction,targetR:targetR||0});picking=false;});
$('splitPosition').onclick=()=>attempt(()=>action('split'));
$('addPosition').onclick=()=>{const {qty:maxQty,refillVersion}=desk.position?.addition||{};if(maxQty>0)attempt(()=>action('add',{maxQty,refillVersion}));};
$('limitPrice').oninput=renderLimit;
$('setLimit').onclick=()=>submitLimit(Number($('limitPrice').value));
$('restoreLimit').onclick=()=>submitLimit(desk.position.target,true);
$('flatten').onclick=()=>attempt(()=>action('flatten'));$('reducePosition').onclick=()=>{const size=reductionSize();attempt(()=>action('reduce',{size}))};$('reduceMode').onchange=render;$('reduceQty').oninput=render;$('moveBreakeven').onclick=()=>{if(desk.position)commitLevel('stop',snap(desk.position.entry))};
document.querySelectorAll('[data-root]').forEach(b=>b.onclick=()=>{const c=live.contracts?.filter(c=>M.specs[productName(c.name)]?.root===b.dataset.root).sort((a,b)=>productName(a.name).startsWith('M')?-1:1)[0];if(c)setContract(c.id)});$('contract').onchange=()=>setContract($('contract').value);$('accountSelect').onchange=()=>{const targetAccountId=Number($('accountSelect').value);if(!Number.isInteger(targetAccountId)||targetAccountId===live.account?.id)return;attempt(async()=>{await flushPlan();await action('select_account',{targetAccountId});barStamp=''})};
document.querySelectorAll('[data-frame]').forEach(b=>b.onclick=()=>{frame=Number(b.dataset.frame);document.querySelectorAll('[data-frame]').forEach(x=>x.classList.toggle('selected',x===b));chartData(true);render()});
document.querySelectorAll('[data-table]').forEach(b=>b.onclick=()=>{table=b.dataset.table;document.querySelectorAll('[data-table]').forEach(x=>x.setAttribute('aria-selected',String(x===b)));renderTable()});
$('resetChart').onclick=()=>{chart.priceScale('right').applyOptions({autoScale:true});chart.timeScale().fitContent();placeHandles()};$('toggleFeed').onclick=()=>{playing=!playing;$('toggleFeed').textContent=playing?'Ⅱ 暂停':'▶ 播放'};
function saveAssessment(){const note=demoNotes.get(journalId);if(!note)return;note.entry_emotions=[...document.querySelectorAll('[name=entryEmotion]:checked')].map(x=>x.value);note.entry_confidence=$('entryConfidence').value;note.custom_emotion=$('customEmotion').value;render();scheduleSave();}
$('customEmotion').oninput=saveAssessment;$('entryConfidence').onchange=saveAssessment;document.querySelectorAll('[name=entryEmotion]').forEach(x=>x.onchange=saveAssessment);document.querySelectorAll('[data-grade]').forEach(b=>b.onclick=()=>{const note=demoNotes.get(journalId);if(!note)return;note.grade=b.dataset.grade;render();scheduleSave();});
$('tradeHistory').addEventListener('click',e=>{if(e.target===$('tradeHistory')){const r=e.target.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)e.target.close()}});
async function recordExternal(){
 const note=demoNotes.get(journalId);
 if(commandBusy||live.busy||note?.status!=='plan'||!meaningful(note))return;
 if(capturing){toast('请等待截图完成');return}
 if(!confirm('已在其他平台成交？为本次成交单独记录，保留当前计划。此操作不会下单。'))return;
 const id=note.id,accountId=live.account?.id;
 await attempt(async()=>{
  $('demoJournal').inert=true;
  try{
   await flushPlan();
   if(id!==journalId||accountId!==live.account?.id)throw Error('账户或计划已切换，请核对当前草稿');
   const result=await action('record_external',{version:demoNotes.get(id).version});
   location.assign('/review-calendar?'+new URLSearchParams({day:result.day,trade:result.journalId}));
  }finally{$('demoJournal').inert=false}
 });
}
$('recordExternal').onclick=recordExternal;
$('scratchPlan').onclick=()=>attempt(async()=>{await flushPlan();const result=await action('scratch');acceptPlan(result.plan)});$('captureImage').onclick=captureImage;document.addEventListener('keydown',screenshotShortcut);
$('demoImages').onchange=()=>{addImages($('demoImages').files);$('demoImages').value=''};
$('demoJournal').addEventListener('paste',e=>{const files=[...e.clipboardData.items].filter(i=>i.kind==='file').map(i=>i.getAsFile()).filter(Boolean);if(files.length){e.preventDefault();addImages(files)}});
$('demoJournal').addEventListener('dragover',e=>{if(e.dataTransfer.types.includes('Files'))e.preventDefault()});$('demoJournal').addEventListener('drop',e=>{e.preventDefault();addImages(e.dataTransfer.files)});
$('openSettings').onclick=()=>$('deskSettings').showModal();$('showVolume').onchange=()=>volume.applyOptions({visible:$('showVolume').checked});$('resetDemo').onclick=()=>attempt(async()=>{await action('reconnect');$('deskSettings').close()});
window.addEventListener('beforeunload',e=>{if(saveFlight||meaningful(demoNotes.get(journalId))&&fingerprint(payload())!==lastSaved){e.preventDefault();e.returnValue=''}});
const DESK_POLL_MS=400;
setInterval(()=>poll(),DESK_POLL_MS);
poll();
})();
