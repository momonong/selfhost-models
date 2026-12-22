"""Synthetic integration check. Requires isolated network namespace, empty tmpfs."""
from pathlib import Path
import http.client as h
import io
import wave
import threading
from selfhost_models.cball import Binding
from worker.cball_worker import Worker
import secrets,subprocess as sp,sys,time,json
from set_account import ACCOUNT,update
import registry

assert all(Path(d).is_mount() for d in ['/auth','/registry','/run/cball'])
assert not ACCOUNT.exists() and not registry.FILE.exists()
base=Path('/run/cball')
models=['whisper-all19','gemma-3-12b-it']
registry.save(registry.initial(models))
cfg={'clients':{},'port':18080,'deployments':[]}
for name in ['neuroai','studio','w1','w2']:
    p=base/name
    p.write_text(secrets.token_hex(32))
    p.chmod(0o600)
    if name in ['neuroai','studio']:
        cfg['clients'][name]={'token_file':str(p),'models':models}
for i,name in enumerate(models):
    cfg['deployments'].append({'binding':{'model':name,'backend':['all19_hf','llama_cpp'][i],
        'model_version':'a'*64,'runtime_id':'test-run'},'port':18100+i,'token_file':str(base/f'w{i+1}')})
(base/'gateway.json').write_text(json.dumps(cfg))
pw=secrets.token_hex(12)
update('test-user',pw,pw)
session=''
def req(path,expected=200,body=None,key='',port=18763,origin='https://cball.computing.ncku.edu.tw'):
    c=h.HTTPConnection('127.0.0.1',port,timeout=8)
    headers={'Origin':origin,'X-Cball-Studio':'1','Cookie':session,'Content-Type':'application/json'}
    if key:headers['Authorization']='Bearer '+key
    c.request('GET' if body is None else 'POST','/selfhost/'+path,None if body is None else json.dumps(body),headers)
    r=c.getresponse()
    raw=r.read()
    assert r.status==expected,(path,r.status,expected)
    if path=='login':return r.getheader('Set-Cookie').split(';')[0]
    return json.loads(raw) if raw and expected==200 else {}

