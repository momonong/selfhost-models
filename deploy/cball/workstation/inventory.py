"""Publish only fixed project names, image identities and aggregate health."""
import copy
import hashlib
import http.client
import json
import sys
import urllib.request
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

TARGET = Path('/data/services/selfhost/status')
PROJECTS = ['cball-live-175', 'cball-selfhost', 'ad_system', 'ad_village',
            'ai-dialogue', 'cball-trial-175', 'cball-standby-175']
SERVICES = set('backend core whisper llm-server frontend db edge lexilight_backend cball-gateway asr llm llama portal proxy'.split())


def run(*args):
    return subprocess.check_output(args, text=True, timeout=10, stderr=subprocess.DEVNULL).strip()


def collect():
    assert run('findmnt', '-M', '/data', '-no', 'SOURCE') == '/dev/nvme0n1p1'
    fmt = '{{.Label "com.docker.compose.project"}}|{{.Label "com.docker.compose.service"}}|{{.State}}|{{.ID}}'
    stats = {k: [0, 0] for k in PROJECTS}
    images = {}
    for row in run('docker','ps','-a','--format',fmt).splitlines():
        project, name, state, cid = row.split('|')
        if project not in stats:
            continue
        stats[project][0] += int(state == 'running')
        stats[project][1] += 1
        if project in PROJECTS[:2] and name in SERVICES:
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
    return dict(time=int(time.time()), projects=stats, images=images, gpu=gpu,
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
        # Public Selfhost only. The private comparison happens on the maintainer's machine.
        url = f"https://api.github.com/repos/momonong/selfhost-models/compare/{deployed}...{ref['sha']}?per_page=1"
        try:
            with urllib.request.urlopen(url, timeout=5) as result:
                if json.load(result).get('status') == 'ahead':
                    ref['comparison'] = 'update'
        except (OSError, ValueError, AttributeError, http.client.HTTPException):
            ref['comparison'] = 'unknown'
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


def versions(spec, public):
    ref = spec[PRIV]['ref']
    private = reference(ref)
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
    import fcntl  # host only; the client can also run on Windows
    os.umask(0o077)
    mode = sys.argv[1:]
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
        elif not mode:
            spec = read(path)
            report = collect()
            report['versions'] = versions(spec, public_ref(spec[PUB]['revision']))
            save(TARGET / 'inventory.json', report)
        else:
            raise SystemExit('expected --plan, --refresh or --accept')


if __name__ == '__main__':
    main()
