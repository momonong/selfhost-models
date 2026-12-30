"""Synthetic integration check. Requires isolated network namespace, empty tmpfs."""
from pathlib import Path
import http.client as h
import io
import socket
import wave
import threading
from selfhost_models.cball import Binding
from worker.cball_worker import Worker
import secrets,subprocess as sp,sys,time,json
from set_account import ACCOUNT,update
import registry

if not __debug__:
    raise RuntimeError('Run the workstation check with Python assertions enabled')
assert all(Path(d).is_mount() for d in ['/auth','/registry','/run/cball','/status','/station-edits'])
assert not any(Path('/station-edits').iterdir())
assert not ACCOUNT.exists() and not registry.FILE.exists() and not Path('/status/inventory.json').exists()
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
    c.close()
    if path=='login':return r.getheader('Set-Cookie').split(';')[0]
    return json.loads(raw) if raw and expected in (200,202) else {}

def check_proxy_limits():
    """Nginx must decide these requests before reading or forwarding the body."""
    studio = '/selfhost/studio/audio/transcriptions'
    for path, length, expected in (
        (studio, 4096, 401),
        (studio, 4097, 401),
        (studio, 60 * 1024**2, 401),
        (studio, 60 * 1024**2 + 1, 413),
        ('/selfhost/login', 4097, 413),
        ('/selfhost/management', 16385, 413),
        ('/selfhost/inventory', 16385, 413),
    ):
        conn = h.HTTPConnection('127.0.0.1', 18763, timeout=5)
        try:
            # No credentials. Declare the length without allocating or sending a 60 MiB file.
            conn.request('POST', path, headers={'Content-Length': str(length), 'Expect': '100-continue'})
            response = conn.getresponse()
            if path == studio and expected == 401:
                assert response.getheader('X-Cball-Auth-Status') == '401'
                assert len(response.getheader('X-Cball-Request-Id', '')) == 32
            assert response.status == expected, (
                f'POST {path} ({length} bytes) expected HTTP {expected}, got {response.status}'
            )
        finally:
            conn.close()


def studio_upload(expected, *, seconds=1, suggestion=False, runtime='test-run',
                  origin='https://cball.computing.ncku.edu.tw', body_size=None):
    """Match the studio FormData order, including metadata after the WAV."""
    audio = io.BytesIO()
    with wave.open(audio, 'wb') as wav:
        wav.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        wav.writeframes(bytes(round(32000 * seconds)))
    route = 'segment-suggestions' if suggestion else 'transcriptions'

    def field(name, value):
        return f'--studio\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()

    body = (field('model', models[0]) + field('model_version', 'a' * 64)
            + field('expected_runtime_id', runtime)
            + b'--studio\r\nContent-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
              b'Content-Type: audio/wav\r\n\r\n' + audio.getvalue() + b'\r\n')
    if suggestion:
        body += field('start_sec', 10) + field('end_sec', 11) + field('audio_offset_sec', 10)
    else:
        spans = json.dumps([dict(start=0, end=seconds, speaker='Adult')])
        body += field('response_format', 'verbose_json')
        mode = field('segment_mode', 'native_sentences')
        if body_size is not None:
            # JSON permits trailing whitespace. Keep the WAV and the expected span identical.
            pad = body_size - len(body + field('segments', spans) + mode + b'--studio--\r\n')
            assert pad >= 0
            spans += ' ' * pad
        body += field('segments', spans) + mode
    body += b'--studio--\r\n'
    assert body_size is None or len(body) == body_size
    headers={'X-Cball-Studio':'1','Cookie':session,'Origin':origin,
             'Content-Type':'multipart/form-data; boundary=studio'}
    c=h.HTTPConnection('127.0.0.1',18763,timeout=8)
    try:
        c.request('POST','/selfhost/studio/audio/'+route,body,headers)
        r=c.getresponse()
        raw=r.read()
        assert r.status == expected, (
            f'Studio {route} ({len(body)} bytes) expected HTTP {expected}, got {r.status}'
        )
        auth = '401' if expected == 401 else '204'
        assert r.getheader('X-Cball-Auth-Status') == auth
        assert len(r.getheader('X-Cball-Request-Id', '')) == 32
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
            studio_upload(401,origin='https://example.invalid')
            studio_upload(409,runtime='stale')
            for size in (4096, 4097):
                short = studio_upload(200, seconds=0.1, body_size=size)
                assert short['segments'] == [dict(start=0, end=0.1, speaker='Adult', text='test')]
            result=studio_upload(200,seconds=30)
            assert result['segment_mode']=='native_sentences'
            assert result['segments']==[dict(start=0,end=30,speaker='Adult',text='test')]
            suggestion=studio_upload(200,suggestion=True)
            assert (suggestion['start_sec'],suggestion['end_sec'],suggestion['text'])==(10,11,'test')
        finally:
            worker.shutdown()
            thread.join(5)
            assert not thread.is_alive()


