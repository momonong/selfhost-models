let registryState, editing, requestNo=0;
function notifyAdmin(message,error=false){
 el('notice').textContent=message;
 el('notice').className=error?'error':'';
}
function actionButton(label,handler,cls=''){
 const b=node('button',label);b.type='button';b.className=cls;b.onclick=handler;return b;
}
function card(list,title,desc){
 const row=node('article',''),body=node('div',''),tools=node('div','');
 tools.className='tools';body.append(node('h2',title),node('small',desc));
 row.append(body,tools);el(list).append(row);return {body,tools};
}
async function management(payload){
 const options={cache:'no-store',redirect:'error',headers:{...authHeaders}};
 if(payload){options.method='POST';options.headers['Content-Type']='application/json';options.body=JSON.stringify(payload)}
 const r=await fetch('/selfhost/management',options);
 if(r.status===401){location.replace('/selfhost/');throw Error('請重新登入')}
 if(r.status===409)throw Error('資料已變更。請取消後重新開啟此頁籤。');
 if(r.status===422)throw Error('請檢查名稱、標籤和選用模型，名稱不可重複。');
 if(!r.ok)throw Error('操作未完成，請重新整理檢查。');
 return r.json();
}
async function loadManagement(){
 const n=++requestNo;
 try{
  const data=await management();if(n!==requestNo)return;
  registryState=data;renderManagement();notifyAdmin('');
 }catch(e){notifyAdmin(e.message,true)}
}
function renderModels(){
 const table=el('modelList');
 for(const body of Array.from(table.tBodies))body.remove();
 if(!registryState)return;
 const {models,tags}=registryState;
 const filter=el('modelFilter').value;
 const ids=[...new Set([...models,...Object.keys(tags)])];
 for(const id of ids){
  const registered=models.includes(id);
  if(filter!=='all'&&registered!==(filter==='registered'))continue;
  const pairs=Object.hasOwn(tags,id)&&tags[id].length?tags[id]:[['','']];
  const group=table.createTBody();
  for(const [index,[project,user]] of pairs.entries()){
   const row=group.insertRow();
   if(index===0){
    const label=node('th','');
    label.scope='rowgroup';label.rowSpan=pairs.length;
    const name=typeof displayName(id)==='string'?displayName(id):id;
    label.append(node('b',name));
    if(name!==id)label.append(node('code',id));
    row.append(label);
   }
   for(const [header,value] of [['專案',project],['使用者',user]]){
    const cell=row.insertCell();
    cell.dataset.label=header;
    if(!value){cell.textContent='—';continue}
    const text=node('span',value);
    if(header==='使用者'){
     const initial=node('span',Array.from(value)[0]);
     initial.className='initial';
     initial.setAttribute('aria-hidden','true');
     initial.style.setProperty('--identity',String(value.codePointAt(0)*137%360));
     text.prepend(initial);
    }
    cell.append(text);
   }
   if(index===0){
    const status=row.insertCell(),actions=row.insertCell();
    status.rowSpan=actions.rowSpan=pairs.length;
    status.className='registration';actions.className='actions';
    const badge=node('span',registered?'已登錄':'尚未部署');
    badge.className=registered?'registered':'waiting';
    status.append(badge);
    const button=actionButton('編輯標籤',()=>edit('tags',{id}));
    button.setAttribute('aria-label','編輯標籤 '+id);
    actions.append(button);
   }
  }
 }
 el('modelCount').textContent='共 '+table.tBodies.length+' 個模型';
 el('noModels').hidden=table.tBodies.length!==0;
}
el('modelFilter').onchange=renderModels;
function renderManagement(){
 const {keys}=registryState;
 el('newLabel').disabled=el('newKey').disabled=false;
 el('keyList').replaceChildren();
 renderModels();
 if(!keys.length)el('keyList').append(node('p','尚未建立外部專案金鑰。'));
 for(const k of [...keys].reverse()){
  const date=new Date((k.revoked||k.issued)*1000).toLocaleString('zh-TW');
  const {body,tools}=card('keyList',k.name,(k.revoked?'已撤銷':'已簽發')+' · '+date+' · ID '+k.id);
  for(const id of k.models){const chip=node('span',id);chip.className='chip';body.append(chip)}
  if(!k.revoked)tools.append(actionButton('權限',()=>edit('scope',k)),actionButton('輪替',()=>edit('rotate',k)),actionButton('撤銷',()=>edit('revoke',k),'danger'));
 }
}
function fieldInput(parent,label,value='',required=true){
 const wrapper=node('label',''),input=node('input','');
 wrapper.append(node('span',label));
 input.value=value;input.maxLength=48;input.required=required;input.autocomplete='off';
 wrapper.append(input);parent.append(wrapper);return input;
}
function edit(action,entry={}){
 if(!registryState)return;
 const parent=el('fields');parent.replaceChildren();el('saveError').textContent='';
 const title={tags:entry.id?'編輯模型標籤':'新增模型標籤',create:'建立 API Key',scope:'修改模型權限',rotate:'輪替金鑰',revoke:'撤銷金鑰'}[action];
 el('editTitle').textContent=title+(entry.name?' · '+entry.name:'');
 el('applyEdit').textContent=['rotate','revoke'].includes(action)?'確認'+title:'儲存';
 const payload={revision:registryState.revision,action,id:entry.id};
 if(action==='tags'){
  const id=fieldInput(parent,'模型 ID',entry.id);id.readOnly=!!entry.id;
  id.placeholder='與部署時的 model ID 一致';
  const rows=node('div','');rows.className='pairs';
  parent.append(node('p','每列至少填寫一欄。移除所有列並儲存，即可清除標籤。'),rows);
  function pair(values=['','']){
   const row=node('div','');row.className='pair';
   const project=fieldInput(row,'專案',values[0],false);
   const user=fieldInput(row,'使用者',values[1],false);
   project.placeholder='專案名稱';user.placeholder='使用者姓名';
   for(const input of [project,user])input.oninput=()=>project.setCustomValidity('');
   row.append(actionButton('移除',()=>{row.remove();add.disabled=false;add.focus()},'danger'));
   rows.append(row);
   add.disabled=rows.children.length>=32;
   return project;
  }
  const add=actionButton('加入一組',()=>pair().focus(),'addPair');
  const existing=Object.hasOwn(registryState.tags,entry.id)?registryState.tags[entry.id]:null;
  for(const value of existing||[['','']])pair(value);
  parent.append(add);
  editing=()=>{
   const pairs=Array.from(rows.children,r=>{
    const [project,user]=r.querySelectorAll('input');
    if(!project.value.trim()&&!user.value.trim()){
     project.setCustomValidity('請填寫專案或使用者，或移除此列。');
     project.reportValidity();
     throw Error('請檢查空白的標籤列。');
    }
    return [project.value.trim(),user.value.trim()];
   });
   return {...payload,model:id.value.trim(),pairs};
  };
 }else if(action==='create'||action==='scope'){
  const name=action==='create'?fieldInput(parent,'專案 / 服務名稱'):null;
  const list=node('fieldset','');list.id='scopes';list.append(node('legend','允許使用的模型'));
  for(const id of registryState.models){
   const label=node('label',''),check=node('input','');check.type='checkbox';check.value=id;
   check.checked=entry.models?.includes(id)||false;label.append(check,node('span',id));list.append(label);
  }
  parent.append(list);
  editing=()=>{
   const selected=Array.from(list.querySelectorAll(':checked'),i=>i.value);
   if(!selected.length)throw Error('請選擇至少一個模型。');
   return {...payload,name:name?.value.trim(),models:selected};
  };
 }else{
  parent.append(node('p',action==='revoke'?'舊金鑰立即失效，無法復原。':'將產生一把新金鑰，舊金鑰立即失效。請同步更新使用端。'));
  editing=()=>payload;
 }
 el('editor').showModal();
 el('editor').scrollTop=0;
}
el('newKey').onclick=()=>edit('create');
el('newLabel').onclick=()=>edit('tags');
setupDialog(el('editor'));
el('editing').onsubmit=async e=>{
 e.preventDefault();const save=el('applyEdit');if(save.disabled)return;
 save.disabled=true;el('dismiss').disabled=true;
 try{
  const res=await management(editing());++requestNo;registryState=res.data;
  el('editor').close();renderManagement();notifyAdmin('已儲存。');
  if(res.token){el('issuedValue').value=res.token;el('copyKey').textContent='複製金鑰';el('issued').showModal()}
 }catch(e){el('saveError').textContent=e.message}
 finally{save.disabled=false;el('dismiss').disabled=false}
};
setupDialog(el('issued'), () => { el('issuedValue').value = ''; });
el('copyKey').onclick=async()=>{
 try{await navigator.clipboard.writeText(el('issuedValue').value);el('copyKey').textContent='已複製'}
 catch{el('issuedValue').select();el('copyKey').textContent='請手動複製'}
};
