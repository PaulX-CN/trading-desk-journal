(()=>{'use strict';
const $=id=>document.getElementById(id),keys=['start','end','in_system','profitable','grade','q'];
const node=(tag,text='',cls='')=>{const e=document.createElement(tag);e.textContent=text;if(cls)e.className=cls;return e};
let requestedTrade=new URLSearchParams(location.search).get('trade');
let packet=null,selected=null,draft=null,dirty=false,busy=false,reading=false,capturing=false,page=1,request=0,toastTimer=null;
let sortOrder='grade';try{sortOrder=localStorage.getItem('journal-sort')==='time'?'time':'grade'}catch{}
const sortParam=new URLSearchParams(location.search).get('sort');if(['time','grade'].includes(sortParam))sortOrder=sortParam;
let journalMode='edit';try{journalMode=localStorage.getItem('journal-mode')==='read'?'read':'edit'}catch{}
const readingJournal=()=>isCalendar()&&journalMode==='read';
const isStats=()=>location.pathname.endsWith('/stats');
const isCalendar=()=>location.pathname==='/review-calendar';
let calendar=null,calendarDay=new URLSearchParams(location.search).get('day')||'',notesDirty=false,notesSaving=false;
let notesTimer=null,notesFlight=null,notesRevision=0,notesError='';
const percent=(n,total)=>total?Math.round(n/total*100)+'%':'—';
const label=r=>(r.in_system==null?'待评估':r.in_system?'符合系统':'不符合系统')+' · '+(r.profitable==null?'待补成交':r.profitable==='not_taken'?'没做':r.profitable==='breakeven'?(r.exit_kind==='mixed'?'盈亏相抵':'保本损'):r.profitable?'盈利':'未盈利');
const todayNY=()=>{const p=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date());const v=k=>p.find(x=>x.type===k).value;return `${v('year')}-${v('month')}-${v('day')}`};
const symbols=['NQ','ES','GC','YM','CL'];
const tradeLabel=r=>{
 const trades=r.broker?.trades||[];
 const label=trades.length===1?trades[0].symbol:r.symbol;
 const time=r.entry_day&&r.entry_day<r.day?'前夜 '+r.time:r.time;
 return [time,label].filter(Boolean).join(' · ')||'交易记录';
};
const imageUrl=f=>f.data?'data:'+f.type+';base64,'+f.data:'/images/'+f.name;
function toast(message,error=false,undo=null){clearTimeout(toastTimer);const dialogs=[...document.querySelectorAll('dialog[open]')];(dialogs.at(-1)||document.body).append($('toast'));$('toastText').textContent=message;$('toast').classList.toggle('error',error);$('toast').hidden=false;$('undoDelete').hidden=!undo;$('undoDelete').onclick=undo;toastTimer=setTimeout(()=>$('toast').hidden=true,undo?12000:5000)}
function clearJournalFilters(day=''){
 $('filters').reset();
 if(day)$('start').value=$('end').value=day;
 page=1;
}
function query(){const params=new URLSearchParams();for(const key of keys)if($(key).value)params.set(key,$(key).value);params.set('sort',sortOrder);if(page>1)params.set('page',page);return params}
function updateLinks(){const q=isCalendar()?'sort='+sortOrder:query().toString();for(const [id,path] of [['browseTab','/review-calendar'],['listTab','/review-calendar/trades'],['statsTab','/review-calendar/stats']]){$(id).href=path+(id==='browseTab'?('?'+(calendarDay?'day='+calendarDay+'&':'')+'sort='+sortOrder+(window.reviewDashboard?.query()||'')):(q?'?'+q:''));$(id).removeAttribute('aria-current');if(location.pathname===path)$(id).setAttribute('aria-current','page')}}
async function load(){if(!(await saveDayNotes()))return;const seq=++request;$('loadError').hidden=true;try{
 let cal=null;if(isCalendar()){
  const r=await fetch('/api/review-calendar'+('?'+(calendarDay?'day='+calendarDay+'&':'')+'sort='+sortOrder));cal=await r.json();if(!r.ok)throw Error(cal.error);if(seq!==request)return;
  calendarDay=cal.entry.day;$('start').value=calendarDay;$('end').value=calendarDay;
 }
 const search=query();
 if(isStats()){search.set('mfe','1');search.set('mfe_basis',$('mfeBasis').value)}
 const r=await fetch('/api/trade-journal?'+search);let p=await r.json();if(!r.ok)throw Error(p.error);if(seq!==request)return;if((readingJournal()||requestedTrade)&&p.pages>1){
  for(let next=2;next<=p.pages;next++){
   if(!readingJournal()&&p.entries.some(x=>x.id===requestedTrade))break;
   const params=query();params.set('page',next);const extra=await fetch('/api/trade-journal?'+params),part=await extra.json();
   if(!extra.ok)throw Error(part.error);if(seq!==request)return;if(readingJournal())p.entries.push(...part.entries);else if(part.entries.some(x=>x.id===requestedTrade))p=part;
  }
 }
 packet=p;page=p.page;
 if(cal){if(calendar?.entry.day===cal.entry.day&&(notesDirty||notesSaving||cal.entry.version<calendar.entry.version))cal=calendar;calendar=cal;renderCalendar();}
 const q=isCalendar()?'day='+calendarDay+'&sort='+sortOrder+(window.reviewDashboard?.query()||''):query().toString();history.replaceState(null,'',location.pathname+(q?'?'+q:''));updateLinks();render();if(isCalendar())window.journalBroker?.loadDay(calendarDay);window.journalCoach?.load(isCalendar()?calendarDay:null);if(requestedTrade){const target=packet.entries.find(x=>x.id===requestedTrade);if(target){requestedTrade=null;openEditor(target)}}
 }catch(e){if(seq===request){$('loadError').textContent='加载失败：'+e.message;$('loadError').hidden=false}}}
const dayFields=['summary','lesson','bodyNotes'];
function notesStatus(){for(const id of ['saveStatus','saveStatusBottom'])$(id).textContent=notesError?'未保存：'+notesError:notesSaving?'正在保存…':notesDirty?'等待保存…':calendar?.entry.version?'已保存':''}
// Serialize saves and retain edits typed while a request is in flight.
async function saveDayNotes(){
 clearTimeout(notesTimer);
 if(notesFlight)return notesFlight;
 if(!calendar||!notesDirty)return true;
 notesFlight=(async()=>{
  notesSaving=true;notesError='';notesStatus();
  try{
   while(notesDirty){
    const revision=notesRevision;
    const body={day:calendarDay,version:calendar.entry.version,summary:$('summary').value,lesson:$('lesson').value,body_notes:$('bodyNotes').value};
    const r=await fetch('/api/review-calendar',{method:'POST',headers:{'Content-Type':'application/json','X-Coach-Token':document.querySelector('meta[name=coach-token]').content},body:JSON.stringify(body)}),p=await r.json();
    if(!r.ok)throw Error(p.error||'自动保存失败');
    calendar=p;notesDirty=notesRevision!==revision;
    if(typeof window!=='undefined')window.journalCoach?.changed();
   }
   return true;
  }catch(e){notesError=e.message;return false}
  finally{notesSaving=false;notesStatus()}
 })();
 try{return await notesFlight}finally{notesFlight=null}
}
function renderCalendar(){
 $('dayTitle').textContent=calendarDay;
 if(!notesDirty){$('summary').value=calendar.entry.summary;$('lesson').value=calendar.entry.lesson;$('bodyNotes').value=calendar.entry.body_notes||'';}
 window.reviewDashboard.update(calendar,calendarDay,selectDay);notesStatus();
}
async function selectDay(day,scroll=false){if(!(await saveDayNotes()))return;for(const id of dayFields)$(id).disabled=true;calendarDay=day;page=1;try{await load()}finally{for(const id of dayFields)$(id).disabled=false}if(scroll&&$('loadError').hidden)$('dayNotes').scrollIntoView({behavior:'smooth',block:'start'})}
function shiftMonth(step){if(!calendar)return;const [y,m]=calendar.month.split('-').map(Number),d=new Date(y,m-1+step,1);selectDay(d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')+'-01')}
$('prevMonth').onclick=()=>shiftMonth(-1);$('nextMonth').onclick=()=>shiftMonth(1);$('today').onclick=()=>{if(calendar)selectDay(calendar.today)};
for(const id of dayFields){
 $(id).oninput=()=>{notesDirty=true;notesRevision++;notesError='';notesStatus();clearTimeout(notesTimer);notesTimer=setTimeout(saveDayNotes,700)};
 $(id).addEventListener('blur',()=>saveDayNotes());
}
addEventListener('online',()=>saveDayNotes());
document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='hidden')saveDayNotes()});
// Finish the pending save before following an in-app navigation link.
document.addEventListener('click',async e=>{
 const a=e.target.closest('a[href]');
 if(!a||e.defaultPrevented||e.button!==0||e.metaKey||e.ctrlKey||e.shiftKey||e.altKey||a.target||a.hasAttribute('download')||(!notesDirty&&!notesSaving))return;
 const url=new URL(a.href,location.href);if(url.origin!==location.origin||url.hash&&url.pathname===location.pathname&&url.search===location.search)return;
 e.preventDefault();if(await saveDayNotes())location.assign(url.href);
});
function badges(r){
 const box=node('div','','badges');
 if(r.in_system!=null)box.append(node('span',r.in_system?'符合系统':'不符合系统','badge '+(r.in_system?'yes':'no')));box.append(node('span',r.profitable==null?'待补成交':r.profitable==='not_taken'?'没做':r.profitable==='breakeven'?(r.exit_kind==='mixed'?'盈亏相抵':'保本损'):r.profitable?'盈利':'未盈利','badge '+(r.profitable==null?'pending':r.profitable==='not_taken'?'not-taken':r.profitable==='breakeven'?'breakeven':r.profitable?'yes':'loss')));return box}
