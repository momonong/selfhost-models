// Keep the displayed rows and the opt-in architecture export on the same snapshot.
const versionServices = [
  ['backend', 'NeuroAI Backend'],
  ['frontend', 'NeuroAI Frontend'],
  ['core', 'NeuroAI Core'],
  ['selfhost', 'Selfhost']
];
let versionSnapshot = null;
function versionPin(value) {
  return typeof value === 'string' && /^[a-f0-9]{40}$/.test(value) ? value : '';
}
function freshInventory(data) {
  const now = Date.now()/1000;
  return Number.isFinite(data?.time) && data.time <= now+30 && now-data.time <= 150;
}
function versionRows() {
  const data = versionSnapshot, now = Date.now()/1000;
  const fresh = freshInventory(data);
  return versionServices.map(([key, name])=>{
    const product = key !== 'selfhost';
    const repo = product ? '@@neuroai_repo@@' : 'momonong/selfhost-models';
    const branch = product ? 'main' : 'cball';
    const ref = data?.versions?.[product ? 'neuroai' : 'selfhost-models'];
    const row = product ? ref?.components?.[key] : ref;
    const deployed = versionPin(row?.deployed), remote = versionPin(ref?.remote);
    const expected = versionPin(row?.expected), observed = versionPin(row?.observed);
    const checked = ref?.checked;
    const valid = Number.isFinite(checked) && checked > 0 && checked <= now+30;
    const stamp = valid ? new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Taipei',year:'numeric',
      month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(checked*1000) : '—';
    const expired = valid && now-checked > (product && ref?.auto !== true ? 86400 : 1200);
    let label, detail = '', tone = 'warn';
    if (!data) label = '待核對';
    else if (!fresh) label = '工作站資料過期';
    else if (row?.state === 'offline') label = '服務未就緒';
    else if (row?.state === 'changed') {
      label = '部署內容異動';
      detail = expected ? '上次驗收 ' + expected.slice(0,8) : '請核對映像及掛載';
    } else if (row?.state !== 'verified' || !deployed) label = '部署待核對';
    else if (expired) label = '版本紀錄過期';
    else if (!valid || !remote || ref.failed !== false) label = 'GitHub 待核對';
    else if (deployed === remote) {
      label = '核對一致';
      tone = 'ok';
    } else if (row.comparison === 'same_files') {
      label = '相關檔案一致';
      tone = 'ok';
    } else if (['shared','update'].includes(row.comparison)) {
      if (row.comparison === 'shared') detail = '僅共用程式有變更';
      label = '有新版可更新';
      tone = 'available';
    } else label = '版本差異待核對';
    if (fresh && expired && label !== '版本紀錄過期') {
      detail = [detail,'版本紀錄過期'].filter(Boolean).join(' · ');
    }
    return {key, name, repo, branch, deployed, observed, remote, expected, stamp, label, detail, tone};
  });
}
function shareVersions() {
  return versionRows().map(v=>{
    const active = v.deployed || (v.observed ? '未驗收的映像標記 '+v.observed : '待核對');
    return v.name+' / '+v.branch+'　部署 '+active+'，GitHub '+(v.remote||'待核對')+
      '，'+v.label+(v.detail?'（'+v.detail+'）':'')+'，GitHub 核對時間（台灣）'+v.stamp;
  }).join('\n');
}
function renderVersions(data) {
  versionSnapshot = data;
  const neuroai = data?.versions?.neuroai;
  el('versionSchedule').textContent = !neuroai ? '等待工作站回報核對方式。' :
    neuroai.auto === true ?
      '工作站每 10 分鐘自動核對 NeuroAI 和 Selfhost 的 GitHub 版本，超過 20 分鐘會標示過期。核對不會自動部署。' :
      'Selfhost 每 10 分鐘核對 GitHub。NeuroAI 使用維護端最近一次核對的紀錄，超過 24 小時會標示過期。';
  const body = el('versions175');
  body.replaceChildren();
  for (const v of versionRows()) {
    const row = node('tr',''), title = node('th',v.name);
    row.dataset.service = v.key;
    title.scope = 'row';
    row.append(title);
    function cell(label, text='') {
      const td = node('td',text);
      td.dataset.label = label;
      row.append(td);
      return td;
    }
    function link(td, path, text, description) {
      const a = node('a',text);
      a.href = 'https://github.com/'+v.repo+'/'+path;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      a.setAttribute('aria-label',v.name+' '+description);
      td.append(a);
    }
    cell('分支',v.branch).className = 'branch175';
    for (const [label,value] of [['部署版本',v.deployed || v.observed], ['GitHub 版本',v.remote]]) {
      const td = cell(label,value?'':'—');
      if (value) {
        link(td,'commit/'+value,value.slice(0,8),label+' '+value);
        if (label === '部署版本' && !v.deployed) td.append(node('small','未驗收標記'));
      }
    }
    const result = cell('核對結果'), status = node('b',v.label);
    status.className = v.tone;
    result.append(status);
    if (v.detail) result.append(node('small',v.detail));
    if (v.tone === 'available') {
      link(result,'compare/'+v.deployed+'...'+v.remote,'查看差異','查看部署與 GitHub 的差異');
    }
    cell('核對時間（台灣）',v.stamp).className = 'stamp175';
    body.append(row);
  }
}