def verify_record():
    import inventory as m
    m.ROOT = Path('/tmp')
    m.ARCHITECTURE = m.ROOT / 'architecture.local.md'
    m.INBOX = Path('/station-edits')
    text = Path('architecture.example.md').read_text()
    for key, value in json.loads(Path('site.example.json').read_bytes()).items():
        text = text.replace('@@' + key + '@@', value)
    m.ARCHITECTURE.write_text(text.replace('2026-12-20', '2020-01-01'))

    def report(consume=True, age=0):
        status = m.process_edit(consume=consume)
        record = m.architecture(m.ARCHITECTURE)
        m.save(Path('/status/inventory.json'), dict(status, time=time.time()-age, architecture=record))
        return record

    doc = report(age=151)
    change = dict(revision=doc['revision'], table='services', action='add', index=None,
                  values=['Fixture', 'fixture-demo', 'Example', '/demo', '站內'], share_confirmed=False,
                  service='Fixture', version='v1', location='/demo', reason='test-only',
                  owner='Fixture team', verification='Passed')
    req('inventory',503,change)
    report()
    req('inventory',401,change,origin='https://example.invalid')
    req('inventory',422,dict(change, reason='bad\nrow'))
    req('inventory',422,dict(change, owner='token=invalid'))
    req('inventory',422,dict(change, path='/tmp'))
    req('inventory',409,dict(change, revision='1'*12))
    assert req('inventory')['edit']==dict(state='idle')
    accepted=req('inventory',202,change)
    assert accepted['state']=='pending'
    req('inventory',409,change)
    assert report(consume=False)==doc
    snapshot=req('inventory')
    assert snapshot['edit']==accepted and 'test-only' not in json.dumps(snapshot)
    updated=report()
    assert updated['services'][-1]==change['values'] and updated['changes'][:-1]==doc['changes']
    expected=dict(id=accepted['id'],state='applied',revision=updated['revision'])
    for consume in (True, False):
        assert report(consume)==updated
        assert req('inventory')['edit']==expected
    req('inventory',409,change)
    # A manual update wins while a request is queued. Never overwrite or replay the stale change.
    request=req('inventory',202,dict(change, revision=updated['revision'], table='network',
                    values=['Another service','Internal','站內']))
    m.ARCHITECTURE.write_bytes(m.ARCHITECTURE.read_bytes()+b'\n')
    current=report()
    rejected=req('inventory')['edit']
    assert rejected['id']==request['id'] and rejected['state']=='rejected'
    assert current['changes']==updated['changes']
    print('PASS authenticated station edit, limits, single pending request, host receipt and conflict')


def mutation(action,**kw):
    return req('management',body=dict(action=action,revision=req('management')['revision'],**kw))

svc=[sp.Popen([sys.executable,'-B','managed_gateway.py']),
     sp.Popen([sys.executable,'-B','-m','uvicorn','portal:app','--port','18764','--no-access-log','--log-level','critical'])]
