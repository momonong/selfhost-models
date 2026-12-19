"""Offline provisioning step for the standalone studio, before compose up."""
import json
import os
from pathlib import Path

p = Path('/data/services/selfhost/private')
files = [Path('compose.json'),p/'gateway.json',p/'llm.json']
compose,gateway,worker = [json.loads(f.read_text()) for f in files]
cmd = compose['services']['llama']['command']
assert len(cmd) == 1 and cmd[0].count(' -ngl 99 ') == 1
cmd[0] = cmd[0].replace(' -ngl 99 ', ' -ngl 16 -t 6 ')
match, = [item['binding'] for item in gateway['deployments'] if item['binding']['backend']=='llama_cpp']
assert match == worker['binding'] and match['runtime_id']=='llama-f8e7c336-ctx8192-gemma-3-12b-it'
match['runtime_id'] = 'llama-f8e7c336-ngl16-t6-ctx8192-gemma-3-12b-it'
worker['binding'] = match
for f,data in zip(files,[compose,gateway,worker]):
    assert not f.is_symlink()
    temp = f.with_suffix('.ngl16')
    with os.fdopen(os.open(temp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),'w') as out:
        json.dump(data,out,indent=2)
    os.link(f,f.with_suffix('.original'))
    os.replace(temp,f)
