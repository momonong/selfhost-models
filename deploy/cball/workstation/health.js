// Keep untrusted upstream text, prompts, transcripts, and registry data out of reports.
const checkedDeployments = {
  'whisper-all19': {
    model_version:'6e1a9f197164e955598491dcbab1d1f707556f37b4953e59e35a00737891d55c',
    runtime_id:'whisper-e27cec1c-cu130-all19', backend:'all19_hf'
  },
  'gemma-3-12b-it': {
    model_version:'328525af0162a61fd1346066b5f41ae6d1af7c8b9d793cba6f99fecbd4778797',
    runtime_id:'llama-f8e7c336-ngl16-t6-ctx8192-gemma-3-12b-it', backend:'llama_cpp'
  }
};
const replies = new WeakMap();
const feedback = {
  401:'登入已過期，請重新登入。',
  403:'請管理員核對模型權限。',
  404:'請更新模型清單並核對部署版本。',
  409:'部署版本已變更，請更新模型清單。',
  413:'請縮短錄音，或核對代理的上傳限制。',
  415:'請確認錄音可轉為 WAV。',
  422:'請檢查音訊格式、角色及時間範圍。',
  429:'服務忙碌中，請稍後檢查模型狀態。',
  503:'請確認模型是否就緒或正在執行其他工作。'
};

function requestInfo(response, route, model) {
  const id = response?.headers.get('X-Cball-Request-Id');
  const auth = response?.headers.get('X-Cball-Auth-Status');
  return {
    at:new Date().toISOString(), http:response?.status || 0,
    trace:/^[0-9a-f]{32}$/.test(id) ? id : '',
    auth:/^[2-5]\d\d$/.test(auth) ? Number(auth) : 0,
    model:Object.hasOwn(checkedDeployments, model?.id) ? model.id : model ? '其他模型' : '',
    operation:Object.keys(routes).map(k=>routes[k]===route ? labels[k] : '').find(Boolean) || '模型目錄'
  };
}

function diagnostic(info, stage, hint, dispatched) {
  const status = info.http ? 'HTTP '+info.http : '未收到回應';
  const context = [info.operation,info.model,stage,status].filter(Boolean).join(' · ');
  if (info.model && dispatched !== false) hint += ' 請先確認上次推論是否結束，避免重複送出。';
  const report = ['CBALL Selfhost · 工作站 175',info.at,context,
    info.auth ? '登入驗證 HTTP '+info.auth : '',
    info.model ? '模型派送　'+(dispatched===true?'已送出':dispatched===false?'未送出':'未確認') : '',
    info.trace ? '請求編號　'+info.trace : '',hint
  ].filter(Boolean).join('\n');
  return Object.assign(new Error(hint),{context,report,trace:info.trace});
}

function showFailure(error) {
  const dest = el('result');
  const line = node('p',error.message);
  line.className = 'error';
  dest.replaceChildren(line);
  if (!error.report) return;
  const box = node('div','');
  box.className = 'diagnostic';
  box.append(node('p',error.context));
  if (error.trace) box.append(node('small','請求編號　'+error.trace));
  const button = actionButton('複製診斷資訊給 AI');
  button.id = 'copyDiagnostic';
  enableGuideCopy(button,'診斷資訊',()=>error.report);
  box.append(button);
  dest.append(box);
}

async function studioCall(route, body, model, timeout=body ? 630000 : 12000) {
  const headers = {...authHeaders};
  if (typeof body==='string') headers['Content-Type']='application/json';
  let response, data;
  const abort = new AbortController();
  const timer = setTimeout(()=>abort.abort(),timeout);
  try {
    response = await fetch('/selfhost/studio/'+route,{
      method:body?'POST':'GET',headers,body,redirect:'error',credentials:'same-origin',
      cache:'no-store',referrerPolicy:'no-referrer',signal:abort.signal
    });
    data = await response.json().catch(()=>null);
  } catch {
    throw diagnostic(requestInfo(null,route,model),'網路連線','請檢查連線與服務入口。');
  } finally {
    clearTimeout(timer);
  }
  const info = requestInfo(response,route,model);
  if (!response.ok) {
    if (info.auth && info.auth !== 204) {
      const hint = info.auth===413 ? '驗證子請求超過大小限制，請核對 /authorize 設定。'
        : info.auth===401 ? feedback[401] : '請檢查登入服務與代理設定。';
      throw diagnostic(info,'登入驗證',hint,false);
    }
    const dispatched = data?.error?.dispatched;
    const stage = info.auth===204 ? (dispatched===true?'模型執行':'模型 API') : '服務入口';
    throw diagnostic(info,stage,feedback[response.status] || '請執行基本檢查，並將診斷資訊交給管理員。',dispatched);
  }
  if (!data || typeof data!=='object' || (!model && !Array.isArray(data.data))) {
    throw diagnostic(info,'回應格式','請核對工作台與 API 版本。');
  }
  replies.set(data,info);
  return data;
}

