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


def tag_note(value):
    if not isinstance(value, str) or len(value) > 300:
        raise ValueError
    # Keep ordinary multiline text. Reject control characters, invalid Unicode and bidi overrides.
    if any(not ch.isprintable() and ch not in '\n\u3000' for ch in value):
        raise ValueError
    return value.strip()


def change(data, req):
    action=req['action']
    now=int(time.time())
    if action=='tags':
        model=label(req['model'])
        pairs=req['pairs']
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*',model) or not isinstance(pairs,list) or len(pairs)>32:
            raise ValueError
        # Portal metadata only. Never use the display label for a gateway model_version pin.
        kind = req.get('model_type', 'auto')
        if kind not in ('auto', 'llm', 'asr', 'tts', 'vision', 'vlm', 'embedding', 'image_generation', 'other'):
            raise ValueError
        version = req.get('display_version', '')
        if not isinstance(version, str) or len(version) > 32 or not version.isprintable():
            raise ValueError
        version = version.strip()
        # Old clients send only pairs. Preserve existing notes by identity, not by row number.
        previous = data['tags'].get(model, [])
        old_notes = data.get('tag_notes', {}).get(model, [])
        existing = {tuple(pair): note for pair, note in zip(previous, old_notes)}
        notes = req.get('notes', [])
        if 'notes' in req and (not isinstance(notes, list) or len(notes) != len(pairs)):
            raise ValueError
        result = {}
        for index, pair in enumerate(pairs):
            if not isinstance(pair,list) or len(pair)!=2:
                raise ValueError
            project,user=pair
            if not isinstance(project,str) or not isinstance(user,str) or not (project.strip() or user.strip()):
                raise ValueError
            value = tuple(label(x) if x.strip() else '' for x in pair)
            note = tag_note(notes[index]) if 'notes' in req else existing.get(value, '')
            if value in result and result[value] != note:
                raise ValueError
            result[value] = note
        # Persist only explicit overrides. An older editor must not erase a newer assignment.
        if kind != 'auto':
            data.setdefault('model_types', {})[model] = kind
        elif 'model_type' in req:
            data.get('model_types', {}).pop(model, None)
        if version:
            data.setdefault('display_versions', {})[model] = version
        elif 'display_version' in req:  # Explicit clear. Omission by an older editor preserves it.
            data.get('display_versions', {}).pop(model, None)
        if result:
            data['tags'][model] = [list(pair) for pair in result]
        else:
            data['tags'].pop(model, None)
        if any(result.values()):
            data.setdefault('tag_notes', {})[model] = list(result.values())
        else:
            data.get('tag_notes', {}).pop(model, None)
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
