"""Retention cleanup for generated exports, known temporary files, and job history."""
from __future__ import annotations

import json
import re
import stat
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from .cleanup_io import (
    append_cleanup_issues,
    remove_checked,
    safe_path,
    trusted_root,
    update_cleanup_log,
)
from .import_batch_cleanup import BatchCleanupConflict, cleanup_import_batch
from .display_proxy_jobs import JOB_TYPE_DISPLAY_PROXY, display_proxy_names
from .models import Annotation, BackgroundJob, Clip, Video, VideoImportBatch
from .database_observability import logged_db_job, set_db_job_id
from .context_cache import CACHE_LOCK, PINNED_KEYS, cache_root, evict_cache

TERMINAL_JOB_STATUSES = ("succeeded", "failed", "cancelled")
_VIDEO_TEMP = re.compile(r"^[0-9a-fA-F]{32}\.part$")
_CLIP_TEMP = re.compile(r"^\.clip_\d+_rev(?:sub)?\d+\.[0-9a-fA-F]{32}\.mp4\.part$")
_THUMB_TEMP = re.compile(r"^\.clip_\d+_rev(?:sub)?\d+\.[0-9a-fA-F]{32}\.jpg\.part$")
_EXPORT_STAGING = re.compile(r"^\.export(?:-\d+|_\d+_\d+)\.staging$")
_EXPORT_TEMP_ZIP = re.compile(r"^\.export(?:-\d+|_\d+_\d+)\.tmp\.zip$")
_SUBMISSION_STAGING = re.compile(
    r"^\.submission(?:-media-job-\d+-|_media_job_\d+_)[0-9a-fA-F]{32}\.staging$"
)
_EXPORT_ZIP = re.compile(r"^export_project_\d+_\d+\.zip$")
_MEDIA_NAME = re.compile(r"^clip_(?P<annotation_id>\d+)_rev(?P<revision>\d+)\.(?P<ext>mp4|jpg)$")
_DISPLAY_FINAL = re.compile(
    r"^video-\d+-[0-9a-f]{16}-candidate-720p-h264-crf28-g30-sar1(?:-ordinal-cfr)?\.mp4$"
)
_DISPLAY_TEMP = re.compile(
    r"^\.video-\d+-[0-9a-f]{16}-candidate-720p-h264-crf28-g30-sar1(?:-ordinal-cfr)?\.mp4\.part$"
)


def _safe_path(
    stored: str | None, root_dir: Path, data_dir: Path
) -> tuple[Path | None, str | None]:
    return safe_path(stored, root_dir, data_dir)


def _older_than(path: Path, cutoff: datetime) -> bool:
    try:
        return path.stat(follow_symlinks=False).st_mtime < cutoff.timestamp()
    except (FileNotFoundError, OSError):
        return False