function verifyReply(data, model) {
  if (data.model!==model.id || data.model_version!==model.model_version || data.runtime_id!==model.runtime_id) {
    throw diagnostic(replies.get(data),'模型身分','回應的模型、版本或執行環境與所選部署不符。',true);
  }
}

// A basic check never sends a decodable request to a model.
async function checkRequest(path, probe=false) {
  const abort = new AbortController();
  const timer = setTimeout(()=>abort.abort(),12000);
  try {
    const response = await fetch('/selfhost/'+path,{
      method:probe?'POST':'GET', headers:authHeaders, redirect:'error', cache:'no-store',
      credentials:path==='v1/models'?'omit':'same-origin', signal:abort.signal,
      body:probe ? new Blob([new Uint8Array(4097)],{type:'application/octet-stream'}) : undefined
    });
    const data = await response.json().catch(()=>null);
    if (probe) {
      const info=requestInfo(response,routes.transcription,null);
      if (response.status!==415 || info.auth!==204 || !info.trace ||
          data?.error?.code!=='unsupported_media_type' || data.error.dispatched!==false) {
        throw diagnostic(info,'上傳驗證','請核對 /authorize、請求編號及上傳大小限制。');
      }
    } else if (path==='v1/models') {
      expectCheck(response.status===401 && data?.error?.code==='unauthorized','未帶金鑰的請求應回 401。');
    } else {
      expectCheck(response.ok && data,feedback[response.status] || '無法取得工作台狀態。');
    }
    return data;
  } finally {
    clearTimeout(timer);
  }
}

function expectCheck(ok,message) {
  if (!ok) throw Object.assign(new Error(message),{safe:true});
}

function pinnedModel(records,id,capabilities) {
  const matches=records.filter(m=>m.id===id);
  const m=matches[0];
  const pin=checkedDeployments[id];
  expectCheck(matches.length===1 && m.model_version===pin.model_version && m.runtime_id===pin.runtime_id &&
    m.backend===pin.backend, '目錄與工作站核准版本不一致，請核對部署。');
  expectCheck(capabilities.every(c=>m.capabilities?.[c]===true),'缺少必要的推論功能。');
  expectCheck(m.ready===true,'模型忙碌或未就緒，稍後再檢查。');
  return m;
}

async function probeAudio(model, suggestion) {
  // The fixed WAV is checked by build.py. Never read a microphone or the user's file input here.
  const wav = Uint8Array.from(atob('__CHECK_WAV__'),ch=>ch.charCodeAt(0));
  const seconds = (wav.length-44)/32000;
  const form = new FormData();
  form.set('model',model.id);
  form.set('model_version',model.model_version);
  form.set('expected_runtime_id',model.runtime_id);
  form.set('file',new Blob([wav],{type:'audio/wav'}),'audio.wav');
  if (suggestion) {
    form.set('start_sec',100);
    form.set('end_sec',100+seconds);
    form.set('audio_offset_sec',100);
  } else {
    form.set('response_format','verbose_json');
    form.set('segment_mode','native_sentences');
    form.set('segments',JSON.stringify([{start:0,end:seconds,speaker:'Adult'}]));
  }
  const data = await studioCall(suggestion?routes.segment_suggestions:routes.transcription,form,model,60000);
  verifyReply(data,model);
  if (suggestion) {
    expectCheck(data.start_sec===100 && data.end_sec===100+seconds && typeof data.text==='string' && data.text.trim(),
                '建議文字為空或絕對時間不符。');
    return '已核對建議文字與原檔第 100 秒起的時間。';
  }
  expectCheck(data.segment_mode==='native_sentences' && Array.isArray(data.segments) && data.segments.length &&
    data.segments.every(s=>s.speaker==='Adult' && typeof s.text==='string' && s.text.trim() &&
        Number.isFinite(s.start) && Number.isFinite(s.end) && 0<=s.start && s.start<s.end && s.end<=seconds+.001),
    '未取得有效的逐句文字、角色與時間。');
  return '已取得逐句文字，角色與時間範圍正確。';
}

