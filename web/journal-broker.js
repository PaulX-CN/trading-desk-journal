(()=>{'use strict';
const $=id=>document.getElementById(id),el=(tag,text='',cls='')=>{const n=document.createElement(tag);n.textContent=text;if(cls)n.className=cls;return n};
const cash=n=>n==null?'—':(n<0?'−':n>0?'+':'')+'$'+Math.abs(n).toLocaleString('en-US',{maximumFractionDigits:2,minimumFractionDigits:2});
const time=ms=>new Date(ms).toLocaleTimeString('en-GB',{timeZone:'America/New_York',hourCycle:'h23',hour:'2-digit',minute:'2-digit'});
const openDayPanel=location.hash==='#brokerDayPanel';
let choiceControls=[],refreshTimer,correctingPeak=false;
let pendingBroker=new URLSearchParams(location.search).get('broker');
let bridge=null,editing=null,choices=[],generation=0,dayGeneration=0,linkError='',manualR='',manualRisk='',manualPeak='',autoStop=null;
async function getDay(day){const r=await fetch('/api/journal-broker?day='+encodeURIComponent(day)),p=await r.json();if(!r.ok)throw Error(p.error||'成交加载失败');return p;}
function sessionTime(r){
 const actual=new Date(r.entry_ms).toLocaleDateString('sv-SE',{timeZone:'America/New_York'});
 return (r.day&&actual!==r.day?actual.slice(5).replace('-','/')+' ':'')+time(r.entry_ms);
}
function description(r){return `${sessionTime(r)}–${time(r.exit_ms)} · ${r.symbol} · ${r.side==='Long'?'多':'空'} · ${r.quantity} 手`;}
const journalSymbol=s=>({MNQ:'NQ',MES:'ES',MGC:'GC',MYM:'YM',MCL:'CL'})[s]||s;
function syncMetadata(selected){
 if(!selected.length)return;
 const first=selected.reduce((a,b)=>a.entry_ms<b.entry_ms||(a.entry_ms===b.entry_ms&&a.id<b.id)?a:b);
 const symbol=[...new Set(selected.map(r=>journalSymbol(r.product)))].sort().join(' / ');
 const field=$('entrySymbol');
 if(![...field.children].some(o=>o.value===symbol)){const option=el('option',symbol);option.value=symbol;field.append(option);}
 $('entryTime').value=time(first.entry_ms);$('entryTime').setCustomValidity('');field.value=symbol;
}
function linked(d){return Boolean(d?.broker_links?.length);}
function labels(r){const risk=r.execution,extra=[];if(risk){if(risk.state!=='closed')extra.push('实际风险 '+(risk.actual_risk==null?'待核对':cash(risk.actual_risk).replace(/^\+/, '')));if(risk.max_actual_risk!=null)extra.push('最大实际风险 '+cash(risk.max_actual_risk).replace(/^\+/, ''))}if(!r.broker)return extra;if(r.broker.status!=='linked')return [...extra,'成交关联待核对，请重新选择'];return [...extra,`券商${r.broker.basis==='net'?'净':'毛'}盈亏 ${cash(r.broker.pnl)}`,r.initial_stop!=null?'初始止损 '+r.initial_stop:'',r.initial_risk?'初始风险 $'+r.initial_risk:'',r.r_basis==='budget'?'1R = $'+r.r_basis_amount:'',r.max_profit_price!=null?'浮盈价 '+r.max_profit_price+' · 全仓折算':'',r.max_profit_amount!=null?'浮盈折算 '+cash(r.max_profit_amount):'',r.broker.peak_error||'',r.broker.risk_error||''].filter(Boolean);}
function linkActions(r,p,create){
 const pending=(p.journals||[]).filter(j=>j.profitable==null&&!j.broker_links?.length&&journalSymbol(j.symbol)===journalSymbol(r.product));
 if(!pending.length)return create;
 const group=el('div','','broker-link-actions'),select=el('select'),empty=el('option','选择已有入场记录');empty.value='';select.append(empty);
 for(const j of pending){const option=el('option',`${j.time||'时间未填'} · ${j.symbol} · ${(j.notes||'入场记录').slice(0,28)}`);option.value=j.id;select.append(option)}
 select.setAttribute('aria-label','关联已有入场记录');const link=el('button','关联');link.type='button';link.disabled=true;select.onchange=()=>{link.disabled=!select.value};
 link.onclick=async()=>{const j=pending.find(x=>x.id===select.value);if(!j)return;link.disabled=true;select.disabled=true;create.disabled=true;
  try{const response=await fetch('/api/journal-link',{method:'POST',headers:{'Content-Type':'application/json','X-Coach-Token':document.querySelector('meta[name=coach-token]').content},body:JSON.stringify({id:j.id,version:j.version,broker_id:r.id})}),packet=await response.json();if(!response.ok)throw Error(packet.error||'关联失败');await bridge.refresh();bridge.toast('已补齐成交，原记录已保留');}
  catch(e){bridge.toast(e.message,true);link.disabled=false;select.disabled=false;create.disabled=false;}
 };
 create.textContent='新建复盘';group.append(select,link,create);return group;
}
async function loadDay(day,retry=0){
 clearTimeout(refreshTimer);
 const seq=++dayGeneration,root=$('brokerDayRows'),panel=$('brokerDayPanel'),summary=$('brokerDaySummary');
 if(!retry)panel.hidden=true;
 try{const p=await getDay(day);if(seq!==dayGeneration)return;
  const unreviewed=p.trades.filter(r=>!r.journal_ids.length);
  panel.hidden=unreviewed.length===0;
  summary.textContent=panel.hidden?'':`券商成交 · ${p.trades.length} 笔 · ${unreviewed.length} 笔待复盘`;
  root.replaceChildren();
  const pending=unreviewed.some(r=>!r.planned_tp&&!r.mfe&&!r.mfe_unavailable);
  if(pending&&retry<6)refreshTimer=setTimeout(async()=>{
   if(seq!==dayGeneration||document.querySelector('dialog[open]')||root.contains(document.activeElement))return;
   await loadDay(day,retry+1);
  },5000);
  if(!panel.hidden&&!retry&&(openDayPanel||p.journals?.some(j=>j.profitable==null&&!linked(j)&&unreviewed.some(r=>journalSymbol(j.symbol)===journalSymbol(r.product)))))panel.open=true;
  const changed=async()=>{await bridge.refresh();bridge.toast('成交已删除')};
  for(const r of p.trades){
   if(r.journal_ids.length&&pendingBroker!==r.id)continue;
   const row=el('div','','broker-row'),info=el('div');info.append(el('strong',description(r)),el('small',r.account));if(r.mfe_unavailable)info.append(el('small','暂无秒级行情'));if(r.mfe)info.append(el('small','最大浮盈约 '+cash(r.mfe.amount)+(r.mfe.peak_ms?' · '+time(r.mfe.peak_ms):'')+(r.mfe.upper>r.mfe.amount?' · 可能高至 '+cash(r.mfe.upper):''),'mfe-note'));const pnl=el('strong',cash(r.gross),r.gross<0?'broker-loss':'broker-win'),action=el('button',r.journal_ids.length?'查看复盘':'写复盘');action.type='button';
   action.onclick=()=>{if(r.journal_ids.length){const j=p.journals.find(j=>r.journal_ids.includes(j.id));if(j)bridge.detail(j);else bridge.toast('关联日记日期已改变，请在交易列表查看',true);return;}
    const symbol=({MNQ:'NQ',MES:'ES',MGC:'GC',MYM:'YM',MCL:'CL'})[r.product]||r.product;
    bridge.open({id:crypto.randomUUID().replaceAll('-','').slice(0,24),version:0,day:r.day,time:time(r.entry_ms),symbol,notes:'',in_system:null,grade:null,profitable:r.gross==null?null:r.gross===0?'breakeven':r.gross>0,images:[],broker_links:[{id:r.id}],broker_basis:'gross',initial_risk:null});
   };const tools=el('div','','broker-review-tools');tools.append(linkActions(r,p,action));if(r.revision)tools.append(window.brokerRemoval(r,changed));row.append(info,pnl,tools);if(!r.journal_ids.length)root.append(row);if(pendingBroker===r.id){pendingBroker=null;action.onclick();}}
 }catch(e){if(seq!==dayGeneration)return;panel.hidden=false;panel.open=true;root.replaceChildren();summary.textContent='券商成交 · 加载失败';const retry=el('button','重试');retry.type='button';retry.onclick=()=>loadDay(day);root.append(el('span',e.message),retry);}
}
function defaultLosingStop(){
 const selected=choices.filter(r=>editing?.broker_links?.some(l=>l.id===r.id));
 if(autoStop!==null&&String($('initialStop').value)===autoStop){$('initialStop').value='';$('initialRisk').value=manualRisk;$('realizedR').value=manualR;}
 autoStop=null;
 if($('initialStop').value!==''||$('initialRisk').value!==''||manualR!==''||!selected.length||selected.length!==editing.broker_links.length)return;
 const kind=$('exitTag').value||automaticExit(selected);
 if(['be','tp','mixed'].includes(kind)||$('exitTag').value==='other')return;
 if(selected.some(r=>r.gross==null)||selected.reduce((n,r)=>n+r.gross,0)>=0)return;
 if(new Set(selected.map(r=>(r.price_family||r.symbol)+'|'+r.side)).size!==1)return;
 if(selected.some(r=>!(r.quantity>0&&r.point_value>0&&Number(r.exit)>0)))return;
 const weight=selected.reduce((n,r)=>n+r.quantity*r.point_value,0);
 const price=Number((selected.reduce((n,r)=>n+Number(r.exit)*r.quantity*r.point_value,0)/weight).toFixed(8));
 if(calculateStopRisk(price,selected).error)return;
 autoStop=String(price);$('initialStop').value=autoStop;
}
function renderChoices(){
 const root=$('brokerChoices');root.replaceChildren();choiceControls=[];const selected=new Set((editing.broker_links||[]).map(x=>x.id));
 for(const r of choices){const taken=r.journal_ids.some(id=>id!==editing.id)||selected.size>0&&!selected.has(r.id),label=el('label','','broker-choice'),check=el('input');check.type='checkbox';check.checked=selected.has(r.id);check.disabled=taken&&!check.checked;choiceControls.push({check,taken});
  const info=el('span'),exit=({be:'BE',sl:'SL',likely_sl:'推测止损',tp:'TP'})[r.auto_exit];info.append(el('strong',description(r)),el('small',r.account+(exit?' · '+exit:'')+(r.journal_ids.some(id=>id!==editing.id)?' · 已有复盘':'')));label.append(check,info,el('b',cash(r[$('brokerBasis').value])));
  check.onchange=()=>{if(check.disabled)return;editing.broker_links=choices.filter(x=>x.id===r.id?check.checked:selected.has(x.id)).map(x=>({id:x.id}));linkError='';if(check.checked)$('notTaken').checked=false;defaultLosingStop();bridge.mark();bridge.preview();renderChoices();};root.append(label);
 }
 if(!choices.length)root.append(el('p','当天没有可关联的成交。','scope'));
 const unresolved=[...selected].filter(id=>!choices.some(r=>r.id===id));
 if(unresolved.length){linkError='原成交已变化，请移除关联后重新选择。';const clear=el('button','移除失效关联');clear.type='button';clear.onclick=()=>{editing.broker_links=editing.broker_links.filter(l=>!unresolved.includes(l.id));linkError='';bridge.mark();bridge.preview();renderChoices();};root.append(clear);}
 $('brokerLinkStatus').textContent=linkError|| (selected.size?`已选 ${selected.size} 笔成交`:'选填 · 按时间和账户选择对应成交');
}
async function edit(draft,callbacks){
 bridge={...bridge,...callbacks};editing=draft;autoStop=null;const seq=++generation;choices=[];linkError='';manualR=draft.initial_risk?'':$('realizedR').value;
 manualPeak=draft.max_profit_price!=null?'':$('maxProfitR').value;$('maxProfitPrice').value=draft.max_profit_price??'';
 manualRisk=draft.initial_stop!=null?'':draft.initial_risk??'';$('initialStop').value=draft.initial_stop??'';
 $('initialRisk').value=draft.initial_risk??'';$('brokerBasis').value=draft.broker_basis||'gross';$('brokerLinkPanel').open=false;$('brokerChoices').replaceChildren();$('brokerLinkStatus').textContent='正在读取当天成交…';
 try{const p=await getDay($('entryDay').value);if(seq!==generation)return;choices=p.trades;
  const symbol=$('entrySymbol').value,stamp=$('entryTime').value;
  const normalize=s=>({MNQ:'NQ',MES:'ES',MGC:'GC',MYM:'YM',MCL:'CL'})[s]||s;
  const minutes=s=>s?Number(s.slice(0,2))*60+Number(s.slice(3,5)):0;
  const rank=r=>(normalize(r.product)===symbol?0:10000)+(stamp?Math.abs(minutes(r.time)-minutes(stamp)):0);
  choices.sort((a,b)=>rank(a)-rank(b)||a.entry_ms-b.entry_ms);
  // Expand durable references to the current grouping after re-import.
  const saved=p.journals.find(j=>j.id===draft.id);
  if(saved?.broker?.status==='linked')editing.broker_links=saved.broker.trades.map(r=>({id:r.id}));
  if(draft.version&&!linked(draft)&&draft.profitable==null&&choices.some(r=>!r.journal_ids.length&&normalize(r.product)===symbol))$('brokerLinkPanel').open=true;
  defaultLosingStop();renderChoices();bridge.preview();
 }catch(e){if(seq===generation){linkError=e.message;$('brokerLinkStatus').textContent=e.message;}}
}
function calculateStopRisk(stop,rows){
 if(!rows.length)return {error:'请先关联券商成交'};
 if(new Set(rows.map(r=>(r.price_family||r.symbol)+'|'+r.side)).size!==1)return {error:'不同合约或方向请清空止损价，直接填写风险金额。'};
 let amount=0;const lines=[];
 for(const r of rows){
  if(!(r.point_value>0))return {error:'该合约暂不支持自动换算，请直接填写金额。'};
  const distance=(Number(r.entry)-stop)*(r.side==='Long'?1:-1);
  if(!(stop>0&&distance>0))return {error:'多单止损需低于入场均价，空单止损需高于入场均价。'};
  amount+=distance*r.quantity*r.point_value;
  lines.push(`${r.symbol}：${Number(distance.toFixed(4))} 点 × ${r.quantity} 手 × $${r.point_value}/点`);
 }
 return {amount:Math.round((amount+Number.EPSILON)*100)/100,text:lines.join('；')+'。按共用止损计算，不含费用。'};
}
function calculatePeakProfit(price,rows){
 if(!rows.length)return {error:'请先关联券商成交'};
 if(new Set(rows.map(r=>(r.price_family||r.symbol)+'|'+r.side)).size!==1)return {error:'不同合约或方向请手填最大浮盈 R。'};
 if(!(price>0))return {error:'请填写有效的最大浮盈价。'};
 let amount=0;
 for(const r of rows){
  if(!(r.point_value>0))return {error:'该合约暂不支持浮盈价换算。'};
  amount+=(price-Number(r.entry))*(r.side==='Long'?1:-1)*r.quantity*r.point_value;
 }
 if(amount<0)return {error:'浮盈价需位于盈利方向：多单向上、空单向下。'};
 return {amount:Math.round((amount+Number.EPSILON)*100)/100};
}
function automaticExit(trades){
 if(!trades?.length)return '';
 const kinds=new Set(trades.map(t=>t.auto_exit||(t.planned_tp?'tp':'')));
 if(kinds.size===1)return [...kinds][0];
 if(kinds.size===2&&kinds.has('likely_sl')&&kinds.has('sl'))return 'likely_sl';
 return 'mixed';
}
function autoExitLabel(trades,pnl){
 const prefix='自动识别';
 if(!trades?.length)return prefix;
 const kind=automaticExit(trades);
 if(kind){
  const label={tp:'按计划 TP',be:'BE · 保本',sl:'SL · 止损',likely_sl:'推测止损',protected:'止损单成交',mixed:'多种离场',other:'其他离场'}[kind];
  return prefix+' · '+label;
 }
 if(pnl===0)return prefix+' · BE';
 if(trades.length===1&&trades[0].stopped)return prefix+' · 止损单成交';
 if(trades.every(t=>t.account?.startsWith('executions:')&&t.stopped==null))return prefix+' · 缺少订单类型';
 return prefix+' · 无法判定';
}
function preview(){
 if(!editing)return null;
 const active=linked(editing),selected=choices.filter(r=>editing.broker_links?.some(l=>l.id===r.id)),basis=$('brokerBasis').value;
 if(active&&selected.length===editing.broker_links.length)syncMetadata(selected);
 $('entryTime').disabled=active;$('entrySymbol').disabled=active;
 $('brokerRiskFields').hidden=!active;$('entryDay').disabled=active;$('notTaken').disabled=active;
 const stop=$('initialStop').value,fromStop=active&&stop!=='';
 $('initialRisk').readOnly=fromStop;let stopError='';
 if(fromStop){const calc=calculateStopRisk(Number(stop),selected);stopError=calc.error||'';$('initialRisk').value=calc.error?'':calc.amount;$('stopRiskHint').textContent=calc.error||calc.text;}
 else $('stopRiskHint').textContent='填写初始止损价自动换算；止损不同或多次调整时，可直接填写风险金额。';
 const budget=selected.length===editing.broker_links?.length&&selected.length&&selected.every(r=>r.id.startsWith('topstep:')&&Number(r.risk_budget)>0)?selected.reduce((sum,r)=>sum+Number(r.risk_budget),0):null;
 const risk=budget||Number($('initialRisk').value);
 if(budget)$('stopRiskHint').textContent='1R = '+cash(budget).replace(/^\+/, '');
 const ready=active&&selected.length===editing.broker_links.length&&selected.every(r=>r[basis]!=null);
 const pnl=ready?selected.reduce((sum,r)=>sum+r[basis],0):null;
 const tag=$('exitTag').value;
 const exitKind=tag||(active&&selected.length===editing.broker_links.length?automaticExit(selected):'');
 const plannedTP=exitKind==='tp';
 const peakPrice=$('maxProfitPrice').value,fromPrice=!plannedTP&&active&&peakPrice!=='';
 $('maxProfitPrice').disabled=$('maxProfitR').disabled=plannedTP;
 $('maxProfitPriceField').hidden=!active;$('maxProfitR').readOnly=fromPrice;$('maxProfitPriceHint').hidden=!fromPrice;
 if(fromPrice){
  const calc=selected.length===editing.broker_links.length?calculatePeakProfit(Number(peakPrice),selected):{error:'关联成交待核对'};
  $('maxProfitR').value=calc.error||!(risk>0)?'':Number((calc.amount/risk).toFixed(4));
  $('maxProfitPriceHint').textContent=calc.error||`浮盈金额 ${cash(calc.amount)}`;
 }
 const estimate=!plannedTP&&selected.length===1&&editing.broker_links.length===1?selected[0].mfe:null;
 // Leave the stored override empty so new quotes and risk edits can update the estimate.
 const manual=fromPrice||$('maxProfitR').value!=='';
 const showInputs=!plannedTP&&(!estimate||manual||correctingPeak);
 $('maxProfitRField').hidden=!showInputs;
 $('maxProfitPriceField').hidden=!active||!showInputs;
 $('togglePeak').hidden=!estimate;
 $('togglePeak').textContent=showInputs?'使用自动值':'手动修正';
 const autoPeakR=estimate&&!manual&&risk>0?Number((estimate.amount/risk).toFixed(4)):null;
 const autoPeak=estimate?(risk>0?Number((estimate.amount/risk).toFixed(4))+'R':cash(estimate.amount)):'';
 $('autoPeak').hidden=!estimate||manual;
 $('autoPeak').textContent=estimate?'最大浮盈约 '+cash(estimate.amount)+(risk>0?' · '+autoPeak:'')+(estimate.peak_ms?' · '+time(estimate.peak_ms)+' ET':'')+(estimate.upper>estimate.amount?' · 可能高至 '+cash(estimate.upper):'')+(estimate.missing?' · '+estimate.missing+' 秒无行情':''):'';
 if($('exitTag').options?.length)$('exitTag').options[0].textContent=autoExitLabel(ready?selected:[],pnl);
 const automatic=active&&(risk>0||fromStop);
 $('realizedR').readOnly=automatic;
 if(automatic)$('realizedR').value=pnl==null||!(risk>0)?'':Number((pnl/risk).toFixed(4));
 $('brokerAmount').textContent=active?(pnl==null?'成交待核对':`券商${basis==='net'?'净':'毛'}盈亏 ${cash(pnl)}`):'';
 if(!active)return null;
 return {autoPeak,autoPeakR,plannedTP,exitKind,outcome:pnl==null?'':exitKind==='be'||pnl===0?'breakeven':pnl>0?'yes':'no',hint:stopError?stopError:pnl==null?'成交待核对，请重新选择或切换盈亏口径。':automatic?(budget?'最终 R 已按券商盈亏 ÷ 满仓风险预算计算。':'最终 R 已按券商盈亏 ÷ 初始风险计算。'):'结果来自券商成交；可填写 R，或填写初始风险自动计算。'};
}
function fields(){const selected=choices.filter(r=>editing?.broker_links?.some(l=>l.id===r.id));const budget=selected.length&&selected.length===editing?.broker_links?.length&&selected.every(r=>r.id.startsWith('topstep:')&&Number(r.risk_budget)>0);return {r_basis:budget?'budget':'initial_risk',broker_links:editing?.broker_links||[],broker_basis:$('brokerBasis').value,initial_risk:$('initialRisk').value,initial_stop:linked(editing)?$('initialStop').value:'',max_profit_price:linked(editing)&&!$('maxProfitPrice').disabled?$('maxProfitPrice').value:''};}
function lock(blocked=false){$('togglePeak').disabled=blocked;$('entryTime').disabled=blocked||linked(editing);$('entrySymbol').disabled=blocked||linked(editing);$('entryDay').disabled=blocked||linked(editing);$('notTaken').disabled=blocked||linked(editing);for(const {check,taken} of choiceControls)check.disabled=blocked||(taken&&!check.checked);}
function reset(){generation++;$('maxProfitPrice').disabled=$('maxProfitR').disabled=false;correctingPeak=false;$('maxProfitRField').hidden=false;$('togglePeak').hidden=true;if($('exitTag').options?.length)$('exitTag').options[0].textContent=autoExitLabel([]);$('autoPeak').hidden=true;autoStop=null;editing=null;choices=[];$('entryTime').disabled=false;$('entrySymbol').disabled=false;$('entryDay').disabled=false;$('notTaken').disabled=false;$('realizedR').readOnly=false;$('initialRisk').readOnly=false;$('maxProfitR').readOnly=false;$('maxProfitPriceField').hidden=true;$('maxProfitPriceHint').hidden=true;$('brokerRiskFields').hidden=true;}
function init(callbacks){bridge=callbacks;
 $('exitTag').onchange=()=>{defaultLosingStop();bridge.mark();bridge.preview()};
 $('togglePeak').onclick=()=>{
  if($('maxProfitRField').hidden){
   correctingPeak=true;
   bridge.preview();
   $('maxProfitR').focus?.();
  }else{
   correctingPeak=false;
   const changed=$('maxProfitPrice').value!==''||$('maxProfitR').value!=='';
   manualPeak='';$('maxProfitPrice').value='';$('maxProfitR').value='';
   if(changed)bridge.mark();
   bridge.preview();
  }
 };
 $('maxProfitPrice').oninput=()=>{if(!$('maxProfitPrice').value)$('maxProfitR').value=manualPeak;bridge.mark();bridge.preview();};
 $('maxProfitR').addEventListener('input',()=>{if(!$('maxProfitR').readOnly)manualPeak=$('maxProfitR').value});
 $('initialStop').oninput=()=>{autoStop=null;if(!$('initialStop').value){$('initialRisk').value=manualRisk;$('realizedR').value=manualR;}bridge.mark();bridge.preview();};
 $('initialRisk').oninput=()=>{manualRisk=$('initialRisk').value;if(!$('initialRisk').value)$('realizedR').value=manualR;bridge.mark();bridge.preview();};
 $('brokerBasis').onchange=()=>{bridge.mark();bridge.preview();renderChoices();};
 $('entryDay').addEventListener('change',()=>{if(editing)edit(editing,bridge)});
 $('realizedR').addEventListener('input',()=>{if(!$('realizedR').readOnly)manualR=$('realizedR').value});
}
window.journalBroker={autoExitLabel,init,lock,reset,loadDay,edit,preview,fields,labels};
})();
