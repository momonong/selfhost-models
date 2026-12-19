"""Fetch the pinned H3 base weights or the optional reference model."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import platform
import runpy


REPO = 'Comfy-Org/MiniMax-H3'
REVISION = '4b53a35191437de05370da548e59aeabe2a5a09a'
WEIGHTS = (
    ('diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors', 20970379616,
     'e889202c41dafb67b10d67b97f0d8541508036a6090af23425a5c2615d03c47a'),
    ('text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors', 15687142551,
     '35a88d51044231fe332301d7a62aa81e3f2cba62febeb446e2c1e3e0ef76f2c6'),
    ('vae/minimax_h3_video_vae_int8_convrot.safetensors', 2811065184,
     '52a2c8c73583c86e4f41cdcce3a6ad0ea562987bc0bf3d60a0cef5f5c8e60c0e'),
    ('vae/minimax_h3_audio_vae_fp32.safetensors', 605254808,
     '8e505d95dd1561d47abd43d4238fd40d9bb1ae9e147ed0a4cba778d76ae4db48'),
)


REFERENCE = (
    'diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors', 20970379616,
    '9255f52b6677845ad238f20dfaafa94727053694127ab7f255c048f0f9365779',
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hub', type=Path, required=True)
    parser.add_argument('--cache-helper', type=Path, default=Path(__file__).with_name('fetch-weights.py'))
    parser.add_argument('--reference', action='store_true', help='Fetch only the optional Ref2VA model')
    args = parser.parse_args()
    if platform.node() != 'spark-server' or platform.machine() != 'aarch64':
        parser.error('Run on the ARM64 spark-server.')
    os.umask(0o077)
    hub = args.hub.resolve(strict=True)
    download = runpy.run_path(str(args.cache_helper.resolve(strict=True)))['download']
    weights = (REFERENCE,) if args.reference else WEIGHTS
    with ThreadPoolExecutor(max_workers=3) as executor:
        jobs = [executor.submit(download, hub, REPO, REVISION, weight) for weight in weights]
        for job in jobs:
            job.result()
    print(hub / 'models--Comfy-Org--MiniMax-H3' / 'snapshots' / REVISION, flush=True)


if __name__ == '__main__':
    main()
