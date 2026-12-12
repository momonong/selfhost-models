#!/usr/bin/env python3
"""Render one timed MiniMax H3 clip using a private, offline ComfyUI process."""

import argparse
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import wave

sys.path.insert(0, str(Path(__file__).resolve().parent))
from h3_media import AUDIO_RATE, MAX_VIDEO_REQUEST, decode_guide


RUNTIME = Path.home() / '.local/share/momonong-selfhost/h3/runtime'
COMFY = RUNTIME / 'comfy-ed3df0df89c03f5e3b94059277983993ba68a7f6'
PYTHON = RUNTIME / 'venv/bin/python'
WEIGHTS = (Path.home() / '.cache/huggingface/hub/models--Comfy-Org--MiniMax-H3/snapshots'
           / '4b53a35191437de05370da548e59aeabe2a5a09a')
UNET = 'minimax_h3_fl2va_pruned_int8_convrot.safetensors'
CLIP = 'qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors'
VIDEO_VAE = 'minimax_h3_video_vae_int8_convrot.safetensors'
AUDIO_VAE = 'minimax_h3_audio_vae_fp32.safetensors'
MAX_PROMPT = 2000
WIDTH, HEIGHT, FPS = 512, 288, 24
STEPS = 20


class RenderError(Exception):
    pass


def read_request(stream):
    raw = stream.read(MAX_VIDEO_REQUEST + 1)
    if len(raw) > MAX_VIDEO_REQUEST:
        raise RenderError('input exceeds the request limit')
    payload = json.loads(raw)
    if not isinstance(payload, dict) or set(payload) - {'prompt', 'duration_seconds', 'guide'} or not isinstance(payload.get('prompt'), str):
        raise RenderError('expected a JSON object containing a prompt')
    prompt = payload['prompt'].strip()
    if not prompt or len(prompt) > MAX_PROMPT or '\0' in prompt:
        raise RenderError('prompt must contain 1 to 2000 characters')
    seconds = payload.get('duration_seconds', 10)
    if type(seconds) is not int or not 2 <= seconds <= 15:
        raise RenderError('duration_seconds must be an integer from 2 to 15')
    return prompt, seconds, payload.get("guide")


def native_frames(seconds):
    # H3 accepts 17*k+5 frames. Round up so trimming never stretches playback.
    return 5 + 17 * ((seconds * FPS - 5 + 16) // 17)


def workflow(prompt, seconds, kind=None):
    descriptions = ('integrated_multimodal_description:', 'overall_soundscape:', 'non_diegetic_music:')
    if not all(field in prompt for field in descriptions):
        prompt = (f'{descriptions[0]} {prompt}\n'
                  f'{descriptions[1]} Generate the requested sounds in sync with the scene.\n'
                  f'{descriptions[2]} Include music only if the scene description requests it.')

    def node(class_type, **inputs):
        return {'class_type': class_type, 'inputs': inputs}

    # The fixed text-to-video path of the official ComfyUI FL2VA template, without its optional LoRA.
    graph = {
        '1': node('UNETLoader', unet_name=UNET, weight_dtype='default'),
        '2': node('CLIPLoader', clip_name=CLIP, type='minimax', device='default'),
        '3': node('VAELoader', vae_name=VIDEO_VAE),
        '4': node('VAELoader', vae_name=AUDIO_VAE),
        '5': node('MiniMaxH3ImageToVideo', clip=['2', 0], vae=['3', 0], prompt=prompt,
                  width=WIDTH, height=HEIGHT, length=native_frames(seconds)),
        '6': node('RandomNoise', noise_seed=1),
        '7': node('BasicGuider', model=['1', 0], conditioning=['5', 0]),
        '8': node('KSamplerSelect', sampler_name='res_multistep'),
        '9': node('BasicScheduler', model=['1', 0], scheduler='simple', steps=STEPS, denoise=1.0),
        '10': node('SamplerCustomAdvanced', noise=['6', 0], guider=['7', 0], sampler=['8', 0],
                   sigmas=['9', 0], latent_image=['5', 1]),
        '11': node('VAEDecode', samples=['10', 0], vae=['3', 0]),
        '12': node('VAEDecodeAudio', samples=['10', 0], vae=['4', 0]),
        '13': node('CreateVideo', images=['11', 0], audio=['12', 0], fps=FPS, bit_depth=8),
        '14': node('SaveVideo', video=['13', 0], filename_prefix='h3', format='mp4',
                   **{'format.codec': 'h264'}),
    }


    if kind == 'image':
        graph['15'] = node('LoadImage', image='guide.png')
        graph['5']['inputs']['first_frame'] = ['15', 0]
    elif kind in ('video', 'audio'):
        inputs = {'positive': ['5', 0], 'latent': ['5', 1], 'frame_idx': 0}
        if kind == 'video':
            graph['15'] = node('LoadVideo', file='guide.mp4')
            graph['16'] = node('GetVideoComponents', video=['15', 0])
            inputs.update(vae=['3', 0], image=['16', 0])
        else:
            graph['15'] = node('LoadAudio', audio='guide.wav')
            inputs.update(audio_vae=['4', 0], audio=['15', 0])
        graph['17'] = node('MiniMaxH3AddGuide', **inputs)
        graph['7']['inputs']['conditioning'] = ['17', 0]
    return graph


def write_guide(directory, guide, seconds):
    raw = decode_guide(guide, seconds)
    kind = guide['kind']
    if kind == 'audio':
        with wave.open(str(directory / 'guide.wav'), 'wb') as audio:
            audio.setparams((1, 2, AUDIO_RATE, 0, 'NONE', ''))
            audio.writeframes(raw)
    else:
        image = kind == 'image'
        target = directory / ('guide.png' if image else 'guide.mp4')
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-n', '-f', 'rawvideo',
                        '-pixel_format', 'rgb24', '-video_size', '512x288' if image else '160x90',
                        '-framerate', '24', '-i', 'pipe:0', '-frames:v', '1' if image else '22',
                        '-threads', '1', target], input=raw, capture_output=True, timeout=20, check=True)
    return kind


