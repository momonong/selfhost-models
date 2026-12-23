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
 if(payload){
  options.method='POST';options.headers['Content-Type']='application/json';options.body=JSON.stringify(payload);
  if(new TextEncoder().encode(options.body).length>16384)throw Error('這次儲存的內容超過 16 KiB，請縮短備註或標籤。');
 }
 const r=await fetch('/selfhost/management',options);
 if(r.status===401){location.replace('/selfhost/');throw Error('請重新登入')}
 if(r.status===409)throw Error('資料已變更。請取消後重新開啟此頁籤。');
 if(r.status===422&&payload?.action==='tags')throw Error('請檢查模型類型、版本號、標籤與備註。同一組專案和使用者只能有一則備註。');
 if(r.status===422)throw Error('請檢查名稱、標籤和選用模型，名稱不可重複。');
 if(!r.ok)throw Error('操作未完成，請重新整理檢查。');
 return r.json();
}
async function loadManagement(){
 const n=++requestNo;
 try{
  const data=await management();if(n!==requestNo)return;
  selectedTags.clear();
  registryState=data;renderManagement();notifyAdmin('');
 }catch(e){notifyAdmin(e.message,true)}
}
function modelNotes(id){
 const notes=registryState.tag_notes;
 return notes&&Object.hasOwn(notes,id)?notes[id]:[];
}
setupDialog(el('noteViewer'),()=>{
 for(const id of ['noteOwner','noteModel','noteText'])el(id).textContent='';
});
function noteButton(id,project,user,note){
 const owner=[project,user].filter(Boolean).join(' · ');
 const button=actionButton('',()=>{
  el('noteOwner').textContent=owner;
  el('noteModel').textContent=id;
  el('noteText').textContent=note;
  el('noteViewer').showModal();
  el('noteViewer').scrollTop=0;
 },'readNote');
 button.title='查看備註';
 button.setAttribute('aria-label','查看備註 '+id+' '+owner);
 button.setAttribute('aria-haspopup','dialog');
 button.append(el('noteIcon').content.cloneNode(true),node('span','備註'));
 return button;
}
// Suffixes are a display convention only. Every read and edit still uses the exact ID.
const selectedTags=new Map();
function displayVersion(id){
 const versions=registryState.display_versions;
 return id&&versions&&Object.hasOwn(versions,id)?versions[id]:'';
}
// Display metadata only. A category never creates a test route or grants model access.
const modelTypes={
 llm:['文字生成','LLM'], asr:['語音辨識','ASR'], tts:['語音合成','TTS'],
 vision:['視覺辨識','Vision'], vlm:['多模態','VLM'], embedding:['向量嵌入','Embedding'],
 image_generation:['圖像生成',''], other:['其他','']
};
function typeOverride(id){
 const types=registryState?.model_types;
 return id&&types&&Object.hasOwn(types,id)&&Object.hasOwn(modelTypes,types[id])?types[id]:'auto';
}
function automaticType(id){
 const caps=models.find(m=>m?.id===id)?.capabilities;
 if(caps){
  const has=(...names)=>names.some(key=>caps[key]===true);
  const image=has('vision','image_input','vision_input','image_understanding');
  if(has('vlm','multimodal')||(has('chat')&&image))return 'vlm';
  if(has('image_generation','text_to_image'))return 'image_generation';
  if(has('embeddings','embedding'))return 'embedding';
  if(has('speech_synthesis','text_to_speech','tts'))return 'tts';
  if(has('transcription','segment_suggestions','asr'))return 'asr';
  if(image||has('object_detection','image_classification'))return 'vision';
  if(has('chat','text_generation'))return 'llm';
 }else{
  // Preserve the two existing card families when the catalog is still loading or unavailable.
  if(/^whisper(?:-|$)/i.test(id))return 'asr';
  if(/^gemma(?:-|$)/i.test(id))return 'llm';
 }
 return 'other';
}
async function refreshCatalog(){
 await loadModels();
 // Management and the studio catalog can resolve in either order.
 if(!el('labels').hidden){
  renderModels();
  if(el('editor').open)el('modelType')?.dispatchEvent(new Event('change'));
 }
}
// Only the version is removable. The quantization stays in the card's model ID.
function modelEntry(id){
 const suffix=id.match(/^(.+)-(v\d+(?:\.\d+)*(?:-(?:rc|alpha|beta)\d+)?)(-q[234568](?:_[01]|_k(?:_[sml])?)?)?$/i);
 const base=suffix?suffix[1]+(suffix[3]||''):id;
 const quant=base.match(/-(q[234568](?:_[01]|_k(?:_[sml])?)?)$/i);
 const stem=quant?base.slice(0,quant.index):base;
 const quantization=quant?'量化 '+quant[1].toUpperCase():'';
 const family=stem.match(/^(whisper-all19|whisper-small|gemma-3-12b-it)(?:-|$)/)?.[1]||stem;
 const display=displayName(family);
 const alias=typeof display==='string'?display:stem;
 const name=alias.replace('（微調）','');
 const override=typeOverride(id);
 const kind=override==='auto'?automaticType(id):override;
 const idVersion=suffix?.[2]||'';
 return {id,base,name,alias,kind,quantization,idVersion,version:displayVersion(id)||idVersion};
}

