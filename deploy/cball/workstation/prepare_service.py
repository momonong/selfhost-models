"""Prepare versioned gateway deployment on .175. Never print secrets."""
import json,os,secrets
from pathlib import Path
import registry
root=Path('/data/infrastructure/selfhost')
v=Path(__file__).resolve().parent
state=Path('/data/services/selfhost')
private=state/'private'
assert v==root/'versions/20261219'
assert not (state/'active/gpu.active').exists()
cfg=json.loads((root/'compose.json').read_bytes())
s=cfg['services']
gateway=json.loads((private/'gateway.json').read_bytes())
assert set(gateway['clients'])=={'studio'}
ids=sorted(d['binding']['model'] for d in gateway['deployments'])
assert ids==['gemma-3-12b-it','whisper-all19']
def write(path,value):
    with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w') as f:f.write(value)
def bind(src,target,ro=True):
    assert src.exists()
    return dict(type='bind',source=str(src),target=target,read_only=ro,bind={'create_host_path':False})
registry.ROOT=state/'registry'
registry.FILE=registry.ROOT/'state.json'
registry.ROOT.mkdir(mode=0o700)
registry.save(registry.initial(ids))
write(private/'neuroai',secrets.token_hex(32))
gateway['clients']['neuroai']=dict(token_file='/run/cball/neuroai',models=ids)
write(private/'gateway-1219.json',json.dumps(gateway))
for k in ['portal','proxy','cball-gateway']:
    for m in s[k]['volumes']:
        name=Path(m['source']).name
        if name in ('workspace.html','private.conf','portal.py'):
            m['source']=str(v/name)
        if name=='gateway.json':
            m['source']=str(private/'gateway-1219.json')
    if k!='proxy':
        s[k]['volumes'].extend([bind(v/'registry.py','/portal/registry.py'),bind(state/'registry','/registry',k!='portal')])
s['portal']['volumes'].append(bind(private/'gateway-1219.json','/run/cball/gateway.json'))
g=s['cball-gateway']
g['entrypoint']=['python','-B','/portal/managed_gateway.py']
g['volumes'].extend([bind(v/'managed_gateway.py','/portal/managed_gateway.py'),
                      bind(v/'cball.py','/opt/cball/selfhost_models/cball.py'),
                      bind(private/'neuroai','/run/cball/neuroai')])
cfg['networks']['inference']={'external':True,'name':'cball-175-inference'}
g['networks']['inference']={'aliases':['cball-gateway']}
assert not any(c.get('ports') for c in s.values())
write(v/'next.json',json.dumps(cfg,indent=2))
print('independent caller, private inference network and initial model tags prepared')
