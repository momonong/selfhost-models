// The record and the deployment rows must come from the same inventory response.
// Explicit opt-in per row. Never copy Compose IDs, deployment paths or change notes.
const sharedRecordLine={
 network:([name,desc])=>name+' · '+desc,
 services:([name,,desc])=>name+' · '+desc,
 repos:([name,repo,branch,desc])=>
   [name,repo==='-'?'':'github.com/'+repo,branch==='-'?'':branch,desc].filter(Boolean).join(' · '),
 dirs:([name,path,desc])=>[name,path,desc].join(' · ')
};
function architecture(){
 const doc=versionSnapshot.architecture;
 const lines=['# CBALL 175 工作站架構 · 分享版',
   '架構紀錄 '+doc.changes.at(-1)[0]+' · '+doc.revision];
 if(!freshInventory(versionSnapshot))lines.push('工作站資料過期，請向維護者確認現況。');
 function section(title,key){
   const shared=doc[key].filter(row=>row.at(-1)==='可分享');
   if(shared.length)lines.push('## '+title,...shared.map(sharedRecordLine[key]));
 }
 section('主機與網路','network');
 section('服務與責任','services');
 section('程式庫','repos');
 section('資料與維運目錄','dirs');
 lines.push('## 部署版本',shareVersions(),
   '請勿分享實際設定檔、金鑰或個案。這份說明不授權部署、讀取私有資料或重啟服務。');
 return lines.join('\n');
}

function updateArchitectureGuide(available){
 for(const button of [el('copyOps'),el('readArchitecture'),el('copyArchitecture')])button.disabled=!available;
 el('architectureHint').textContent=available?'服務分工、程式庫與目錄 · '+versionSnapshot.architecture.revision:
   '架構紀錄無法讀取，請到「工作站架構」更新狀態。';
 if(!el('docDialog').open||el('docTitle').textContent!=='工作站架構')return;
 const text=available?architecture():'架構紀錄無法讀取，請關閉後重試。';
 if(el('docText').value===text)return;
 const position=el('docPreview').scrollTop;
 writeDoc('工作站架構',text);
 el('docPreview').scrollTop=position;
 el('again').disabled=!available;
 el('docStatus').textContent=available?'架構紀錄或版本已更新。':'';
}

// The project API and the studio have different credentials. The examples use
// only the public API, even when the page is previewed from a local file.
const quickstart = () => [
  '# 接入 CBALL 175 · 給 AI 開發工具',
  '請先檢查目前專案的後端、設定方式和測試，再依既有架構接入 CBALL。若還沒有專案 API Key，先列出要向管理員申請的模型和用途。不要向使用者索取金鑰內容。',
  '## 連線與授權',
  '設定 CBALL_BASE_URL=' + defaultBase + '。CBALL_API_KEY_FILE 指向後端唯讀的金鑰檔。只從後端送出 Authorization: Bearer <從檔案讀取>。保留 TLS 驗證，禁止跟隨重新導向。金鑰不可出現在前端、Git、日誌或 AI 對話中。',
  '請使用專案 API，不使用工作台的 Cookie、管理員帳密、Studio 或 NeuroAI 私網。接入現有模型不需要在 175 上部署服務。',
  '## 完成條件',
  '1. GET /models 以這把金鑰的 data 為準。比對已核准的 id、model_version、runtime_id、capabilities 和 ready=true。不要自動切換到其他版本或模型。',
  '2. 依需求選用 POST /chat/completions、/audio/transcriptions 或 /audio/segment-suggestions。先用合成內容測試。成功後仍須核對 model、model_version、runtime_id，身分不符就停止採用結果。',
  '3. 測試金鑰無效、權限不足、版本變更和斷線。只有明確未派送的暫時性失敗才能有限重試。派送不明時保留工作，不自動重送。回報實測範圍與待驗證項目，不列出金鑰或真實輸入。',
  '## 需要在 175 部署新服務時',
  '另與維護者確認負責人、程式庫、路由、儲存目錄與 GPU 需求。使用獨立 Compose 專案、固定映像、健康檢查及回復設定，由既有 Nginx 轉送。勿佔用主機 80、443 或公開資料庫與模型埠。部署需另行核准。',
  useDoc()
].join('\n\n');

