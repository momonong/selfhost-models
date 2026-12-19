"""Single-process, single-administrator workstation UI. No Docker socket."""
import json
import secrets
import time
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response

from set_account import ACCOUNT

HERE = Path(__file__).parent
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


@app.get(BASE + 'inventory')
def inventory(request: Request):
    if not valid(request) or not internal(request):
        return Response(status_code=401)
    return Response(Path('/status/inventory.json').read_bytes(), media_type='application/json')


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