const naturalVersion=new Intl.Collator('en',{numeric:true,sensitivity:'base'});
function byModelId(a,b){
 return a.id.localeCompare(b.id,'en',{sensitivity:'base'})||a.id.localeCompare(b.id,'en');
}
function newestFirst(a,b){
 const numbered=/^v?(\d+(?:\.\d+)*)(?:-(alpha|beta|rc)[.-]?(\d*))?$/i;
 const left=a.version.match(numbered), right=b.version.match(numbered);
 if(!left||!right){
  if(left||right)return left?-1:1;
  return naturalVersion.compare(b.version,a.version)||byModelId(a,b);
 }
 const stage=m=>['alpha','beta','rc',''].indexOf((m[2]||'').toLowerCase());
 return naturalVersion.compare(right[1],left[1])||stage(right)-stage(left)||
  naturalVersion.compare(right[3]||'0',left[3]||'0')||byModelId(a,b);
}

function modelCards(groups){
 const cards=[];
 for(const group of groups.values()){
  // Keep unlabeled and ambiguous IDs editable without adding non-version menu items.
  const count=new Map(), versions=[];
  for(const {version} of group)count.set(version,(count.get(version)||0)+1);
  for(const entry of group){
   if(entry.version&&count.get(entry.version)===1)versions.push(entry);
   else cards.push([entry]);
  }
  if(versions.length)cards.push(versions.sort(newestFirst));
 }
 return cards.sort((a,b)=>byModelId(a[0],b[0]));
}

function tagLine(entry,index){
 const [project,user]=entry.pairs[index];
 const row=node('div',''),person=node('span',user||'—');
 row.className='tag-line tag-row';
 person.className='tag-person';
 if(user){
  const initial=node('span',Array.from(user)[0]);
  initial.className='initial';
  initial.setAttribute('aria-hidden','true');
  initial.style.setProperty('--identity',String(user.codePointAt(0)*137%360));
  person.prepend(initial);
 }
 row.append(node('span',project||'—'),person);
 const note=modelNotes(entry.id)[index];
 if(note)row.append(noteButton(entry.id,project,user,note));
 return row;
}

