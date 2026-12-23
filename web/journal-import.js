(()=>{
 const $=id=>document.getElementById(id);let bridge,files=[],prepared=null,busy=false;
 function state(){for(const id of ['journalImportFiles','journalImportPaste','journalImportInspect','closeJournalImport'])$(id).disabled=busy;$('journalImportConfirm').disabled=busy||!prepared;}
 function message(text,error=false){$('journalImportStatus').textContent=text;$('journalImportStatus').style.color=error?'#a44336':'';}
 async function inspect(){
  if(busy)return;busy=true;prepared=null;state();message('正在检查文件…');
  try{const upload=await window.csvUpload.prepare(files,$('journalImportPaste').value),r=await fetch('/api/preview',{method:'POST',headers:{'X-Coach-Token':document.querySelector('meta[name=coach-token]').content,...upload.headers},body:upload.body}),p=await r.json();if(!r.ok)throw Error(p.error);prepared=upload;
   const tradovate=p.accounts.some(a=>a.startsWith('tradovate:'));
   const count=p.summary?.entry_groups!=null?p.summary.entry_groups+' 笔交易':p.rows+' 条成交';
   message(`${p.days[0]} — ${p.days.at(-1)} · ${count} · ${p.accounts.length} 个账户`+(tradovate?' · Tradovate 按纽约时间，未扣费':''));
  }
  catch(e){message(e.message,true)}finally{busy=false;state()}
 }
 async function upload(){
  if(busy||!prepared)return;busy=true;state();message('正在导入并关联入场记录…');
  try{
   if(!(await bridge.save()))throw Error('日记尚未保存，请稍后重试');
   const r=await fetch('/api/import',{method:'POST',headers:{'X-Coach-Token':document.querySelector('meta[name=coach-token]').content,...prepared.headers},body:prepared.body}),p=await r.json();
   if(p.result)await bridge.refresh();
   if(!r.ok)throw Error(p.error||'导入失败');
   const result=p.result;prepared=null;files=[];$('journalImportFiles').value='';$('journalImportPaste').value='';$('journalImportDialog').close();
   bridge.toast(`导入成功 · 新增 ${result.imported} 条，重复 ${result.duplicate} 条 · 已关联 ${result.journal_matching?.linked||0} 笔入场记录${result.journal_matching?.pending?'，'+result.journal_matching.pending+' 笔可手动关联':''}`);
   message('支持多个账户，重复成交自动跳过。');
  }catch(e){message(e.message,true)}finally{busy=false;state()}
 }
 function open(){if(!$('journalImportDialog').open)$('journalImportDialog').showModal()}
 window.journalImport={init(callbacks){bridge=callbacks;$('openJournalImport').onclick=open;$('closeJournalImport').onclick=()=>{if(!busy)$('journalImportDialog').close()};$('journalImportDialog').addEventListener('cancel',e=>{if(busy)e.preventDefault()});$('journalImportDialog').addEventListener('click',e=>{if(e.target===$('journalImportDialog')&&!busy){const b=e.target.getBoundingClientRect();if(e.clientX<b.left||e.clientX>b.right||e.clientY<b.top||e.clientY>b.bottom)e.target.close()}});$('journalImportFiles').onchange=()=>{files=[...$('journalImportFiles').files];inspect()};$('journalImportPaste').oninput=()=>{prepared=null;state()};$('journalImportInspect').onclick=inspect;$('journalImportConfirm').onclick=upload;
 const drop=$('journalImportDrop');drop.ondragover=e=>{e.preventDefault()};drop.ondrop=e=>{e.preventDefault();if(busy)return;files=[...e.dataTransfer.files];inspect()};if(location.hash==='#import')open();}};
})();
