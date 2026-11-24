"""Optional local Docling adapter. No document content is sent to remote services."""
import json
import os
from pathlib import Path
import subprocess
import tempfile


class DoclingAdapter:
    def __init__(self, python_path=None, timeout_sec=300):
        self.python_path = python_path or os.environ.get('ISTANBULZEMIN_DOCLING_PYTHON')
        if not self.python_path:
            config=Path(__file__).resolve().parents[1]/'extraction-settings.json'
            if config.exists():
                configured=json.loads(config.read_text(encoding='utf-8-sig')).get('docling_python')
                if configured:
                    target=Path(configured)
                    self.python_path=str(target if target.is_absolute() else config.parent/target)
        self.timeout_sec = timeout_sec

    def convert(self, path, needs_ocr=False, page_numbers=None):
        if not self.python_path or not Path(self.python_path).is_file():
            raise RuntimeError('Docling Python ortamı ayarlanmamış: ISTANBULZEMIN_DOCLING_PYTHON')
        from models.settings_model import resolve_docling_cache_dir

        project = Path(__file__).resolve().parents[1]
        cache = resolve_docling_cache_dir()
        cache.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, HF_HOME=str(cache / 'huggingface'), TORCH_HOME=str(cache / 'torch'),
                   HF_HUB_DISABLE_TELEMETRY='1', DO_NOT_TRACK='1', PYTHONUTF8='1')
        with tempfile.TemporaryDirectory(prefix='run-', dir=cache) as run:
            output = Path(run) / 'result.json'
            args = [str(self.python_path), str(project / 'workers' / 'docling_extract.py'),
                    str(Path(path).resolve()), str(output), '1' if needs_ocr else '0', json.dumps(page_numbers)]
            from services.local_process import run_local_process
            result = run_local_process(args, timeout=self.timeout_sec, env=env)
            if result.returncode or not output.exists():
                raise RuntimeError('Docling çıkarımı başarısız: '+result.stderr[-1500:])
            return json.loads(output.read_text(encoding='utf-8'))
