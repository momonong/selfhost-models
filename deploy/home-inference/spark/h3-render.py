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
from h3_media import AUDIO_RATE, MAX_SECONDS, MAX_VIDEO_REQUEST, decode_guide, segment_lengths


RUNTIME = Path.home() / '.local/share/momonong-selfhost/h3/runtime'
COMFY = RUNTIME / 'comfy-ed3df0df89c03f5e3b94059277983993ba68a7f6'
PYTHON = RUNTIME / 'venv/bin/python'
WEIGHTS = (Path.home() / '.cache/huggingface/hub/models--Comfy-Org--MiniMax-H3/snapshots'
           / '4b53a35191437de05370da548e59aeabe2a5a09a')
UNET = 'minimax_h3_fl2va_pruned_int8_convrot.safetensors'
REFERENCE_MODEL = 'minimax_h3_ref2va_pruned_int8_convrot.safetensors'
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
    if type(seconds) is not int or not 2 <= seconds <= MAX_SECONDS:
        raise RenderError('duration_seconds must be an integer from 2 to 300')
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

    if kind == 'reference' and '<Picture 1>' not in prompt:
        prompt = prompt.replace(descriptions[0], f'{descriptions[0]} Use <Picture 1> as the visual reference.', 1)

    def node(class_type, **inputs):
        return {'class_type': class_type, 'inputs': inputs}

    # The two H3 paths share the text encoder, VAEs and sampler.
    graph = {
        '1': node('UNETLoader', unet_name=REFERENCE_MODEL if kind == 'reference' else UNET, weight_dtype='default'),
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

    if kind == 'reference':
        graph['15'] = node('LoadImage', image='guide.png')
        graph['5']['class_type'] = 'MiniMaxH3ReferenceToVideo'
        graph['5']['inputs'].update({'ref_images.ref_image_0': ['15', 0], 'ref_image_size': 'match'})
    elif kind in ('first', 'last', 'pair'):
        graph['15'] = node('LoadImage', image='guide.png')
        field = 'last_frame' if kind == 'last' else 'first_frame'
        graph['5']['inputs'][field] = ['15', 0]
        if kind == 'pair':
            graph['16'] = node('LoadImage', image='last.png')
            graph['5']['inputs']['last_frame'] = ['16', 0]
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
        write_audio(directory / 'guide.wav', raw)
    elif kind == 'image':
        mode = guide.get('mode', 'first')
        if mode == 'pair':
            raw, last = raw
            write_rgb(directory / 'last.png', last, WIDTH, HEIGHT, 1)
        write_rgb(directory / 'guide.png', raw, WIDTH, HEIGHT, 1)
        return mode
    else:
        write_rgb(directory / 'guide.mp4', raw, 160, 90, 22)
    return kind


def write_rgb(target, raw, width, height, frames):
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-n', '-f', 'rawvideo',
                    '-pixel_format', 'rgb24', '-video_size', f'{width}x{height}',
                    '-framerate', str(FPS), '-i', 'pipe:0', '-frames:v', str(frames),
                    '-threads', '1', target], input=raw, capture_output=True, timeout=20, check=True)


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


def generate(port, worker, graph):
    status, submitted = request(port, '/prompt', {'prompt': graph})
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


def validate_graph(port, kind=None):
    graph = workflow('Local CPU validation.', 10, kind)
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


def trim_output(source, video, seconds, kind=None):
    filters = []
    frames = seconds * FPS
    native = native_frames(seconds)
    if kind in ('last', 'pair') and native > frames:
        # Map both endpoints onto the output grid. Trimming the tail loses the last keyframe.
        scale = f'{frames - 1}/{native - 1}'
        select = f"select='gt(floor(n*{scale}),floor((n-1)*{scale}))',setpts=N/({FPS}*TB)"
        filters = ['-vf', select, '-af', f'atempo={native / frames},apad']
    subprocess.run(['ffmpeg', '-nostdin', '-loglevel', 'error', '-n', '-i', source,
                    '-map', '0:v:0', '-map', '0:a:0', '-map_metadata', '-1', *filters, '-t', str(seconds),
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


def segment_graph(prompt, duration, kind, index, count, audio_name=None):
    # Each continuation uses the exported last frame, not the original start image.
    final = index == count - 1
    last = final and kind in ('last', 'pair')
    opening = kind if index == 0 else None
    if kind in ('last', 'pair') and not final:
        opening = 'first' if index == 0 and kind == 'pair' else None
    if kind == 'audio':
        opening = 'audio' if audio_name else None
    graph = workflow(prompt, duration, opening)
    graph['6']['inputs']['noise_seed'] = index + 1
    if audio_name:
        graph['15']['inputs']['audio'] = audio_name
    if index:
        graph['18'] = {'class_type': 'LoadImage', 'inputs': {'image': f'continue-{index}.png'}}
        graph['5']['inputs']['first_frame'] = ['18', 0]
        if last:
            end = 'last.png' if kind == 'pair' else 'guide.png'
            graph['19'] = {'class_type': 'LoadImage', 'inputs': {'image': end}}
            graph['5']['inputs']['last_frame'] = ['19', 0]
    return graph


def write_audio(path, samples):
    with wave.open(str(path), 'wb') as audio:
        audio.setparams((1, 2, AUDIO_RATE, 0, 'NONE', ''))
        audio.writeframes(samples)


def soundtrack_file(work, guide, seconds, samples):
    target = work / 'music.wav'
    if guide.get('encoding') == 'mp3':
        # No probing of containers or external files. Decode only bounded Layer III audio.
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-n', '-protocol_whitelist', 'pipe',
                        '-f', 'mp3', '-c:a', 'mp3float', '-i', 'pipe:0', '-map', '0:a:0',
                        '-vn', '-map_metadata', '-1', '-t', str(seconds), '-ac', '2', '-ar', '44100',
                        '-c:a', 'pcm_s16le', target], input=samples, capture_output=True, timeout=45, check=True)
        if target.stat().st_size < 88200:
            raise RenderError('soundtrack is too short')
    else:
        write_audio(target, samples)
    return target


