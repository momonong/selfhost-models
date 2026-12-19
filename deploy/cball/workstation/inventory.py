"""Publish only fixed project names, image identities and aggregate health."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

TARGET = Path('/data/services/selfhost/status')
PROJECTS = ['cball-live-175', 'cball-selfhost', 'ad_system', 'ad_village',
            'ai-dialogue', 'cball-trial-175', 'cball-standby-175']
SERVICES = set('backend core whisper llm-server frontend db edge lexilight_backend cball-gateway asr llm llama portal proxy'.split())


def run(*args):
    return subprocess.check_output(args, text=True, timeout=10, stderr=subprocess.DEVNULL).strip()


def collect():
    assert run('findmnt', '-M', '/data', '-no', 'SOURCE') == '/dev/nvme0n1p1'
    fmt = '{{.Label "com.docker.compose.project"}}|{{.Label "com.docker.compose.service"}}|{{.State}}|{{.ID}}'
    stats = {k: [0, 0] for k in PROJECTS}
    images = {}
    for row in run('docker','ps','-a','--format',fmt).splitlines():
        project, name, state, cid = row.split('|')
        if project not in stats:
            continue
        stats[project][0] += int(state == 'running')
        stats[project][1] += 1
        if project in PROJECTS[:2] and name in SERVICES:
            image, health = run('docker','inspect','--format',
                                '{{.Image}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}', cid).split('|')
            if re.fullmatch('sha256:[a-f0-9]{64}', image):
                # A stopped container can retain a stale unhealthy result.
                status = health if state == 'running' and health else state
                images[project + '/' + name] = [image[7:19], status]
    gpu = None
    try:
        used, total = run('nvidia-smi','--query-gpu=memory.used,memory.total',
                          '--format=csv,noheader,nounits').splitlines()[0].split(',')
        gpu = [int(used), int(total)]
    except (subprocess.SubprocessError, ValueError, IndexError, OSError):
        pass
    disk = shutil.disk_usage('/data')
    return dict(time=int(time.time()), projects=stats, images=images, gpu=gpu,
                disk=[round(disk.used / 2**30), round(disk.total / 2**30)])


if __name__ == '__main__':
    data = collect()
    with tempfile.NamedTemporaryFile('w', dir=TARGET, delete=False) as f:
        json.dump(data, f)
    os.replace(f.name, TARGET/'inventory.json')