try:
    deadline = time.monotonic() + 12
    for port in (18764, 18080):
        while True:
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=1):
                    break
            except OSError:
                if time.monotonic() >= deadline or any(p.poll() is not None for p in svc):
                    raise RuntimeError(f'Test service did not start on port {port}')
                time.sleep(0.05)
    check_proxy_limits()
    req('management',401)
    req('inventory',401)
    req('inventory',401,{})
    req('studio/models',401)
    studio_upload(401)
    session=req('login',204,dict(user='test-user',password=pw))
    req('inventory',401,origin='https://example.invalid')
    for revision in ('first', 'second'):
        report = {'architecture': {'revision': revision}}
        Path('/status/inventory.json').write_text(json.dumps(report))
        assert req('inventory') == dict(report,edit={'state':'disabled'})
    verify_record()
    assert len(req('studio/models')['data'])==2
    # Match the health tab: a non-audio body must cross authorization, not reach inference.
    check = h.HTTPConnection('127.0.0.1', 18763, timeout=5)
    try:
        check.request('POST', '/selfhost/studio/audio/transcriptions', bytes(4097),
                      {'Cookie':session, 'X-Cball-Studio':'1', 'Content-Type':'application/octet-stream'})
        result = check.getresponse()
        assert result.status == 415 and result.getheader('X-Cball-Auth-Status') == '204'
        failure = json.loads(result.read())['error']
        assert failure['code'] == 'unsupported_media_type' and failure['dispatched'] is False
    finally:
        check.close()
    verify_studio()
    data=req('management')
    assert data['tags']=={}
    req('management',401,{},origin='https://example.invalid')
    req('management',409,dict(revision=-1,action='tags'))
    req('management',422,dict(action='create',revision=data['revision'],models=['missing'],name='bad'))
    pairs=[['Example','Reviewer A'],['Demo','Reviewer B']]
    mutation('tags',model=models[0],pairs=pairs)
    assert req('management')['tags'][models[0]]==pairs
    version='lab-v2.0-test'
    result=mutation('tags',model=models[0],pairs=pairs,notes=['test only','lab'],display_version=version,model_type='vision')
    assert req('management')['model_types']=={models[0]:'vision'}
    req('management',422,dict(action='tags',revision=result['data']['revision'],model=models[0],
                              pairs=[],model_type='invalid'))
    assert req('management')['model_types']=={models[0]:'vision'}
    assert req('management')['display_versions']=={models[0]:version}
    req('management',422,dict(action='tags',revision=result['data']['revision'],model=models[0],
                              pairs=[],display_version='x'*33))
    assert result['data']['tag_notes'][models[0]]==['test only','lab']
    req('management',409,dict(action='tags',revision=data['revision'],model=models[0],pairs=[],notes=[]))
    req('management',422,dict(action='tags',revision=result['data']['revision'],model=models[0],pairs=pairs,notes=[]))
    assert req('management')['tag_notes'][models[0]]==['test only','lab']
    studio=req('studio/models')
    assert 'test only' not in str(studio) and version not in str(studio)
    assert 'model_types' not in studio
    mutation('tags',model=models[0],pairs=pairs,model_type='auto')
    assert not req('management')['model_types']
    assert req('management')['tag_notes'][models[0]]==['test only','lab']
    req('v1/models',401)
    row=mutation('create',name='synthetic',models=models[:1])
    t=row['token']
    kid=row['data']['keys'][0]['id']
    assert t not in registry.FILE.read_text() and 'digest' not in str(req('management'))
    catalog=req('v1/models',key=t)
    assert [m['id'] for m in catalog['data']]==models[:1] and version not in str(catalog)
    assert catalog['data'][0]['model_version']=='a'*64
    assert catalog['data'][0]['runtime_id']=='test-run'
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
    req('inventory',401)
    req('management',401)
    print('PASS studio proxy limits, 4096/4097 bytes, 30s WAV, suggestion, auth, runtime mismatch, admin, tags, stale edit, key lifecycle, 403 model grants, private/public separation, logout')
finally:
    for p in svc:p.terminate()
    for p in svc:p.wait(8)