def request(port, path, payload=None):
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=15)
    try:
        data = None if payload is None else json.dumps(payload).encode('utf-8')
        connection.request('GET' if data is None else 'POST', path, data,
                           {'Content-Type': 'application/json'})
        response = connection.getresponse()
        body = response.read(2_097_153)
        if len(body) > 2_097_152:
            raise RenderError('local ComfyUI response exceeded its size limit')
        return response.status, json.loads(body)
    finally:
        connection.close()


@contextmanager
def server(work, *, cpu):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    cache = RUNTIME / 'cache'
    for subdirectory in ('torch-inductor', 'triton', 'cuda'):
        (cache / subdirectory).mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ, HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1',
                       HF_HUB_DISABLE_TELEMETRY='1', PYTHONDONTWRITEBYTECODE='1',
                       XDG_CACHE_HOME=str(cache), TORCHINDUCTOR_CACHE_DIR=str(cache / 'torch-inductor'),
                       TRITON_CACHE_DIR=str(cache / 'triton'), CUDA_CACHE_PATH=str(cache / 'cuda'))
    private_headers = RUNTIME / 'python-build/include'
    if (private_headers / 'python3.12/Python.h').is_file():
        environment['CPATH'] = os.pathsep.join((str(private_headers / 'python3.12'), str(private_headers)))
    args = [str(PYTHON), '-B', str(COMFY / 'main.py'), '--listen', '127.0.0.1', '--port', str(port),
            '--offline', '--disable-all-custom-nodes', '--disable-metadata',
            '--input-directory', str(work / 'input'), '--output-directory', str(work / 'output'),
            '--temp-directory', str(work / 'temp'), '--user-directory', str(work / 'user'),
            '--extra-model-paths-config', str(work / 'models.yaml')]
    if cpu:
        args.append('--cpu')
    with (work / 'comfy.log').open('wb') as log, subprocess.Popen(
            args, cwd=COMFY, env=environment, stdin=subprocess.DEVNULL, stdout=log, stderr=log) as worker:
        try:
            deadline = time.monotonic() + 150
            while time.monotonic() < deadline:
                if worker.poll() is not None:
                    raise RenderError(f'local ComfyUI exited at startup ({worker.returncode})')
                try:
                    status, data = request(port, '/object_info/MiniMaxH3ImageToVideo')
                    if status == 200 and 'MiniMaxH3ImageToVideo' in data:
                        break
                except (OSError, http.client.HTTPException):
                    pass
                time.sleep(1)
            else:
                raise RenderError('local MiniMax H3 nodes did not become ready')
            yield port, worker
        finally:
            if worker.poll() is None:
                worker.terminate()
                try:
                    worker.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    worker.wait()


def generate(port, worker, prompt, seconds, kind=None):
    status, submitted = request(port, '/prompt', {'prompt': workflow(prompt, seconds, kind)})
    if status != 200:
        bad_nodes = submitted.get('node_errors', {})
        indices = ','.join(name for name in bad_nodes if re.fullmatch(r'[0-9]{1,3}', name))
        raise RenderError(f'local ComfyUI rejected the H3 graph ({status}; nodes {indices or "unknown"})')
    job = submitted['prompt_id']
    if not isinstance(job, str) or not re.fullmatch(r'[0-9a-f-]{36}', job):
        raise RenderError('local ComfyUI returned an invalid job identifier')
    deadline = time.monotonic() + 3200
    while time.monotonic() < deadline:
        if worker.poll() is not None:
            raise RenderError(f'local ComfyUI exited during generation ({worker.returncode})')
        status, results = request(port, f'/history/{job}')
        if status == 200 and job in results:
            outcome = results[job].get('status', {})
            if outcome.get('completed') and outcome.get('status_str') == 'success':
                return
            for event, details in outcome.get('messages', []):
                if event == 'execution_error':
                    stage = str(details.get('node_type', ''))
                    error = str(details.get('exception_type', ''))
                    if re.fullmatch(r'[A-Za-z][A-Za-z0-9_.]{0,64}', stage) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_.]{0,88}', error):
                        raise RenderError(f'local generation failed at {stage} ({error})')
            raise RenderError('local ComfyUI reported a failed generation')
        time.sleep(2)
    raise RenderError('local generation exceeded its time limit')


