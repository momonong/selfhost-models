"""Publish the workstation record, scoped project counts and verified runtime facts."""
import copy
from datetime import date, datetime, timedelta, timezone
import hashlib
import http.client
import json
import sys
import urllib.request
import os
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path

TARGET = Path('/data/services/selfhost/status')
INBOX = TARGET.parent / 'architecture-inbox'
ARCHITECTURE = Path(__file__).with_name('architecture.local.md')
MONITORED = ('cball-live-175', 'cball-selfhost')
SERVICES = set('backend core whisper llm-server frontend db edge lexilight_backend cball-gateway asr llm llama portal proxy'.split())

# Restricted Markdown tables. Never interpret links, HTML, commands or file references.
TABLES = {
    '主機與網路': ('network', '項目 說明 範圍'),
    '服務與部署位置': ('services', '服務 Compose專案 說明 部署位置 範圍'),
    '程式庫與部署目錄': ('repos', '系統 GitHub 分支 說明 部署目錄 範圍'),
    '資料與維運目錄': ('dirs', '用途 目錄 說明 範圍'),
    '變更紀錄': ('changes', '日期 維護組 變更 驗證'),
}


def read_record(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('請提供一般檔案')
    with path.open('rb') as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError('文件超過 64 KiB')
    return raw


def parse_record(raw):
    lines = raw.decode('utf-8-sig').splitlines()
    if not lines or lines[0].strip() != '# CBALL 175 工作站架構':
        raise ValueError('請保留範本標題')
    tables, projects = {}, set()
    key = None
    for number, line in enumerate(lines[1:], 2):
        line = line.strip()
        if not line:
            continue
        if line.startswith('## ') and line[3:] in TABLES:
            key, columns = TABLES[line[3:]]
            if key in tables:
                raise ValueError(f'第 {number} 行的章節重複')
            tables[key] = []
            header = columns.split()
            stage = 0
            continue
        if not key or not line.startswith('|') or not line.endswith('|'):
            raise ValueError(f'第 {number} 行應為範本章節或表格列')
        cells = [cell.strip() for cell in line[1:-1].split('|')]
        if len(cells) != len(header) or not all(cells):
            raise ValueError(f'第 {number} 行欄位數有誤或留白')
        if stage == 0:
            if [v.replace(' ', '') for v in cells] != header:
                raise ValueError(f'第 {number} 行請保留範本欄名與順序')
            stage = 1
            continue
        if stage == 1:
            if not all(re.fullmatch(':?-{3,}:?', v) for v in cells):
                raise ValueError(f'第 {number} 行應為表格分隔線')
            stage = 2
            continue
        if (any(len(v) > 400 or not v.isprintable() for v in cells) or '@@' in line
                or re.search(r'(?i)bearer\s+\S+|-----BEGIN |(?:password|token|api[_-]?key|cookie)\s*[:=]', line)):
            raise ValueError(f'第 {number} 行請檢查長度、未填代號或敏感資訊')
        if key != 'changes':
            if cells[-1] not in ('可分享', '站內'):
                raise ValueError(f'第 {number} 行請指定站內或可分享')
            if cells[-1] == '可分享' and re.search(r'(?i)(?:[0-9]{1,3}\.){3}[0-9]{1,3}|https?://[^/ ]+@', line):
                raise ValueError(f'第 {number} 行請移除 IP 或帳號')
        if key == 'services' and cells[1] != '-':
            project = cells[1]
            if not re.fullmatch('[a-z0-9][a-z0-9_-]{0,99}', project) or project in projects:
                raise ValueError(f'第 {number} 行 Compose 專案有誤或重複')
            projects.add(project)
        if key == 'repos':
            repo, branch = cells[1:3]
            if repo != '-' and not re.fullmatch(r'[\w-]+/[\w-][\w.-]*', repo, re.ASCII):
                raise ValueError(f'第 {number} 行 GitHub 請填 owner/repo')
            if not re.fullmatch(r'[\w./-]+', branch, re.ASCII) or '..' in branch or branch.startswith('/'):
                raise ValueError(f'第 {number} 行分支格式有誤')
        if key == 'changes':
            try:
                stamp = date.fromisoformat(cells[0])
            except ValueError:
                raise ValueError(f'第 {number} 行日期應為 YYYY-MM-DD') from None
            if (stamp.isoformat() != cells[0] or '-' in cells
                    or (tables[key] and cells[0] < tables[key][-1][0])):
                raise ValueError(f'第 {number} 行請依日期先後填妥變更紀錄')
        tables[key].append(cells)
    if not all(tables.get(name) for name, _ in TABLES.values()):
        raise ValueError('請保留五張表，每張至少一列資料')
    return dict(state='ok', revision=hashlib.sha256(raw).hexdigest()[:12], **tables)


def architecture(path):
    return parse_record(read_record(path))


def publish_record(base, draft):
    return publish_bytes(base, read_record(draft))


def publish_bytes(base, raw):
    """Called under monitor.lock. Install the exact bytes that passed validation."""
    if len(raw) > 65536:
        raise ValueError('文件超過 64 KiB，請聯絡維護者整理文件。')
    record = parse_record(raw)
    if ARCHITECTURE.exists() or ARCHITECTURE.is_symlink():
        current = architecture(ARCHITECTURE)
        if base != current['revision']:
            raise ValueError('架構紀錄已更新，請用最新版重新整合草稿。')
        history = current['changes']
        if record['changes'][:len(history)] != history or len(record['changes']) <= len(history):
            raise ValueError('請保留既有變更紀錄並在末尾新增一列。')
    elif base != 'new':
        raise ValueError('找不到原本的架構紀錄，請先核對站點。')
    f = tempfile.NamedTemporaryFile('wb', dir=ARCHITECTURE.parent, delete=False)
    try:
        with f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, ARCHITECTURE)
    except BaseException:
        Path(f.name).unlink(missing_ok=True)
        raise
    return record