def _issue(kind: str, path: str | None, reason: str, **extra: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {"kind": kind, "reason": reason}
    if path is not None:
        entry["path"] = path
    entry.update(extra)
    return entry


def _root_issue(root: Path, reason: str) -> dict[str, Any]:
    return _issue("untrusted-root", str(root), reason, root=root.name)


def _referenced_media_paths(db: Session, settings) -> set[Path]:
    referenced: set[Path] = set()
    for clip_path, thumbnail_path in db.query(Clip.clip_path, Clip.thumbnail_path).all():
        for stored, root in (
            (clip_path, settings.clips_dir),
            (thumbnail_path, settings.thumbnails_dir),
        ):
            path, reason = _safe_path(stored, root, settings.data_dir)
            if path is not None and reason is None:
                referenced.add(path)
    return referenced


def _retry_cleanup_issues(
    db: Session, settings, report: dict[str, Any], *, dry_run: bool
) -> None:
    log_path = settings.cleanup_log
    if not log_path.exists():
        return
    referenced = _referenced_media_paths(db, settings)
    def consume(lines: list[str]) -> list[str]:
        replacements: list[str] = []
        for line in lines:
            try:
                entry = json.loads(line)
            except (json.JSONDecodeError, TypeError):
                replacements.append(line)
                report["issues_retained"] += 1
                continue
            if not isinstance(entry, dict) or entry.get("cleanup_status") == "resolved":
                replacements.append(line)
                report["issues_retained"] += 1
                continue
            if entry.get("kind") != "delete-failed":
                replacements.append(line)
                report["issues_retained"] += 1
                continue
            match = _MEDIA_NAME.fullmatch(Path(str(entry.get("path", ""))).name)
            if match is None:
                replacements.append(line)
                report["issues_retained"] += 1
                continue
            annotation_id = int(match.group("annotation_id"))
            revision = int(match.group("revision"))
            root = settings.clips_dir if match.group("ext") == "mp4" else settings.thumbnails_dir
            path, reason = _safe_path(entry.get("path"), root, settings.data_dir)
            trusted, _ = trusted_root(settings.data_dir, root)
            if path is None or trusted is None or path.parent != trusted or path in referenced:
                replacements.append(line)
                report["issues_retained"] += 1
                continue
            row = (
                db.query(Annotation.id, Video.annotation_revision)
                .join(Video, Video.id == Annotation.video_id)
                .filter(Annotation.id == annotation_id)
                .one_or_none()
            )
            if row is not None and row.annotation_revision == revision:
                replacements.append(line)
                report["issues_retained"] += 1
                continue
            if dry_run:
                replacements.append(line)
                report["issues_would_resolve"] += 1
                continue
            _deleted, delete_reason = remove_checked(
                path, root_dir=root, data_dir=settings.data_dir
            )
            if delete_reason is not None:
                replacements.append(line)
                report["issues_retained"] += 1
                continue
            entry["cleanup_status"] = "resolved"
            entry["resolved_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            replacements.append(json.dumps(entry, ensure_ascii=False))
            report["issues_resolved"] += 1
        return replacements

    try:
        update_cleanup_log(log_path, consume, write=not dry_run)
    except OSError as exc:
        report["issues"].append(_issue("issue-log-read-failed", str(log_path), str(exc)))


def _remove_known_temp(
    data_dir: Path,
    root_dir: Path,
    pattern: re.Pattern[str],
    cutoff: datetime,
    report: dict[str, Any],
    *,
    directories: bool = False,
    dry_run: bool,
) -> None:
    root, reason = trusted_root(data_dir, root_dir)
    if root is None:
        report["issues"].append(_root_issue(root_dir, reason or "unsafe"))
        return
    if not root.exists():
        return
    for candidate in root.iterdir():
        path, path_reason = _safe_path(candidate.name, root_dir, data_dir)
        if path is None:
            if pattern.fullmatch(candidate.name):
                report["issues"].append(_issue("unsafe-path", str(candidate), path_reason or "unsafe"))
            continue
        if not pattern.fullmatch(path.name) or not _older_than(path, cutoff):
            continue
        try:
            expected_type = path.is_dir() if directories else path.is_file()
        except OSError:
            expected_type = False
        if not expected_type:
            continue
        if dry_run:
            report["would_delete"] += 1
            continue
        deleted, delete_reason = remove_checked(
            path,
            directory=directories,
            root_dir=root_dir,
            data_dir=data_dir,
        )
        report["deleted"] += int(deleted)
        if delete_reason is not None:
            report["issues"].append(_issue("delete-failed", str(path), delete_reason))


def _valid_export_path(job: BackgroundJob, settings, now: datetime) -> Path | None:
    if (
        job.job_type != "export"
        or (job.status in TERMINAL_JOB_STATUSES and (job.status != "succeeded"
            or job.expires_at is None or job.expires_at <= now))
        or not job.result_path
        or not _EXPORT_ZIP.fullmatch(Path(job.result_path).name)
    ):
        return None
    path, reason = _safe_path(job.result_path, settings.exports_dir, settings.data_dir)
    root, _ = trusted_root(settings.data_dir, settings.exports_dir)
    if reason is not None or path is None or root is None or path.parent != root:
        return None
    return path


def _display_delete_manifest_refs(settings, report: dict[str, Any]) -> tuple[set[str], bool]:
    """Read only relative display keys; uncertainty disables orphan-final deletion."""
    root_dir = settings.data_dir / "video-delete-quarantine"
    root, reason = trusted_root(settings.data_dir, root_dir)
    if root is None:
        report["issues"].append(_root_issue(root_dir, reason or "unsafe"))
        return set(), False
    if not root.exists():
        return set(), True
    refs: set[str] = set()
    safe = True
    try:
        children = list(root.iterdir())
    except OSError as exc:
        report["issues"].append(_issue("display-manifest-scan-failed", str(root), str(exc)))
        return refs, False
    for child in children:
        try:
            mode = child.lstat().st_mode
            if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
                continue
            raw = json.loads((child / "manifest.json").read_text(encoding="utf-8"))
            entries = raw.get("entries")
            if not isinstance(entries, list):
                raise ValueError("invalid entries")
            for entry in entries:
                if not isinstance(entry, dict) or entry.get("root_kind") != "display_proxies":
                    continue
                key = entry.get("relative_key")
                if (isinstance(key, str) and Path(key).name == key
                        and (_DISPLAY_FINAL.fullmatch(key) or _DISPLAY_TEMP.fullmatch(key))):
                    refs.add(key)
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            safe = False
            report["issues"].append(_issue(
                "display-manifest-unreadable", str(child), str(exc)
            ))
    return refs, safe


def _cleanup_display_proxies(
    db: Session, settings, cutoff: datetime, report: dict[str, Any], *, dry_run: bool
) -> None:
    root, root_reason = trusted_root(settings.data_dir, settings.display_proxies_dir)
    if root is None:
        report["issues"].append(_root_issue(settings.display_proxies_dir, root_reason or "unsafe"))
        return
    if not root.exists():
        return
    protected: set[str] = {
        value for (value,) in db.query(Video.display_path).filter(
            Video.display_status == "ready", Video.display_path.is_not(None)
        ).all() if isinstance(value, str)
    }
    jobs = db.query(BackgroundJob).filter(BackgroundJob.job_type == JOB_TYPE_DISPLAY_PROXY).all()
    for job in jobs:
        if job.status in {"queued", "running"}:
            names = display_proxy_names(job.payload)
            if names is not None:
                protected.update(names)
        if job.status in TERMINAL_JOB_STATUSES and isinstance(job.result_path, str):
            protected.add(job.result_path)
    manifest_refs, manifests_safe = _display_delete_manifest_refs(settings, report)
    protected.update(manifest_refs)
    for candidate in root.iterdir():
        path, reason = _safe_path(candidate.name, settings.display_proxies_dir, settings.data_dir)
        recognized = bool(_DISPLAY_TEMP.fullmatch(candidate.name) or _DISPLAY_FINAL.fullmatch(candidate.name))
        if path is None:
            if recognized:
                report["issues"].append(_issue("unsafe-path", str(candidate), reason or "unsafe"))
            continue
        is_temp = _DISPLAY_TEMP.fullmatch(path.name) is not None
        is_final = _DISPLAY_FINAL.fullmatch(path.name) is not None
        if (not (is_temp or is_final) or path.name in protected
                or not manifests_safe or not _older_than(path, cutoff)):
            continue
        try:
            if not stat.S_ISREG(path.lstat().st_mode):
                continue
        except OSError:
            continue
        if dry_run:
            report["would_delete"] += 1
            continue
        deleted, delete_reason = remove_checked(
            path, root_dir=settings.display_proxies_dir, data_dir=settings.data_dir
        )
        report["deleted"] += int(deleted)
        if delete_reason is not None:
            report["issues"].append(_issue("delete-failed", str(path), delete_reason))


def _cleanup_context_cache(db, settings, cutoff, report, *, dry_run, active_material):
    from .video_delete_io import VideoDeleteIO, DeletePath

    with CACHE_LOCK:
        root, reason = trusted_root(settings.data_dir, cache_root(settings))
        if root is None:
            report["issues"].append(_root_issue(cache_root(settings), reason or "unsafe"))
            return
        if not root.exists() or active_material:
            return
        io = VideoDeleteIO(settings)
        try:
            # Validate the whole tree before calling the shared LRU implementation.
            io._validate_directory_tree(root)
            if not dry_run:
                report["context_cache"] = evict_cache(settings)
            for video in root.iterdir():
                match = re.fullmatch(r"video-([1-9][0-9]*)", video.name)
                if not match or not video.is_dir() or PINNED_KEYS:
                    continue
                video_id = int(match[1])
                orphan = db.get(Video, video_id) is None
                for candidate in list(video.iterdir()):
                    scratch = re.fullmatch(r"\.job-([1-9][0-9]*)-[a-f0-9]{32}", candidate.name)
                    entry = re.fullmatch(r"[a-f0-9]{64}", candidate.name)
                    if not candidate.is_dir() or not _older_than(candidate, cutoff):
                        continue
                    if scratch:
                        owner = db.get(BackgroundJob, int(scratch[1]))
                        if (owner is None or owner.job_type not in {"export", "context_prewarm"}
                                or owner.status not in TERMINAL_JOB_STATUSES):
                            continue
                    elif not (orphan and entry):
                        continue
                    if dry_run:
                        report["would_delete"] += 1
                        continue
                    # Reuse identity-frozen quarantine and descriptor-safe purge.
                    manifest = io.prepare(video_id, [DeletePath(
                        "context_cache", f"{video.name}/{candidate.name}", "directory")])
                    io.quarantine(manifest)
                    io.purge(manifest)
                    report["deleted"] += 1
        except (OSError, ValueError, RuntimeError) as exc:
            report["issues"].append(_issue("context-cache-cleanup-failed", None, str(exc)))


def run_retention_cleanup(
    db: Session,
    settings,
    *,
    now: datetime | None = None,
    dry_run: bool = False,
    current_job_id: int | None = None,
) -> dict[str, Any]:
    """Run one deterministic retention pass. ``now`` is injectable for boundary tests."""
    now = now or datetime.utcnow()
    temp_cutoff = now - timedelta(hours=settings.temp_retention_hours)
    job_cutoff = now - timedelta(days=settings.job_retention_days)
    report: dict[str, Any] = {
        "dry_run": dry_run,
        "deleted": 0,
        "would_delete": 0,
        "result_paths_cleared": 0,
        "result_paths_would_clear": 0,
        "jobs_deleted": 0,
        "jobs_would_delete": 0,
        "issues_resolved": 0,
        "issues_would_resolve": 0,
        "issues_retained": 0,
        "issues": [],
        "import_batches_deleted": 0,
        "import_batches_would_delete": 0,
    }

    _retry_cleanup_issues(db, settings, report, dry_run=dry_run)
    active_material = db.query(BackgroundJob.id).filter(
        BackgroundJob.job_type.in_(("export", "context_prewarm", "media")),
        ~BackgroundJob.status.in_(TERMINAL_JOB_STATUSES),
    ).first() is not None
    stale_batches = db.query(VideoImportBatch.id, VideoImportBatch.project_id).filter(
        ((VideoImportBatch.status.in_(("uploading", "failed"))) |
         ((VideoImportBatch.status == "processing") & (VideoImportBatch.source == "heuristic") &
          VideoImportBatch.created_video_id.is_(None))),
        VideoImportBatch.updated_at < temp_cutoff,
    ).all()
    for batch_id, project_id in stale_batches:
        try:
            result = cleanup_import_batch(
                db,
                batch_id,
                project_id,
                settings,
                dry_run=dry_run,
                stale_before=temp_cutoff,
                allow_active_upload_slots=False,
            )
            if dry_run:
                report["import_batches_would_delete"] += 1
                report["would_delete"] += result["files"]
            else:
                report["import_batches_deleted"] += 1
                report["deleted"] += result["files"]
                report["issues"].extend(result.get("issues", []))
        except (BatchCleanupConflict, LookupError) as exc:
            db.rollback()
            issue = _issue(
                "import-batch-cleanup-skipped", None,
                exc.detail if isinstance(exc, BatchCleanupConflict) else str(exc),
                batch_id=batch_id, project_id=project_id,
            )
            report["issues"].append(issue)
            if not dry_run:
                append_cleanup_issues(settings.cleanup_log, [issue])
        except Exception as exc:
            db.rollback()
            issue = _issue(
                "import-batch-cleanup-failed", None, str(exc),
                batch_id=batch_id, project_id=project_id,
            )
            report["issues"].append(issue)
            if not dry_run:
                append_cleanup_issues(settings.cleanup_log, [issue])
    expired_exports = (
        db.query(BackgroundJob)
        .filter(
            BackgroundJob.job_type == "export",
            BackgroundJob.status.in_(TERMINAL_JOB_STATUSES),
            BackgroundJob.result_path.is_not(None),
            BackgroundJob.expires_at.is_not(None),
            BackgroundJob.expires_at <= now,
        )
        .all()
    )
    expired_ids = {job.id for job in expired_exports}
    for job in expired_exports:
        path, reason = _safe_path(job.result_path, settings.exports_dir, settings.data_dir)
        root, root_reason = trusted_root(settings.data_dir, settings.exports_dir)
        if root is None:
            issue = _root_issue(settings.exports_dir, root_reason or "unsafe")
            issue["job_id"] = job.id
            report["issues"].append(issue)
            if not dry_run:
                append_cleanup_issues(settings.cleanup_log, [issue])
            continue
        if path is None or path.parent != root or not _EXPORT_ZIP.fullmatch(path.name):
            issue = _issue("unsafe-path", job.result_path, reason or "invalid-export-name", job_id=job.id)
            report["issues"].append(issue)
            if dry_run:
                report["result_paths_would_clear"] += 1
                continue
            append_cleanup_issues(settings.cleanup_log, [issue])
            job.result_path = None
            try:
                db.commit()
            except Exception as exc:
                db.rollback()
                failure = _issue("db-update-failed", None, str(exc), job_id=job.id)
                report["issues"].append(failure)
                append_cleanup_issues(settings.cleanup_log, [failure])
                continue
            report["result_paths_cleared"] += 1
            continue
        if dry_run:
            report["would_delete"] += int(path.exists())
            report["result_paths_would_clear"] += 1
            continue
        deleted, delete_reason = remove_checked(
            path, root_dir=settings.exports_dir, data_dir=settings.data_dir
        )
        if delete_reason is not None:
            issue = _issue("delete-failed", str(path), delete_reason, job_id=job.id)
            report["issues"].append(issue)
            append_cleanup_issues(settings.cleanup_log, [issue])
            continue
        report["deleted"] += int(deleted)
        job.result_path = None
        try:
            db.commit()
        except Exception as exc:
            db.rollback()
            issue = _issue("db-update-failed", str(path), str(exc), job_id=job.id)
            report["issues"].append(issue)
            append_cleanup_issues(settings.cleanup_log, [issue])
            continue
        report["result_paths_cleared"] += 1

    for root, pattern, directories in (
        (settings.videos_dir, _VIDEO_TEMP, False),
        (settings.videos_dir, _SUBMISSION_STAGING, False),
        (settings.detection_imports_dir, _VIDEO_TEMP, False),
        (settings.clips_dir, _CLIP_TEMP, False),
        (settings.thumbnails_dir, _THUMB_TEMP, False),
        (settings.exports_dir, _EXPORT_STAGING, True),
        (settings.exports_dir, _EXPORT_TEMP_ZIP, False),
    ):
        # ponytail: retain all temporary media while any worker owns material;
        # narrow by descriptor only if concurrent retention becomes necessary.
        if active_material:
            continue
        _remove_known_temp(
            settings.data_dir,
            root,
            pattern,
            temp_cutoff,
            report,
            directories=directories,
            dry_run=dry_run,
        )

    _cleanup_display_proxies(db, settings, temp_cutoff, report, dry_run=dry_run)
    _cleanup_context_cache(db, settings, temp_cutoff, report,
                           dry_run=dry_run, active_material=active_material)

    all_result_jobs = db.query(BackgroundJob).filter(BackgroundJob.result_path.is_not(None)).all()
    referenced_exports = {
        path for job in all_result_jobs if (path := _valid_export_path(job, settings, now)) is not None
    }
    exports_root, exports_reason = trusted_root(settings.data_dir, settings.exports_dir)
    if exports_root is None:
        report["issues"].append(_root_issue(settings.exports_dir, exports_reason or "unsafe"))
    elif exports_root.exists():
        for candidate in exports_root.iterdir():
            path, reason = _safe_path(candidate.name, settings.exports_dir, settings.data_dir)
            if path is None:
                if _EXPORT_ZIP.fullmatch(candidate.name):
                    report["issues"].append(_issue("unsafe-path", str(candidate), reason or "unsafe"))
                continue
            if (
                not _EXPORT_ZIP.fullmatch(path.name)
                or path in referenced_exports
                or not _older_than(path, temp_cutoff)
            ):
                continue
            if dry_run:
                report["would_delete"] += 1
            else:
                deleted, delete_reason = remove_checked(
                    path, root_dir=settings.exports_dir, data_dir=settings.data_dir
                )
                report["deleted"] += int(deleted)
                if delete_reason is not None:
                    report["issues"].append(_issue("delete-failed", str(path), delete_reason))

    dirty_jobs = [
        job
        for job in all_result_jobs
        if job.id not in expired_ids
        and job.job_type != JOB_TYPE_DISPLAY_PROXY
        and job.status in TERMINAL_JOB_STATUSES
        and _valid_export_path(job, settings, now) is None
    ]
    for job in dirty_jobs:
        if dry_run:
            report["result_paths_would_clear"] += 1
            continue
        job.result_path = None
        try:
            db.commit()
        except Exception as exc:
            db.rollback()
            report["issues"].append(_issue("db-update-failed", None, str(exc), job_id=job.id))
            continue
        report["result_paths_cleared"] += 1

    old_jobs = (
        db.query(BackgroundJob)
        .filter(
            BackgroundJob.status.in_(TERMINAL_JOB_STATUSES),
            BackgroundJob.finished_at.is_not(None),
            BackgroundJob.finished_at < job_cutoff,
            BackgroundJob.job_type != "export",
            BackgroundJob.result_path.is_(None),
        )
        .all()
    )
    old_jobs = [job for job in old_jobs if job.id != current_job_id]
    if dry_run:
        report["jobs_would_delete"] = len(old_jobs)
    else:
        for job in old_jobs:
            db.delete(job)
        if old_jobs:
            db.commit()
        report["jobs_deleted"] = len(old_jobs)
    return report


class RetentionCleaner:
    """Single-process periodic runner with overlap prevention and prompt shutdown."""

    def __init__(self, session_factory, settings, *, synchronous: bool = False) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.synchronous = synchronous
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not self.settings.cleanup_enabled:
            return
        if self.synchronous:
            self.run_once()
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_loop, name="retention-cleaner", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)

    def _run_loop(self) -> None:
        while not self._stop.is_set():
            self.run_once()
            if self._stop.wait(self.settings.cleanup_interval_seconds):
                return

    @logged_db_job("cleanup")
    def run_once(self, *, now: datetime | None = None) -> dict[str, Any] | None:
        if not self._lock.acquire(blocking=False):
            return None
        job_id: int | None = None
        try:
            with self.session_factory() as db:
                job = BackgroundJob(
                    job_type="cleanup", status="running", progress=0, started_at=now or datetime.utcnow()
                )
                db.add(job)
                db.commit()
                db.refresh(job)
                job_id = job.id
                set_db_job_id(job_id)
            with self.session_factory() as db:
                report = run_retention_cleanup(db, self.settings, now=now, current_job_id=job_id)
                job = db.get(BackgroundJob, job_id)
                if job is not None:
                    job.status = "succeeded"
                    job.progress = 100
                    job.payload = report
                    job.finished_at = now or datetime.utcnow()
                    db.commit()
                return report
        except Exception as exc:
            if job_id is not None:
                try:
                    with self.session_factory() as db:
                        job = db.get(BackgroundJob, job_id)
                        if job is not None:
                            job.status = "failed"
                            job.error = str(exc)[:2000]
                            job.finished_at = now or datetime.utcnow()
                            db.commit()
                except Exception:
                    pass
            return None
        finally:
            self._lock.release()