def validate_graph(port):
    graph = workflow('Local CPU validation.', 10)
    # Removing one required output field forces validation to finish without enqueuing work.
    del graph['14']['inputs']['filename_prefix']
    status, result = request(port, '/prompt', {'prompt': graph})
    errors = result.get('node_errors', {})
    output_errors = errors.get('14', {}).get('errors', [])
    if (status != 400 or set(errors) != {'14'} or len(output_errors) != 1
            or output_errors[0].get('type') != 'required_input_missing'
            or output_errors[0].get('extra_info', {}).get('input_name') != 'filename_prefix'):
        nodes = ','.join(name for name in errors if re.fullmatch(r'[0-9]{1,3}', name))
        raise RenderError(f'local H3 graph failed CPU validation ({status}; nodes {nodes or "unknown"})')


def trim_output(source, video, seconds):
    # Re-encode to cut at the requested frame, including when it is not a key frame.
    subprocess.run(['ffmpeg', '-nostdin', '-loglevel', 'error', '-n', '-i', source,
                    '-map', '0:v:0', '-map', '0:a:0', '-map_metadata', '-1', '-t', str(seconds),
                    '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '15', '-pix_fmt', 'yuv420p',
                    '-c:a', 'aac', '-b:a', '160k', '-movflags', '+faststart', video],
                   check=True, capture_output=True, timeout=90)


def check_output(video, seconds):
    result = subprocess.run(['ffprobe', '-v', 'error', '-show_entries',
                             'stream=codec_name,codec_type,width,height,nb_frames,r_frame_rate,duration',
                             '-of', 'json', video], capture_output=True, check=True, timeout=20)
    streams = {stream['codec_type']: stream for stream in json.loads(result.stdout)['streams']}
    picture, audio = streams.get('video', {}), streams.get('audio', {})
    if (picture.get('codec_name'), picture.get('width'), picture.get('height'), picture.get('nb_frames'),
            picture.get('r_frame_rate'), audio.get('codec_name')) != ('h264', WIDTH, HEIGHT, str(seconds * FPS), '24/1', 'aac'):
        raise RenderError('rendered MP4 failed its audio and video checks')
    if any(not abs(float(track.get('duration', 0)) - seconds) < 0.05 for track in (picture, audio)):
        raise RenderError('rendered MP4 failed its duration check')


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_mutually_exclusive_group(required=True)
    commands.add_argument('--output', type=Path)
    commands.add_argument('--check', action='store_true', help='Verify the local model graph is discoverable in CPU mode')
    args = cli.parse_args()
    try:
        if args.output is not None:
            if not args.output.is_absolute() or args.output.suffix != '.mp4' or args.output.exists() or args.output.is_symlink():
                raise RenderError('output must be a new, absolute .mp4 path')
            prompt, seconds, guide = read_request(sys.stdin.buffer)
        if not (COMFY / 'main.py').is_file() or not PYTHON.is_file() or not WEIGHTS.is_dir():
            raise RenderError('the pinned runtime and weights must be installed')
        for kind, name in (('diffusion_models', UNET), ('text_encoders', CLIP), ('vae', VIDEO_VAE), ('vae', AUDIO_VAE)):
            if not (WEIGHTS / kind / name).is_file():
                raise RenderError(f'missing pinned weight for {kind}')
        scratch = args.output.parent if args.output else RUNTIME
        with tempfile.TemporaryDirectory(prefix='.h3-', dir=scratch) as directory:
            work = Path(directory)
            for item in ('input', 'output', 'temp', 'user'):
                (work / item).mkdir()
            (work / 'models.yaml').write_text(json.dumps({'h3': {'base_path': str(WEIGHTS),
                'diffusion_models': 'diffusion_models', 'text_encoders': 'text_encoders', 'vae': 'vae'}}))
            kind = write_guide(work / 'input', guide, seconds) if not args.check and guide is not None else None
            with server(work, cpu=args.check) as (port, worker):
                if args.check:
                    validate_graph(port)
                    print('Pinned H3 files and all 14 local graph nodes passed CPU validation.')
                    return
                generate(port, worker, prompt, seconds, kind)
            videos = list((work / 'output').glob('h3_*.mp4'))
            if len(videos) != 1 or not videos[0].is_file():
                raise RenderError('local generation did not leave exactly one MP4')
            exported = work / 'export.mp4'
            trim_output(videos[0], exported, seconds)
            check_output(exported, seconds)
            exported.chmod(0o600)
            os.link(exported, args.output)
    except RenderError as error:
        cli.exit(1, f'{error}\n')
    except (OSError, ValueError, KeyError, http.client.HTTPException, subprocess.SubprocessError) as error:
        cli.exit(1, f'H3 local runner failed ({type(error).__name__}).\n')


if __name__ == '__main__':
    main()
