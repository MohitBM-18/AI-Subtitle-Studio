"""
Persistent JSON-backed Job & Project Store for AI Auto Editor.
Survives server restarts, avoids in-memory-only state loss, and supports
saving/revising projects later.
"""
from __future__ import annotations
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from backend.config import settings
from backend.models.auto_editor_schemas import AutoEditorJobStatus


class PersistentJobStore:
    def __init__(self, base_dir: Optional[Path] = None) -> None:
        self._base_dir = base_dir or (settings.auto_editor_path / "jobs")
        self._base_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._cache: Dict[str, AutoEditorJobStatus] = {}
        self._load_existing()

    def _job_file(self, job_id: str) -> Path:
        safe_id = Path(job_id).name
        if not safe_id or safe_id in {".", ".."}:
            raise ValueError("Invalid job_id")
        return self._base_dir / f"{safe_id}.json"

    def _load_existing(self) -> None:
        with self._lock:
            for p in self._base_dir.glob("*.json"):
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    job = AutoEditorJobStatus(**data)
                    # Mark jobs that were mid-flight during an unexpected shutdown
                    if job.status in {"processing", "rendering"}:
                        job.status = "failed"
                        job.error = "Job was interrupted by server restart. You can re-run analysis or rendering."
                        self.save(job)
                    self._cache[job.job_id] = job
                except Exception:
                    continue

    def save(self, job: AutoEditorJobStatus) -> AutoEditorJobStatus:
        with self._lock:
            now = datetime.now(timezone.utc).isoformat()
            if not job.created_at:
                job.created_at = now
            job.updated_at = now
            self._cache[job.job_id] = job
            target = self._job_file(job.job_id)
            tmp = target.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(job.model_dump(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp.replace(target)
            return job

    def get(self, job_id: str) -> Optional[AutoEditorJobStatus]:
        with self._lock:
            if job_id in self._cache:
                return self._cache[job_id]
            p = self._job_file(job_id)
            if p.is_file():
                data = json.loads(p.read_text(encoding="utf-8"))
                job = AutoEditorJobStatus(**data)
                self._cache[job_id] = job
                return job
            return None

    def list_jobs(self) -> List[AutoEditorJobStatus]:
        with self._lock:
            return sorted(
                self._cache.values(),
                key=lambda j: j.updated_at or "",
                reverse=True,
            )

    def delete(self, job_id: str) -> bool:
        with self._lock:
            self._cache.pop(job_id, None)
            p = self._job_file(job_id)
            if p.is_file():
                p.unlink()
                return True
            return False


job_store = PersistentJobStore()
