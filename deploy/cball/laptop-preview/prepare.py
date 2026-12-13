import hashlib, json, pathlib
from importlib.metadata import version
paths=pathlib.Path
state=paths('/run/cball')
state.mkdir(mode=0o700,exist_ok=True)
if any(state.iterdir()):
    raise RuntimeError("Initialize the laptop preview only in a fresh private state directory")
import secrets, os
os.umask(0o077)
def save(name,value):
    (state/name).write_text(json.dumps(value,sort_keys=True),encoding='utf8')
def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda:f.read(1048576),b''):
            h.update(block)
    return h.hexdigest()
# Deployment-specific identities use actual bytes and the frozen local runtime.
deploy=[]
for name,backend,root,port,packages in [
 ('whisper-small','faster_whisper','/assets/whisper',18101,['faster-whisper','ctranslate2']),
 ('whisper-all19','all19_hf','/assets/all19',18102,['transformers','torch','safetensors']),
 ('gemma-3-12b-it-q4','llama_cpp','/assets/gemma',18103,[])]:
    pins={k:version(k) for k in packages}
    files={str(f.relative_to(root)):digest(f) for f in sorted(paths(root).rglob('*')) if f.is_file()}
    manifest={'model':name,'backend':backend,'packages':pins,'files':files}
    runtime='whisper-312f9164-cu130' if packages else 'llama-39f4f2c5-ngl30-ctx2048'
    if not packages:
        manifest.update(runtime_image='sha256:39f4f2c5fd4537f85208f905e70269b5b691fbc6de00fd916c37a60a710b7d52',entrypoint=next(iter(files)),context_length=2048,gpu_layers=30)
    mf=name+'.manifest';save(mf,manifest)
    binding=dict(model=name,model_version=digest(state/mf),backend=backend,runtime_id=runtime+'-'+name)
    token=state/(name+'.key');token.write_text(secrets.token_urlsafe(32))
    d=dict(port=port,binding=binding,token_file=str(token));deploy.append(d)
    save(name+'.json',dict(**d,assets=root,manifest=str(state/mf),active_file=str(state/'gpu.active')))
client=state/'user.key';client.write_text(secrets.token_urlsafe(32))
save('gateway.json',dict(port=18760,clients={'preview':dict(token_file=str(client),models=[d['binding']['model'] for d in deploy])},deployments=deploy))