function render(){const stats=isStats();$('calendarSection').hidden=!isCalendar();$('dayNotes').hidden=!isCalendar();$('postMarket').hidden=!isCalendar();$('tradeStageTitle').hidden=!isCalendar()||readingJournal();$('premarketEditor').hidden=readingJournal();$('postMarket').hidden=!isCalendar()||readingJournal();$('saveStatus').hidden=readingJournal();$('addTrade').hidden=readingJournal();$('entries').hidden=readingJournal();$('pagination').hidden=readingJournal();$('journalReadView').hidden=!readingJournal();$('editMode').setAttribute('aria-pressed',String(journalMode==='edit'));$('readMode').setAttribute('aria-pressed',String(journalMode==='read'));$('filters').hidden=isCalendar();$('browse').hidden=stats;$('statistics').hidden=!stats;$('resultCount').textContent=packet.total+' 笔 · '+packet.stats.days+' 天';if(stats)renderStats();else renderList()}
for(const [id,mode] of [['sortTime','time'],['sortGrade','grade']])$(id).onclick=()=>{if(sortOrder===mode)return;sortOrder=mode;page=1;try{localStorage.setItem('journal-sort',mode)}catch{}load()};
function renderList(){for(const [id,mode] of [['sortTime','time'],['sortGrade','grade']])$(id).setAttribute('aria-pressed',String(packet.sort===mode));if(readingJournal()){renderJournalRead();return}const root=$('entries');root.replaceChildren();let day='',grid=null;for(const r of packet.entries){if(r.day!==day){day=r.day;const h=node('div','','day-heading');h.append(node('h2',day),node('span',packet.stats.daily.find(d=>d.day===day).count+' 笔 · '+(packet.sort==='time'?'时间从早到晚':'评级 A+ → C')));
  const add=node('button','＋ 记录');
  add.onclick=()=>openEditor(null,r.day);
  h.append(add);
 root.append(h);grid=node('div','','trade-grid');root.append(grid)}const card=node('button','','trade-card');card.type='button';card.setAttribute('aria-label','查看交易：'+r.day+' · '+tradeLabel(r)+' · '+r.grade);const cover=node('div','','cover');if(r.images.length){const img=node('img');img.src=imageUrl(r.images[0]);img.alt=r.images[0].caption||tradeLabel(r);img.loading='lazy';cover.append(img,node('span',r.images.length+' 张图片','photo-count'))}else cover.append(node('span',r.symbol||'JOURNAL','placeholder'));const body=node('div','','card-body'),meta=node('div','','card-meta');meta.append(node('span',tradeLabel(r)),node('span',r.grade||'待评级','grade-badge'));body.append(meta,badges(r));
  body.append(profitSummary(r,true));
  const mindset=[...(r.entry_emotions||[]),r.custom_emotion,r.entry_confidence].filter(Boolean);
  if(mindset.length)body.append(node('p',mindset.join(' · '),'card-mindset'));
 if(r.notes)body.append(node('p',r.notes,'snippet'));
 card.append(cover,body);card.onclick=()=>openDetail(r);grid.append(card)}if(!packet.entries.length){const empty=node('div','','empty');empty.append(node('h2','还没有交易记录'));
  const add=node('button','＋ 记录一笔交易','primary');
  add.onclick=()=>openEditor();
  empty.append(add);
 root.append(empty)}const pagination=$('pagination');pagination.replaceChildren();if(packet.pages>1){const prev=node('button','上一页'),next=node('button','下一页');prev.disabled=page===1;next.disabled=page===packet.pages;prev.onclick=()=>{page--;load()};next.onclick=()=>{page++;load()};pagination.append(prev,node('span',page+' / '+packet.pages),next)}}