def markdown(doc):
    lines = ['# CBALL 175 工作站架構']
    for title, (key, columns) in TABLES.items():
        header = columns.split()
        if key == 'services':
            header[1] = 'Compose 專案'
        lines.extend(['', '## ' + title, ''])
        for row in (header, ['---'] * len(header), *doc[key]):
            lines.append('| ' + ' | '.join(row) + ' |')
    return ('\n'.join(lines) + '\n').encode()


def apply_edit(req):
    """The portal controls fields only. Paths, Markdown, dates and history belong to the host."""
    doc = architecture(ARCHITECTURE)
    marker = ' [#' + req['id'] + ']'
    if doc['changes'][-1][3].endswith(marker):
        return doc['revision']  # Recovered after replace but before saving the receipt.
    if set(req) != {'id', 'revision', 'table', 'index', 'action', 'values', 'owner', 'share_confirmed',
                    'service', 'location', 'version', 'reason', 'verification'}:
        raise ValueError('請核對表單欄位。')
    if req['revision'] != doc['revision']:
        raise ValueError('架構已更新，請比對最新版後重新登記。')
    tables = {key: fields.split() for key, fields in TABLES.values() if key != 'changes'}
    table, action, idx, values = req['table'], req['action'], req['index'], req['values']
    if not isinstance(table, str) or table not in tables or action not in ('add', 'update', 'remove'):
        raise ValueError('請選擇架構項目。')
    rows, labels = doc[table], tables[table]
    if (not isinstance(values, list) or len(values) != (0 if action == 'remove' else len(labels))
            or (action == 'add' and idx is not None)
            or (action != 'add' and (type(idx) is not int or not 0 <= idx < len(rows)))):
        raise ValueError('請核對項目與欄位數量。')
    for value in [*values, *(req[k] for k in ('owner', 'service', 'location', 'version', 'reason', 'verification'))]:
        if (not isinstance(value, str) or not value or value != value.strip() or not value.isprintable()
                or '|' in value or len(value) > 400):
            raise ValueError('欄位需填妥且限單行 400 字，不可含直線符號。')
    if (values and values[-1] == '可分享' and (action == 'add' or rows[idx] != values)
            and req['share_confirmed'] is not True):
        raise ValueError('請先確認本列是否適合分享。')
    if action == 'add':
        rows.append(values)
        change = '新增' + labels[0] + ' ' + '、'.join(values)
    elif action == 'remove':
        change = '移除' + labels[0] + ' ' + '、'.join(rows.pop(idx))
    else:
        before = rows[idx]
        diff = [f'{k} {a} → {b}' for k, a, b in zip(labels, before, values) if a != b]
        change = before[0] + ' · ' + ('、'.join(diff) or '登記版本，架構欄位未變')
        rows[idx] = values
    summary = f"{req['service']} · {req['version']} · {req['location']}。{change}。原因：{req['reason']}"
    if len(summary) > 400 or len(req['verification'] + marker) > 400:
        raise ValueError('變更摘要或驗證結果超過 400 字，請縮短內容或分次修改。')
    today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    doc['changes'].append([today, req['owner'], summary, req['verification'] + marker])
    return publish_bytes(req['revision'], markdown(doc))['revision']


