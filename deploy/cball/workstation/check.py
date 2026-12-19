"""Run only inside an isolated container with tmpfs /auth and no real credentials."""
import http.client
import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

from set_account import ACCOUNT, update

assert not ACCOUNT.exists()
assert Path('/auth').is_mount()
assert not Path('/run/cball/studio').exists()
Path('/run/cball').mkdir(parents=True)
Path('/run/cball/studio').write_text(secrets.token_hex(32))
Path('/status').mkdir()
Path('/status/inventory.json').write_text('{}')
server = subprocess.Popen([sys.executable, '-B', '-m', 'uvicorn', 'portal:app', '--port', '18764',
                           '--no-access-log', '--log-level', 'critical'])
cookie = ''
headers = {'Origin':'https://cball.computing.ncku.edu.tw','X-Cball-Studio':'1'}
def call(method, path, expected, data=None, extra=None):
    c = http.client.HTTPConnection('127.0.0.1',18764,timeout=5)
    c.request(method,path,json.dumps(data) if data else None,
              {**headers,'Cookie':cookie,**(extra or {})})
    r=c.getresponse()
    body=r.read()
    assert r.status==expected,(path,r.status)
    return r,body


try:
    for i in range(50):
        try:
            assert b'signin' in call('GET','/selfhost/',200)[1]
            break
        except ConnectionRefusedError:
            time.sleep(.1)
    form=dict(user='test-user',password=secrets.token_hex(5))
    call('POST','/selfhost/login',503,form)
    call('GET','/authorize',401)
    call('GET','/selfhost/inventory',401)
    pw=form['password']
    for bad,confirm in [(pw[:-1],pw[:-1]),(pw,'different')]:
        try:
            update(form['user'],bad,confirm)
        except ValueError:
            continue
        raise AssertionError('invalid password accepted')
    update(form['user'],pw,pw)
    assert ACCOUNT.stat().st_mode & 0o777 == 0o600
    call('POST','/selfhost/login',401,dict(form,password='wrong'))
    call('POST','/selfhost/login',403,form,{'Origin':'https://example.invalid'})
    for step in range(2):
        r,_=call('POST','/selfhost/login',204,form)
        sc=r.getheader('Set-Cookie')
        assert all(k in sc for k in ['HttpOnly','Secure','SameSite=strict','Path=/selfhost/'])
        cookie=sc.split(';')[0]
        assert b'tabOps' in call('GET','/selfhost/',200)[1]
        call('GET','/selfhost/inventory',200)
        call('GET','/authorize',204)
        call('GET','/authorize',401,extra={'X-Cball-Studio':''})
        if step==0:
            call('POST','/selfhost/logout',204)
        else:
            update(form['user'],pw,pw)
        call('GET','/authorize',401)
    print('PASS setup, login, origin, inventory, relay, logout, rotation')
finally:
    server.terminate()
    server.wait(10)
