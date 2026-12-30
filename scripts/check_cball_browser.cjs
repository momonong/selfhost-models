// Headless Chromium, no network. The browser records only the bundled synthetic speech.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');

const pageFile = fs.readFileSync(process.argv[2]);
const record = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const wav = path.resolve(__dirname, '../deploy/cball/workstation/check.wav');
const origin = 'https://studio.test';
const voice = {
  id:'whisper-all19', backend:'all19_hf', ready:true,
  runtime_id:'whisper-e27cec1c-cu130-all19',
  model_version:'6e1a9f197164e955598491dcbab1d1f707556f37b4953e59e35a00737891d55c',
  capabilities:{transcription:true, segment_suggestions:true, native_sentences:true, der_segments:true},
  max_audio_seconds:1800, max_der_spans:512
};
const text = {
  id:'gemma-3-12b-it', backend:'llama_cpp', ready:true,
  runtime_id:'llama-f8e7c336-ngl16-t6-ctx8192-gemma-3-12b-it',
  model_version:'328525af0162a61fd1346066b5f41ae6d1af7c8b9d793cba6f99fecbd4778797',
  capabilities:{chat:true}
};
const trace = '1234567890abcdef'.repeat(2);
const headers = {'x-cball-request-id':trace,'x-cball-auth-status':'204'};
const identity = m => ({model:m.id, model_version:m.model_version, runtime_id:m.runtime_id});