function profitLabels(r){
 if(r.profitable==='not_taken')return [];
 const peak=r.max_profit_r,final=r.realized_r,labels=window.journalBroker?.labels(r)||[];
 const fmt=n=>Number(n.toFixed(4));
 if(peak!=null)labels.push('最大浮盈 '+fmt(peak)+'R');
 if(final!=null)labels.push('最终落袋 '+(final>0?'+':'')+fmt(final)+'R');
 if(peak!=null&&final!=null)labels.push('峰值回吐 '+fmt(peak-final)+'R');
 if(r.be_return==='whole')labels.push('整单回到 BE');
 if(r.be_return==='runner')labels.push('runner 回到 BE');
 if(r.be_return&&typeof r.be_target_hit==='boolean')labels.push(r.be_target_hit?'BE 后到达原目标':'BE 后未到原目标');
 return labels;
}
function profitSummary(r,compact=false){
 const root=node('div','','trade-result-summary'+(compact?' compact':''));
 if(r.profitable==='not_taken'){root.hidden=true;return root;}
 const number=n=>typeof n==='number'&&Number.isFinite(n),money=n=>(n<0?'−':n>0?'+':'')+'$'+Math.abs(n).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}),rr=n=>(n>0?'+':n<0?'−':'')+Math.abs(n).toLocaleString('en-US',{maximumFractionDigits:2})+'R';
 const pnl=r.broker?.status==='linked'?r.broker.pnl:null,final=r.realized_r,peak=r.max_profit_r;
 const loss=r.profitable!=='breakeven'&&(number(final)?final<0:number(pnl)?pnl<0:r.profitable===false);
 const metrics=node('div','','trade-result-metrics');
 const metric=(label,value,tone)=>{const cell=node('div','','trade-result-metric');cell.append(node('span',label,'trade-metric-label'),node('strong',value,'trade-metric-value'+(tone?' '+tone:'')));metrics.append(cell);return cell;};
 if(number(pnl))metric(r.broker.basis==='net'?'净盈亏':'毛盈亏',money(pnl),pnl>0?'gain':pnl<0?'loss':'');
 metric('最终结果',number(final)?rr(final):'待补齐',number(final)?final>0?'gain':final<0?'loss':'':'muted');
 const plannedTP=r.planned_tp||r.exit_tag==='tp';
 const estimate=!plannedTP&&r.mfe_auto?r.mfe:null;
 if(!plannedTP){
 const peakCell=metric((loss?'亏损前最大浮盈':'最大浮盈')+(estimate?' · 估算':''),number(peak)?rr(peak):estimate?money(estimate.amount):'待补记',number(peak)||estimate?'':'muted');
 if(estimate&&number(peak))peakCell.append(node('span',money(estimate.amount),'trade-metric-label'));
 if(!compact&&!estimate){const edit=node('button',number(peak)?'修改':'记录浮盈','peak-edit');edit.type='button';edit.onclick=()=>{if($('detail').open)$('detail').close();openEditor(r);const input=$(r.max_profit_price!=null?'maxProfitPrice':'maxProfitR');input.focus();input.scrollIntoView({block:'center',behavior:'smooth'});};peakCell.append(edit);}
 }
 root.append(metrics);
 if(compact)return root;
 const followup=node('div','','trade-result-followup');
 if(!plannedTP&&number(peak)&&number(final))followup.append(node('span','峰值到离场 '+Math.max(0,peak-final).toLocaleString('en-US',{maximumFractionDigits:2})+'R'));
 if(estimate){
  const time=estimate.peak_ms?new Date(estimate.peak_ms).toLocaleTimeString('en-GB',{timeZone:'America/New_York',hourCycle:'h23'})+' ET':'';
  if(time)followup.append(node('span',time+' · '+estimate.price));
  if(estimate.upper>estimate.amount)followup.append(node('span','成交秒内可能高至 '+money(estimate.upper)));
  if(estimate.missing)followup.append(node('span',estimate.missing+' 秒无行情'));
 }
 const autoExit=!r.be_return&&r.broker?.status==='linked'?window.journalBroker?.autoExitLabel?.(r.broker.trades,pnl):'';
 const exitLabel=({tp:'按计划 TP',sl:'止损',be:'保本',other:'其他离场'})[r.exit_tag]||autoExit||(!r.be_return&&r.mfe?.stopped?'止损单成交':'');
 if(exitLabel&&!(r.exit_tag==='be'&&r.be_return==='whole'))followup.append(node('span',exitLabel));
 if(r.be_return)followup.append(node('span',r.be_return==='runner'?'Runner 回到 BE':'整单回到 BE'));
 if(r.be_return&&typeof r.be_target_hit==='boolean')followup.append(node('span',r.be_target_hit?'BE 后到达目标':'BE 后未到目标'));
 if(followup.children.length)root.append(followup);
 const rows=[];
 if(number(r.initial_stop))rows.push(['初始止损价',r.initial_stop.toLocaleString('en-US',{maximumFractionDigits:4})]);
 if(number(r.initial_risk))rows.push(['初始风险',money(r.initial_risk).replace(/^\+/, '')]);
 const maximum=r.execution?.max_actual_risk;
 if(number(maximum)&&(!number(r.initial_risk)||Math.abs(maximum-r.initial_risk)>.005))rows.push(['最大实际风险',money(maximum).replace(/^\+/, '')]);
 if(r.execution?.state!=='closed'&&number(r.execution?.actual_risk))rows.push(['当前实际风险',money(r.execution.actual_risk).replace(/^\+/, '')]);
 if(rows.length||number(r.r_basis_amount)){
  const detail=node('details','','trade-risk-details'),summary=node('summary');summary.append(node('span','风险明细'));
  if(number(r.r_basis_amount))summary.append(node('span','1R = '+money(r.r_basis_amount).replace(/^\+/, ''),'risk-unit'));
  detail.append(summary);const list=node('dl');for(const [key,value]of rows)list.append(node('dt',key),node('dd',value));detail.append(list);root.append(detail);
 }
 if(r.broker?.risk_error||r.broker?.peak_error)root.append(node('p',[r.broker.risk_error,r.broker.peak_error].filter(Boolean).join('；'),'scope'));
 return root;
}
function updateProfitPreview(){
 const broker=window.journalBroker?.preview();
 const notTaken=$('notTaken').checked;
 const plannedTP=($('exitTag')?.value==='tp'||broker?.plannedTP);
 const final=$('realizedR').value,peak=plannedTP?'':$('maxProfitR').value||broker?.autoPeakR?.toString()||'';
 const legacy=draft?.realized_r==null&&draft?.profitable!=='not_taken'?draft?.profitable:null;
 let outcome=typeof legacy==='boolean'?(legacy?'yes':'no'):legacy==='breakeven'?legacy:'';
 if(notTaken)outcome='not_taken';
 else if(final!==''&&Number.isFinite(Number(final)))outcome=Number(final)>0?'yes':Number(final)<0?'no':'breakeven';
 if(broker)outcome=broker.outcome;
 else if(!notTaken&&$('exitTag')?.value==='be')outcome='breakeven';
 const wholeBE=outcome==='breakeven'&&(!broker?.exitKind||broker.exitKind==='be');
 $('profitOutcome').value=outcome;
 const result=$('tradeResult');
 result.textContent=({yes:'盈利',no:'亏损',breakeven:broker?.exitKind==='mixed'?'盈亏相抵':'保本损',not_taken:'没做'})[outcome]||'待补成交';
 const correction=$('exitTag');
 if(correction){
  correction.hidden=notTaken;
  const kind=correction.value||broker?.exitKind;
  const suffix=({tp:'TP',sl:'SL',likely_sl:'推测止损'})[kind];
  if(!correction.hidden&&suffix)result.textContent+=' · '+suffix;
 }
 result.dataset.outcome=outcome;
 $('realizedR').required=false;
 $('peakFieldLabel').textContent=outcome==='no'?'亏损前最大浮盈 R':'最大浮盈 R';
 $('maxProfitR').placeholder=outcome==='no'?'没浮盈填 0；有浮盈填最高 R':'例如 3.5';
 if(broker?.autoPeak)$('maxProfitR').placeholder=broker.autoPeakR!=null?'自动 '+broker.autoPeak:'输入 R 倍数';
 $('peakMissing').hidden=!!plannedTP||!!broker?.autoPeak||notTaken||outcome!=='no'||peak!=='';
 $('maxProfitR').dataset.missing=String(!plannedTP&&!broker?.autoPeak&&!notTaken&&outcome==='no'&&peak==='');
 $('profitFields').hidden=notTaken;
 $('runnerBeField').hidden=!!plannedTP||wholeBE;
 $('beReturn').value=notTaken||plannedTP?'':wholeBE?'whole':$('runnerBe').checked?'runner':'';
 $('beTargetField').hidden=!$('beReturn').value;
 $('resultHint').textContent=notTaken?'仅记录 setup，不计入实做统计。':final!==''?'根据最终落袋 R 自动判断。':outcome?'已保留原记录结果；填写最终落袋 R 后自动更新。':'可先保存入场记录，成交后自动补齐结果。';
 result.hidden=false;
 if(broker)$('resultHint').textContent=broker.hint;
 $('profitPreview').textContent=peak!==''&&final!==''&&Number.isFinite(Number(peak))&&Number.isFinite(Number(final))?'峰值回吐 '+Number((Number(peak)-Number(final)).toFixed(4))+'R':'';
}
for(const id of ['maxProfitR','realizedR'])$(id).addEventListener('input',updateProfitPreview);
$('runnerBe').addEventListener('change',updateProfitPreview);
$('notTaken').addEventListener('change',()=>{
 if($('notTaken').checked){$('maxProfitR').value='';$('realizedR').value='';$('runnerBe').checked=false;$('beTargetHit').value=''}
 updateProfitPreview();
});
function renderJournalRead(){
 const root=$('journalReadView');root.replaceChildren();
 const section=(title)=>{const block=node('section','','journal-read-section');block.append(node('h2',title));root.append(block);return block};
 const daily=calendar.entry;
 if(daily.body_notes){const pre=section('盘前 · 今天的我');pre.append(node('p',daily.body_notes,'notes'))}
 const trades=section('每笔交易');
 if(!packet.entries.length)trades.append(node('p','当天还没有交易记录。','scope'));
 for(const [index,r] of packet.entries.entries()){
  const block=node('section','','journal-read-trade'),head=node('header','','journal-read-trade-head');
  head.append(node('h3',`第 ${index+1} 笔 · ${tradeLabel(r)}`),node('span',r.grade||'待评级','grade-badge'));
  block.append(head,badges(r));block.append(profitSummary(r));
  const feelings=[...(r.entry_emotions||[]),r.custom_emotion,r.entry_confidence].filter(Boolean);
  if(feelings.length){const mindset=node('div','','journal-read-mindset');
   if(feelings.length)mindset.append(node('p',feelings.join(' · '),'notes'));
   block.append(mindset);
  }
  if(r.notes)block.append(node('p',r.notes,'notes'));
  for(const [i,f] of r.images.entries()){
   const figure=node('figure'),img=node('img');img.src=imageUrl(f);img.alt=f.caption||'交易图片 '+(i+1);img.loading='lazy';img.tabIndex=0;img.setAttribute('role','button');img.setAttribute('aria-label','放大交易图片 '+(i+1));img.onclick=()=>zoom(f);img.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();zoom(f)}};
   figure.append(img);if(f.caption)figure.append(node('figcaption',f.caption));block.append(figure);
  }
  trades.append(block);
 }
 if(daily.summary||daily.lesson){const post=section('盘后 · 回顾与收获');
  for(const [key,label] of [['summary','当日行情总结'],['lesson','深刻教训']])if(daily[key])post.append(node('h3',label),node('p',daily[key],'notes'));
 }
}
for(const [id,mode] of [['editMode','edit'],['readMode','read']])$(id).onclick=async()=>{
 if(journalMode===mode||!(await saveDayNotes()))return;
 journalMode=mode;page=1;try{localStorage.setItem('journal-mode',mode)}catch{}await load();
};
function goToRecords(extra){for(const [k,v] of Object.entries(extra))$(k).value=v;page=1;location.href='/review-calendar/trades?'+query()}
$('mfeBasis').onchange=()=>{if($('mfeBasis').reportValidity())load()};
function renderThresholds(report){
 if(!report)return;
 const grid=$('mfeLevels');grid.replaceChildren();
 for(const name of ['曾达到','交易数','回到 BE',report.estimated_stops?'止损（含推测）':'止损','其他亏损','BE + 止损占比'])grid.append(node('span',name));
 for(const g of report.levels){
  const percentage=g.reached?Math.round(100*(g.be+g.sl)/g.reached)+'%':'—';
  for(const value of [g.r+'R',g.reached,g.be])grid.append(node('b',String(value)));
  const stops=node('b',String(g.sl));
  if(g.estimated_sl)stops.append(node('small',' 含 '+g.estimated_sl+' 推测'));
  grid.append(stops,node('b',String(g.other_loss)),node('b',percentage));
 }
 const parts=[report.measured+' 笔可统计'];
 if(report.estimated_stops)parts.push('缺少订单类型的亏损按推测止损统计');
 if(report.using_default)parts.push(report.using_default+' 笔按参考风险换算');
 if(report.unscaled)parts.push(report.unscaled+' 笔缺风险金额');
 if(report.missing)parts.push(report.missing+' 笔未取得峰值');
 $('mfeScope').textContent=parts.join(' · ')+'。各档累计，成交秒内未确认的峰值不计入。';
}
function renderStats(){const s=packet.stats;
 renderThresholds(packet.thresholds);
 const profit=s.profit||{},fmt=n=>n==null?'—':n+'R';
 $('profitScope').textContent=(profit.recorded||0)+' 笔记录了最大浮盈 · '+(profit.paired||0)+' 笔同时记录了最终结果';
 $('profitMetrics').replaceChildren();
 for(const [label,value] of [['平均最大浮盈',profit.average_peak],['平均最终落袋',profit.average_realized],['平均峰值回吐',profit.average_giveback]]){
  const item=node('div','','metric');item.append(node('span',label),node('strong',fmt(value)));$('profitMetrics').append(item);
 }
 $('profitBeFollowup').replaceChildren();
 for(const row of profit.be_followup||[]){
  const line=node('p');line.append(node('strong',row.kind==='whole'?'整单 BE 后':'runner BE 后'),node('span',`到达原目标 ${row.reached} / ${row.observed} 笔 · ${percent(row.reached,row.observed)}`));$('profitBeFollowup').append(line);
 }
 $('profitBeFollowup').append(node('p','仅统计已填写后续结果的记录；未记录不算“否”。','scope'));
 $('profitBeCounts').textContent='整单回到 BE：'+(profit.whole_be||0)+' 笔 · runner 回到 BE：'+(profit.runner_be||0)+' 笔';
$('metrics').replaceChildren();for(const [name,value] of [['记录数',s.count],['已完成',s.executed],['待补成交',s.pending||0],['没做',s.not_taken],['系统执行率',percent(s.in_system,s.assessed??s.executed)],['盈利占比',percent(s.wins,s.executed)],['记录天数',s.days]]){const item=node('div','','metric');item.append(node('span',name),node('strong',String(value)));$('metrics').append(item)}$('quadrants').replaceChildren();for(const r of s.quadrants){const b=node('button','','quadrant');b.dataset.system=String(r.in_system);b.append(node('span',label(r)),node('strong',String(r.count)),node('small','占全部记录 '+percent(r.count,s.count)));b.onclick=()=>goToRecords({in_system:r.in_system?'yes':'no',profitable:typeof r.profitable==='string'?r.profitable:r.profitable?'yes':'no'});$('quadrants').append(b)}$('gradeBars').replaceChildren();for(const g of s.grades){const row=node('div','','grade-row'),body=node('div'),caption=node('div','','bar-caption'),track=node('div','','bar-track'),fill=node('div','','bar-fill');caption.append(node('span',g.count+' 条 · 保本损 '+g.breakeven+' · 没做 '+g.not_taken),node('span','盈利 '+percent(g.wins,g.executed)+' · 系统内 '+percent(g.in_system,g.assessed??g.executed)));fill.style.width=(s.count?g.count/s.count*100:0)+'%';track.append(fill);body.append(caption,track);row.append(node('span',g.grade,'grade-label'),body);$('gradeBars').append(row)}const daily=$('dailyStats');daily.replaceChildren();const h=node('div','','daily-row head');for(const t of ['日期','实做 / 没做','系统内','盈利'])h.append(node('span',t));daily.append(h);let shown=0;function appendDays(){for(const d of s.daily.slice(shown,shown+14)){const row=node('div','','daily-row'),a=node('a',d.day);const q=query();q.set('start',d.day);q.set('end',d.day);q.delete('page');a.href='/review-calendar?day='+d.day;row.append(a,node('span',d.executed+' / '+d.not_taken),node('span',percent(d.in_system,d.assessed??d.executed)),node('span',percent(d.wins,d.executed)));daily.append(row)}shown+=14;if(shown<s.daily.length){const more=node('button','显示更多日期','daily-more');more.onclick=()=>{more.remove();appendDays()};daily.append(more)}}appendDays();if(!s.count)daily.append(node('p','保存交易后，这里会显示每日统计。','scope'))}
function zoom(f){$('largeImage').src=imageUrl(f);$('largeImage').alt=f.caption||'交易图表';$('largeCaption').textContent=f.caption||'';$('lightbox').showModal()}
function openDetail(r){selected=r;const trace=r.execution;const riskEvents=(trace?.risk_history||[]).filter(e=>e.amount!=null).map(e=>({...e,kind:'实际风险',risk:true})); $('detailExecution').hidden=!trace;$('detailExecutionRows').replaceChildren(...[...(trace?.events||[]),...riskEvents].sort((a,b)=>a.time-b.time).map(e=>node('p',new Intl.DateTimeFormat('en-GB',{timeZone:'America/New_York',hourCycle:'h23',hour:'2-digit',minute:'2-digit',second:'2-digit'}).format(new Date(e.time))+' · '+e.kind+' · '+(e.risk?(e.amount==null?'待核对':'$'+e.amount.toFixed(2))+' · '+e.qty+' 手':e.qty+' 手 · '+e.price)))); $('detailTitle').textContent=tradeLabel(r);$('detailMeta').textContent=r.day;$('detailBadges').replaceChildren(...badges(r).children,node('span',r.grade||'待评级','grade-badge'));const mindset=$('detailMindset');mindset.replaceChildren();const feelings=[...(r.entry_emotions||[]),r.custom_emotion,r.entry_confidence].filter(Boolean);if(feelings.length)mindset.append(node('strong','开单状态 · '+feelings.join(' / ')));mindset.hidden=!feelings.length;$('detailProfit').replaceChildren(profitSummary(r));$('detailProfit').hidden=r.profitable==='not_taken';
 $('detailExecution').before($('detailProfit'));
 $('detailNotes').textContent=r.notes;$('detailNotes').hidden=!r.notes;$('detailImages').replaceChildren();for(const [i,f] of r.images.entries()){const figure=node('figure'),img=node('img');img.src=imageUrl(f);img.alt=f.caption||'交易图片 '+(i+1);img.tabIndex=0;img.onclick=()=>zoom(f);img.onkeydown=e=>{if(e.key==='Enter')zoom(f)};figure.append(img);if(f.caption)figure.append(node('figcaption',f.caption));$('detailImages').append(figure)}$('detail').showModal()}
