const authHeaders={'X-Cball-Studio':'1'};
function tab(id){
 for(const b of el('toolnav').querySelectorAll('button')){
  const active=b.dataset.page===id;
  b.setAttribute('aria-pressed',String(active));
  el(b.dataset.page).hidden=!active;
 }
 el('viewTitle').textContent=el('toolnav').querySelector('[aria-pressed=true]').textContent;
 el('screenName').textContent=el('viewTitle').textContent;
 for(const item of document.querySelectorAll('[data-for]'))item.hidden=item.dataset.for!==id;
 el('notice').textContent='';
 window.scrollTo(0,0);
 if(id==='station'||id==='connect')inventory();
 if(['keys','labels'].includes(id))loadManagement();
}
for(const b of el('toolnav').querySelectorAll('button'))b.onclick=()=>tab(b.dataset.page);
el('toggle').onclick=()=>{
 if(busy)return;
 refreshCatalog();
 if(!el('labels').hidden||!el('keys').hidden)loadManagement();
};
el('logout').onclick=async()=>{
 const r=await fetch('/selfhost/logout',{method:'POST',headers:authHeaders});
 if(r.ok)location.replace('/selfhost/');else alert('未能登出，請重試。');
};
function row(id,label,desc,path,status,kind=''){
 const a=node('article',''),b=node('div',''),c=node('div',desc);
 b.append(node('b',label));
 if(status){const s=node('small',status);s.className=kind;b.append(s)}
 if(path && path!=='-')c.append(node('code',path));
 a.append(b,c);el(id).append(a);
 return c;
}

function renderRecord(data){
 const doc=data?.architecture, valid=doc?.state==='ok';
 const stamp=el('recordStamp');
 for(const id of ['network','groups','dirs','repos','changes'])el(id).replaceChildren();
 for(const id of ['lastChange','serviceSection','pathSection'])el(id).hidden=!valid;
 stamp.className=valid?'':'warn';
 stamp.textContent=valid?'架構紀錄 · '+doc.changes.at(-1)[0]+' · '+doc.revision:
   '架構紀錄無法讀取，請檢查工作站上的文件。';
 updateArchitectureGuide(valid);
 if(!valid)return;
 el('lastChange').textContent=doc.changes.at(-1)[2];
 for(const [date,team,change,check] of [...doc.changes].reverse()){
   row('changes',date,change,null,team).append(node('small','驗證 · '+check));
 }
 for(const [name,desc] of doc.network)row('network',name,desc);
 for(const [name,key,desc,path] of doc.services){
   const [n,total]=data.projects[key]||[];
   if(total==null){row('groups',name,desc,path,key==='-'?'未盤點':key+' · —');continue}
   const standby=key==='cball-live-175'?['whisper','llm-server'].filter(k=>data.images[key+'/'+k]?.[1]==='exited').length:0;
   const status=key+' · '+n+' / '+total+(standby?'（含 '+standby+' 個已停用的舊模型）':'');
   row('groups',name,desc,path,status,n+standby===total&&n?'ok':'warn');
 }
 for(const [name,repo,branch,desc,path] of doc.repos){
   const body=row('repos',name,desc,path,branch==='-'?'':branch);
   if(repo==='-')continue;
   const a=node('a',repo);
   a.href='https://github.com/'+repo+(branch==='-'?'':'/tree/'+branch);
   a.target='_blank';
   a.rel='noopener noreferrer';
   body.prepend(a);
 }
 for(const [name,path,desc] of doc.dirs)row('dirs',name,desc,path);
}

let inventoryRequest=0;
async function inventory(){
 const request=++inventoryRequest;
 try{
   const r=await fetch('/selfhost/inventory',{headers:authHeaders,cache:'no-store',signal:AbortSignal.timeout(15000)});
   if(r.status===401){location.replace('/selfhost/');return}
   if(!r.ok)throw Error();
   const d=await r.json();
   if(request!==inventoryRequest)return;
   const old=!freshInventory(d);
   renderVersions(d);
   renderRecord(d);
   el('updated').textContent=(old?'盤點已過期 · ':'主機盤點 · ')+new Date(d.time*1000).toLocaleString('zh-TW',{timeZone:'Asia/Taipei'});
   el('updated').className=old?'warn':'';
   el('gpu').textContent=d.gpu?d.gpu.join(' / ')+' MiB':'暫時無法讀取';
   el('disk').textContent=d.disk?d.disk.join(' / ')+' GiB':'—';
   el('images').replaceChildren();
   for(const [k,[image,status]] of Object.entries(d.images).sort()){
     const standby=['cball-live-175/whisper','cball-live-175/llm-server'].includes(k)&&status==='exited';
     row('images',k.split('/')[1],k.split('/')[0],image,standby?'已停用，保留回復':status,standby?'':(['running','healthy'].includes(status)?'ok':'warn'));
   }
 }catch{
   if(request!==inventoryRequest)return;
   renderVersions(null);
   renderRecord(null);
   el('images').replaceChildren();
   el('gpu').textContent=el('disk').textContent='—';
   el('updated').className='warn';
   el('updated').textContent='盤點讀取失敗，請按「更新狀態」重試。';
 }
}
function refreshInventory(){
 if(!document.hidden&&(!el('station').hidden||!el('connect').hidden))inventory();
}
el('reloadOps').onclick=inventory;
setInterval(refreshInventory,60000);
document.addEventListener('visibilitychange',refreshInventory);
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload()});