async function check(browser) {
  const context = await browser.newContext({offline:true, serviceWorkers:'block', viewport:{width:1440,height:900}});
  const page = await context.newPage();
  page.setDefaultTimeout(8500);
  const errors = [], calls = [];
  let mode = 'ok', probes = 0;
  let recordEdit={state:'idle'}, submission;
  const management = {models:[voice.id,text.id],keys:[],revision:1,
    tags:{[voice.id]:[['Research','Alex'],['Teaching','Casey']]}};
  const marker = 'Fixture only <b>PRIVATE_NOTE</b>';
  page.on('pageerror', e => errors.push(e.name));
  await page.addInitScript(() => {
    window.writes = [];
    const interval = window.setInterval;
    window.setInterval=(callback,delay,...args)=>{
      if(delay===60000)window.minuteTick=callback;
      return interval(callback,delay,...args);
    };
    Object.defineProperty(navigator, 'clipboard', {value:{writeText:async t => window.writes.push(t)}});
  });
  async function handle(route) {
    const req = route.request(), url = new URL(req.url()), p = url.pathname;
    assert.equal(url.origin, origin);
    const send = (json, status=200, hdrs=headers) => route.fulfill({status, headers:hdrs, json});
    if (p === '/selfhost/') return route.fulfill({body:pageFile, contentType:'text/html; charset=utf-8'});
    if (p === '/selfhost/v1/models') {
      assert.equal(req.headers().authorization, undefined);
      return send({error:{code:'unauthorized'}}, 401);
    }
    assert.equal(req.headers()['x-cball-studio'], '1');
    if (p === '/selfhost/management') {
      if (mode === 'expired') return send({}, 401);
      if (req.method() === 'GET') return send(management);
      const body=req.postDataJSON();
      assert.equal(body.action,'tags');
      if(management.revision===1){
        assert.equal(body.model,voice.id);
        assert.deepEqual(body.notes,[marker,'']);
        assert.equal(body.display_version,'');
      }else if(body.model===voice.id+'-v2.0'){
        assert.deepEqual(body.notes,['v2 saved']);
        assert.equal(body.display_version,'');
      }else{
        assert.equal(body.model,text.id+'-q4');
        assert.deepEqual(body.notes,['']);
      }
      assert.deepEqual(body.pairs,management.tags[body.model]);
      management.display_versions??={};
      if(body.display_version)management.display_versions[body.model]=body.display_version;
      else delete management.display_versions[body.model];
      assert.equal(body.revision,management.revision);
      management.tag_notes={...management.tag_notes,[body.model]:body.notes};
      management.revision++;
      return send({data:management});
    }
    if (p === '/selfhost/inventory' && mode==='no-report') return send({},503);
    if (p === '/selfhost/inventory' && req.method()==='POST') {
      assert.equal(req.headers()['content-type'],'application/json');
      submission=req.postDataJSON();
      assert.equal(submission.revision,record.revision);
      recordEdit={state:'pending',id:'a'.repeat(16)};
      return send(recordEdit,202);
    }
    if (p === '/selfhost/inventory') return send({
      edit:recordEdit,
      architecture:mode==='bad-record'?{state:'unavailable'}:record,
      time:Date.now()/1000 - (mode==='old' ? 500 : 0), projects:{'cball-selfhost':[6,6]},
      images:Object.fromEntries(['asr','llm','llama','cball-gateway','portal','proxy'].map(k=>['cball-selfhost/'+k,['sample','running']])),
      versions:{'neuroai':{
        auto:mode.startsWith('auto-'),
        checked:Math.floor(Date.now()/1000)-(mode==='stale-ref' ? 90000 : mode==='auto-expired' ? 1300 : 0),
        failed:mode==='auto-failed',remote:'b'.repeat(40),
        components:{
          backend:{state:'verified',deployed:'b'.repeat(40)},
          frontend:{state:'changed',expected:'a'.repeat(40),observed:'PRIVATE_MARKER'},
          core:{state:'verified',deployed:'c'.repeat(40),comparison:'shared'}
        }},
        'selfhost-models':{state:'verified',deployed:'a'.repeat(40),remote:'a'.repeat(40),checked:Date.now()/1000,failed:false}},
      disk:[400,3666],gpu:[18000,32607]
    });
    if (p === '/selfhost/studio/models') return send({
      data:[mode==='drift'?{...voice,runtime_id:'wrong'}:voice,text]
    });
    assert.equal(req.method(),'POST');
    if (req.headers()['content-type'] === 'application/octet-stream') {
      assert.equal(req.postDataBuffer().length,4097);
      probes++;
      return send({error:{code:'unsupported_media_type',dispatched:false}},415);
    }
    if (p === '/selfhost/studio/chat/completions') {
      const body = req.postDataJSON();
      assert.equal(body.model,text.id);
      assert.equal(body.model_version,text.model_version);
      calls.push('chat');
      return send({...identity(text),choices:[{finish_reason:'stop',message:{content:'OK'}}]});
    }
    const bytes = req.postDataBuffer();
    const form = await new Response(bytes,{headers:{'content-type':req.headers()['content-type']}}).formData();
    const file = form.get('file'), pcm = Buffer.from(await file.arrayBuffer());
    assert.equal(file.name,'audio.wav');
    assert.equal(file.type,'audio/wav');
    assert.equal(pcm.toString('ascii',0,4),'RIFF');
    assert.equal(pcm.readUInt16LE(22),1);
    assert.equal(pcm.readUInt32LE(24),16000);
    assert.equal(pcm.readUInt16LE(34),16);
    assert.equal(pcm.readUInt32LE(40),pcm.length-44);
    assert.ok(pcm.length>4096 && pcm.subarray(44).some(x=>x!==0));
    assert.equal(form.get('model'),voice.id);
    assert.equal(form.get('model_version'),voice.model_version);
    assert.equal(form.get('expected_runtime_id'),voice.runtime_id);
    if (p.endsWith('/segment-suggestions')) {
      calls.push('suggest');
      const start_sec=Number(form.get('start_sec')),end_sec=Number(form.get('end_sec'));
      assert.equal(start_sec,Number(form.get('audio_offset_sec')));
      if(mode==='invalid-time') return send({...identity(voice),start_sec:0,end_sec,text:'語音測試'});
      return send({...identity(voice),start_sec,end_sec,text:'語音測試'});
    }
    assert.equal(p,'/selfhost/studio/audio/transcriptions');
    assert.equal(form.get('segment_mode'),'native_sentences');
    const [span] = JSON.parse(form.get('segments'));
    assert.equal(span.end,(pcm.length-44)/32000);
    calls.push('asr');
    if (mode==='fail') return send({error:{code:'PRIVATE_MARKER',message:'PRIVATE_MARKER'}},500,
                                    {...headers,'x-cball-auth-status':'413'});
    if (mode==='unavailable') return send({error:{dispatched:false,code:'worker_not_ready'}},503);
    if (mode==='wrong-id') return send({...identity(voice),runtime_id:'wrong',segments:[]});
    const segments=[{start:0,end:Math.min(span.end,1),speaker:'Adult',text:'語音測試'}];
    return send({...identity(voice),segment_mode:'native_sentences',segments});
  }
  await context.route('**/*', r => handle(r).catch(async e => {
    errors.push(e.message); await r.abort();
  }));
  const click = id => page.locator('#'+id).click();
  const wait = (sel,t) => page.locator(sel).filter({hasText:t}).first().waitFor();
  const copied = () => page.evaluate(()=>window.writes.at(-1));
  await page.goto(origin+'/selfhost/');
  await wait('#state','2 / 2');
  await page.selectOption('#models','0');
  await click('pickMic'); await click('record');
  await wait('#record','停止錄音');
  await page.waitForTimeout(1250);  // Capture audio, not a delay for UI readiness.
  await click('record'); await wait('#micStatus','已就緒');
  await click('run'); await wait('#result .segment','語音測試');
  await click('pickFile'); await page.setInputFiles('#file',wav);
  await page.waitForFunction(()=>document.getElementById('player').duration>1);
  await click('run'); await wait('#result .segment','語音測試');
  assert.deepEqual(calls,['asr','asr']);
  console.log('PASS fake microphone, native MediaRecorder, file upload, PCM16, model pins and result');
  mode = 'fail';
  await click('run'); await wait('#result','HTTP 500');
  assert.equal(await copied(),undefined);
  await click('copyDiagnostic');
  const report = await copied();
  for (const marker of [trace,'登入驗證','HTTP 500',voice.id]) assert.ok(report.includes(marker),marker);
  assert.doesNotMatch(report,/PRIVATE_MARKER|語音測試|audio\.wav|Bearer|cookie/i);
  mode='ok';
  await click('run'); await wait('#result .segment','語音測試');
  assert.equal(await page.locator('#copyDiagnostic').count(),0);
  assert.deepEqual(calls,['asr','asr','asr','asr']);
  calls.length=0;
  await page.locator('[data-page=health]').click();
  await wait('#healthSummary','尚未檢查');
  assert.equal(probes,0);
  const run = async id => {
    await click(id);
    await page.waitForFunction(()=>document.getElementById('health').getAttribute('aria-busy')==='false');
  };
  await run('checkBasic');
  assert.equal(probes,1);
  assert.deepEqual(calls,[]);
  await wait('#healthSummary','基本檢查通過');
  for (const issue of ['drift','old','expired']) {
    mode=issue;
    await run('checkFull');
    await wait('#healthSummary','未通過');
    assert.deepEqual(calls,[]);
  }
  for (const [issue,expected] of [['wrong-id',['asr']],['unavailable',['asr']],['invalid-time',['asr','suggest']]]) {
    mode=issue;
    await run('checkFull');
    await wait('#healthSummary','未通過');
    assert.deepEqual(calls,expected);
    calls.length=0;
  }
  mode='ok';
  await run('checkFull');
  await wait('#healthSummary','完整檢查通過');
  assert.deepEqual(calls,['asr','suggest','chat']);
  await click('copyHealth');
  assert.match(await copied(),/完整檢查通過/);
  assert.doesNotMatch(await copied(),/PRIVATE_MARKER|語音測試|audio\.wav|Bearer|cookie/i);
  if (process.env.CBALL_SCREENSHOTS) {
    const html = await page.evaluate(()=>{
      const doc = document.documentElement.cloneNode(true);
      doc.querySelectorAll('script').forEach(s=>s.remove());
      doc.querySelector('#copyHealth').textContent='複製報告給 AI';
      return '<!doctype html>'+doc.outerHTML;
    });
    fs.writeFileSync(path.join(process.env.CBALL_SCREENSHOTS,'inspect.html'),html);
  }
  for(const width of [1440,768,390,320]) {
    await page.setViewportSize({width,height:900});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true,'overflow '+width);
    if (process.env.CBALL_SCREENSHOTS) {
      await page.screenshot({path:path.join(process.env.CBALL_SCREENSHOTS,'health-'+width+'.png'),fullPage:true});
    }
  }
  await click('tabOps');
  await wait('#versions175','有新版可更新');
  const neuroRepo = process.env.CBALL_TEST_NEUROAI_REPO || 'example/neuroai';
  const version = key=>page.locator('#versions175 tr[data-service="'+key+'"]');
  assert.equal(await page.locator('#versions175 tr').count(),4);
  assert.match(await version('backend').innerText(),/一致/);
  assert.match(await version('frontend').innerText(),/部署內容異動/);
  assert.match(await version('core').innerText(),/有新版可更新/);
  assert.match(await version('core').innerText(),/僅共用程式/);
  assert.equal(await version('core').locator('a').last().getAttribute('href'),
               'https://github.com/'+neuroRepo+'/compare/'+'c'.repeat(40)+'...'+'b'.repeat(40));
  assert.equal(await version('backend').locator('a').first().getAttribute('href'),
               'https://github.com/'+neuroRepo+'/commit/'+'b'.repeat(40));
  assert.equal(await page.evaluate(()=>window.writes.length),2);
  await click('copyOps');
  assert.match(await copied(),/NeuroAI Core.*有新版可更新/);
  assert.match(await copied(),/RTX 5090/);
  assert.ok((await copied()).includes(record.revision));
  assert.doesNotMatch(await copied(),/ad-system|轉送目標|live\.json|備份用途|預同步資料庫|維護組|\/srv\/apps/);
  assert.match(await page.locator('#groups').innerText(),/cball-selfhost · 6 \/ 6/);
  assert.equal(await page.locator('#repos a').first().getAttribute('href'),'https://github.com/momonong/selfhost-models/tree/cball');
  assert.doesNotMatch(await copied(),/PRIVATE_MARKER|Bearer\s+(?!API。)|cookie|192\.168\./i);
  for(const width of [1440,768,390,320]) {
    await page.setViewportSize({width,height:900});
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'versions overflow '+width);
    if(process.env.CBALL_SCREENSHOTS) {
      await page.locator('#versions175').screenshot({path:path.join(process.env.CBALL_SCREENSHOTS,'versions-'+width+'.png')});
    }
  }
  if(process.env.CBALL_SCREENSHOTS) {
    const html=await page.evaluate(()=>{
      const doc=document.documentElement.cloneNode(true);
      doc.querySelectorAll('script').forEach(s=>s.remove());
      doc.querySelector('#copyOps').textContent='複製架構給 AI';
      return '<!doctype html>'+doc.outerHTML;
    });
    fs.writeFileSync(path.join(process.env.CBALL_SCREENSHOTS,'station.html'),html);
  }
  mode='stale-ref';
  await click('reloadOps');
  await wait('#versions175','版本紀錄過期');
  assert.doesNotMatch(await version('core').innerText(),/有新版可更新/);
  assert.match(await version('frontend').innerText(),/部署內容異動/);
  assert.match(await page.locator('.version-note').innerText(),/24 小時/);
  mode='auto-failed';
  await click('reloadOps');
  await wait('#versions175','GitHub 待核對');
  assert.doesNotMatch(await version('core').innerText(),/有新版可更新/);
  assert.match(await page.locator('.version-note').innerText(),/每 10 分鐘/);
  assert.doesNotMatch(await page.locator('.version-note').innerText(),/24 小時/);
  mode='auto-expired';
  await click('reloadOps');
  await wait('#versions175','版本紀錄過期');
  assert.match(await version('backend').innerText(),/版本紀錄過期/);
  assert.match(await version('selfhost').innerText(),/核對一致/);
  mode='auto-fresh';
  await click('reloadOps');
  await wait('#versions175','有新版可更新');
  assert.match(await version('backend').innerText(),/核對一致/);
  mode='old';
  await click('reloadOps');
  await wait('#versions175','工作站資料過期');
  await click('copyOps');
  assert.doesNotMatch(await copied(),/核對一致|有新版可更新/);
  assert.deepEqual(calls,['asr','suggest','chat']);
  console.log('PASS version drift, independent services, expiry, copy, 4 widths');
  const screenshot=async name=>{
    if(!process.env.CBALL_SCREENSHOTS)return;
    const html=await page.evaluate(()=>{
      const doc=document.documentElement.cloneNode(true);
      doc.querySelectorAll('script').forEach(s=>s.remove());
      return '<!doctype html>'+doc.outerHTML;
    });
    fs.writeFileSync(path.join(process.env.CBALL_SCREENSHOTS,name+'.html'),html);
  };
  mode='ok';
  await page.setViewportSize({width:1440,height:900});
  await page.locator('[data-page=connect]').click();
  await wait('#architectureHint',record.revision);
  const written=await page.evaluate(()=>window.writes.length);
  await click('readArchitecture');
  assert.equal(await page.evaluate(()=>window.writes.length),written);
  assert.match(await page.locator('#docText').inputValue(),/RTX 5090/);
  record.revision='123456789abc';
  record.services.push(['New service','demo','/new-test/','/private/fixture','可分享']);
  record.network.push(['INTERNAL','<b>PRIVATE_MARKER</b>','站內']);
  record.changes.push(['2026-12-22','Demo team','Internal only','Confirmed']);
  await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
  await wait('#docPreview','/new-test/');
  const refreshed=await page.locator('#docText').inputValue();
  assert.match(refreshed,/123456789abc/);
  assert.doesNotMatch(refreshed,/INTERNAL|PRIVATE_MARKER|Internal only|Demo team|\/private\/fixture/);
  await click('closeDoc');
  await click('copyArchitecture');
  assert.equal(await copied(),refreshed);
  await click('tabOps');
  await wait('#groups','/new-test/');
  await page.locator('.record-help summary').click();
  await wait('#changes','Internal only');
  assert.match(await page.locator('#changes article').first().innerText(),/Demo team/);
  await page.locator('.record-help summary').click();
  assert.match(await page.locator('#network').innerText(),/<b>PRIVATE_MARKER<\/b>/);
  assert.equal(await page.locator('#network b').filter({hasText:'PRIVATE_MARKER'}).count(),0);
  await click('copyOps');
  assert.equal(await copied(),refreshed);
  const recordDialog=page.locator('#recordDialog');
  const inspectEditor=async name=>{
    for(const width of [1440,390,320]){
      await page.setViewportSize({width,height:width===1440?900:844});
      assert.ok(await recordDialog.evaluate(el=>el.scrollWidth<=el.clientWidth),'record form overflow '+width);
      if(process.env.CBALL_SCREENSHOTS && width>320)
        await recordDialog.screenshot({path:path.join(process.env.CBALL_SCREENSHOTS,name+'-'+width+'.png')});
    }
    await page.setViewportSize({width:1440,height:900});
  };
  await click('editRecord');
  await page.selectOption('#recordItem','new');
  assert.equal(await page.locator('#recordValues select').inputValue(),'站內');
  await page.selectOption('#recordItem',String(record.services.length-1));
  const description=page.locator('#recordValues input').nth(2);
  await description.fill('/new-location/');
  await page.evaluate(()=>window.minuteTick());
  await wait('#groups','/new-test/');
  assert.equal(await description.inputValue(),'/new-location/');
  await inspectEditor('station-fields');
  await click('recordNext');
  await wait('#recordDiff','/new-test/');
  await wait('#recordDiff','/new-location/');
  await click('recordBack');
  await page.locator('#recordValues input').nth(3).fill('/private/updated');
  await click('recordNext');
  assert.equal(await page.inputValue('#changeLocation'),'/private/updated');
  assert.equal(await page.textContent('#sharePreview'),'New service · /new-location/');
  await page.fill('#changeVersion','demo-2');
  await page.fill('#changeReason','Internal note');
  await page.fill('#changeVerification','Test passed');
  await page.fill('#changeOwner','Fixture');
  await click('recordNext');
  assert.equal(submission,undefined);
  await page.check('#confirmShare');
  await inspectEditor('station-review');
  await click('recordNext');
  await wait('#editStatus','等待主機寫入');
  assert.ok(await page.isDisabled('#editRecord'));
  assert.deepEqual(submission,{table:'services',action:'update',index:record.services.length-1,
    revision:record.revision,values:['New service','demo','/new-location/','/private/updated','可分享'],
    share_confirmed:true,service:'New service',location:'/private/updated',version:'demo-2',owner:'Fixture',
    reason:'Internal note',verification:'Test passed'});
  await click('copyOps');
  assert.equal(await copied(),refreshed);
  recordEdit={...recordEdit,state:'rejected',error:'請修正'};
  await click('reloadOps');
  await wait('#editStatus','請修正');
  await click('editRecord');
  assert.equal(await page.inputValue('#changeOwner'),'Fixture');
  await click('recordNext');
  await wait('#editStatus','等待主機寫入');
  record.services[submission.index]=submission.values;
  record.revision='abcd56789abc';
  recordEdit={...recordEdit,state:'applied',revision:record.revision};
  await click('reloadOps');
  await wait('#editStatus','已寫入');
  await wait('#groups','/new-location/');
  await click('copyOps');
  assert.match(await copied(),/\/new-location\//);
  assert.doesNotMatch(await copied(),/Internal note|\/private\/updated/);
  await click('editRecord');
  await page.selectOption('#recordTable','dirs');
  await page.check('#removeRecord');
  await click('recordNext');
  await wait('#recordDiff','移除');
  record.revision='bbcd56789abc';
  await page.evaluate(()=>window.minuteTick());
  await wait('#recordError','架構已更新');
  await page.keyboard.press('Escape');
  console.log('PASS station edit, diff, share confirmation, stale drafts, receipt and 3 widths');
  mode='bad-record';
  await page.evaluate(()=>window.minuteTick());
  await wait('#recordStamp','無法讀取');
  assert.ok(await page.isDisabled('#editRecord'));
  assert.ok(await page.locator('#copyOps').isDisabled());
  assert.equal(await page.locator('#groups').textContent(),'');
  assert.match(await page.locator('#gpu').innerText(),/18000/);
  assert.match(await version('backend').innerText(),/核對一致/);
  mode='no-report';
  await click('reloadOps');
  await wait('#updated','讀取失敗');
  assert.equal(await page.locator('#gpu').innerText(),'—');
  mode='ok';
  await page.locator('[data-page=connect]').click();
  await wait('#architectureHint',record.revision);
  console.log('PASS changing architecture, guide preview, both copy actions, private rows, errors and recovery');
  const copies=page.locator('#guides .guide-copy');
  await copies.evaluateAll(buttons=>Promise.all(buttons.flatMap(b=>b.getAnimations().map(a=>a.finished))));
  const styles=await copies.evaluateAll(buttons=>buttons.map(b=>{
    const s=getComputedStyle(b);return [s.backgroundColor,s.color,s.borderColor].join(' ');
  }));
  assert.equal(styles.length,4);
  assert.equal(new Set(styles).size,1,'all four AI copies have the same priority');
  await screenshot('guides');
  await page.locator('[data-page=labels]').click();
  await wait('#modelList','Research');
  const table=page.locator('#modelList'), viewer=page.locator('#noteViewer');
  const notes=table.locator('.readNote');
  const edit=page.getByRole('button',{name:'編輯標籤 '+voice.id,exact:true});
  const matchesCard=button=>{
    const card=button.closest('.model-card');
    const accent=getComputedStyle(card.querySelector('.model-trace')).color;
    return getComputedStyle(button.querySelector('span')).color===accent
      && getComputedStyle(button.querySelector('svg path')).stroke===accent;
  };
  assert.equal(await notes.count(),0);
  await edit.hover();
  assert.ok(await edit.evaluate(matchesCard),'edit label and pencil keep the model color on hover');
  await edit.click();
  const editor=page.locator('#editor');
  const memo=editor.locator('textarea').first();
  assert.equal(await memo.isVisible(),false);
  await editor.locator('summary').first().click();
  await memo.fill(marker);
  await editor.locator('summary').first().click();
  assert.equal(await memo.isVisible(),false);
  await click('applyEdit');
  await wait('#notice','已儲存');
  assert.equal(await page.locator('#toggleNotes,#noteHeading').count(),0);
  assert.equal(await notes.count(),1);
  assert.doesNotMatch(await table.innerHTML(),/PRIVATE_NOTE/);
  await notes.first().click();
  assert.equal(await viewer.locator('#noteText').textContent(),marker);
  assert.equal(await viewer.locator('#noteText b').count(),0);
  assert.match(await viewer.innerText(),/Research/);
  await page.keyboard.press('Escape');
  assert.equal(await viewer.isVisible(),false);
  assert.equal(await viewer.locator('#noteText').textContent(),'');
  assert.ok(await notes.first().evaluate(x=>x===document.activeElement));
  const filterBy=mode=>page.locator('#modelFilter [data-filter="'+mode+'"]').click();
  await filterBy('pending');
  await wait('#noModels','沒有符合');
  await filterBy('all');

  const longNote='PRIVATE_NOTE\n'+'長'.repeat(180)+'\n'+'a'.repeat(106);
  assert.equal(longNote.length,300);
  const ids=['whisper-all19-v1.9','whisper-all19-v2.0','whisper-all19-v2.1',
             'whisper-all19-zh-tw-interview-202612-v2.2-rc1','whisper-small-v1.0',
             'whisper-all19-v2.10-rc2','whisper-all19-v2.10','whisper-all19-v2.9'];
  for(const id of ids){
    management.tags[id]=[['Research','Alex']];
    management.tag_notes[id]=[longNote];
  }
  management.tag_notes[voice.id][1]='Casey only';
  management.tags[ids[1]]=[['V2 project','Riley']];
  management.tag_notes[ids[1]]=['Only for 2.0'];
  const q4=text.id+'-q4', q8=text.id+'-q8';
  management.tags[q8]=[['Review','Alex']];
  management.tags[q4]=[['Teaching','Casey']];
  management.display_versions[voice.id]='v1.0';
  await page.locator('[data-page=connect]').click();
  await page.locator('[data-page=labels]').click();
  await wait('#modelList',ids[4]);
  const cards=table.locator('.model-card');
  const cardIds=()=>cards.evaluateAll(nodes=>nodes.map(n=>n.getAttribute('aria-label')));
  const firstCard=cards.filter({has:page.locator('select[aria-label="切換 whisper-all19 的版本"]')});
  const choose=firstCard.locator('select');
  assert.deepEqual(await cardIds(),[text.id,q4,q8,ids[6],ids[3],ids[4]]);
  assert.deepEqual(await choose.locator('option').allTextContents(),
    ['v2.10','v2.10-rc2','v2.9','v2.1','v2.0','v1.9','v1.0']);
  assert.equal(await choose.inputValue(),ids[6]);
  assert.equal(await notes.count(),3);
  const gemma=table.locator('[aria-label="'+q4+'"]'), other=table.locator('[aria-label="'+q8+'"]');
  const versionBadge=gemma.locator('.model-version');
  const versionField=editor.getByRole('textbox',{name:'版本號（選填）',exact:true});
  assert.equal(await table.locator('[data-kind=llm] select').count(),0);
  assert.match(await gemma.innerText(),/量化 Q4/);
  assert.match(await other.innerText(),/量化 Q8/);
  assert.equal(await versionBadge.isVisible(),false);
  await gemma.locator('.edit-tags').click();
  assert.equal(await versionField.inputValue(),'');
  assert.equal(await versionField.getAttribute('maxlength'),'32');
  await versionField.fill('  Lab-R2.7  ');
  await click('applyEdit');
  await editor.waitFor({state:'hidden'});
  assert.match(await versionBadge.innerText(),/Lab-R2\.7/);
  assert.equal(await other.locator('.model-version').isVisible(),false);
  assert.match(await other.innerText(),/Review/);
  await page.locator('[data-page=connect]').click();
  await page.locator('[data-page=labels]').click();
  const lookup=page.locator('#modelSearch');
  await lookup.fill('lab-r2');
  assert.equal(await cards.count(),1);
  assert.equal(await gemma.locator('.model-identity').innerText(),q4);
  assert.match(await gemma.innerText(),/量化 Q4/);
  await gemma.locator('.edit-tags').click();
  assert.equal(await versionField.inputValue(),'Lab-R2.7');
  await versionField.fill('');
  await click('applyEdit');
  await editor.waitFor({state:'hidden'});
  assert.equal(await cards.count(),0);
  await click('clearFilter');
  assert.equal(await versionBadge.isVisible(),false);
  assert.deepEqual(management.display_versions,{[voice.id]:'v1.0'});
  management.display_versions[q8]='Lab-private-fixture';
  assert.doesNotMatch(await table.innerHTML(),/PRIVATE_NOTE|Casey only|Only for 2.0/);
  await choose.selectOption(ids[1]);
  assert.ok((await firstCard.innerText()).includes(ids[1]));
  assert.match(await firstCard.innerText(),/V2 project/);
  assert.doesNotMatch(await firstCard.innerText(),/Research/);
  await firstCard.locator('.readNote').click();
  assert.equal(await viewer.locator('#noteText').textContent(),'Only for 2.0');
  await page.keyboard.press('Escape');
  await firstCard.getByRole('button',{name:'編輯標籤 '+ids[1],exact:true}).click();
  assert.equal(await editor.locator('.tag-id').textContent(),ids[1]);
  assert.equal(await memo.isVisible(),false);
  await editor.locator('summary').first().click();
  assert.equal(await memo.inputValue(),'Only for 2.0');
  await memo.fill('v2 saved');
  await click('applyEdit');
  await editor.waitFor({state:'hidden'});
  assert.equal(await choose.inputValue(),ids[1]);
  assert.deepEqual(management.tag_notes[ids[1]],['v2 saved']);
  assert.deepEqual(management.tag_notes[voice.id],[marker,'Casey only']);
  await choose.selectOption(ids[0]);
  await firstCard.locator('.readNote').click();
  assert.equal(await viewer.locator('#noteText').textContent(),longNote);
  await page.keyboard.press('Escape');
  await choose.selectOption(ids[1]);
  await firstCard.locator('.readNote').click();
  assert.equal(await viewer.locator('#noteText').textContent(),'v2 saved');
  await page.keyboard.press('Escape');
  assert.match(await firstCard.innerText(),/尚未部署/);
  await filterBy('registered');
  assert.equal(await cards.count(),2);
  assert.equal(await table.locator('select').count(),0);
  await filterBy('all');
  assert.equal(await choose.inputValue(),ids[1]);
  const search=page.locator('#modelSearch');
  await search.fill('Riley');
  assert.deepEqual(await cardIds(),[ids[1]]);
  assert.equal(await table.locator('select').count(),0);
  await search.fill('PRIVATE_NOTE');
  await wait('#noModels','沒有符合');
  await click('clearFilter');
  assert.deepEqual(await cardIds(),[text.id,q4,q8,ids[1],ids[3],ids[4]]);
  await search.fill('V2.2-rc1');
  assert.equal(await cards.count(),1);
  assert.ok((await table.innerText()).includes(ids[3]));
  await filterBy('registered');
  await wait('#noModels','沒有符合');
  await filterBy('all');
  await search.fill('');
  await choose.selectOption(voice.id);
  await screenshot('labels');
  for(const width of [1440,1024,844,768,390,375,320]) {
    await page.setViewportSize({width,height:width===844?390:900});
    await page.emulateMedia({reducedMotion:width===375?'reduce':'no-preference',colorScheme:width===390?'dark':'light'});
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'notes overflow '+width);
    const lightPicker=await choose.evaluate(select=>{
      const style=getComputedStyle(select);
      return style.colorScheme==='light' && style.backgroundColor==='rgb(255, 255, 255)' &&
        [...select.options].every(option=>{
          const s=getComputedStyle(option);
          return ['rgb(255, 255, 255)','rgb(229, 244, 236)'].includes(s.backgroundColor)
            && s.color==='rgb(24, 43, 39)';
        });
    });
    assert.ok(lightPicker,'readable version menu '+width);
    if(width===390&&await page.evaluate(()=>CSS.supports('appearance','base-select'))){
      await choose.click();
      assert.ok(await choose.evaluate(s=>s.matches(':open') &&
        getComputedStyle(s,'::picker(select)').backgroundColor==='rgb(255, 255, 255)'));
      await page.keyboard.press('Escape');
      assert.equal(await choose.inputValue(),voice.id);
    }
    assert.ok(await table.locator('button,select').evaluateAll(nodes=>nodes.every(el=>{
      const rect=el.getBoundingClientRect();
      return rect.width>=44 && rect.height>=44;
    })),'control size '+width);
    assert.ok(await cards.evaluateAll(nodes=>nodes.every(el=>el.scrollWidth<=el.clientWidth)),'card overflow '+width);
    assert.ok(await cards.evaluateAll(nodes=>nodes.every(card=>{
      const edit=card.querySelector('.model-banner .edit-tags');
      if(!edit?.querySelector('svg') || edit.innerText.trim()!=='編輯' || card.querySelector('.tag-head button'))return false;
      const button=edit.getBoundingClientRect(), label=edit.querySelector('span').getBoundingClientRect();
      const status=card.querySelector('.model-status').getBoundingClientRect();
      const banner=card.querySelector('.model-banner').getBoundingClientRect();
      return label.width>1 && label.height>1 && button.bottom<=status.top && status.bottom<=banner.bottom
        && Math.abs(button.right-status.right)<=6 && banner.right-button.right<=24 && button.top-banner.top<=20;
    })),'edit and status placement '+width);
    if(width===1440||width===320){
      for(const button of await table.locator('.edit-tags').all()){
        assert.ok(await button.evaluate(matchesCard),'edit label and pencil use the model color '+width);
      }
    }
    const fitsLargeText=await page.locator('#labels').evaluate(section=>{
      const root=document.documentElement, original=root.style.fontSize;
      try{
        root.style.fontSize='200%';
        const separated=[...section.querySelectorAll('.model-banner')].every(banner=>{
          const actions=banner.querySelector('.model-actions').getBoundingClientRect();
          const title=banner.querySelector('.model-title');
          return [title,...title.querySelectorAll('h2,select,small')].every(el=>el.getBoundingClientRect().right<=actions.left);
        });
        return separated && [section,...section.querySelectorAll('#modelFilter, .model-card, .model-banner, .tag-line')]
          .every(el=>el.scrollWidth<=el.clientWidth+1);
      }finally{root.style.fontSize=original}
    });
    assert.ok(fitsLargeText,'model labels overflow at 200% text size '+width);
    await choose.selectOption(ids[2]);
    assert.ok((await firstCard.innerText()).includes(ids[2]));
    await choose.selectOption(voice.id);
    assert.ok(await table.locator('.tag-person').first().evaluate(x=>x.offsetHeight<35),
              'short user name wraps '+width);
    const longRow=cards.filter({hasText:ids[3]});
    const height=await table.evaluate(t=>t.offsetHeight);
    await longRow.locator('.readNote').click();
    assert.equal(await viewer.locator('#noteText').textContent(),longNote);
    assert.ok((await viewer.innerText()).includes(ids[3]));
    assert.doesNotMatch(await viewer.innerText(),/Casey only/);
    assert.ok(await viewer.evaluate(el=>el.scrollWidth<=el.clientWidth && el.offsetHeight<=innerHeight),
              'long note viewport '+width);
    assert.equal(await table.evaluate(t=>t.offsetHeight),height);
    if(width===390) await page.mouse.click(2,2);
    else await viewer.getByRole('button',{name:'關閉'}).click();
    assert.equal(await viewer.isVisible(),false);
    await firstCard.locator('.readNote').nth(1).click();
    assert.equal(await viewer.locator('#noteText').textContent(),'Casey only');
    assert.match(await viewer.innerText(),/Teaching/);
    await page.keyboard.press('Escape');
    assert.equal(await table.evaluate(t=>t.offsetHeight),height);
    await edit.click();
    assert.equal(await editor.locator('textarea:visible').count(),0);
    await editor.locator('summary').first().click();
    assert.equal(await memo.inputValue(),marker);
    assert.ok((await memo.boundingBox()).height<=132,'short note should leave the other controls visible');
    assert.ok(await editor.evaluate(el=>el.scrollWidth<=el.clientWidth),'edit overflow '+width);
    if(process.env.CBALL_SCREENSHOTS) {
      await editor.screenshot({path:path.join(process.env.CBALL_SCREENSHOTS,'edit-'+width+'.png')});
    }
    await editor.locator('summary').nth(1).click();
    assert.equal(await editor.locator('textarea:visible').count(),1);
    assert.equal(await memo.isVisible(),false);
    await page.keyboard.press('Escape');
  }
  // Refresh after an explicit selection. A manual version wins over the ID suffix.
  const q4old=q4+'-v1.9', q4next=q4+'-v2.0';
  management.tags[q4old]=[['Release','A']];
  management.tags[q4next]=[['Release','B']];
  management.display_versions[q4old]='v3.0';
  await page.locator('[data-page=connect]').click();
  await page.locator('[data-page=labels]').click();
  const q4Versions=table.getByRole('combobox',{name:'切換 '+q4+' 的版本',exact:true});
  await q4Versions.waitFor();
  assert.equal(await choose.inputValue(),ids[6]);
  assert.equal(await q4Versions.inputValue(),q4old);
  assert.deepEqual(await q4Versions.locator('option').allTextContents(),['v3.0','v2.0']);
  assert.deepEqual((await cardIds()).slice(0,4),[text.id,q4,q4old,q8]);
  await q4Versions.selectOption(q4next);
  assert.match(await table.locator('[aria-label="'+q4next+'"]').innerText(),/量化 Q4/);
  assert.match(await other.innerText(),/量化 Q8/);
  await page.locator('[data-page=connect]').click();
  for(const button of await copies.all()){
    const before=await page.evaluate(()=>window.writes.length);
    await button.click();
    assert.equal(await page.evaluate(()=>window.writes.length),before+1);
    assert.doesNotMatch(await copied(),/PRIVATE_NOTE|Casey|Alex|v2 saved|V2 project|Riley|Lab-private-fixture/);
  }
  assert.deepEqual(calls,['asr','suggest','chat']);
  console.log('PASS matching guide actions, single-note dialog, 300 characters, sorted ID cards, independent quantization, latest versions and light menu, search, editing, escaping, 7 widths and privacy');
  assert.deepEqual(errors,[]);
  console.log('PASS diagnostics, explicit copy, health check, no GPU on failure, 3 pinned probes, 4 widths');
}

