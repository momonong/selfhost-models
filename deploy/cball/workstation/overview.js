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
const services={
 'cball-live-175':['正式站','Nginx · /transcribe/ · /lexilight/','/data/infrastructure/standby-20261215/live.json'],
 'cball-selfhost':['模型平台','/selfhost/ · 管理頁與推論服務','/data/infrastructure/selfhost/compose.json'],
 ad_system:['AD System','/ad_system/','@@ad_path@@'],
 ad_village:['AD Village','獨立部署','@@village_path@@'],
 'ai-dialogue':['AI Dialogue','目錄與儲存庫待確認'],
 'cball-trial-175':['整合測試','隔離的合成驗收環境','/data/backup-staging/migration-20261215/trial'],
 'cball-standby-175':['預同步資料庫','備份用途，非正式寫入端']};
function row(id,label,desc,path,status,kind){
 const a=node('article',''),b=node('div',''),c=node('div',desc);
 b.append(node('b',label));
 if(status){const s=node('small',status);s.className=kind;b.append(s)}
 if(path)c.append(node('code',path));
 a.append(b,c);el(id).append(a);
}
for(const [label,desc,path] of [
 ['入口','正式站與憑證續期設定','/data/infrastructure/nginx'],
 ['轉錄資料','影音、稿件與工作排程','/data/services/neuroai/live-20261215/data'],
 ['資料庫','PostgreSQL 正式叢集','/data/services/neuroai/pg-live-20261215'],
 ['LexiLight','圖譜及 PDF','/data/services/lexilight/live-20261215'],
 ['Selfhost','工作台狀態、權限及執行目錄','/data/services/selfhost'],
 ['模型','Selfhost 的 All19 與 Gemma 唯讀權重','/data/models'],
 ['快取','轉錄模型快取','/data/cache/neuroai'],
 ['備份','遷移備份與預同步紀錄','/data/backup-staging'],
 ['Docker','主機容器儲存區','/var/lib/docker']])row('dirs',label,desc,path);
async function inventory(){
 try{
 const r=await fetch('/selfhost/inventory',{headers:authHeaders,cache:'no-store'});
 if(r.status===401){location.replace('/selfhost/');return}
 if(!r.ok)throw Error();
 const d=await r.json(),old=Date.now()/1000-d.time>150;
 renderVersions(d);
 el('updated').textContent=(old?'資料已過期 · ':'每分鐘更新 · ')+new Date(d.time*1000).toLocaleString('zh-TW');
 el('updated').className=old?'warn':'';
 el('gpu').textContent=d.gpu?d.gpu.join(' / ')+' MiB':'暫時無法讀取';
 el('disk').textContent=d.disk?d.disk.join(' / ')+' GiB':'—';
 el('groups').replaceChildren();el('images').replaceChildren();
 for(const [key,[name,desc,path]] of Object.entries(services)){
 const [n,total]=d.projects[key]||[];
 if(total==null){row('groups',name,desc,path,key+' · —');continue}
 const standby=key==='cball-live-175'?['whisper','llm-server'].filter(k=>d.images[key+'/'+k]?.[1]==='exited').length:0;
 row('groups',name,desc,path,key+' · '+n+' / '+total+(standby?'（含 '+standby+' 個已停用的舊模型）':''),n+standby===total&&n?'ok':'warn');
 }
 for(const [k,[image,status]] of Object.entries(d.images).sort()){
 const standby=['cball-live-175/whisper','cball-live-175/llm-server'].includes(k)&&status==='exited';
 row('images',k.split('/')[1],k.split('/')[0],image,standby?'已停用，保留回復':status,standby?'':(['running','healthy'].includes(status)?'ok':'warn'));
 }
 }catch{renderVersions(null);el('updated').textContent='狀態讀取失敗，請重新整理。'}
}
el('reloadOps').onclick=inventory;
setInterval(()=>{if(!document.hidden&&!el('station').hidden)inventory()},60000);
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload()});