def studio_upload(expected, *, seconds=1, suggestion=False, runtime='test-run'):
    """Send a browser-style multipart request through the real studio proxy."""
    audio=io.BytesIO()
    with wave.open(audio,'wb') as wav:
        wav.setparams((1,2,16000,0,'NONE','not compressed'))
        wav.writeframes(bytes(32000*seconds))
    fields=dict(model=models[0],model_version='a'*64,expected_runtime_id=runtime)
    route='segment-suggestions' if suggestion else 'transcriptions'
    if suggestion:
        fields.update(start_sec=10,end_sec=11,audio_offset_sec=10)
    else:
        fields.update(response_format='verbose_json',segment_mode='native_sentences',
                      segments=json.dumps([dict(start=0,end=seconds,speaker='Adult')]))
    body=b''.join(f'--studio\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                  for k,v in fields.items())
    body+=(b'--studio\r\nContent-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
           b'Content-Type: audio/wav\r\n\r\n'+audio.getvalue()+b'\r\n--studio--\r\n')
    headers={'X-Cball-Studio':'1','Cookie':session,'Origin':'https://cball.computing.ncku.edu.tw',
             'Content-Type':'multipart/form-data; boundary=studio'}
    c=h.HTTPConnection('127.0.0.1',18763,timeout=8)
    try:
        c.request('POST','/selfhost/studio/audio/'+route,body,headers)
        r=c.getresponse()
        raw=r.read()
        assert r.status==expected,('studio audio',r.status,expected)
        if expected==503:
            # Reaching worker readiness proves that authentication and multipart parsing succeeded.
            e=json.loads(raw)['error']
            assert e['code']=='worker_not_ready' and e['dispatched'] is False
        if expected==200:
            result=json.loads(raw)
            assert result['model']==models[0] and result['model_version']=='a'*64
            assert result['runtime_id']=='test-run'
            return result
    finally:
        c.close()


class SyntheticASR:
    def run(self, operation, payload, path):
        with wave.open(str(path),'rb') as wav:
            seconds=wav.getnframes()/16000
            assert wav.getframerate()==16000 and wav.getnchannels()==1 and wav.getsampwidth()==2
        if operation=='audio/segment-suggestions':
            assert payload==dict(start_sec=10,end_sec=11,audio_offset_sec=10)
            return dict(start_sec=10,end_sec=11,text='test')
        assert operation=='audio/transcriptions'
        assert payload['segment_mode']=='native_sentences'
        assert payload['segments']==[dict(start=0,end=seconds,speaker='Adult')]
        return dict(segments=[dict(start=0,end=seconds,speaker='Adult',text='test')],
                    segment_mode='native_sentences')


def verify_studio():
    # Without a worker, a valid upload must still reach the gateway readiness check.
    studio_upload(503)
    binding=Binding(**cfg['deployments'][0]['binding'])
    with Worker(18100,base/'w1',binding,SyntheticASR(),base/'test.active') as worker:
        thread=threading.Thread(target=worker.serve_forever,daemon=True)
        thread.start()
        try:
            studio_upload(409,runtime='stale')
            result=studio_upload(200,seconds=30)
            assert result['segment_mode']=='native_sentences'
            assert result['segments']==[dict(start=0,end=30,speaker='Adult',text='test')]
            suggestion=studio_upload(200,suggestion=True)
            assert (suggestion['start_sec'],suggestion['end_sec'],suggestion['text'])==(10,11,'test')
        finally:
            worker.shutdown()
            thread.join(5)
            assert not thread.is_alive()


def mutation(action,**kw):
    return req('management',body=dict(action=action,revision=req('management')['revision'],**kw))

svc=[sp.Popen([sys.executable,'-B','managed_gateway.py']),
     sp.Popen([sys.executable,'-B','-m','uvicorn','portal:app','--port','18764','--no-access-log','--log-level','critical'])]
try:
    time.sleep(2)
    req('management',401)
    req('studio/models',401)
    studio_upload(401)
    session=req('login',204,dict(user='test-user',password=pw))
    assert len(req('studio/models')['data'])==2
    verify_studio()
    data=req('management')
    assert data['tags']=={}
    req('management',401,{},origin='https://example.invalid')
    req('management',409,dict(revision=-1,action='tags'))
    req('management',422,dict(action='create',revision=data['revision'],models=['missing'],name='bad'))
    pairs=[['Example','Reviewer A'],['Demo','Reviewer B']]
    mutation('tags',model=models[0],pairs=pairs)
    assert req('management')['tags'][models[0]]==pairs
    req('v1/models',401)
    row=mutation('create',name='synthetic',models=models[:1])
    t=row['token']
    kid=row['data']['keys'][0]['id']
    assert t not in registry.FILE.read_text() and 'digest' not in str(req('management'))
    assert [m['id'] for m in req('v1/models',key=t)['data']]==models[:1]
    req('v1/chat/completions',403,dict(model=models[1],model_version='a'*64),t)
    mutation('scope',id=kid,models=models)
    assert len(req('v1/models',key=t)['data'])==2
    t2=mutation('rotate',id=kid)['token']
    req('v1/models',401,key=t)
    req('v1/models',key=t2)
    mutation('revoke',id=kid)
    req('v1/models',401,key=t2)
    service=(base/'neuroai').read_text()
    req('v1/models',401,key=service)
    req('v1/models',key=service,port=8000)
    req('v1/models',401,key=(base/'studio').read_text(),port=8000)
    req('logout',204,{})
    studio_upload(401)
    req('management',401)
    print('PASS studio 30s WAV, suggestion, auth, runtime mismatch, admin, tags, stale edit, key lifecycle, 403 model grants, private/public separation, logout')
finally:
    for p in svc:p.terminate()
    for p in svc:p.wait(8)
