"""Build only the workstation UI from the pinned CBALL page. Fail closed on drift."""
import base64
import hashlib
import json
import re
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
html = Path(sys.argv[1]).read_text(encoding='utf-8')


def change(start, end, new):
    global html
    assert html.count(start) == 1, start
    a = html.index(start)
    b = html.index(end, a + len(start))
    html = html[:a] + new + html[b:]


# Keep navigation and the shared sheet outside the active view.
change('<header>', '<section class="panel" id="conn">', (here/'overview.html').read_text(encoding='utf-8') + '<div id="lab">')
change('<section class="panel" id="conn">', '<div class="workspace">', '')
html = html.replace('<dialog id="docDialog"', '</div><dialog id="docDialog"')
change('</main><script>', "'use strict';", '</main><script>\n')
change('const defaultBase=', 'let models=', "const defaultBase=el('projectBase').textContent;\n")
change('function connVisible(', 'function setStatus(', """function baseURL(){return defaultBase}
async function call(route, body){
 return studioCall(route, body, route === 'models' ? null : selected());
}
""")
change("el('base').oninput=", 'reset();const seq=', 'async function loadModels(){')
# Reuse the shared, version-checked Python client. The workstation uses the
# project registry, not the laptop gateway's credentials or startup commands.
change('向 CBALL 維護者提供', '", \'本次 API base',
       '提供專案名稱、用途、聯絡人、需要的模型和預估使用量。管理員在「API Key 管理」建立專案金鑰。'
       '只供後端使用，請勿貼到 AI、前端或 Git。工作台登入只供網頁操作。')
change('function addDoc()', 'function showDocument(', '')
html = (html.replace("credentials:'omit'", "credentials:'same-origin'")
        .replace("✓ 已複製", "已複製")
        .replace("connVisible(!models.length)", "")
        .replace("el('run').disabled=busy||", "el('run').disabled=el('health').getAttribute('aria-busy')==='true'||busy||")
        .replace("el('login').querySelector('button').disabled=busy;", "")
        .replace("金鑰無效，請重新連線。", "登入已過期，請重新整理後登入。")
        .replace("'gemma-3-12b-it-q4':", "'gemma-3-12b-it':'Gemma 3 12B','gemma-3-12b-it-q4':")
        .replace('</script></body>', (here/'overview.js').read_text(encoding='utf-8') + '\n</script></body>'))
html = html.replace('<div id="lab">', (here/'admin.html').read_text(encoding='utf-8')+'<div id="lab">')
change("if(data.model!==m.id", "renderResult(data,op)", "verifyReply(data,m);")
change("const p=node('p',e.message);p.className='error';el('result').replaceChildren(p)",
       "}finally{busy=false;", "showFailure(e)")
change("if(seq===connectionSeq)setStatus(err.message,true)", "};\nfunction choose()",
       "if(seq===connectionSeq){setStatus('模型目錄讀取失敗',true);showFailure(err)}}")
for script in ('admin.js', 'versions.js', 'guides.js', 'health.js'):
    html = html.replace('</script></body>', (here/script).read_text(encoding='utf-8')+'\n</script></body>')
html = html.replace('</head>', '<style>\n'+(here/'workstation.css').read_text(encoding='utf-8')+'</style></head>')
assert all(t not in html for t in ("el('token')","field('token')","el('login')","el('base')","connVisible(","ngrok"))
# Only non-secret display values. Restrict substitutions to plain slugs or
# paths as the templates include quoted HTML attributes and JS strings.
sample = (here/'check.wav').read_bytes()
if hashlib.sha256(sample).hexdigest() != '0c99b053599ca442816bea60596ee87b30c7e1c65a6f8f265c8ef72385d2508c':
    raise ValueError('Expected the approved synthetic health-check WAV')
html = html.replace('__CHECK_WAV__', base64.b64encode(sample).decode('ascii'))
profile = here / 'site.local.json'
if not profile.exists():
    profile = here / 'site.example.json'
site = json.loads(profile.read_text(encoding='utf-8'))
# Seed the private record only on explicit first use. Routine page builds never
# read or overwrite the lab's maintained document.
seed = None
if sys.argv[2:] == ['--init-architecture']:
    seed = (here/'architecture.example.md').read_text(encoding='utf-8')
elif sys.argv[2:]:
    raise SystemExit('usage: build.py PAGE [--init-architecture]')
fields = set(json.loads((here/'site.example.json').read_text(encoding='utf-8')))
if not isinstance(site, dict) or set(site) != fields:
    raise ValueError('Station display fields must match site.example.json')
for key, value in site.items():
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_/.-]{1,200}', value) or '..' in value:
        raise ValueError(f'Invalid station display field: {key}')
    html = html.replace('@@' + key + '@@', value)
    if seed is not None:
        seed = seed.replace('@@' + key + '@@', value)
if '@@' in html or (seed is not None and '@@' in seed):
    raise ValueError('Unresolved station display field')
if seed is not None:
    with (here/'architecture.local.md').open('x', encoding='utf-8', newline='\n') as output:
        output.write(seed)
(here/'workspace.html').write_text(html,encoding='utf-8')
