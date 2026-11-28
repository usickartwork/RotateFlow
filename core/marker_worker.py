"""Asynchronous QThread worker for scanning marker clips and auto-sorting Goal Moments."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Optional, Tuple
from PySide6.QtCore import QThread, Signal
from storage.database import DatabaseManager
from storage.models import Job
from .marker_detector import MarkerDetector, MarkerScanResult, natural_sort_key


class MarkerScannerWorker(QThread):
    """Scans imported clips in parallel, detects 2-marker Goal Moments, and updates SQLite."""

    scan_progress = Signal(int, int, str)    # completed_count, total_count, current_filename
    scan_finished = Signal(int, int, int)    # slowmo_count, goal_count, marker_count

    def __init__(
        self,
        db: DatabaseManager,
        project_id: int,
        slowmo_album_id: int,
        goal_album_id: int,
        max_workers: int = 6,
        parent=None,
    ):
        super().__init__(parent)
        self.db = db
        self.project_id = project_id
        self.slowmo_album_id = slowmo_album_id
        self.goal_album_id = goal_album_id
        self.max_workers = max_workers
        self._is_cancelled = False

    def cancel(self) -> None:
        self._is_cancelled = True

    def run(self) -> None:
        jobs: List[Job] = self.db.get_jobs_by_project(self.project_id)
        if not jobs:
            self.scan_finished.emit(0, 0, 0)
            return

        # Sort naturally so progress & sequence order follow camera clip numbering
        jobs_sorted = sorted(jobs, key=lambda j: natural_sort_key(j.original_filename))
        total = len(jobs_sorted)
        scans_by_job_id = {}
        completed = 0

        def _scan_job(j: Job) -> Tuple[Job, MarkerScanResult]:
            res = MarkerDetector.scan_clip(j.source_path, known_duration=j.duration)
            return j, res

        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            futures = {pool.submit(_scan_job, j): j for j in jobs_sorted}
            for fut in as_completed(futures):
                if self._is_cancelled:
                    break
                job, res = fut.result()
                scans_by_job_id[job.id] = res
                completed += 1
                self.scan_progress.emit(completed, total, job.original_filename)

        if self._is_cancelled:
            return

        pairs: List[Tuple[Job, MarkerScanResult]] = [
            (j, scans_by_job_id[j.id]) for j in jobs_sorted if j.id in scans_by_job_id
        ]
        classified = MarkerDetector.classify_sequence(
            pairs,
            slowmo_album_id=self.slowmo_album_id,
            goal_album_id=self.goal_album_id,
        )

        slowmo_count = 0
        goal_count = 0
        marker_count = 0

        for jid, (cat, alb_id, edge, dur) in classified.items():
            self.db.update_job_classification(
                job_id=jid,
                clip_category=cat,
                album_id=alb_id,
                edge_energy=edge,
                duration=dur,
            )
            if cat == "GOAL_MOMENT":
                goal_count += 1
            elif cat == "MARKER":
                marker_count += 1
            else:
                slowmo_count += 1

        self.scan_finished.emit(slowmo_count, goal_count, marker_count)
