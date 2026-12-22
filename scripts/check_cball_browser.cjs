// Headless Chromium, no network. The browser records only the bundled synthetic speech.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');

const pageFile = fs.readFileSync(process.argv[2]);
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
  page.on('pageerror', e => errors.push(e.name));
  await page.addInitScript(() => {
    window.writes = [];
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
      assert.equal(req.method(), 'GET');
      if (mode === 'expired') return send({}, 401);
      return send({models:[voice.id,text.id],keys:[],tags:{},revision:1});
    }
    if (p === '/selfhost/inventory') return send({
      time:Date.now()/1000 - (mode==='old' ? 500 : 0), projects:{'cball-selfhost':[6,6]},
      images:Object.fromEntries(['asr','llm','llama','cball-gateway','portal','proxy'].map(k=>['cball-selfhost/'+k,['sample','running']])),
      versions:{'neuroai':{
        checked:Math.floor(Date.now()/1000)-(mode==='stale-ref' ? 90000 : 0), failed:false,remote:'b'.repeat(40),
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
  mode='old';
  await click('reloadOps');
  await wait('#versions175','工作站資料過期');
  await click('copyOps');
  assert.doesNotMatch(await copied(),/核對一致|有新版可更新/);
  assert.deepEqual(calls,['asr','suggest','chat']);
  console.log('PASS version drift, independent services, expiry, copy, 4 widths');
  assert.deepEqual(errors,[]);
  console.log('PASS diagnostics, explicit copy, health check, no GPU on failure, 3 pinned probes, 4 widths');
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CBALL_TEST_BROWSER || undefined,
    headless:true, args:['--disable-background-networking','--disable-gpu','--disable-extensions',
      '--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream','--use-file-for-fake-audio-capture='+wav]});
  try { await check(browser); } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