const newId=()=>Array.from(crypto.getRandomValues(new Uint8Array(12)),b=>b.toString(16).padStart(2,'0')).join('');
function setStatus(){for(const id of ['saveTrade','cancelEdit','closeEditor','imageFiles','captureImage'])$(id).disabled=busy||reading||capturing;for(const input of $('entryForm').querySelectorAll('input,textarea,select'))input.disabled=busy||reading||capturing;$('captureLabel').textContent=capturing?'截图中…':'截图';$('editStatus').textContent=capturing?'请框选截图区域；Esc 取消':busy?'正在保存…':reading?'正在读取图片…':dirty?'有未保存的修改':'';$('imageCount').textContent=(draft?.images.length||0)+' / 12';window.journalBroker?.lock(busy||reading||capturing)}
function mark(){dirty=true;setStatus()}
// Native time pickers may render AM/PM regardless of the stored 24-hour value.
function normalizeEntryTime(value){
 const text=value.trim().normalize('NFKC');
 if(!text)return '';
 const match=/^([01]?[0-9]|2[0-3]):?([0-5][0-9])$/.exec(text);
 return match?match[1].padStart(2,'0')+':'+match[2]:null;
}
function validateEntryTime(event){
 const field=event.target;
 const time=normalizeEntryTime(field.value);
 field.setCustomValidity(time===null?'请使用 24 小时制，例如 14:30 或 1430':'');
 if(time!==null&&(event.type==='blur'||/^[0-9]{4}$/.test(field.value)))field.value=time;
}
$('entryTime').addEventListener('input',validateEntryTime);
$('entryTime').addEventListener('blur',validateEntryTime);
$('entryTime').addEventListener('focus',event=>event.target.select());
function openEditor(record=null,day=isCalendar()?calendarDay:todayNY()){
 if(!packet)return;
 window.journalBroker?.reset();
 draft=record?structuredClone(record):{id:newId(),version:0,day,time:day===todayNY()?new Intl.DateTimeFormat('en-GB',{timeZone:'America/New_York',hourCycle:'h23',hour:'2-digit',minute:'2-digit'}).format(new Date()):'',symbol:'NQ',notes:'',entry_emotions:[],entry_confidence:'',custom_emotion:'',in_system:null,profitable:null,grade:null,images:[]};$('entryForm').reset();$('entryTime').setCustomValidity('');$('entrySymbol').replaceChildren(...symbols.map(symbol=>new Option(symbol,symbol)));if(record&&!symbols.includes(record.symbol))$('entrySymbol').append(new Option(record.symbol||'未填写（原记录）',record.symbol));for(const [id,key] of [['entryDay','day'],['entryTime','time'],['entrySymbol','symbol'],['entryNotes','notes'],['entryConfidence','entry_confidence'],['customEmotion','custom_emotion'],['maxProfitR','max_profit_r'],['realizedR','realized_r']])$(id).value=key==='max_profit_r'&&draft.mfe_auto?'':draft[key]??'';for(const input of document.querySelectorAll('input[name=entryEmotion]'))input.checked=(draft.entry_emotions||[]).includes(input.value);for(const [name,key] of [['inSystem','in_system'],['rating','grade']]){const value=typeof draft[key]==='boolean'?(draft[key]?'yes':'no'):draft[key];for(const input of document.querySelectorAll(`input[name="${name}"]`))input.checked=input.value===value}$('notTaken').checked=draft.profitable==='not_taken';$('runnerBe').checked=draft.be_return==='runner';$('beTargetHit').value=typeof draft.be_target_hit==='boolean'?(draft.be_target_hit?'yes':'no'):'';updateProfitPreview();
 const original=draft.execution?.entry_grade;
 $('entryGrade').textContent=original?'开仓时 '+original:'';
 $('exitTag').value=draft.exit_tag||'';updateProfitPreview();
 $('saveTrade').textContent='保存交易';
 dirty=false;busy=false;reading=false;$('editorTitle').textContent=(record?.version?'编辑交易':'记录一笔交易');renderImages();setStatus();$('editor').showModal();window.journalBroker?.edit(draft,{preview:updateProfitPreview,mark});$('entryTime').focus()}
