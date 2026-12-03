"""Read-only local preflight. Does not read tokens, cookies, .env or user documents."""
import importlib.metadata
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path


def main():
    info = {'system': platform.system(), 'architecture': platform.machine(),
            'python': platform.python_version(), 'python_executable': Path(sys.executable).name,
            'ffmpeg_on_path': bool(shutil.which('ffmpeg')), 'packages': {},
            'free_disk_GiB': round(shutil.disk_usage(Path(__file__).resolve().parent).free / 1024**3, 1)}
    for package in ('whisperx','torch','torchaudio','ctranslate2','faster-whisper','pyannote.audio','cryptography'):
        try:
            info['packages'][package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            info['packages'][package] = 'not installed'
    gpu = shutil.which('nvidia-smi')
    if gpu:
        try:
            r = subprocess.run([gpu, '--query-gpu=name,driver_version,memory.total', '--format=csv,noheader'],
                               capture_output=True, text=True, timeout=15)
            info['nvidia_gpu'] = r.stdout.strip() if r.returncode == 0 else 'driver query failed'
        except (OSError, subprocess.TimeoutExpired):
            info['nvidia_gpu'] = 'query failed'
    else:
        info['nvidia_gpu'] = 'nvidia-smi unavailable'
    # Import torch only when installed, without enumerating user paths or environment secrets.
    if info['packages']['torch'] != 'not installed':
        try:
            import torch
            info['torch_cuda_available'] = torch.cuda.is_available()
            info['torch_cuda_build'] = torch.version.cuda
        except Exception:
            info['torch_import'] = 'failed'
    print(json.dumps(info, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
