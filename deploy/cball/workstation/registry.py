"""Atomic, single-writer registry. Only the portal writes. The gateway mounts it read-only."""
import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
import time
from pathlib import Path

ROOT = Path('/registry')
FILE = ROOT/'state.json'
GATEWAY_CONFIG = Path('/run/cball/gateway.json')


def read():
    data = json.loads(FILE.read_text(encoding='utf-8'))
    config = GATEWAY_CONFIG
    if config.is_file():
        deployments = json.loads(config.read_bytes())['deployments']
        data['models'] = sorted({d['binding']['model'] for d in deployments})
    return data


def save(state):
    state['revision'] += 1
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=ROOT, delete=False) as f:
        json.dump(state, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, FILE)
    # Windows has no directory file descriptor. The Linux host also syncs
    # the directory entry after the atomic replace.
    if os.name == 'nt':
        return
    fd = os.open(ROOT, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def initial(models):
    # User assignments live in the private, editable registry.
    return dict(revision=0, models=sorted(set(models)), keys=[], tags={})


def view(data):
    return {**data, 'keys':[{k:v for k,v in row.items() if k != 'digest'} for row in data['keys']]}


def label(s):
    if not isinstance(s,str) or not 1 <= len(s.strip()) <= 48 or not s.isprintable():
        raise ValueError
    return s.strip()


def change(data, req):
    action=req['action']
    now=int(time.time())
    if action=='tags':
        model=label(req['model'])
        pairs=req['pairs']
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*',model) or not isinstance(pairs,list) or len(pairs)>32:
            raise ValueError
        result=[]
        for pair in pairs:
            if not isinstance(pair,list) or len(pair)!=2:
                raise ValueError
            project,user=pair
            if not isinstance(project,str) or not isinstance(user,str) or not (project.strip() or user.strip()):
                raise ValueError
            value=[label(x) if x.strip() else '' for x in pair]
            if value not in result:
                result.append(value)
        if result:
            data['tags'][model]=result
        else:
            data['tags'].pop(model,None)
        return None
    if action=='create':
        key={'id':secrets.token_hex(8),'name':label(req['name']),'created':now}
        if any(x['name'].casefold()==key['name'].casefold() and not x.get('revoked') for x in data['keys']):
            raise ValueError
        data['keys'].append(key)
    else:
        key=next((x for x in data['keys'] if x['id']==req['id'] and not x.get('revoked')),None)
        if not key:
            raise ValueError
    if action in ('create','scope'):
        models=req['models']
        if not isinstance(models,list) or not models or any(m not in data['models'] for m in models):
            raise ValueError
        key['models']=sorted(set(models))
        if action=='scope':
            return None
    if action=='revoke':
        key['revoked']=now
        key.pop('digest',None)
        return None
    if action not in ('create','rotate'):
        raise ValueError
    token='cb175_'+secrets.token_urlsafe(32)
    key.update(digest=hashlib.sha256(token.encode()).hexdigest(),issued=now)
    return token


def authorize(headers):
    values=headers.get_all('Authorization',[])
    if len(values)!=1 or not re.fullmatch(r'(?i:Bearer) cb175_[a-zA-Z0-9_-]{43}',values[0]):
        return None
    digest=hashlib.sha256(values[0][7:].encode()).hexdigest()
    try:
        data=read()
        for item in data['keys']:
            if not item.get('revoked') and hmac.compare_digest(item['digest'],digest):
                return set(item['models']).intersection(data['models'])
    except (OSError,ValueError,KeyError,TypeError):
        return None
    return None
