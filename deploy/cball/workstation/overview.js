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
 updateEditStatus(data);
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

// Keep the editor on the exact snapshot the member opened, even during a minute tick.
const updateEditStatus=(()=>{
 const fields={
   services:['服務','Compose 專案','說明','部署位置','範圍'],
   repos:['系統','GitHub','分支','說明','部署目錄','範圍'],
   network:['項目','說明','範圍'],
   dirs:['用途','目錄','說明','範圍']
 };
 const meta=['service','version','location','reason','verification','owner'];
 const dialog=el('recordDialog'), form=el('recordForm'), table=el('recordTable'), item=el('recordItem');
 const remove=el('removeRecord'), next=el('recordNext'), back=el('recordBack'), error=el('recordError');
 const proof=el('recordProof'), first=el('recordFields'), close=dialog.querySelector('.dialog-close');
 const inputs=()=>[...el('recordValues').querySelectorAll('input,select')];
 const details=k=>el('change'+k[0].toUpperCase()+k.slice(1));
 const current=()=>snapshot[table.value][item.value];
 let snapshot, sending=false, submitted=null;
 setupDialog(dialog);

 function loadRow(){
   const original=current(), values=el('recordValues');
   el('removeOption').hidden=!original;
   remove.checked=false;
   error.textContent='';
   values.replaceChildren();
   for(const [i,key] of fields[table.value].entries()){
     const label=node('label',key);
     const field=node(key==='範圍'?'select':'input','');
     if(key==='範圍'){
       field.add(new Option('站內','站內'));
       field.add(new Option('可分享','可分享'));
       field.value=original?.[i]||'站內';
     }else{
       field.maxLength=400;
       field.value=original?.[i]||'';
       field.placeholder=({'GitHub':'owner/repo 或 -','Compose 專案':'專案代號或 -','分支':'分支名稱或 -'})[key]||'';
     }
     if(['說明','部署位置','部署目錄','目錄'].includes(key))label.className='wide';
     field.required=true;
     label.append(field);
     values.append(label);
   }
   details('service').value=details('location').value='';
 }
 function loadItems(){
   item.replaceChildren();
   snapshot[table.value].forEach(([name],i)=>item.add(new Option(name,String(i))));
   item.add(new Option('＋ 新增項目','new'));
   loadRow();
 }
 table.onchange=loadItems;
 item.onchange=loadRow;
 remove.onchange=()=>inputs().forEach(field=>field.disabled=remove.checked);
 function showProof(show){
   error.textContent='';
   proof.hidden=proof.disabled=!show;
   first.hidden=first.disabled=show;
   next.textContent=show?'送出登記':'下一步';
   back.textContent=show?'上一步':'取消';
   if(show){
     const before=current(), labels=fields[table.value];
     const values=remove.checked?[]:inputs().map(input=>input.value.trim());
     const row=remove.checked?before:values;
     const locationIndex={services:3,repos:4,dirs:1}[table.value];
     const location=row[locationIndex];
     for(const [key,value] of [['service',row[0]],['location',location&&location!=='-'?location:'CBALL 175']]){
       const field=details(key);
       if(!field.value||field.value===field.dataset.suggested)field.value=value;
       field.dataset.suggested=value;
     }
     const diff=el('recordDiff');
     diff.replaceChildren(node('b',(remove.checked?'移除':before?'更新':'新增')+' · '+row[0]));
     let changed=false;
     labels.forEach((label,i)=>{
       if(before?.[i]===values[i])return;
       changed=true;
       const line=node('div',label+'　');
       if(before)line.append(node('del',before[i]));
       if(before&&values.length)line.append(' → ');
       if(values.length)line.append(node('strong',values[i]));
       diff.append(line);
     });
     if(!changed)diff.append(node('div','架構欄位未變，只登記版本與驗證結果。'));
     const share=changed&&values.at(-1)==='可分享';
     el('shareOption').hidden=!share;
     el('sharePreview').textContent=share?sharedRecordLine[table.value](values):'';
     el('confirmShare').checked=false;
     el('confirmShare').required=share;
   }
   dialog.scrollTop=0;
   if(dialog.open)(show?details('version'):table).focus({preventScroll:true});
 }
 back.onclick=()=>proof.hidden?dialog.close():showProof(false);
 el('editRecord').onclick=()=>{
   if(submitted&&submitted.id===versionSnapshot.edit?.id&&versionSnapshot.edit.state==='rejected'
       &&snapshot.revision===versionSnapshot.architecture.revision){
     error.textContent=versionSnapshot.edit.error;
   }else{
     form.reset();
     snapshot=versionSnapshot.architecture;
     loadItems();
     showProof(false);
   }
   submitted=null;
   dialog.showModal();
   dialog.scrollTop=0;
 };
 function status(data){
   const report=data?.edit, out=el('editStatus');
   const ready=freshInventory(data)&&data?.architecture?.state==='ok';
   const state=ready?report?.state:'disabled';
   el('editRecord').disabled=sending||!['idle','applied','rejected'].includes(state);
   out.className=state==='rejected'?'warn':'';
   out.textContent=({
     pending:'已送出，等待主機寫入。每分鐘自動更新，請勿重複送出。',
     applied:'最近一筆登記已寫入架構紀錄 · '+report?.revision,
     rejected:'上次登記未寫入。'+report?.error,
     idle:''
   })[state]??'目前僅供查閱，請更新狀態或聯絡維護者。';
   if(dialog.open&&data?.architecture?.revision&&snapshot.revision!==data.architecture.revision){
     error.textContent='架構已更新，請保留填寫內容，再關閉並重新比對。';
   }
 }
 form.onsubmit=async e=>{
   e.preventDefault();
   if(sending)return;
   error.textContent='';
   const controls=proof.hidden?(remove.checked?[]:inputs()):meta.map(details);
   for(const field of controls){
     if(!field.value.trim()||field.value.includes('|')){
       error.textContent='請填妥欄位，並移除直線符號。';
       field.focus();return;
     }
   }
   if(proof.hidden){showProof(true);return}
   if(snapshot.revision!==versionSnapshot?.architecture?.revision){
     error.textContent='架構已更新或無法讀取，請保留填寫內容，再關閉並重新比對。';return;
   }
   const data={revision:snapshot.revision,table:table.value,index:current()?Number(item.value):null,
     share_confirmed:el('confirmShare').checked,
     action:remove.checked?'remove':current()?'update':'add',
     values:remove.checked?[]:inputs().map(field=>field.value.trim())};
   for(const key of meta)data[key]=details(key).value.trim();
   sending=close.disabled=back.disabled=next.disabled=proof.disabled=true;
   try{
     const r=await fetch('/selfhost/inventory',{method:'POST',headers:{...authHeaders,'Content-Type':'application/json'},
       body:JSON.stringify(data),signal:AbortSignal.timeout(15000)});
     if(r.status===401){location.replace('/selfhost/');return}
     if(r.status!==202){
       error.textContent=({409:'架構已更新或有其他登記等待寫入，請重新核對。',413:'內容太長，請縮短後重試。',
         422:'請檢查欄位格式，並移除敏感資訊。',503:'主機暫時無法受理，請稍後再試。'})[r.status]||'登記失敗，請核對最新狀態。';
       return;
     }
     submitted=await r.json();
     dialog.close();
     ++inventoryRequest;
     status({...versionSnapshot,edit:submitted});
   }catch{
     error.textContent='未收到回覆，請先確認最新狀態，避免重複送出。';
   }finally{
     sending=close.disabled=back.disabled=next.disabled=proof.disabled=false;
     inventory();
   }
 };
 return status;
})();
