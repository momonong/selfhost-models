from pathlib import Path
import os, sys, subprocess
os.environ.update(PYTHONPATH='/preview/src:/app',HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',PYTHONDONTWRITEBYTECODE='1')
subprocess.run([sys.executable,'/preview/prepare.py'],check=True)
children=[subprocess.Popen([sys.executable,'/preview/serve.py',model]) for model in ('whisper-small','whisper-all19','gemma-3-12b-it-q4')]
from selfhost_models.cball import serve
serve('/run/cball/gateway.json')
