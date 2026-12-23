(()=>{
'use strict';
function button(row,after){
 const b=document.createElement('button');
 b.type='button';b.className='broker-remove';b.textContent='删除';
 b.onclick=async()=>{
  const stamp=new Date(row.entry_ms).toLocaleTimeString('en-GB',{timeZone:'America/New_York',hourCycle:'h23'});
  if(!confirm(`永久删除这笔成交？\n${row.day} ${stamp} · ${row.symbol} · ${row.quantity} 手\n${row.account}\n\n删除后不可恢复，关联复盘将不再显示。不会操作券商账户。`))return;
  b.disabled=true;
  try{
   const token=window.analyticsToken||document.querySelector('meta[name=coach-token]').content;
   const response=await fetch('/api/broker-review',{method:'POST',headers:{'Content-Type':'application/json','X-Coach-Token':token},
    body:JSON.stringify({id:row.id,revision:row.revision,action:'delete'})});
   const result=await response.json();
   if(!response.ok)throw Error(result.error||'操作失败');
   await after(result);
  }catch(error){alert(error.message)}finally{b.disabled=false}
 };
 return b;
}
window.brokerRemoval=button;
})();