// No model or key is created. Only the admin registry response and capability flags are fixtures.
async function checkModelTypes(browser){
  const context=await browser.newContext({offline:true,serviceWorkers:'block',viewport:{width:1440,height:1000}});
  const page=await context.newPage(), errors=[];
  page.setDefaultTimeout(5000);
  page.on('pageerror',e=>errors.push(e.name));
  const cases=[
    ['qwen-v1',{chat:true},'llm','文字生成'],
    ['qwen-v2',{chat:true,vision:true},'vlm','多模態'],
    ['generic-asr',{transcription:true},'asr','語音辨識'],
    ['generic-tts',{text_to_speech:true},'tts','語音合成'],
    ['generic-camera',{object_detection:true},'vision','視覺辨識'],
    ['generic-search',{embeddings:true},'embedding','向量嵌入'],
    ['generic-paint',{image_generation:true},'image_generation','圖像生成'],
    ['generic-unknown',{chat:false,transcription:'true'},'other','其他'],
    ['whisper-demo',{chat:true},'llm','文字生成']
  ];
  const data=cases.map(([id,capabilities])=>({...text,id,capabilities}));
  const registry={models:data.map(m=>m.id),keys:[],revision:1,tags:{},model_types:{}};
  let release;
  const gate=new Promise(resolve=>{release=resolve});
  await context.route('**/*',async route=>{
    const req=route.request(), url=new URL(req.url());
    if(url.origin===origin){
      if(url.pathname==='/selfhost/')return route.fulfill({body:pageFile,contentType:'text/html; charset=utf-8'});
      if(url.pathname==='/selfhost/studio/models'){
        await gate;
        return route.fulfill({json:{data},headers});
      }
      if(url.pathname==='/selfhost/management'){
        if(req.method()==='GET')return route.fulfill({json:registry});
        const body=req.postDataJSON();
        assert.equal(body.action,'tags');
        assert.equal(body.revision,registry.revision);
        assert.deepEqual(body.pairs,[]);
        assert.deepEqual(body.notes,[]);
        if(body.model_type==='auto')delete registry.model_types[body.model];
        else registry.model_types[body.model]=body.model_type;
        registry.revision++;
        return route.fulfill({json:{data:registry}});
      }
    }
    errors.push('unexpected request');
    return route.abort();
  });
  const labels=()=>page.locator('[data-page=labels]').click();
  const card=id=>page.locator('#modelList .model-card[aria-label="'+id+'"]');
  const dialog=page.locator('#editor');
  const type=dialog.getByRole('combobox',{name:'模型類型',exact:true});
  const save=async()=>{await page.locator('#applyEdit').click();await dialog.waitFor({state:'hidden'})};
  await page.goto(origin+'/selfhost/');
  await labels();
  // Registry loads before the asynchronous studio catalog.
  await card('qwen-v2').waitFor();
  assert.equal(await card('qwen-v2').getAttribute('data-kind'),'other');
  release();
  await card('qwen-v2').locator('.model-category').filter({hasText:'多模態'}).waitFor();
  const checkType=async ([id,,kind,label])=>{
    assert.equal(await card(id).getAttribute('data-kind'),kind,id);
    assert.equal(await card(id).locator('.model-category').innerText(),label);
    assert.equal(await card(id).locator('.model-symbol svg').count(),1);
    assert.ok(await card(id).locator('.model-trace path').count()>0);
  };
  for(const info of cases.slice(1))await checkType(info);
  const picker=page.getByRole('combobox',{name:'切換 qwen 的版本'});
  await picker.selectOption('qwen-v1');
  await checkType(cases[0]);
  await card('qwen-v1').locator('.edit-tags').click();
  assert.equal(await type.inputValue(),'auto');
  assert.equal(await type.locator('option').count(),9);
  await type.selectOption('other');
  await save();
  assert.deepEqual(registry.model_types,{'qwen-v1':'other'});
  await picker.selectOption('qwen-v2');
  await checkType(cases[1]);
  await picker.selectOption('qwen-v1');
  await checkType(['qwen-v1',{},'other','其他']);
  await card('qwen-v1').locator('.edit-tags').click();
  assert.equal(await type.inputValue(),'other');
  await type.selectOption('auto');
  await save();
  await checkType(cases[0]);
  await page.setViewportSize({width:375,height:740});
  await page.emulateMedia({colorScheme:'dark',reducedMotion:'reduce'});
  await page.locator('#newLabel').click();
  await dialog.getByRole('textbox',{name:'模型 ID'}).fill('custom-upload');
  await type.selectOption('embedding');
  assert.ok(await type.evaluate(s=>s.offsetHeight>=44&&getComputedStyle(s).backgroundColor==='rgb(255, 255, 255)'));
  await save();
  assert.deepEqual(registry.model_types,{'custom-upload':'embedding'});
  await page.reload();
  await labels();
  await card('custom-upload').waitFor();
  await checkType(['custom-upload',{},'embedding','向量嵌入']);
  assert.match(await card('custom-upload').innerText(),/尚未部署/);
  await page.locator('#modelSearch').fill('向量嵌入');
  await page.locator('#modelList .model-card').nth(1).waitFor();
  assert.equal(await page.locator('#modelList .model-card').count(),2);
  await card('custom-upload').locator('.edit-tags').click();
  assert.equal(await type.inputValue(),'embedding');
  await type.selectOption('auto');
  await save();
  assert.equal(await card('custom-upload').count(),0);
  assert.deepEqual(registry.model_types,{});
  assert.deepEqual(errors,[]);
  await context.close();
  console.log('PASS eight types, delayed catalog, version-specific override and reset, mobile pre-registration and search');
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CBALL_TEST_BROWSER || undefined,
    headless:true, args:['--disable-background-networking','--disable-gpu','--disable-extensions',
      '--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream','--use-file-for-fake-audio-capture='+wav]});
  try { await check(browser); await checkModelTypes(browser); } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
