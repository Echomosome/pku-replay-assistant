"""Launch the v0.1 companion with the verified Windows GPU environment.

Place beside diagnose.py, then run with the project's virtual-environment Python.
This entry point reuses .models and never rewrites .env or existing course files.
"""
import importlib
import json
import os
from pathlib import Path
import re
import shutil
import sys


# Keep DLL-directory handles alive for the entire service lifetime.
_DLL_HANDLES = []


def set_runtime_environment(root):
    """Apply the same cache and GPU defaults used by the successful smoke test."""
    cache = root / '.models'
    os.environ['HF_HOME'] = str(cache / 'huggingface')
    os.environ['HF_HUB_CACHE'] = str(cache / 'huggingface' / 'hub')
    os.environ['TORCH_HOME'] = str(cache / 'torch')
    os.environ['HF_HUB_DISABLE_TELEMETRY'] = '1'
    os.environ['PYANNOTE_METRICS_ENABLED'] = '0'
    os.environ['ASR_DEVICE'] = 'cuda'
    os.environ['ASR_COMPUTE_TYPE'] = 'float16'
    os.environ.setdefault('ASR_MODEL', 'small')
    os.environ.setdefault('ASR_BATCH_SIZE', '4')


def register_dll_directories(directories, add_directory=None):
    add_directory = add_directory or os.add_dll_directory
    paths = []
    for directory in directories:
        directory = Path(directory).resolve()
        if not directory.is_dir():
            raise RuntimeError(f'Required DLL directory does not exist: {directory}')
        paths.append(str(directory))
        _DLL_HANDLES.append(add_directory(str(directory)))
    os.environ['PATH'] = os.pathsep.join(paths + [os.environ.get('PATH', '')])


def main():
    if os.name != 'nt':
        raise RuntimeError('This launcher is for Windows. Use start_service.py on other systems.')
    root = Path(__file__).resolve().parent
    if not (root / 'server' / 'app.py').is_file():
        raise RuntimeError('Place run_windows_gpu.py in the project directory beside diagnose.py.')
    os.chdir(root)
    sys.path.insert(0, str(root))

    from server.app import load_env, main as service_main
    load_env(root / '.env')
    set_runtime_environment(root)

    # torch loads its own runtime before CTranslate2/WhisperX are imported.
    import torch
    if not torch.cuda.is_available():
        raise RuntimeError('CUDA unavailable. Run with the verified .venv\\Scripts\\python.exe.')
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        raise RuntimeError('ffmpeg not on PATH. Open a new PowerShell window in the project directory.')
    ffmpeg_bin = Path(ffmpeg).resolve().parent
    torch_lib = Path(torch.__file__).resolve().parent / 'lib'
    register_dll_directories([ffmpeg_bin, torch_lib])

    # Fail during startup, rather than after downloading an entire course.
    for module in ('whisperx.asr', 'whisperx.alignment', 'whisperx.diarize'):
        importlib.import_module(module)

    print('GPU_RUNTIME_READY ' + json.dumps({
        'device': 'cuda',
        'gpu': torch.cuda.get_device_name(0),
        'model': os.environ['ASR_MODEL'],
        'compute_type': os.environ['ASR_COMPUTE_TYPE'],
        'batch_size': os.environ['ASR_BATCH_SIZE'],
        'model_cache': '.models/huggingface/hub'
    }, ensure_ascii=False), flush=True)
    service_main()


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as error:
        # Preserve useful startup diagnostics while redacting configured secrets.
        message = str(error)
        for name in ('HF_TOKEN', 'HUGGING_FACE_HUB_TOKEN', 'DEEPSEEK_API_KEY'):
            value = os.getenv(name, '')
            if value:
                message = message.replace(value, '<REDACTED>')
        message = re.sub(r'eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', '<JWT_REDACTED>', message)
        message = re.sub(r'(?i)(Bearer\s+)[^\s\"\']+', r'\1<REDACTED>', message)
        print(f'STARTUP_FAILED [{type(error).__name__}]: {message[:2000]}', file=sys.stderr, flush=True)
        if isinstance(error, OSError) and getattr(error, 'winerror', None) == 10048:
            print('Port already in use. Keep only one companion service running.', file=sys.stderr)
        sys.exit(1)
