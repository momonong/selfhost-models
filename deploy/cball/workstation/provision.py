"""One-time .175 install. Use only the approved, local deployment definitions."""
import json
import os
import secrets
from pathlib import Path

here = Path('/data/infrastructure/selfhost')
state = Path('/data/services/selfhost')
source = Path('/data/backup-staging/migration-20261215/trial')
assert Path.cwd() == here and not (here/'compose.json').exists()
assert not any(state.iterdir())
for n in ['auth','status','active','private','architecture-inbox']:
    (state/n).mkdir(mode=0o700)
private = state/'private'


def write(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600),'wb') as f:
        f.write(data)


def bind(src, dest, ro=True):
    return dict(type='bind', source=str(src), target=dest, read_only=ro,
                bind={'create_host_path':False})


for n in ['studio','all19-worker','gemma-worker']:
    write(private/n, secrets.token_hex(32).encode())
for n in ['asr.json','llm.json','asr-manifest.json','llm-manifest.json']:
    write(private/n, (source/n).read_bytes())
gateway = json.loads((source/'gateway.json').read_text())
gateway['clients']={'studio':{'models':[d['binding']['model'] for d in gateway['deployments']],
                              'token_file':'/run/cball/studio'}}
write(private/'gateway.json', json.dumps(gateway).encode())

trial = json.loads((source/'compose.json').read_text())['services']
services = {k: trial[k] for k in ['cball-gateway','asr','llm','llama']}
gw = services['cball-gateway']
gw['networks']={'front':{'aliases':['cball-console-175']}}
gw['tmpfs']=['/spool:rw,noexec,nosuid,size=160m,mode=0700']
gw['volumes']=[v for v in gw['volumes'] if v['target'] not in ['/run/cball/project','/spool']]
gw['volumes'].append(bind(private/'studio','/run/cball/studio'))
for name, s in services.items():
    for v in s['volumes']:
        t=v['target']
        if t.startswith('/run/cball/'):
            v['source']=str(private/Path(t).name)
        elif t=='/active':
            v['source']=str(state/'active')
        else:
            assert t in ['/models','/models/model.gguf'] and v['read_only']
        assert Path(v['source']).exists() and '/trial/' not in v['source']
    assert not s.get('ports')
    s['restart']='unless-stopped'

def sidecar(image, entry, mounts):
    return dict(image=image, entrypoint=entry, pull_policy='never', restart='unless-stopped',
                logging={'driver':'none'}, network_mode='service:cball-gateway',
                volumes=mounts, security_opt=['no-new-privileges:true'])


services['portal'] = sidecar(gw['image'],
    ['python','-B','-m','uvicorn','portal:app','--app-dir','/portal','--host','127.0.0.1',
     '--port','18764','--no-proxy-headers','--no-access-log','--workers','1','--limit-concurrency','48'],
    [bind(here/n,'/portal/'+n) for n in ['portal.py','set_account.py','workspace.html','login.html']]
    + [bind(state/'auth','/auth',False), bind(state/'status','/status'), bind(private/'studio','/run/cball/studio'),
       bind(state/'architecture-inbox','/station-edits',False)])
services['proxy']=sidecar(trial['proxy']['image'],['nginx','-g','daemon off;'],
                          [bind(here/'private.conf','/etc/nginx/nginx.conf')])
config=dict(name='cball-selfhost',services=services,networks={'front':{'external':True,'name':'cball-live-175_front'}})
write(here/'compose.json',json.dumps(config,indent=2).encode())