def process_edit(*, consume):
    """Run only under monitor.lock. A bad or missing inbox must not block the health report."""
    try:
        info = INBOX.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid():
            return {'edit_ready': False}
        try:
            fd = os.open(INBOX / 'request.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return {'edit_ready': True}
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError
            raw = stream.read(16385)
        if len(raw) > 16384:
            raise ValueError
        req = json.loads(raw)
        if not isinstance(req, dict) or not re.fullmatch('[0-9a-f]{16}', req.get('id', '')):
            raise ValueError
        path = ROOT / 'architecture-result.json'
        receipt = read(path) if path.exists() else {}
        if not isinstance(receipt, dict):
            raise ValueError
        if receipt.get('id') != req['id']:
            if not consume:
                return {'edit_ready': True}
            try:
                receipt = dict(id=req['id'], state='applied', revision=apply_edit(req))
            except UnicodeError:
                receipt = dict(id=req['id'], state='rejected', error='請檢查 UTF-8 編碼。')
            except ValueError as exc:
                receipt = dict(id=req['id'], state='rejected', error=str(exc))
            save(path, receipt)
        return dict(edit_ready=True, edit_receipt=receipt)
    except (OSError, ValueError, TypeError, RecursionError):
        return {'edit_ready': False}


def run(*args):
    return subprocess.check_output(args, text=True, timeout=10, stderr=subprocess.DEVNULL).strip()


def collect():
    assert run('findmnt', '-M', '/data', '-no', 'SOURCE') == '/dev/nvme0n1p1'
    fmt = '{{.Label "com.docker.compose.project"}}|{{.Label "com.docker.compose.service"}}|{{.State}}|{{.ID}}'
    # A broken document must not interrupt health checks or version verification.
    stats = {k: [0, 0] for k in MONITORED}
    try:
        record = architecture(ARCHITECTURE)
        for _, project, *_ in record['services']:
            if project != '-':
                stats[project] = [0, 0]
    except (OSError, ValueError):
        record = {'state': 'unavailable'}
    images = {}
    for row in run('docker','ps','-a','--format',fmt).splitlines():
        project, name, state, cid = row.split('|')
        if project not in stats:
            continue
        stats[project][0] += int(state == 'running')
        stats[project][1] += 1
        if project in MONITORED and name in SERVICES:
            image, health = run('docker','inspect','--format',
                                '{{.Image}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}', cid).split('|')
            if re.fullmatch('sha256:[a-f0-9]{64}', image):
                # A stopped container can retain a stale unhealthy result.
                status = health if state == 'running' and health else state
                images[project + '/' + name] = [image[7:19], status]
    gpu = None
    try:
        used, total = run('nvidia-smi','--query-gpu=memory.used,memory.total',
                          '--format=csv,noheader,nounits').splitlines()[0].split(',')
        gpu = [int(used), int(total)]
    except (subprocess.SubprocessError, ValueError, IndexError, OSError):
        pass
    disk = shutil.disk_usage('/data')
    return dict(time=int(time.time()), projects=stats, images=images, gpu=gpu, architecture=record,
                disk=[round(disk.used / 2**30), round(disk.total / 2**30)])


# The portal only receives the redacted report. Baselines and the lock stay on the host.
ROOT = Path(__file__).resolve().parent / 'versions'
PRIV, PUB = 'neuroai', 'selfhost-models'
ROLES = ('backend', 'frontend', 'core')
UNITS = ('cball-gateway', 'asr', 'llm', 'llama', 'portal', 'proxy')
PAGE = '/portal/workspace.html'
SHA = re.compile('[0-9a-f]{40}')
IMAGE = re.compile('sha256:[0-9a-f]{64}')
DIGEST = re.compile('[0-9a-f]{64}')
CODE = ('/app/backend', '/app/core', '/app/shared', '/app/configs', '/opt/cball',
        '/portal', '/etc/nginx', '/usr/share/nginx')
COMPARISONS = ('update', 'shared', 'same_files', 'unknown')


def save(path, obj):
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False) as f:
        try:
            json.dump(obj, f, separators=(',', ':'), allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            os.unlink(f.name)
            raise
    try:
        os.replace(f.name, path)
    except OSError:
        os.unlink(f.name)
        raise


def read(path):
    return json.loads(path.read_bytes())


def pin(val):
    return val if isinstance(val, str) and SHA.fullmatch(val) else None


def public_ref(deployed):
    """Cache only public branch metadata. A different SHA alone does not prove ancestry."""
    path = ROOT / 'public.json'
    try:
        last = read(path)
        if (last.get('against') == deployed and pin(last.get('sha')) and not last.get('failed')
                and 0 <= time.time() - last['time'] < 600):
            return last
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        last = {}
    try:
        out = subprocess.check_output(
            ['git', '-c', 'http.followRedirects=false', '-c', 'credential.helper=',
             'ls-remote', '--refs', '--exit-code', 'https://github.com/momonong/selfhost-models.git',
             'refs/heads/cball'], text=True, stderr=subprocess.DEVNULL, timeout=7,
            env={**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'GIT_ASKPASS': '/bin/false'})
        match = re.fullmatch(r'([a-f0-9]{40})\s+refs/heads/cball\s*', out)
        if not match:
            raise ValueError('invalid branch')
        ref = dict(sha=match[1], time=int(time.time()), against=deployed, failed=False)
    except (OSError, ValueError, subprocess.SubprocessError):
        # Do not refresh the timestamp of an old SHA on failure.
        return dict(sha=last.get('sha'), time=last.get('time'), failed=True)
    if deployed != ref['sha'] and pin(deployed):
        # Only public Selfhost revisions go to the public comparison endpoint.
        url = f"https://api.github.com/repos/momonong/selfhost-models/compare/{deployed}...{ref['sha']}?per_page=1"
        try:
            with urllib.request.urlopen(url, timeout=5) as result:
                if json.load(result).get('status') == 'ahead':
                    ref['comparison'] = 'update'
        except (OSError, ValueError, AttributeError, http.client.HTTPException):
            ref['comparison'] = 'unknown'
    save(path, ref)
    return ref


PATHS = {'backend': ('backend', 'shared', 'core'), 'frontend': ('frontend',),
         'core': ('core', 'shared', 'configs')}


def compare_trees(scratch, url, head, pins, env):
    """Compare top-level tree IDs, without checking out a private working copy."""
    def git(*args, timeout=4):
        return subprocess.check_output(
            ['git', '-C', str(scratch), *args], text=True, timeout=timeout,
            env=env, stderr=subprocess.DEVNULL).strip()

    git('init', '--bare', '-q')
    git('fetch', '-q', '--no-tags', '--no-recurse-submodules', '--no-auto-gc',
        '--filter=tree:1', '--depth=128', url, 'refs/heads/main', timeout=18)
    if git('rev-parse', '--verify', 'FETCH_HEAD') != head:
        raise ValueError('main changed during the check')

    def trees(sha):
        return {name: entry for entry, name in (
            line.split('\t', 1) for line in git('ls-tree', '-d', sha, '--', 'backend',
                                               'frontend', 'core', 'shared', 'configs').splitlines())}

    latest = trees(head)
    bases = {head: latest}
    results = {}
    for role, base in pins.items():
        if not pin(base):
            raise ValueError('missing deployment revision')
        if base not in bases:
            try:
                git('merge-base', '--is-ancestor', base, head)
                bases[base] = trees(base)
            except subprocess.CalledProcessError:
                # A divergent or older pin beyond the shallow history is not evidence of an update.
                bases[base] = None
        prior = bases[base]
        if prior is None:
            results[role] = 'unknown'
        else:
            changed = {p for p in PATHS[role] if latest.get(p) != prior.get(p)}
            results[role] = ('same_files' if not changed else
                             'shared' if changed == {'shared'} else 'update')
    return results


def lookup_main(repo, pins, last):
    if not re.fullmatch(r'[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*', repo) or '..' in repo:
        raise ValueError('invalid GitHub repository')
    key = ROOT / 'neuroai-readonly'
    info = key.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
            or info.st_mode & 0o077 or key.resolve() != key):
        raise ValueError('invalid deploy key permissions')
    ssh = ('ssh -F /dev/null -o StrictHostKeyChecking=yes -o UpdateHostKeys=no '
           '-o IdentityAgent=none -o IdentitiesOnly=yes -o BatchMode=yes '
           '-o ClearAllForwardings=yes -o ConnectTimeout=6 -i ' + shlex.quote(str(key)))
    env = dict(PATH=os.environ['PATH'], HOME=str(Path.home()), GIT_SSH_COMMAND=ssh,
               GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT='0', GIT_NO_LAZY_FETCH='1')
    url = f'git@github.com:{repo}.git'
    out = subprocess.check_output(
        ['git', 'ls-remote', '--refs', '--exit-code', url, 'refs/heads/main'],
        env=env, text=True, stderr=subprocess.DEVNULL, timeout=10)
    match = re.fullmatch(r'([a-f0-9]{40})\s+refs/heads/main\s*', out)
    if not match:
        raise ValueError('invalid main reference')
    sha = match[1]
    comparisons = last.get('comparisons')
    if (sha == last.get('sha') and isinstance(comparisons, dict) and
            all(comparisons.get(role) in COMPARISONS for role in ROLES)):
        return sha, comparisons
    if all(base == sha for base in pins.values()):
        return sha, dict.fromkeys(ROLES, 'same_files')
    with tempfile.TemporaryDirectory(dir=ROOT) as scratch:
        return sha, compare_trees(scratch, url, sha, pins, env)