function closeEditor(){if(busy||reading||capturing)return;if(dirty&&!confirm('有未保存的修改，确定放弃吗？'))return;dirty=false;$('editor').close()}
function renderImages(){const root=$('imageEditor');root.replaceChildren();draft.images.forEach((f,i)=>{const card=node('div','','image-edit'),img=node('img');img.src=imageUrl(f);img.alt='图片 '+(i+1);img.onclick=()=>zoom(f);const toolbar=node('div','','image-tools');toolbar.append(node('span','图片 '+(i+1)));for(const [title,step] of [['前移',-1],['后移',1]]){const b=node('button',title);b.type='button';b.disabled=i+step<0||i+step>=draft.images.length;b.onclick=()=>{if(busy||reading||capturing)return;[draft.images[i],draft.images[i+step]]=[draft.images[i+step],draft.images[i]];mark();renderImages()};toolbar.append(b)}const remove=node('button','移除');remove.type='button';remove.onclick=()=>{if(busy||reading||capturing)return;draft.images.splice(i,1);mark();renderImages()};toolbar.append(remove);const caption=node('textarea');caption.rows=3;caption.maxLength=2000;caption.placeholder='解释这张图：观察到了什么，为什么入场／离场？';caption.setAttribute('aria-label','图片 '+(i+1)+' 说明');caption.value=f.caption||'';caption.oninput=()=>{f.caption=caption.value;mark()};card.append(img,toolbar,caption);root.append(card)});setStatus()}
async function addFiles(files){if(busy||reading||capturing||!files.length)return;if(draft.images.length+files.length>12){toast('每笔最多 12 张图片',true);return}if(files.some(f=>!/^image\/(png|jpeg|webp|gif)$/.test(f.type))){toast('支持 PNG、JPEG、WebP、GIF 图片',true);return}if(draft.images.filter(f=>f.data).reduce((n,f)=>n+f.size,0)+files.reduce((n,f)=>n+f.size,0)>8*1024*1024){toast('本次新增图片超过 8 MB，可先保存后再添加',true);return}reading=true;setStatus();try{const results=await Promise.all(files.map(f=>new Promise((resolve,reject)=>{const reader=new FileReader();reader.onerror=()=>reject(Error('读取图片失败'));reader.onload=()=>resolve({data:String(reader.result).split(',')[1],type:f.type,size:f.size,caption:''});reader.readAsDataURL(f)})));draft.images.push(...results);mark();renderImages()}catch(e){toast(e.message,true)}finally{reading=false;setStatus();$('imageFiles').value=''}}
async function captureImage(){
 if(busy||reading||capturing||!draft)return;
 if(draft.images.length>=12){toast('每笔最多 12 张图片',true);return}
 capturing=true;setStatus();
 try{
  const r=await fetch('/api/journal/screenshot',{method:'POST',headers:{'X-Coach-Token':document.querySelector('meta[name=coach-token]').content}}),p=await r.json();
  if(!r.ok)throw Error(p.error||'截图失败');
  if(p.cancelled){toast('已取消截图');return}
  const total=draft.images.filter(f=>f.data).reduce((n,f)=>n+f.size,0)+p.size;
  if(total>8*1024*1024)throw Error('新增图片合计超过 8 MB，请先保存当前交易再截图');
  draft.images.push({data:p.data,type:p.type,size:p.size,caption:''});mark();renderImages();
  toast('截图已添加，可填写图片说明');
 }catch(e){toast(e.message,true)}finally{capturing=false;setStatus()}
}
$('captureImage').onclick=captureImage;
function handleCaptureShortcut(e){
 if(e.defaultPrevented||e.isComposing||!e.metaKey||!e.shiftKey||e.ctrlKey||e.altKey||e.key.toLowerCase()!=='s')return;
 if(!$('editor').open||$('lightbox').open||$('captureImage').hidden)return;
 e.preventDefault();
 if(e.repeat||$('captureImage').disabled||busy||reading||capturing)return;
 captureImage();
}
document.addEventListener('keydown',handleCaptureShortcut);

