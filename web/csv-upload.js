(()=>{'use strict';window.csvUpload={async prepare(files,paste=''){
 const items=Array.from(files||[]);if(items.some(f=>f.size>10*1024*1024))throw Error('单个文件超过 10 MB');
 if(items.length===1&&!paste.trim())return {headers:{'Content-Type':'text/csv'},body:items[0]};
 const rows=await Promise.all(items.map(async f=>({name:f.name,content:await f.text()})));
 if(paste.trim())rows.push({name:'pasted-account-trades.tsv',content:paste.trim()});
 if(!rows.length||rows.length>10)throw Error('请选择或粘贴 1–10 份成交记录');
 return {headers:{'Content-Type':'application/json'},body:JSON.stringify({files:rows})};
}}})();