async function probeChat(model) {
  const body=JSON.stringify({model:model.id,model_version:model.model_version,max_tokens:24,temperature:0,
    messages:[{role:'user',content:'Please reply with only the word OK.'}]});
  const answer=await studioCall(routes.chat,body,model,60000);
  verifyReply(answer,model);
  const choice=answer.choices?.[0];
  expectCheck(choice?.finish_reason==='stop' && typeof choice.message?.content==='string' &&
    /^OK[.。!]?$/i.test(choice.message.content.trim()),'未取得完整的指定短回覆。');
  return '收到指定的短回覆，模型正常結束。';
}

function checkPlan() {
  let records,asr,llm,inventory;
  return [
    ['服務與權限','使用目前的登入狀態，檢查 API 與工作站資源。',[
      ['管理員登入',async()=>{
        const registry=await checkRequest('management');
        expectCheck(Array.isArray(registry.models) && Array.isArray(registry.keys),'無法讀取管理權限。');
        return '登入有效，可以讀取模型與金鑰設定。';
      }],
      ['專案 API 保護',async()=>{
        await checkRequest('v1/models');
        return '未帶金鑰的請求已拒絕（HTTP 401）。';
      }],
      ['模型目錄',async()=>{
        records=(await studioCall('models')).data;
        expectCheck(records.length>0,'目錄中沒有可用的模型。');
        return '已連線至 Gateway，共 '+records.length+' 個模型。';
      }],
      ['錄音上傳',async()=>{
        await checkRequest('studio/audio/transcriptions',true);
        return '4,097 bytes 通過登入驗證，測試內容未送入模型。';
      }],
      ['Selfhost 容器',async()=>{
        const inv=await checkRequest('inventory');
        const age=Date.now()/1000-inv.time;
        expectCheck(Number.isFinite(age) && age>=-60 && age<=150,'工作站資料過期，請檢查每分鐘的盤點作業。');
        inventory=inv;
        const required=['portal','proxy','cball-gateway','llama','llm','asr'];
        const up=required.filter(k=>['running','healthy'].includes(inv.images?.['cball-selfhost/'+k]?.[1]));
        expectCheck(up.length===required.length,'部分容器未就緒，請查看工作站架構。');
        return 'Nginx、工作台、Gateway 和推論服務均在運行。';
      }],
      ['GPU 與儲存空間',async()=>{
        expectCheck(inventory,'無法取得最新的資源用量。');
        const free=pair=>Array.isArray(pair) && pair.length===2 && pair.every(Number.isFinite) &&
          pair[0]>=0 && pair[0]<pair[1] ? pair[1]-pair[0] : 0;
        const gpu=free(inventory.gpu), disk=free(inventory.disk);
        expectCheck(gpu>0 && disk>0,'無可用空間或讀不到資源用量。');
        return '可用顯存 '+gpu.toLocaleString('zh-TW')+' MiB，/data 可用 '+disk.toLocaleString('zh-TW')+' GiB。';
      }]
    ]],
    ['模型就緒狀態','比對工作站核准的權重版本、執行環境與功能。',[
      ['Whisper All19',async()=>{
        asr=pinnedModel(records||[],'whisper-all19',['transcription','der_segments','native_sentences','segment_suggestions']);
        expectCheck(asr.max_audio_seconds>=6 && asr.max_der_spans>=1,'音訊或分段上限不符。');
        return '版本相符，可執行轉錄與單段重辨識。';
      }],
      ['Gemma 3 12B',async()=>{
        llm=pinnedModel(records||[],'gemma-3-12b-it',['chat']);
        return '版本相符，可執行文字對話。';
      }]
    ]],
    ['模型實測','完整檢查會依序送出內建合成語音與固定短句，不會使用你的檔案或麥克風。',[
      ['All19 整段轉錄',()=>probeAudio(asr,false)],
      ['All19 單段重辨識',()=>probeAudio(asr,true)],
      ['Gemma 文字對話',()=>probeChat(llm)]
    ]]
  ];
}