// The generic laptop gateway example is not the production registry on 175.
function addDoc() {
  return [
    '# 新增模型到 CBALL 175',
    '先確認需求。若模型已在工作台登錄，只需由管理員在「API Key 管理」調整專案權限。若只有標籤而尚未部署，請依下列流程交給維護者。',
    '## 1. 說明用途與歸屬',
    '提供模型 ID、來源、授權、固定版本、用途、語言、輸入輸出、推論套件、權重格式、顯存需求和測試樣本。列出要開放給哪些專案。到「模型標籤」登錄專案與使用者，可填多組。標籤只記錄歸屬。',
    '## 2. 由維護者準備執行環境',
    '在 selfhost-models 的 cball 分支核對 docs/cball.md 和 deploy/cball/workstation/README.md。確認是否已有相容的 worker。一般 Whisper 使用 faster_whisper，微調 All19 使用 all19_hf，本站 Gemma 使用 llama-server 轉接程式。新架構需先實作並測試對應的轉接程式。',
    '唯讀掛載已核准的權重。manifest 記錄 model、backend、各檔相對路徑與 SHA-256、套件版本。以 manifest 原始位元組的 SHA-256 作為 model_version。runtime_id 識別映像、參數及硬體配置。',
    '## 3. 登錄與測試',
    '先在隔離環境讓 gateway 與 worker 使用相同的模型 ID、model_version、runtime_id、backend 與連線設定。保留已有服務和授權，為新 worker 配置獨立憑證、執行槽、逾時與暫存上限。不要在運行中的工作站重跑初始化。',
    '用合成輸入驗證模型能力、回應格式和執行身分。確認新舊模型能共用資源，再由維護者安排上線和回復方式。',
    '## 4. 開放給專案',
    '在「API Key 管理」授權指定模型，分別以有權和無權的專案驗收。確認 GET /models 只列允許的項目，ready=true 且一次推論成功。交付 API 位址、模型與版本、上限及「模型使用」說明。金鑰另走安全管道。'
  ].join('\n\n');
}

const catalogCode = `import os
from pathlib import Path
import requests

key = Path(os.environ["CBALL_API_KEY_FILE"]).read_text().strip()
response = requests.get(
    "${defaultBase}/models",
    headers={"Authorization": "Bearer " + key},
    allow_redirects=False, timeout=15,
)
if response.status_code != 200:
    raise SystemExit(f"HTTP {response.status_code}")
for model in response.json()["data"]:
    print(model["id"], model["ready"], model["capabilities"])
    print(model["model_version"], model["runtime_id"])`;
el('catalogCode').textContent = catalogCode;

const guideExamples = {
  chat: ['gemma-3-12b-it', '在 messages 放一句測試文字，例如「請用一句話介紹自己」。',
    '從 choices[0].message.content 讀取回答，用 finish_reason 確認是否完整。'],
  transcription: ['whisper-all19', '上傳 16 kHz、單聲道、16 位元 PCM WAV。All19 還需要每段的起訖秒數與角色，例如 0 到 2 秒由 Adult 說話。',
    '從 segments 讀取逐句時間、文字與角色。一段錄音可能沒有句子，也可能有多句。'],
  segment_suggestions: ['whisper-all19', '假設上傳的片段從原檔第 12 秒開始。要重聽第 13 到 15 秒，填入 audio_offset_sec=12、start_sec=13、end_sec=15。',
    '從 text 取得這一段的建議文字。使用者確認後，再由你的應用程式決定是否寫入。']
};
function guideExample(task) {
  for (const button of el('guideTasks').children) {
    button.setAttribute('aria-pressed', String(button.dataset.task === task));
  }
  const [model, input, output] = guideExamples[task];
  el('taskRoute').textContent = '/' + routes[task];
  el('taskModel').textContent = model;
  el('taskInput').textContent = input;
  el('taskOutput').textContent = output;
}
for (const task of Object.keys(guideExamples)) {
  const button = actionButton(labels[task], () => guideExample(task));
  button.dataset.task = task;
  el('guideTasks').append(button);
}
guideExample('chat');