def private_ref(spec, *, force=False):
    """Keep the last successful observation separate from accepted deployment receipts."""
    private = spec[PRIV]
    last = private['ref']
    if private.get('auto') is not True:
        return last
    path = ROOT / 'private.json'
    request = plan(spec)
    repo, pins = request['repo'], request['pins']
    now = int(time.time())
    try:
        cached = read(path)
        if (cached['repo'] == repo and cached['against'] == pins and pin(cached['sha'])
                and last['time'] <= cached['time'] <= cached['attempt'] <= now):
            if not force and now - cached['attempt'] < (60 if cached['failed'] else 600):
                return cached
            last = cached
    except (OSError, ValueError, TypeError, KeyError):
        pass
    try:
        sha, comparisons = lookup_main(repo, pins, last)
        ref = dict(sha=sha, time=now, failed=False, comparisons=comparisons)
    except (OSError, ValueError, subprocess.SubprocessError):
        ref = dict(last, failed=True)
    ref.update(repo=repo, against=pins, attempt=now)
    save(path, ref)
    return ref


def inspect_unit(item, revision):
    name = item['name']
    fmt = ('{{.State.Status}}|{{.Image}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}|'
           '{{index .Config.Labels "org.opencontainers.image.revision"}}|{{json .Mounts}}')
    status, image, health, label, raw = run('docker', 'inspect', '--format', fmt, name).split('|', 4)
    observed = pin(label) if revision else None
    if status != 'running' or health not in ('', 'healthy'):
        return 'offline', observed
    if not IMAGE.fullmatch(image) or image != item['image'] or revision != observed:
        return 'changed', observed
    files = item['files']
    mounts = {m['Destination']: m['RW'] for m in json.loads(raw)}
    for path in mounts:
        if any(path == root or path.startswith(root + '/') or root.startswith(path.rstrip('/') + '/')
               for root in CODE) and path not in files:
            return 'changed', observed
    if files:
        if any(mounts.get(p) is not False for p in files):
            return 'changed', observed
        checked = run('docker', 'exec', name, 'sha256sum', *files)
        if checked != '\n'.join(h + '  ' + p for p, h in files.items()):
            return 'changed', observed
    return 'verified', observed


