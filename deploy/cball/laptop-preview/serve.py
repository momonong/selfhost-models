import sys,json,hashlib,http.client,time
from pathlib import Path
from worker.cball_worker import ModelEngine,Worker
from selfhost_models.cball import Binding
cfg=json.loads((Path('/run/cball')/(sys.argv[1]+'.json')).read_bytes())
b=Binding(**cfg['binding'])
# Python 3.10 is fixed by the existing NeuroAI inference image.
if not hasattr(hashlib,'file_digest'):
    def file_digest(stream,algorithm):
        h=hashlib.new(algorithm)
        for block in iter(lambda:stream.read(1048576),b''): h.update(block)
        return h
    hashlib.file_digest=file_digest
def exchange(method,path,data=None):
    c=http.client.HTTPConnection('127.0.0.1',18109,timeout=550)
    try:
        c.request(method,path,json.dumps(data).encode() if data is not None else None,{'Content-Type':'application/json'})
        r=c.getresponse()
        if r.status!=200: raise ValueError('llama server is not ready')
        return json.loads(r.read())
    finally: c.close()
class LocalLlama:
    def matches(self):
        try: return any(m.get('id')==b.model for m in exchange('GET','/v1/models')['data']) and exchange('GET','/health').get('status')=='ok'
        except (ValueError,OSError,KeyError): return False
    def run(self,operation,payload,path=None):
        if not self.matches(): raise RuntimeError('wrong llama deployment')
        r=exchange('POST','/v1/chat/completions',dict(**payload,model=b.model))
        if r.get('model')!=b.model: raise RuntimeError('wrong llama result')
        return {k:r[k] for k in ('choices','usage','object') if k in r}
class PreviewWorker(Worker):
    def ready(self): return super().ready() and (b.backend!='llama_cpp' or self.engine.matches())
engine=LocalLlama() if b.backend=='llama_cpp' else ModelEngine(b,Path(cfg['assets']),Path(cfg['manifest']))
with PreviewWorker(cfg['port'],Path(cfg['token_file']),b,engine,Path(cfg['active_file'])) as server:
    server.serve_forever()