// Keep the type, artwork and accent attached to the selected ID, even within a version group.
function paintModelType(card,kind){
 if(card.dataset.kind===kind)return;
 card.dataset.kind=kind;
 card.querySelector('.model-category').textContent=modelTypes[kind][0];
 card.querySelector('.model-symbol').replaceChildren(el(kind+'Glyph').content.cloneNode(true));
 const trace=card.querySelector('.model-trace');
 trace.replaceChildren();
 for(let i=0;i<9;i++){
  const line=document.createElementNS(trace.namespaceURI,'path');
  let d;
  switch(kind){
   case 'asr':d='M0 58 C76 '+(84-6*i)+' 75 '+(-41+10*i)+' 139 '+(36+2*i)+' S204 '+(20+i*6)+' 224 30';break;
   case 'llm':d='M10 73 Q'+(140-i*4)+' '+(64+i*3)+' 154 '+(-3+4*i)+' Q'+(171+2*i)+' '+(45-i*3)+' 214 61';break;
   case 'tts':d='M'+(30+8*i)+' 74 Q'+(91+8*i)+' 49 '+(51+9*i)+' '+(29-3*i);break;
   case 'vision':d='M'+(26+i*10)+' 74 v-36 q0 -10 10 -10 h130 M28 '+(31+5*i)+' H204';break;
   case 'vlm':d='M'+(28+7*i)+' 78 v-29 q0 -16 16 -16 h37 l22 18 h44 q12 0 12 12 v15';break;
   case 'embedding':d='M8 63 L'+(30+6*i)+' '+(60-4*i)+' L111 56 L'+(122+6*i)+' '+(14+i*6)+' L196 44';break;
   case 'image_generation':d='M21 79 Q'+(58+10*i)+' '+(26-i*4)+' 130 61 T215 24';break;
   default:d='M22 '+(42+i*4)+' l72 -26 84 26 22 -8';
  }
  line.setAttribute('d',d);
  trace.append(line);
 }
}
function renderModelCard(entries){
 const card=el('modelCard').content.firstElementChild.cloneNode(true);
 const {base,name}=entries[0];
 const title=card.querySelector('.model-title');
 title.querySelector('h2').textContent=name;
 const status=card.querySelector('.model-status'), editTags=card.querySelector('.edit-tags');
 const rows=card.querySelector('.tag-rows');
 function show(entry){
  const {id,registered,pairs}=entry;
  card.setAttribute('aria-label',id);
  paintModelType(card,entry.kind);
  const code=card.querySelector('.model-identity');
  code.textContent=id;
  code.hidden=id===name;
  const badge=title.querySelector('.model-version');
  badge.hidden=entries.length>1||!entry.version;
  badge.textContent=badge.hidden?'':'版本 '+entry.version;
  status.textContent=registered?'已登錄':'尚未部署';
  status.classList.toggle('is-pending',!registered);
  editTags.setAttribute('aria-label','編輯標籤 '+id);
  editTags.onclick=()=>edit('tags',{id});
  rows.replaceChildren();
  rows.scrollTop=0;
  if(!pairs.length){
   rows.append(node('p','尚未設定專案或使用者'));
   return;
  }
  pairs.forEach((_,index)=>rows.append(tagLine(entry,index)));
 }
 const current=entries.find(e=>e.id===selectedTags.get(base))||entries[0];
 if(entries.length>1){
  const control=node('label',''), select=node('select','');
  control.className='model-switch';
  select.setAttribute('aria-label','切換 '+base+' 的版本');
  for(const entry of entries){
   const option=node('option',entry.version);
   option.value=entry.id;
   option.defaultSelected=entry===current;
   select.append(option);
  }
  select.onchange=()=>{
   const entry=entries[select.selectedIndex];
   selectedTags.set(base,entry.id);
   show(entry);
   el('modelCount').textContent=[entry.id,modelTypes[entry.kind][0],entry.version&&'版本 '+entry.version,status.textContent,
    entry.pairs.length+' 組標籤'].filter(Boolean).join('，');
  };
  control.append(select);
  title.append(control);
 }
 if(current.quantization)title.querySelector('h2').after(node('small',current.quantization));
 show(current);
 return card;
}
function renderModels(){
 if(!registryState)return;
 const {models,tags}=registryState;
 const buttons=el('modelFilter').querySelectorAll('button');
 const filter=el('modelFilter').querySelector('[aria-pressed="true"]').dataset.filter;
 const query=el('modelSearch').value.trim().toLowerCase();
 const ids=new Set([...models,...Object.keys(tags),...Object.keys(registryState.display_versions||{}),...Object.keys(registryState.model_types||{})]);
 const groups=new Map(), counts={all:0,registered:0,pending:0};
 for(const id of ids){
  const pairs=Object.hasOwn(tags,id)?tags[id]:[];
  const entry={...modelEntry(id),registered:models.includes(id),pairs};
  if(query&&![id,entry.alias,entry.version,entry.quantization,...modelTypes[entry.kind],...pairs.flat()].some(s=>s.toLowerCase().includes(query)))continue;
  const state=entry.registered?'registered':'pending';
  counts.all++;counts[state]++;
  if(filter!=='all'&&filter!==state)continue;
  if(!groups.has(entry.base))groups.set(entry.base,[]);
  groups.get(entry.base).push(entry);
 }
 for(const b of buttons)b.querySelector('span').textContent=counts[b.dataset.filter];
 const cards=modelCards(groups);
 el('modelSummary').textContent=cards.length+' 張模型卡 · '+counts[filter]+' 個模型 ID';
 el('modelCount').textContent=el('modelSummary').textContent;
 el('modelList').replaceChildren(...cards.map(renderModelCard));
 el('noModels').hidden=groups.size!==0;
 el('noModels').querySelector('b').textContent=ids.size?'沒有符合條件的模型':'還沒有模型，請先新增標籤。';
 el('clearFilter').hidden=!ids.size;
}
function setModelFilter(filter){
 for(const b of el('modelFilter').querySelectorAll('button')){
  b.setAttribute('aria-pressed',String(b.dataset.filter===filter));
 }
 renderModels();
}
for(const b of el('modelFilter').querySelectorAll('button'))b.onclick=()=>setModelFilter(b.dataset.filter);
el('modelSearch').oninput=renderModels;
el('clearFilter').onclick=()=>{
 el('modelSearch').value='';
 setModelFilter('all');
 el('modelSearch').focus();
};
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
function typeField(parent,entry,input){
 const label=node('label','模型類型'), field=node('div',''),select=node('select','');
 const icon=node('span',''),help=node('small','');
 field.className='type-picker';
 select.id='modelType';label.htmlFor=select.id;
 help.id='typeHelp';help.setAttribute('aria-live','polite');
 select.setAttribute('aria-describedby',help.id);
 icon.setAttribute('aria-hidden','true');
 select.add(new Option('自動判斷','auto'));
 for(const [kind,[name,abbr]] of Object.entries(modelTypes)){
  select.add(new Option(abbr?name+' · '+abbr:name,kind));
 }
 select.value=typeOverride(entry.id);
 function preview(){
  const id=entry.id||input.value.trim(),auto=select.value==='auto';
  const kind=auto?automaticType(id):select.value;
  field.dataset.kind=kind;
  icon.replaceChildren(el(kind+'Glyph').content.cloneNode(true));
  if(!auto)help.textContent='手動指定只影響管理頁顯示。';
  else if(!id)help.textContent='依 API 能力判斷，可手動指定。';
  else if(kind==='other')help.textContent='無法辨識類型，將顯示「其他」。';
  else help.textContent=(models.find(m=>m?.id===id)?.capabilities?'依 API 能力':'依模型名稱')+'判斷為「'+modelTypes[kind][0]+'」。';
 }
 select.onchange=preview;
 if(input)input.addEventListener('input',preview);
 preview();
 field.append(icon,select);
 parent.append(label,field,help);
 return select;
}
function edit(action,entry={}){
 if(!registryState)return;
 const parent=el('fields');parent.replaceChildren();el('saveError').textContent='';
 const title={tags:entry.id?'編輯模型標籤':'新增模型標籤',create:'建立 API Key',scope:'修改模型權限',rotate:'輪替金鑰',revoke:'撤銷金鑰'}[action];
 el('editTitle').textContent=title+(entry.name?' · '+entry.name:'');
 el('applyEdit').textContent=['rotate','revoke'].includes(action)?'確認'+title:'儲存';
 const payload={revision:registryState.revision,action,id:entry.id};
 el('editor').classList.toggle('tag-editor',action==='tags');
 if(action==='tags'){
  let id;
  if(entry.id){
   const code=node('code',entry.id);
   code.className='tag-id';
   parent.append(code);
  }else{
   id=fieldInput(parent,'模型 ID');
   id.placeholder='與部署時的模型 ID 一致';
  }
  const meta=node('div',''),typeBox=node('div',''),versionBox=node('div','');
  meta.className='model-fields';
  meta.append(typeBox,versionBox);
  parent.append(meta);
  const type=typeField(typeBox,entry,id);
  const version=fieldInput(versionBox,'版本號（選填）',displayVersion(entry.id),false);
  version.maxLength=32;
  version.placeholder='例如 v1.2.0 或 2026.12';
  const inferred=entry.id&&modelEntry(entry.id).idVersion;
  const hint=node('small',inferred?'留白會使用模型 ID 中的 '+inferred+'。只影響管理頁顯示與排序。':
   '僅供管理頁顯示與排序。Q4、Q8 是量化規格，無須填入。');
  hint.id='versionHelp';
  version.setAttribute('aria-describedby',hint.id);
  const rows=node('div','');rows.className='pairs';
  versionBox.append(hint);
  parent.append(rows);
  function pair(values=['',''],note=''){
   const row=node('div','');row.className='pair';
   const project=fieldInput(row,'專案',values[0],false);
   const user=fieldInput(row,'使用者',values[1],false);
   project.placeholder='專案名稱';user.placeholder='使用者姓名';
   for(const input of [project,user])input.oninput=()=>project.setCustomValidity('');
   const remove=actionButton('',()=>{row.remove();add.disabled=false;add.focus()},'remove-tag');
   remove.title='移除這組標籤';
   remove.setAttribute('aria-label',remove.title);
   remove.append(el('removeTagIcon').content.cloneNode(true));
   row.append(remove);
   const details=node('details',''),summary=node('summary',''),memo=node('textarea','');
   details.className='tagMemo';details.setAttribute('name','tag-notes');
   memo.rows=2;memo.maxLength=300;memo.autocomplete='off';memo.value=note;
   memo.setAttribute('aria-label','備註');
   memo.placeholder='例如：用於訪談轉錄，先由專案成員測試。';
   const hint=node('small','最多 300 字，請勿填入金鑰或個案內容。');
   const caption=()=>{summary.textContent=details.open?'收合備註':memo.value.trim()?'編輯備註':'新增備註'};
   details.ontoggle=caption;
   memo.oninput=caption;caption();
   details.append(summary,memo,hint);
   row.append(details);
   rows.append(row);
   add.disabled=rows.children.length>=32;
   return project;
  }
  const add=actionButton('加入一組',()=>pair().focus(),'addPair');
  const existing=entry.id&&Object.hasOwn(registryState.tags,entry.id)?registryState.tags[entry.id]:null;
  const notes=modelNotes(entry.id);
  for(const [i,value] of (existing||[['','']]).entries())pair(value,notes[i]);
  parent.append(add);
  editing=()=>{
   const model=entry.id||id.value.trim(), display_version=version.value.trim();
   const model_type=type.value;
   if(!entry.id&&(Object.hasOwn(registryState.tags,model)||displayVersion(model)||typeOverride(model)!=='auto')){
    throw Error('這個 ID 已有資料，請按模型卡片右上角的「編輯」。');
   }
   const pairs=[], notes=[];
   for(const row of rows.children){
    const [project,user]=row.querySelectorAll('input');
    const note=row.querySelector('textarea').value.trim();
    if(!project.value.trim()&&!user.value.trim()){
     // The initial blank pair can be left untouched when only display metadata changes.
     if(!existing&&rows.children.length===1&&!note)continue;
     project.setCustomValidity('請填寫專案或使用者，或移除此列。');
     project.reportValidity();
     throw Error('請檢查空白的標籤列。');
    }
    pairs.push([project.value.trim(),user.value.trim()]);
    notes.push(note);
   }
   if(!entry.id&&!pairs.length&&!display_version&&model_type==='auto')throw Error('請指定模型類型、填寫版本號或新增一組標籤。');
   return {...payload,model,pairs,notes,display_version,model_type};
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
  const request=editing();
  const res=await management(request);++requestNo;registryState=res.data;
  // Only a deliberate choice in the picker overrides newest-first ordering.
  el('editor').close();renderManagement();notifyAdmin('已儲存。');
  if(request.action==='tags'){
   const target=Array.from(el('modelList').children).find(c=>c.getAttribute('aria-label')===request.model);
   (target?.querySelector('.edit-tags')||el('modelSearch')).focus({preventScroll:true});
  }
  if(res.token){el('issuedValue').value=res.token;el('copyKey').textContent='複製金鑰';el('issued').showModal()}
 }catch(e){el('saveError').textContent=e.message}
 finally{save.disabled=false;el('dismiss').disabled=false}
};
setupDialog(el('issued'), () => { el('issuedValue').value = ''; });
el('copyKey').onclick=async()=>{
 try{await navigator.clipboard.writeText(el('issuedValue').value);el('copyKey').textContent='已複製'}
 catch{el('issuedValue').select();el('copyKey').textContent='請手動複製'}
};
