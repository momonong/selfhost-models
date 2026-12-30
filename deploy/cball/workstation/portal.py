"""Single-process, single-administrator workstation UI. No Docker socket."""
import json
import os
import re
import secrets
import stat
import tempfile
import time
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from set_account import ACCOUNT

HERE = Path(__file__).parent
STATUS = Path('/status/inventory.json')
INBOX = Path('/station-edits')
COOKIE = '__Secure-cball175'
BASE = '/selfhost/'
ORIGIN = 'https://cball.computing.ncku.edu.tw'
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
sessions = {}
hasher = PasswordHasher()


def account():
    try:
        return json.loads(ACCOUNT.read_text())
    except FileNotFoundError:
        return None


def valid(req):
    entry = sessions.get(req.cookies.get(COOKIE))
    if not entry or entry[0] < time.monotonic():
        return False
    cfg = account()
    return bool(cfg and entry[1] == cfg['revision'])


def internal(req):
    return (req.headers.get('x-cball-studio') == '1'
            and req.headers.get('origin', ORIGIN) == ORIGIN
            and req.headers.get('sec-fetch-site', 'same-origin') == 'same-origin')


@app.get(BASE)
def index(request: Request):
    name = 'workspace.html' if valid(request) else 'login.html'
    return HTMLResponse((HERE / name).read_text())


@app.post(BASE + 'login')
async def login(request: Request):
    if not internal(request) or request.headers.get('origin') != ORIGIN:
        return Response(status_code=403)
    cfg = account()
    if not cfg:
        return Response(status_code=503)
    try:
        data = await request.json()
        user, pw = data['user'], data['password']
        if not isinstance(user, str) or not isinstance(pw, str) or len(pw) > 256:
            raise ValueError
        hasher.verify(cfg['digest'], pw)
        if user != cfg['user']:
            raise ValueError
    except (VerificationError, TypeError, KeyError, ValueError, RecursionError):
        return Response(status_code=401)
    now = time.monotonic()
    for key, (expiry, revision) in list(sessions.items()):
        if expiry <= now or revision != cfg['revision']:
            sessions.pop(key, None)
    if len(sessions) >= 8:
        sessions.pop(next(iter(sessions)), None)
    key = secrets.token_urlsafe(32)
    sessions[key] = (now + 28800, cfg['revision'])
    response = Response(status_code=204)
    response.set_cookie(COOKIE, key, path=BASE, max_age=28800, httponly=True,
                        secure=True, samesite='strict')
    return response


@app.post(BASE + 'logout')
async def logout(request: Request):
    if not internal(request):
        return Response(status_code=403)
    sessions.pop(request.cookies.get(COOKIE), None)
    r = Response(status_code=204)
    r.delete_cookie(COOKIE, path=BASE, secure=True, httponly=True, samesite='strict')
    return r