const checkLabels={pending:'待檢查',running:'檢查中',pass:'通過',fail:'未通過',skip:'未執行'};

function drawChecks() {
  const groups=el('checkGroups');
  groups.replaceChildren();
  return checkPlan().flatMap(([title,description,items],index)=>{
    const group=node('section',''), head=node('h3',title), count=node('small','');
    group.className='check-group';
    head.append(count);
    group.append(head,node('p',description));
    groups.append(group);
    let passed=0;
    return items.map(([name,run])=>{
      const row=node('div',''),entry=node('div',''),note=node('span',''),state=node('span','');
      row.className='check-line';
      entry.className='check-entry';
      state.className='check-state';
      entry.append(node('b',name),note);
      row.append(entry,state);
      group.append(row);
      const gpu=index===2;
      function update(key,message) {
        if (key==='pass') passed++;
        count.textContent=passed || key==='fail' || key==='running' ?
          passed+' / '+items.length+' 通過' : '尚未執行';
        row.dataset.state=key;
        state.textContent=checkLabels[key];
        note.textContent=message;
      }
      update('pending',gpu?'完整檢查時執行':'—');
      return {gpu,run,name,update};
    });
  });
}

let healthReport='';
const health=el('health');
async function runChecks(full) {
  if (health.getAttribute('aria-busy')==='true') return;
  if (busy || capture) {
    notifyAdmin('請先等候模型回應或停止錄音。',true);
    return;
  }
  notifyAdmin('');
  health.setAttribute('aria-busy','true');
  el('run').disabled=true;
  const summary=el('healthSummary');
  const buttons=[el('checkBasic'),el('checkFull')];
  for (const b of buttons) b.disabled=true;
  el('copyHealth').disabled=true;
  healthReport='';
  summary.className='';
  const rows=drawChecks(), report=[];
  const mode=full?'完整檢查':'基本檢查';
  const time=new Date();
  el('checkTime').textContent='正在檢查，請勿重複送出。';
  let failed=false, passed=0;
  try {
    for (const row of rows) {
      const {name,gpu,update}=row;
      if (gpu && (!full || failed)) {
        update('skip',full?'前項未通過，已停止模型實測。':'基本檢查不執行推論。');
        report.push(name+' · 未執行');
        continue;
      }
      summary.textContent='檢查中 · '+name;
      update('running','請稍候…');
      try {
        const result=await row.run();
        update('pass',result);
        report.push(name+' · 通過');
        passed++;
      } catch (error) {
        failed=true;
        const message=(error.report || error.safe) ? error.message : '無法完成檢查，請核對連線與服務狀態。';
        update('fail',message);
        report.push(name+' · 未通過\n'+(error.report || message));
      }
    }
    const total=rows.filter(row=>full || !row.gpu).length;
    summary.textContent=mode+(failed?'未通過':'通過')+' · '+passed+' / '+total;
    summary.classList.toggle('error',failed);
    el('checkTime').textContent='本次檢查 '+time.toLocaleString('zh-TW')+(full?'':' · 未使用 GPU');
    healthReport=['CBALL Selfhost · 工作站 175',time.toISOString(),summary.textContent,...report].join('\n');
    el('copyHealth').disabled=false;
  } finally {
    for (const b of buttons) b.disabled=false;
    health.setAttribute('aria-busy','false');
    controls();
  }
}
el('checkBasic').onclick=()=>runChecks(false);
el('checkFull').onclick=()=>runChecks(true);
enableGuideCopy(el('copyHealth'),'檢查報告',()=>healthReport);
drawChecks();
refreshCatalog();