for (const button of el('connect').querySelectorAll('[data-open]')) {
  button.onclick = () => {
    tab(button.dataset.open);
    el('screenName').tabIndex = -1;
    el('screenName').focus({preventScroll: true});
  };
}
el('toGuides').onclick = () => {
  el('guideTitle').focus();
  el('guideTitle').scrollIntoView({block: 'start'});
};
el('readModel').onclick = () => {
  writeDoc('模型使用', useDoc());
  const heading = [...el('docPreview').querySelectorAll('h3')].find(h => h.textContent === 'Python 範例');
  if (heading) el('docPreview').scrollTop = heading.offsetTop;
};
el('deployGuide').onclick = () => writeDoc('新增模型', addDoc());

function enableGuideCopy(button, title, make) {
  const caption = button.firstChild;
  const label = caption.textContent;
  if (button.classList.contains('guide-copy')) {
    button.prepend(el('guideCopyIcon').content.cloneNode(true));
  }
  let timer;
  button.onclick = async () => {
    if (button.getAttribute('aria-busy') === 'true') return;
    const text = make();
    clearTimeout(timer);
    button.setAttribute('aria-busy', 'true');
    try {
      await navigator.clipboard.writeText(text);
      caption.textContent = '已複製';
      el('guideFeedback').textContent = '已複製' + title;
      timer = setTimeout(() => {
        caption.textContent = label;
        if (el('guideFeedback').textContent === '已複製' + title) el('guideFeedback').textContent = '';
      }, 1800);
    } catch {
      caption.textContent = label;
      writeDoc(title, text);
      el('docPreview').hidden = true;
      el('docText').hidden = false;
      el('docText').focus();
      el('docText').select();
      el('docStatus').textContent = '無法自動複製，請手動複製已選取的內容。';
    } finally {
      button.removeAttribute('aria-busy');
    }
  };
}
enableGuideCopy(el('copyBase'), 'API 位址', () => defaultBase);
enableGuideCopy(el('copyQuick'), '接入 175', quickstart);
enableGuideCopy(el('copyCode'), '查詢範例', () => catalogCode);
enableGuideCopy(el('copyOps'), '工作站架構', architecture);
for (const [name, hint, make] of [
  ['接入 175', '把 API 接進現有專案', quickstart],
  ['模型使用', '請求欄位與 Python 範例', useDoc],
  ['工作站架構', '服務分工、程式庫與目錄', architecture],
  ['新增模型', '準備權重、測試與開放權限', addDoc]
]) {
  const item = node('article', ''), intro = node('div', ''), tools = node('div', '');
  intro.append(node('h3', name), node('small', hint));
  tools.className = 'tools';
  const read = actionButton('閱讀', () => writeDoc(name, make()), 'guide-read');
  const copy = actionButton('複製給 AI', null, 'guide-copy');
  read.setAttribute('aria-label', '閱讀「' + name + '」');
  copy.setAttribute('aria-label', '複製「' + name + '」給 AI');
  if(make===architecture){
    read.id='readArchitecture';
    copy.id='copyArchitecture';
    read.disabled=copy.disabled=true;
    intro.lastChild.id='architectureHint';
    intro.lastChild.textContent='正在讀取架構紀錄…';
  }
  enableGuideCopy(copy, name, make);
  tools.append(read, copy);
  item.append(intro, tools);
  el('guides').append(item);
}