def verification(items, expected, revision=None):
    states = []
    observed = None
    try:
        if not expected or not items:
            raise ValueError('no baseline')
        for item in items:
            state, observed = inspect_unit(item, revision)
            states.append(state)
        state = next((x for x in ('offline', 'changed') if x in states), 'verified')
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        state = 'unknown'
    return dict(state=state, expected=expected, observed=observed,
                deployed=expected if state == 'verified' else None)


def reference(ref):
    checked = ref.get('time')
    return dict(remote=pin(ref.get('sha')), checked=checked if type(checked) is int else None,
                failed=ref.get('failed') is not False)


def units(spec, repo):
    return {c['name']: c for c in spec[repo]['containers']}


def versions(spec, public, ref=None):
    if ref is None:
        ref = spec[PRIV]['ref']
    private = reference(ref)
    private['auto'] = spec[PRIV].get('auto') is True
    private['components'] = rows = {}
    entries = units(spec, PRIV)
    for role in ROLES:
        item = entries.get(f'cball-live-175-{role}-1', {})
        rev = pin(item.get('revision'))
        rows[role] = verification([item], rev, rev)
        comparison = ref.get('comparisons', {}).get(role)
        if comparison in COMPARISONS:
            rows[role]['comparison'] = comparison
    expected = pin(spec[PUB]['revision'])
    group = spec[PUB]['containers']
    complete = {f'cball-selfhost-{unit}-1' for unit in UNITS}
    if set(units(spec, PUB)) != complete or len(group) != len(complete):
        group = []
    result = verification(group, expected)
    result.update(reference(public))
    if public.get('against') == expected and public.get('comparison') == 'update':
        result['comparison'] = 'update'
    return {PRIV: private, PUB: result}


