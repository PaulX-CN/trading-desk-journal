(() => {
 const $=id=>document.getElementById(id);
 let day='',epoch=0,timer=null,bridge={},packet=null,sending=false;
 const node=(tag,text,cls)=>{const n=document.createElement(tag);n.textContent=text||'';if(cls)n.className=cls;return n};
 function render(){
  const p=packet,job=p?.job,review=p?.review,active=sending||['pending','running'].includes(job?.state);
  $('journalCoach').hidden=!p?.available&&!review;
  $('journalCoachButton').disabled=active||!p?.available||!p.has_content;
  $('journalCoachButton').textContent=active?'正在复盘…':review?'重新生成':'生成复盘';
  $('journalCoachStatus').textContent=active?'正在整理当天 Journal…':p?.stale?'日记已更新，可以重新生成复盘。':review?'已保存 · '+new Date(review.updated*1000).toLocaleString('zh-CN',{timeZone:'America/New_York',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'}):p&&!p.has_content?'记录交易或盘后总结后即可生成。':'';
  $('journalCoachError').textContent=job?.state==='error'?'生成失败：'+job.error:'';
  $('journalCoachError').hidden=job?.state!=='error';
  const root=$('journalCoachResult');root.replaceChildren();
  const r=review?.result;if(!r)return;
  if(r.reflection){
   const essay=node('article','','coach-reflection');
   for(const block of r.reflection.split(/\n\s*\n/).filter(x=>x.trim())){
    const text=block.trim(),heading=/^#{1,3}\s+([^\n]+)$/.exec(text)||/^\*\*([^\n]+)\*\*$/.exec(text);
    essay.append(node(heading?'h3':'p',heading?heading[1]:text));
   }
   root.append(essay);return;
  }
  root.append(node('p',r.summary,'coach-conclusion'));
  for(const [key,title] of [['strengths','做得好'],['improvements','下次改进']]){
   if(!r[key]?.length)continue;
   const section=node('section'),list=node('ul');section.append(node('h3',title));
   for(const item of r[key]){const li=node('li');if(item.trade)li.append(node('span',item.trade,'coach-trade'));li.append(node('p',item.advice));list.append(li)}
   section.append(list);root.append(section);
  }
  if(r.next_session){const next=node('section','','coach-next');next.append(node('h3','明天只练习一件事'),node('p',r.next_session));root.append(next)}
 }
 async function refresh(seq){
  clearTimeout(timer);
  try{
   const r=await fetch('/api/journal-coach?day='+encodeURIComponent(day)),p=await r.json();if(seq!==epoch)return;
   if(!r.ok)throw Error(p.error||'复盘加载失败');packet=p;render();
   if(['pending','running'].includes(p.job?.state))timer=setTimeout(()=>refresh(seq),2500);
  }catch(e){if(seq!==epoch)return;$('journalCoachError').hidden=false;$('journalCoachError').textContent=e.message;if(packet?.job&&['pending','running'].includes(packet.job.state))timer=setTimeout(()=>refresh(seq),5000)}
 }
 async function generate(){
  if(sending||!packet?.available)return;
  if(!confirm('将本日和近期日记文字、情绪、图片说明与成交摘要发送给 OpenAI 进行分析，继续吗？'))return;
  const seq=epoch,target=day;sending=true;render();
  try{
   if(!(await bridge.save()))throw Error('日记尚未保存，请稍后再试');
   if(seq!==epoch)return;
   const r=await fetch('/api/journal-coach',{method:'POST',headers:{'Content-Type':'application/json','X-Coach-Token':document.querySelector('meta[name=coach-token]').content},body:JSON.stringify({day:target})}),p=await r.json();
   if(seq!==epoch)return;if(!r.ok)throw Error(p.error||'生成失败');packet=p;
  }catch(e){if(seq===epoch)bridge.toast(e.message,true)}
  finally{if(seq===epoch){sending=false;render();if(['pending','running'].includes(packet?.job?.state))timer=setTimeout(()=>refresh(seq),1500)}}
 }
 window.journalCoach={
  init(callbacks){bridge=callbacks;$('journalCoachButton').onclick=generate},
  load(value){const changed=day!==value;day=value;epoch++;sending=false;clearTimeout(timer);$('journalCoach').hidden=!value;if(!value)return;if(changed)packet=null;render();refresh(epoch)},
  changed(){if(day)refresh(epoch)}
 };
})();
