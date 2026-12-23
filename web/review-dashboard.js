(()=>{'use strict';
const $=id=>document.getElementById(id),node=(tag,text='',cls='')=>{const e=document.createElement(tag);e.textContent=text;e.className=cls;return e};
const params=new URLSearchParams(location.search);let unit=params.get('unit'),basis=params.get('basis')||'gross',mode='cumulative',cal=null,selected='',select=null,packet=null,epoch=0;
try{unit=unit||localStorage.getItem('review-unit')}catch{}unit=unit==='r'?'r':'usd';basis=basis==='net'?'net':'gross';
const num=(v,d=2)=>v==null?'—':Number(v).toLocaleString('en-US',{maximumFractionDigits:d});
const amount=(v,sign=true)=>v==null?'—':(v<0?'−':v>0&&sign?'+':'')+(unit==='usd'?'$':'')+num(Math.abs(v))+(unit==='r'?'R':'');
const calendarAmount=v=>unit==='usd'&&v!=null?(v<0?'−':v>0?'+':'')+'$'+num(Math.abs(v),0):amount(v);
const tone=v=>v==null?'':v>0?' gain':v<0?' loss':' flat';
const source=()=>unit==='r'?'Journal · 已填写 R':'券商成交 · '+(basis==='net'?'扣费后':'未扣费');
function syncControls(){
 $('unitR').setAttribute('aria-pressed',String(unit==='r'));$('unitUsd').setAttribute('aria-pressed',String(unit==='usd'));
 $('dashboardBasis').hidden=unit==='r';$('dashboardBasis').value=basis;
 $('equityCumulative').setAttribute('aria-pressed',String(mode==='cumulative'));$('equityDaily').setAttribute('aria-pressed',String(mode==='daily'));
 $('dashboardSource').textContent=source();$('equityUnit').textContent=unit==='r'?'交易结果 · R':(basis==='net'?'净收益':'交易盈亏')+' · USD';
 if(cal)$('dashboardMonth').value=cal.month;
 const url=new URL(location.href);url.searchParams.set('unit',unit);url.searchParams.set('basis',basis);history.replaceState(null,'',url.href);
}
const total=rows=>{const priced=rows.filter(d=>d.value!=null);return priced.length?Number(priced.reduce((n,d)=>n+d.value,0).toFixed(4)):null};
function summaryCards(){
 const s=packet?.summary||{},root=$('dashboardMetrics');root.replaceChildren();
 const specs=[['累计'+(unit==='r'?'收益':basis==='net'?'净盈亏':'交易盈亏'),amount(s.value)+(s.missing&&s.value!=null?'*':''),s.recorded?`${s.recorded} 笔`:'暂无结果',s.value],['胜率',s.win_rate==null?'—':num(s.win_rate,1)+'%',s.recorded?`${s.wins} 胜 / ${s.losses} 负 / ${s.flat} 平`:'—'],['盈亏比',s.payoff==null?'—':num(s.payoff)+' : 1','平均盈利 / 平均亏损'],['盈利因子',s.no_losses?'∞':num(s.profit_factor),'总盈利 / 总亏损']];
 for(const [label,value,caption,v] of specs){const card=node('article','','dashboard-metric');card.append(node('span',label),node('strong',value,tone(v)),node('small',caption));if(s.missing)card.title=`仅统计 ${s.recorded} 笔已有数值的交易，另 ${s.missing} 笔未计入`;root.append(card)}
}
function calendar(){
 const [y,m]=cal.month.split('-').map(Number),last=new Date(y,m,0).getDate(),first=new Date(y,m-1,1),start=new Date(y,m-1,1-(first.getDay()+6)%7),days=new Map((packet?.daily||[]).map(d=>[d.day,d])),journalDays=new Map(cal.calendar_days.map(d=>[d.day,d]));
 const grid=$('dayGrid');grid.replaceChildren();let cursor=new Date(start);
 while(cursor.getFullYear()<y||cursor.getMonth()<m-1||cursor.getDate()<=last&&cursor.getMonth()===m-1){
  const week=[];let inMonth=false;
  for(let i=0;i<7;i++){
   const date=new Date(cursor);date.setDate(date.getDate()+i);
   const day=`${date.getFullYear()}-${String(date.getMonth()+1).padStart(2,'0')}-${String(date.getDate()).padStart(2,'0')}`;
   const inside=date.getFullYear()===y&&date.getMonth()===m-1;
   if(inside){inMonth=true;if(days.has(day))week.push(days.get(day))}
   if(i>4)continue;
   if(!inside){grid.append(node('div','','empty-cell'));continue}
   const d=days.get(day),j=journalDays.get(day),missing=d?.missing||0;
   const b=node('button','','day-cell'+tone(d?.value)+(day===cal.today?' is-today':''));b.type='button';b.setAttribute('aria-pressed',String(day===selected));
   const value=calendarAmount(d?.value)+(missing&&d?.value!=null?'*':'');
   b.title=`${day} · ${source()} · ${amount(d?.value)}`+(missing?` · ${missing} 笔未计入`:'');b.setAttribute('aria-label',b.title);
   b.append(node('span',String(date.getDate()).padStart(2,'0'),'day-number'),node('span',value,'day-result'));
   const footer=node('div','','day-grades');
   if(unit==='usd'&&d?.count)footer.append(node('span',d.count+' 笔','day-trade-count'));
   for(const grade of ['A+','A','B','C'])if(j?.grades?.[grade])footer.append(node('span',grade+' ×'+j.grades[grade],'day-grade'));
   b.append(footer);b.onclick=()=>select(day,true);grid.append(b);
  }
  if(inMonth){const value=total(week),missing=week.reduce((n,d)=>n+d.missing,0),count=week.reduce((n,d)=>n+d.count,0),w=node('div','','week-total'+tone(value));w.title='本周 '+amount(value)+(missing?` · ${missing} 笔未计入`:'');w.append(node('strong',calendarAmount(value)+(missing&&value!=null?'*':'')),node('small',count?count+' 笔':''));grid.append(w)}
  cursor.setDate(cursor.getDate()+7);if(cursor.getFullYear()>y||cursor.getMonth()>m-1)break;
 }
 $('monthTitle').textContent=y+'年 '+m+'月';
 const s=packet?.summary;$('monthCount').textContent=s?.missing?`* ${s.missing} 笔未填写${unit==='r'?' R':'当前口径金额'}`:source();
}
function chart(){
 const root=$('equityChart');root.replaceChildren();$('equityFocus').textContent='';const rows=(packet?.daily||[]).filter(d=>d.value!=null);
 $('equityCoverage').textContent=packet?.summary.recorded?packet.summary.recorded+' 笔 · '+rows.length+' 天':'';
 if(!rows.length){root.append(node('p',unit==='r'?'填写最终落袋 R 后显示收益曲线':'本月暂无已导入成交','dashboard-empty'));return}
 const ns='http://www.w3.org/2000/svg',svg=(tag,attrs={},text)=>{const e=document.createElementNS(ns,tag);for(const [k,v]of Object.entries(attrs))e.setAttribute(k,v);if(text!=null)e.textContent=text;return e};
 const figure=svg('svg',{viewBox:'0 0 600 550',role:'img','aria-label':mode==='cumulative'?'累计收益曲线':'每日盈亏'});let sum=0;
 const points=mode==='cumulative'?[{day:null,value:0},...rows.map(d=>({day:d.day,value:sum+=d.value}))]:rows.map(d=>({day:d.day,value:d.value}));
 const min=Math.min(0,...points.map(d=>d.value)),max=Math.max(0,...points.map(d=>d.value)),span=max-min||1;
 const low=min-span*.08,high=max+span*.08,x=i=>74+(points.length===1?.5:i/(points.length-1))*500,y=v=>502-(v-low)/(high-low)*474;
 for(let i=0;i<=4;i++){const v=min+(max-min)*i/4;if(max===min&&i>0)continue;figure.append(svg('line',{x1:74,x2:574,y1:y(v),y2:y(v),class:'gridline'}),svg('text',{x:65,y:y(v)+4,'text-anchor':'end',class:'axis'},amount(v,false)))}
 if(mode==='cumulative')figure.append(svg('polyline',{points:points.map((p,i)=>`${x(i)},${y(p.value)}`).join(' '),fill:'none',stroke:'#007f70','stroke-width':3,'stroke-linejoin':'round'}));
 const focus=(p)=>{$('equityFocus').textContent=p.day+' · '+amount(p.value)};
 points.forEach((p,i)=>{if(!p.day)return;const dot=mode==='daily'?svg('rect',{x:x(i)-Math.min(12,190/points.length),y:Math.min(y(p.value),y(0)),width:Math.min(24,380/points.length),height:Math.max(2,Math.abs(y(p.value)-y(0))),rx:2,fill:p.value<0?'#c27b68':'#529c87'}):svg('circle',{cx:x(i),cy:y(p.value),r:5,fill:'#007f70'});dot.setAttribute('tabindex','0');dot.setAttribute('role','button');dot.setAttribute('aria-label',p.day+' · '+amount(p.value)+' · 查看日记');dot.append(svg('title',{},p.day+' · '+amount(p.value)));dot.onmouseenter=dot.onfocus=()=>focus(p);dot.onclick=()=>select(p.day,true);dot.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();select(p.day,true)}if(e.key==='ArrowRight'||e.key==='ArrowLeft'){e.preventDefault();const all=[...figure.querySelectorAll('[role=button]')],at=all.indexOf(dot),next=all[at+(e.key==='ArrowRight'?1:-1)];next?.focus()}};figure.append(dot)});
 const indexes=[0,Math.floor((points.length-1)/2),points.length-1];for(const i of [...new Set(indexes)])figure.append(svg('text',{x:x(i),y:533,'text-anchor':'middle',class:'axis'},points[i].day?.slice(5)||'起点'));
 root.append(figure);
}
function daySummary(){
 const target=$('selectedDayResults'),d=packet?.daily.find(d=>d.day===selected);target.replaceChildren();target.hidden=unit!=='usd'||!d?.count;
 if(target.hidden)return;
 target.append(node('strong',`券商成交 ${d.count} 笔`),node('span',amount(d.value)+(d.missing?'*':''),tone(d.value)));
}
function render(){summaryCards();calendar();chart();daySummary()}
async function update(newCal,day,selectDay){
 cal=newCal;selected=day;select=selectDay;syncControls();
 const seq=++epoch;
 if(packet?.month!==cal.month||packet?.unit!==unit||packet?.basis!==basis){packet=null;render()}
 else{calendar();daySummary()}
 $('dashboardError').hidden=true;$('calendarSection').setAttribute('aria-busy','true');
 try{const response=await fetch('/api/review-dashboard?'+new URLSearchParams({month:cal.month,unit,basis})),body=await response.json();if(seq!==epoch)return;if(!response.ok)throw Error(body.error||'统计加载失败');packet=body;render()}
 catch(e){if(seq===epoch){packet=null;render();$('dashboardError').textContent=e.message+'，点击重试。';$('dashboardError').hidden=false}}
 finally{if(seq===epoch)$('calendarSection').setAttribute('aria-busy','false')}
}
for(const [id,value]of [['unitR','r'],['unitUsd','usd']])$(id).onclick=()=>{unit=value;try{localStorage.setItem('review-unit',unit)}catch{}if(cal)update(cal,selected,select)};
$('dashboardBasis').onchange=()=>{basis=$('dashboardBasis').value;if(cal)update(cal,selected,select)};
$('dashboardMonth').onchange=async()=>{const value=$('dashboardMonth').value;if(/^\d{4}-\d{2}$/.test(value)&&select)await select(value+'-01');if(cal)$('dashboardMonth').value=cal.month};
for(const [id,value]of [['equityCumulative','cumulative'],['equityDaily','daily']])$(id).onclick=()=>{mode=value;syncControls();chart()};
$('dashboardError').onclick=()=>{if(cal)update(cal,selected,select)};
window.reviewDashboard={update,query:()=> '&unit='+unit+'&basis='+basis};
})();