def plan(spec):
    canonical = json.dumps(spec, sort_keys=True, separators=(',', ':')).encode()
    items = units(spec, PRIV)
    return dict(base=hashlib.sha256(canonical).hexdigest(), repo=spec[PRIV]['repo'],
                pins={k: items[f'cball-live-175-{k}-1']['revision'] for k in ROLES})


def confirm(ref):
    if (not pin(ref.get('sha')) or type(ref.get('time')) is not int
            or not -20 <= time.time() - ref['time'] < 150 or ref.get('failed', False) is not False):
        raise ValueError('invalid or expired GitHub reference')


def update(request, *, release):
    """Commit a checked plan under the same host lock used by the periodic collector."""
    path = ROOT / 'versions.json'
    before = read(path)
    if request['base'] != plan(before)['base']:
        raise ValueError('another deployment or refresh won the lock')
    private = request['private']
    confirm(private)
    comparisons = private['comparisons']
    if set(comparisons) != set(ROLES) or not all(v in COMPARISONS for v in comparisons.values()):
        raise ValueError('invalid comparisons')
    images = request.get('images', {})
    workspace = request.get('workspace')
    if bool(images or workspace) != release or not set(images).issubset(ROLES):
        raise ValueError('wrong operation or component')
    spec = copy.deepcopy(before)
    spec[PRIV]['ref'] = dict(sha=private['sha'], time=private['time'], failed=False,
                             comparisons=comparisons)
    for role, image in images.items():
        if not IMAGE.fullmatch(image):
            raise ValueError('expected an immutable image ID')
        item = units(spec, PRIV)[f'cball-live-175-{role}-1']
        item.update(image=image, revision=private['sha'])
    if workspace:
        confirm(workspace)
        if workspace['monitor'] != hashlib.sha256(Path(__file__).read_bytes()).hexdigest():
            raise ValueError('host collector differs from the release')
        if not DIGEST.fullmatch(workspace['page']):
            raise ValueError('invalid workstation page')
        spec[PUB]['revision'] = workspace['sha']
        files = units(spec, PUB)['cball-selfhost-portal-1']['files']
        if PAGE not in files:
            raise ValueError('workspace binding missing')
        files[PAGE] = workspace['page']
        if 'portal' in workspace:
            if '/portal/portal.py' not in files or not DIGEST.fullmatch(workspace['portal']):
                raise ValueError('invalid portal binding or digest')
            files['/portal/portal.py'] = workspace['portal']
        public = dict(sha=workspace['sha'], time=workspace['time'], failed=False, against=workspace['sha'])
        spec[PUB]['ref'] = public
    else:
        try:
            public = read(ROOT / 'public.json')
        except FileNotFoundError:
            public = {}
        if public.get('against') != spec[PUB]['revision']:
            public = spec[PUB].get('ref', {})
    report = collect()
    report.update(process_edit(consume=False))
    report['versions'] = checked = versions(spec, public)
    if (any(checked[PRIV]['components'][role]['state'] != 'verified' for role in images)
            or (workspace and checked[PUB]['state'] != 'verified')):
        raise ValueError('deployed image, health or mounted files differ from the release')
    save(path, spec)
    try:
        save(TARGET / 'inventory.json', report)
    except BaseException:
        save(path, before)
        raise
    return plan(spec)