fetch('/api/journal/screenshot').then(r=>r.ok?r.json():null).then(p=>{$('captureImage').hidden=!p?.available}).catch(()=>{});
async function post(body){const r=await fetch('/api/trade-journal',{method:'POST',headers:{'Content-Type':'application/json','X-Coach-Token':document.querySelector('meta[name=coach-token]').content},body:JSON.stringify(body)});const p=await r.json();if(!r.ok)throw Error(p.error||'保存失败');return p}
window.journalCoach?.init({save:saveDayNotes,toast});
window.journalImport?.init({save:saveDayNotes,refresh:load,toast});
$('entryForm').onsubmit=async e=>{e.preventDefault();if(busy||reading||capturing)return;const form=new FormData($('entryForm'));const body={...(window.journalBroker?.fields()||{}),id:draft.id,version:draft.version,day:$('entryDay').value,time:normalizeEntryTime($('entryTime').value),symbol:$('entrySymbol').value,notes:$('entryNotes').value,...({exit_tag:$('exitTag').value,entry_emotions:form.getAll('entryEmotion'),entry_confidence:$('entryConfidence').value,custom_emotion:$('customEmotion').value}),max_profit_r:$('maxProfitR').disabled?'':$('maxProfitR').value,realized_r:$('realizedR').value,be_return:$('beReturn').value,be_target_hit:$('beTargetHit').value===''?null:$('beTargetHit').value==='yes',in_system:form.get('inSystem')?form.get('inSystem')==='yes':null,profitable:['not_taken','breakeven'].includes(form.get('isProfit'))?form.get('isProfit'):form.get('isProfit')?form.get('isProfit')==='yes':null,grade:form.get('rating'),images:draft.images.map(f=>f.data?{data:f.data,caption:f.caption}:{name:f.name,caption:f.caption})};
 busy=true;setStatus();
 let saved=false;
 try{
  const {entry}=await post(body);
  saved=true;dirty=false;$('editor').close();selected=entry;
  if(isCalendar()&&calendarDay!==entry.day)await selectDay(entry.day);
  else await load();
  openDetail(entry);
  if($('loadError').hidden)toast('已保存');
  else toast('记录已保存，列表刷新失败，请刷新页面查看。',true);
 }catch(e){
  toast(saved?'记录已保存，页面更新失败，请刷新查看，无需重复提交。':e.message,true);
 }finally{busy=false;setStatus()}
};
$('deleteTrade').onclick=async()=>{if(busy||!selected)return;if(!confirm('删除这笔 Journal 记录？不会影响券商成交。'))return;busy=true;$('deleteTrade').disabled=true;try{const p=await post({action:'delete',id:selected.id,version:selected.version});$('detail').close();await load();toast('记录已删除',false,async()=>{try{await post({action:'restore',id:p.entry.id,version:p.entry.version});toast('已恢复记录');await load()}catch(e){toast(e.message,true)}})}catch(e){toast(e.message,true)}finally{busy=false;$('deleteTrade').disabled=false}};
async function downloadPdf(path,filename,button){
 const original=button.textContent;button.disabled=true;button.textContent='正在导出…';
 try{
  const response=await fetch(path);
  if(!response.ok){const p=await response.json();throw Error(p.error||'PDF 导出失败')}
  const blob=await response.blob(),url=URL.createObjectURL(blob),link=node('a');
  link.href=url;link.download=filename;
  document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),60000);
  toast('PDF 已生成，下载已开始');
 }catch(e){toast(e.message||'PDF 导出失败',true)}finally{button.disabled=false;button.textContent=original}
}
$('exportPdf').onclick=()=>{
 if(!selected)return;
 const entry=selected;
 return downloadPdf('/api/trade-journal/'+encodeURIComponent(entry.id)+'/pdf','trade-'+entry.day+'-'+(entry.time.replace(':','')||entry.id.slice(0,6))+'.pdf',$('exportPdf'));
};
$('exportDayPdf').onclick=async()=>{
 if(!calendar)return;
 if(!(await saveDayNotes())){toast('日记尚未保存，暂时无法导出 PDF',true);return}
 return downloadPdf('/api/review-calendar/'+calendarDay+'/pdf?sort='+sortOrder,'journal-'+calendarDay+'.pdf',$('exportDayPdf'));
};
$('editTrade').onclick=()=>{$('detail').close();openEditor(selected)};$('closeDetail').onclick=()=>$('detail').close();$('closeLightbox').onclick=()=>$('lightbox').close();$('closeEditor').onclick=closeEditor;$('cancelEdit').onclick=closeEditor;$('editor').addEventListener('cancel',e=>{e.preventDefault();closeEditor()});$('entryForm').addEventListener('input',mark);$('addTrade').onclick=()=>openEditor();window.journalBroker?.init({open:openEditor,detail:openDetail,preview:updateProfitPreview,mark,toast,refresh:load});$('imageFiles').onchange=()=>addFiles([...$('imageFiles').files]);
// Close only a genuine backdrop click; selecting or dragging content stays inside.
for(const [id,close] of [['detail',()=>$('detail').close()],['lightbox',()=>$('lightbox').close()],['editor',closeEditor]]){
 const dialog=$(id);let startedOutside=false;
 const outside=e=>{const r=dialog.getBoundingClientRect();return e.target===dialog&&(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)};
 dialog.addEventListener('pointerdown',e=>{startedOutside=outside(e)});
 dialog.addEventListener('click',e=>{if(startedOutside&&outside(e))close();startedOutside=false});
 dialog.addEventListener('pointercancel',()=>{startedOutside=false});
}
for(const name of ['dragenter','dragover'])$('dropZone').addEventListener(name,e=>{e.preventDefault();$('dropZone').classList.add('dragging')});$('dropZone').ondragleave=()=>$('dropZone').classList.remove('dragging');$('dropZone').ondrop=e=>{e.preventDefault();$('dropZone').classList.remove('dragging');addFiles([...e.dataTransfer.files])};$('editor').onpaste=e=>{const files=[...e.clipboardData.items].filter(i=>i.type.startsWith('image/')).map(i=>i.getAsFile()).filter(Boolean);if(files.length){e.preventDefault();addFiles(files)}};
$('filters').onsubmit=e=>{e.preventDefault();page=1;load()};$('clearFilters').onclick=()=>{clearJournalFilters();load()};addEventListener('beforeunload',e=>{if(dirty||busy||reading||capturing||notesDirty||notesSaving){e.preventDefault();e.returnValue=''}});
window.addEventListener('focus',()=>{if(!dirty&&!busy&&!notesDirty&&!document.querySelector('dialog[open]'))load()});
const params=new URLSearchParams(location.search);for(const key of keys)$(key).value=isCalendar()?'':params.get(key)||'';page=Number(params.get('page'))||1;load();
})();