def edit_status(report):
    if (report.get('edit_ready') is not True or report.get('architecture', {}).get('state') != 'ok'
            or not -30 <= time.time() - report['time'] <= 150):
        return {'state': 'disabled'}
    try:
        directory = INBOX.lstat()
        if not stat.S_ISDIR(directory.st_mode) or directory.st_mode & 0o077:
            return {'state': 'disabled'}
        try:
            fd = os.open(INBOX / 'request.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return {'state': 'idle'}
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 16384:
                raise ValueError
            ticket = json.loads(stream.read(16385))['id']
        if not re.fullmatch('[0-9a-f]{16}', ticket):
            raise ValueError
    except (OSError, KeyError, ValueError, TypeError, RecursionError):
        return {'state': 'disabled'}
    receipt = report.get('edit_receipt', {})
    if receipt.get('id') == ticket:
        return receipt
    return dict(id=ticket, state='pending')


def encode_edit(data):
    meta = {'owner', 'service', 'location', 'version', 'reason', 'verification'}
    if (not isinstance(data, dict) or set(data) != meta | {'revision', 'action', 'table', 'index', 'values', 'share_confirmed'}
            or type(data['share_confirmed']) is not bool):
        raise ValueError
    size = {'network': 3, 'services': 5, 'repos': 6, 'dirs': 4}[data['table']]
    action, idx, values = data['action'], data['index'], data['values']
    if (action not in ('add', 'remove', 'update') or not re.fullmatch('[0-9a-f]{12}', data['revision'])
            or (action == 'add' and idx is not None)
            or (action != 'add' and (type(idx) is not int or idx < 0))
            or not isinstance(values, list) or len(values) != (0 if action == 'remove' else size)):
        raise ValueError
    for field in [*values, *(data[k] for k in meta)]:
        if (not isinstance(field, str) or not field or field != field.strip() or not field.isprintable()
                or len(field) > 400 or '|' in field or '@@' in field
                or re.search(r'(?i)bearer\s+\S+|-----BEGIN |(?:password|token|api[_-]?key|cookie)\s*[:=]', field)):
            raise ValueError
    ticket = secrets.token_hex(8)
    raw = json.dumps(dict(data, id=ticket), ensure_ascii=False, separators=(',', ':')).encode()
    if len(raw) > 16384:
        raise ValueError
    return ticket, raw


def queue_edit(raw):
    # The private directory is owned by the collector. The container may run as a different UID.
    f = tempfile.NamedTemporaryFile('wb', dir=INBOX, delete=False)
    try:
        with f:
            f.write(raw)
            f.flush()
            os.fchmod(f.fileno(), 0o644)
            os.fsync(f.fileno())
        os.replace(f.name, INBOX / 'request.json')
    except BaseException:
        Path(f.name).unlink(missing_ok=True)
        raise


@app.api_route(BASE + 'inventory', methods=['GET', 'POST'])
async def inventory(request: Request):
    if not valid(request) or not internal(request):
        return Response(status_code=401)
    if request.method == 'POST':
        if request.headers.get('origin') != ORIGIN or request.headers.get('content-type') != 'application/json':
            return Response(status_code=403)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 16384:
                return Response(status_code=413)
            body.extend(chunk)
        try:
            data = json.loads(body)
            ticket, raw = encode_edit(data)
        except (KeyError, ValueError, TypeError, RecursionError):
            return Response(status_code=422)
        if not valid(request):
            return Response(status_code=401)
    # One portal event loop, no await between checking the slot and replacing it.
    try:
        report = json.loads(STATUS.read_bytes())
        edit = edit_status(report)
        headers = {'Cache-Control': 'no-store'}
        if request.method == 'GET':
            report.pop('edit_receipt', None)
            return JSONResponse(dict(report, edit=edit), headers=headers)
        if edit['state'] == 'disabled':
            return Response(status_code=503)
        if edit['state'] == 'pending' or data['revision'] != report['architecture']['revision']:
            return Response(status_code=409)
        queue_edit(raw)
        return JSONResponse(dict(id=ticket, state='pending'), status_code=202, headers=headers)
    except (OSError, ValueError, KeyError, TypeError):
        return Response(status_code=503)


@app.api_route(BASE + 'management', methods=['GET', 'POST'])
async def manage(request: Request):
    import registry
    if not internal(request) or not valid(request):
        return Response(status_code=401)
    if request.method == 'GET':
        return registry.view(registry.read())
    if request.headers.get('origin') != ORIGIN or request.headers.get('content-type') != 'application/json':
        return Response(status_code=403)
    # A single event loop serializes the read/check/write below. No await inside it.
    try:
        req = await request.json()
        data = registry.read()
        if req['revision'] != data['revision']:
            return Response(status_code=409)
        token = registry.change(data, req)
    except (KeyError, TypeError, ValueError, RecursionError):
        return Response(status_code=422)
    registry.save(data)
    return {'data':registry.view(data), 'token':token}


@app.get('/authorize')
def authorize(request: Request):
    if not internal(request) or not valid(request):
        return Response(status_code=401)
    return Response(status_code=204, headers={
        'X-Upstream': 'Bearer ' + Path('/run/cball/studio').read_text().strip()})