def main():
    mode = sys.argv[1:]
    if mode[:1] in (['--check-architecture'], ['--publish-architecture']):
        try:
            if mode[0] == '--check-architecture' and len(mode) <= 2:
                record = architecture(Path(mode[1]) if len(mode) == 2 else ARCHITECTURE)
            elif mode[0] == '--publish-architecture' and len(mode) == 3 and sys.platform == 'linux':
                import fcntl
                with (ROOT / 'monitor.lock').open('a') as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    record = publish_record(mode[1], Path(mode[2]))
            else:
                raise SystemExit('expected --check-architecture [FILE] or --publish-architecture REV FILE (Linux)')
        except (OSError, UnicodeError):
            raise SystemExit('無法讀寫架構文件，請檢查檔案、權限及 UTF-8 編碼。') from None
        except ValueError as error:
            raise SystemExit(str(error)) from None
        print('OK', record['revision'], record['changes'][-1][0])
        return
    import fcntl  # host only; the client can also run on Windows
    os.umask(0o077)
    if not mode and not (ROOT / 'versions.json').exists():
        # A new station without an accepted baseline still publishes basic resources.
        save(TARGET / 'inventory.json', collect())
        return
    request = json.load(sys.stdin) if mode in (['--accept'], ['--refresh']) else None
    with (ROOT / 'monitor.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = ROOT / 'versions.json'
        if request is not None:
            print(json.dumps(update(request, release=mode == ['--accept'])))
        elif mode == ['--plan']:
            print(json.dumps(plan(read(path))))
        elif mode in (['--neuroai-auto', 'on'], ['--neuroai-auto', 'off']):
            spec = read(path)
            if mode[1] == 'on':
                spec[PRIV]['auto'] = True
                if private_ref(spec, force=True)['failed']:
                    raise SystemExit('NeuroAI automatic check not enabled. Check GitHub access and key permissions.')
            else:
                spec[PRIV].pop('auto', None)
            save(path, spec)
            print('NeuroAI automatic check:', mode[1])
        elif not mode:
            spec = read(path)
            if INBOX.exists() and run('findmnt', '-M', '/data', '-no', 'SOURCE') != '/dev/nvme0n1p1':
                raise RuntimeError('unexpected data mount')
            edits = process_edit(consume=True)
            report = collect()
            report.update(edits)
            report['versions'] = versions(spec, public_ref(spec[PUB]['revision']), private_ref(spec))
            save(TARGET / 'inventory.json', report)
        else:
            raise SystemExit('expected --plan, --refresh, --accept or --neuroai-auto on|off')


if __name__ == '__main__':
    main()
