"""Interactive only. Called inside the portal container via an SSH terminal."""
import getpass
import json
import os
import re
import secrets
import sys
import tempfile
import warnings
from pathlib import Path

from argon2 import PasswordHasher

ACCOUNT = Path('/auth/account.json')


def update(user, pw, confirm, path=ACCOUNT):
    if not re.fullmatch(r'[A-Za-z0-9._-]{3,48}', user):
        raise ValueError("Username must be 3-48 characters, letters, digits, dot, dash or underscore.")
    if not 10 <= len(pw) <= 256 or pw.isspace() or user.casefold() == pw.casefold():
        raise ValueError("Use a unique password with 10-256 characters.")
    if not secrets.compare_digest(pw.encode(), confirm.encode()):
        raise ValueError("Passwords differ.")
    data = dict(user=user, digest=PasswordHasher().hash(pw), revision=secrets.token_hex(16))
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False) as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


if __name__ == '__main__':
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        sys.exit('An interactive SSH terminal is required.')
    warnings.simplefilter('error', getpass.GetPassWarning)
    if ACCOUNT.exists() and input('Replace the only administrator and revoke existing sessions? Type YES: ') != 'YES':
        sys.exit('No changes made.')
    try:
        update(input('Username (3-48 letters, numbers, dot, dash, underscore): ').strip(),
               getpass.getpass('New password (10-256 characters): '),
               getpass.getpass('Repeat password: '))
    except (ValueError, getpass.GetPassWarning) as exc:
        sys.exit(str(exc))
    print('Updated. Previous sessions are no longer valid.')