def assemble(work, clips, seconds, soundtrack):
    if len(clips) == 1 and not soundtrack:
        return clips[0]
    manifest = work / 'segments.txt'
    manifest.write_text(''.join(f'file {clip.name}\n' for clip in clips))
    music = ['-i', soundtrack] if soundtrack else []
    target = work / 'export.mp4'
    # Re-clock AAC at the seams. Limit the peak bitrate to fit the 64 MiB delivery budget.
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-n', '-f', 'concat', '-safe', '1',
                    '-i', manifest, *music, '-map', '0:v:0', '-map', '1:a:0' if music else '0:a:0',
                    '-map_metadata', '-1', '-vf', 'setpts=N/(24*TB)', '-af', 'aresample=async=1:first_pts=0,apad',
                    '-t', str(seconds), '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '17',
                    '-maxrate', '1450k', '-bufsize', '2900k', '-pix_fmt', 'yuv420p', '-r', '24',
                    '-c:a', 'aac', '-b:a', '160k', '-movflags', '+faststart', target],
                   check=True, capture_output=True, timeout=240)
    return target


def render_sequence(work, port, worker, prompt, seconds, guide, progress):
    lengths = segment_lengths(seconds)
    source = work / 'input'
    clips, elapsed = [], 0
    music = samples = kind = None
    if guide and guide.get('kind') == 'audio':
        samples = decode_guide(guide, seconds)
        if guide.get('usage') == 'soundtrack':
            music = soundtrack_file(work, guide, seconds, samples)
            samples = None
        else:
            kind = 'audio'
    elif guide is not None:
        kind = write_guide(source, guide, seconds)
    def publish(done):
        if len(lengths) > 1:
            temporary = work / 'progress'
            temporary.write_text(f'{done} {len(lengths)}')
            os.replace(temporary, progress)

    publish(0)
    for index, duration in enumerate(lengths):
        audio_name = None
        if samples:
            chunk = samples[elapsed * AUDIO_RATE * 2:(elapsed + duration) * AUDIO_RATE * 2]
            if chunk:
                audio_name = f'audio-{index}.wav'
                write_audio(source / audio_name, chunk.ljust(AUDIO_RATE, b'\0'))
        graph = segment_graph(prompt, duration, kind, index, len(lengths), audio_name)
        generate(port, worker, graph)
        videos = list((work / 'output').glob('h3_*.mp4'))
        if len(videos) != 1 or not videos[0].is_file():
            raise RenderError('local generation did not leave exactly one MP4')
        clip = work / f'clip-{index}.mp4'
        trim_output(videos[0], clip, duration, 'pair' if len(lengths) > 1 else kind)
        check_output(clip, duration)
        videos[0].unlink()
        clips.append(clip)
        elapsed += duration
        if index + 1 < len(lengths):
            subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-n', '-i', clip,
                            '-vf', f"select='eq(n,{duration * FPS - 1})'", '-frames:v', '1',
                            '-threads', '1', source / f'continue-{index+1}.png'],
                           check=True, capture_output=True, timeout=30)
        publish(index + 1)
    return assemble(work, clips, seconds, music)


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
        reference = not args.check and isinstance(guide, dict) and guide.get('mode') == 'reference'
        if reference and not (WEIGHTS / 'diffusion_models' / REFERENCE_MODEL).is_file():
            raise RenderError('missing pinned reference model')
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
            with server(work, cpu=args.check) as (port, worker):
                if args.check:
                    validate_graph(port)
                    write_rgb(work / 'input/guide.png', bytes(WIDTH * HEIGHT * 3), WIDTH, HEIGHT, 1)
                    write_rgb(work / 'input/last.png', bytes(WIDTH * HEIGHT * 3), WIDTH, HEIGHT, 1)
                    validate_graph(port, 'pair')
                    print('H3 base and keyframe graphs passed CPU validation.')
                    if (WEIGHTS / 'diffusion_models' / REFERENCE_MODEL).is_file():
                        validate_graph(port, 'reference')
                        print('H3 reference graph passed CPU validation.')
                    else:
                        print('Optional Ref2VA weight absent. Reference mode unavailable.')
                    return
                exported = render_sequence(work, port, worker, prompt, seconds, guide,
                                           args.output.with_suffix('.progress'))
            check_output(exported, seconds)
            exported.chmod(0o600)
            os.link(exported, args.output)
    except RenderError as error:
        cli.exit(1, f'{error}\n')
    except (OSError, ValueError, KeyError, http.client.HTTPException, subprocess.SubprocessError) as error:
        cli.exit(1, f'H3 local runner failed ({type(error).__name__}).\n')


if __name__ == '__main__':
    main()
