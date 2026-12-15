"""Create a loopback-only local PostgreSQL runtime; never prints generated secrets."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys

root = Path(__file__).resolve().parents[1]
private = root / 'private'
private.mkdir(mode=0o700, exist_ok=True)
runtime = private / 'runtime.json'
name = 'termsdesk-db'
exists = subprocess.run(['docker', 'container', 'inspect', name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
if exists and not runtime.exists():
    sys.exit('Existing pilot database has no local runtime file. Recover its private configuration; it will not be overwritten.')
if not runtime.exists():
    values = {'DJANGO_SECRET_KEY': secrets.token_urlsafe(48), 'DJANGO_DEBUG': 'true',
              'DB_NAME': 'termsdesk', 'DB_USER': 'termsdesk',
              'DB_PASSWORD': secrets.token_urlsafe(32), 'DB_HOST': '127.0.0.1', 'DB_PORT': '55459'}
    with open(runtime, 'x', opener=lambda p,f: os.open(p, f, 0o600)) as handle:
        json.dump(values, handle, indent=2)
else:
    values = json.loads(runtime.read_text())
(private / 'evidence').mkdir(mode=0o700, exist_ok=True)
(private / 'credentials').mkdir(mode=0o700, exist_ok=True)
if exists:
    subprocess.run(['docker', 'start', name], check=True, stdout=subprocess.DEVNULL)
else:
    env = {**os.environ, 'POSTGRES_PASSWORD': values['DB_PASSWORD']}
    subprocess.run(['docker', 'run', '-d', '--name', name, '--publish', '127.0.0.1:55459:5432',
                    '--env', 'POSTGRES_DB=termsdesk', '--env', 'POSTGRES_USER=termsdesk',
                    '--env', 'POSTGRES_PASSWORD', '--volume', 'termsdesk-db:/var/lib/postgresql/data',
                    'pgvector/pgvector:pg17'], env=env, check=True, stdout=subprocess.DEVNULL)
print('Local database started. Private runtime retained. Run migrations after PostgreSQL becomes ready.')
