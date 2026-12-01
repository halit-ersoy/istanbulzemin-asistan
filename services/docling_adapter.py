"""Optional local Docling adapter. No document content is sent to remote services."""
import json
import os
from pathlib import Path
import tempfile


class DoclingAdapter:
    def __init__(self, python_path=None, timeout_sec=300, device=None, num_threads=None):
        self.python_path = python_path or os.environ.get('ISTANBULZEMIN_DOCLING_PYTHON')
        if not self.python_path:
            config=Path(__file__).resolve().parents[1]/'extraction-settings.json'
            if config.exists():
                configured=json.loads(config.read_text(encoding='utf-8-sig')).get('docling_python')
                if configured:
                    target=Path(configured)
                    self.python_path=str(target if target.is_absolute() else config.parent/target)
        self.timeout_sec = timeout_sec
        self.device = (device or os.environ.get('ISTANBULZEMIN_OCR_DEVICE', 'auto')).strip().lower()
        self.num_threads = num_threads

    def _run_worker(self, path, ocr_flag: str, page_numbers=None, device=None, num_threads=None):
        if not self.python_path or not Path(self.python_path).is_file():
            raise RuntimeError('Docling Python ortamı ayarlanmamış: ISTANBULZEMIN_DOCLING_PYTHON')
        from models.settings_model import resolve_docling_cache_dir

        project = Path(__file__).resolve().parents[1]
        cache = resolve_docling_cache_dir()
        cache.mkdir(parents=True, exist_ok=True)
        eff_device = (device or self.device or os.environ.get('ISTANBULZEMIN_OCR_DEVICE', 'auto')).strip().lower()
        eff_threads = num_threads if num_threads is not None else self.num_threads
        env = dict(
            os.environ,
            HF_HOME=str(cache / 'huggingface'),
            TORCH_HOME=str(cache / 'torch'),
            HF_HUB_DISABLE_TELEMETRY='1',
            DO_NOT_TRACK='1',
            PYTHONUTF8='1',
            ISTANBULZEMIN_OCR_DEVICE=eff_device,
        )
        if eff_threads:
            env['ISTANBULZEMIN_OCR_THREADS'] = str(int(eff_threads))
        with tempfile.TemporaryDirectory(prefix='run-', dir=cache) as run:
            output = Path(run) / 'result.json'
            args = [
                str(self.python_path),
                str(project / 'workers' / 'docling_extract.py'),
                str(Path(path).resolve()),
                str(output),
                ocr_flag,
                json.dumps(page_numbers),
            ]
            from services.local_process import run_local_process
            result = run_local_process(args, timeout=self.timeout_sec, env=env)
            if result.returncode or not output.exists():
                raise RuntimeError('Docling çıkarımı başarısız: ' + result.stderr[-1500:])
            return json.loads(output.read_text(encoding='utf-8'))

    def convert(self, path, needs_ocr=False, page_numbers=None, device=None, num_threads=None):
        return self._run_worker(
            path,
            '1' if needs_ocr else '0',
            page_numbers=page_numbers,
            device=device,
            num_threads=num_threads,
        )

    def convert_image(self, path, device=None, num_threads=None):
        return self._run_worker(
            path,
            'image',
            page_numbers=[1],
            device=device,
            num_threads=num_threads,
        )
