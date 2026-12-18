"""项目级分类导出接口：状态、入队和安全下载。"""
from __future__ import annotations

from datetime import datetime
from contextlib import ExitStack
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Query, Path
from fastapi.responses import FileResponse
from sqlalchemy import func, text
from sqlalchemy.orm import Session, defer
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ..database import get_db
from ..context_cache import preparation
from ..deps import project_access, require_membership
from ..export_jobs import (
    export_query, can_baseline, publication_query, require_baseline,
    ExportScheduleError,
    _resolve_within,
    asset_rows,
    enqueue_export_job,
    latest_export_job,
    schedule_export_job,
)
from ..models import BackgroundJob, BehaviorCategory, ExportBaseline
from ..permissions import require_manager
from ..schemas import (ExportRequest, ExportStatusOut, JobOut, MissingClipOut,
                       ExportHistoryItem, ExportHistoryOut, ExportBaselineRequest)
from ..video_operation_dependency import VIDEO_OPERATION_BUSY_DETAIL
from ..video_operation_gate import VideoOperationBusyError

router = APIRouter(tags=["exports"])


def _require_export_role(access: tuple) -> None:
    require_manager(access[1], "Only owner/admin can manage exports")


def _begin_manager_write(db, project_id, access):
    _require_export_role(access)
    user_id = access[1].user_id
    db.execute(text('BEGIN IMMEDIATE'))
    # 等待写锁期间可能撤销了权限。
    db.expire(access[1])
    membership = require_membership(db, project_id, user_id)
    require_manager(membership)
    return membership


def _job_out(job: BackgroundJob) -> JobOut:
    return JobOut.model_validate(job)


@router.post("/api/projects/{project_id}/export", response_model=JobOut, status_code=201)
def create_export(
    project_id: int,
    body: ExportRequest,
    request: Request,
    access: tuple = Depends(project_access),
    db: Session = Depends(get_db),
) -> JobOut:
    """owner/admin 发起导出；同项目 active 导出排他。"""
    membership = _begin_manager_write(db, project_id, access)
    category_ids = list(dict.fromkeys(body.category_ids or []))
    if category_ids:
        found = {
            row[0]
            for row in db.query(BehaviorCategory.id)
            .filter(
                BehaviorCategory.project_id == project_id,
                BehaviorCategory.id.in_(category_ids),
            )
            .all()
        }
        if found != set(category_ids):
            raise HTTPException(
                status_code=400, detail="Category does not belong to this project"
            )
    try:
        with ExitStack() as stack:
            gate = request.app.state.video_operation_gate
            job = enqueue_export_job(
                db, access[0], category_ids, source=body.source, purpose=body.purpose,
                operator=membership.user.username, baseline_id=body.baseline_id,
                acquire_videos=lambda ids: stack.enter_context(gate.acquire_many(ids)))
            if job is None:
                raise HTTPException(status_code=409, detail="An export is already queued or running")
            schedule_export_job(db, request.app.state.export_worker, job)
    except VideoOperationBusyError as exc:
        raise HTTPException(status_code=409, detail=VIDEO_OPERATION_BUSY_DETAIL) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ExportScheduleError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    db.refresh(job)
    return _job_out(job)


@router.get("/api/projects/{project_id}/export/status", response_model=ExportStatusOut)
def export_status(
    project_id: int,
    request: Request,
    source: Literal["manual", "heuristic", "all"] = "manual",
    access: tuple = Depends(project_access),
    db: Session = Depends(get_db),
) -> ExportStatusOut:
    """返回最近任务范围内可导出、实体就绪和缺失片段统计。"""
    _require_export_role(access)
    latest = latest_export_job(db, project_id, source)
    category_ids = None
    if latest is not None:
        category_ids = (latest.payload or {}).get("category_ids") or None
    rows = asset_rows(db, project_id, category_ids, source=source)
    missing: list[MissingClipOut] = []
    ready = 0
    for annotation, submission, clip in rows:
        path = None
        if clip is not None and clip.status == "ready":
            path, _ = _resolve_within(clip.clip_path, request.app.state.settings.clips_dir)
        if path is not None and path.is_file():
            ready += 1
        else:
            missing.append(
                MissingClipOut(
                    annotation_id=annotation.id,
                    category_name=annotation.category_name,
                    video_filename=submission.source_video_filename,
                )
            )
    return ExportStatusOut(
        source=source, category_ids=category_ids,
        latest_job=_job_out(latest) if latest is not None else None,
        exportable_count=len(rows),
        ready_count=ready,
        missing_count=len(missing),
        missing_clips=missing,
        preparation=preparation(db, request.app.state.settings, rows),
    )


@router.get("/api/projects/{project_id}/export/download")
def download_export(
    project_id: int,
    request: Request,
    source: Literal["manual", "heuristic", "all"] = "manual",
    access: tuple = Depends(project_access),
    db: Session = Depends(get_db),
):
    """下载项目最近成功且未过期的安全导出文件。"""
    _require_export_role(access)
    job = latest_export_job(db, project_id, source, succeeded=True)
    return _download(job, request)


def _download_path(job, request):
    if not job or job.status != 'succeeded' or not job.expires_at or job.expires_at <= datetime.utcnow():
        return None
    root = request.app.state.settings.exports_dir
    try:
        path, _ = _resolve_within(job.result_path, root)
        if path == root.resolve() / f'export_project_{job.project_id}_{job.id}.zip' and path.is_file():
            return path
    except (OSError, ValueError, RuntimeError):
        return None
    return None


def _download(job, request):
    path = _download_path(job, request)
    if path is None:
        raise HTTPException(status_code=404, detail="Export not found")
    return FileResponse(path, media_type="application/zip", filename=path.name)


@router.get('/api/projects/{project_id}/export/history/{job_id}/download')
def download_history(project_id: int, request: Request, job_id: int = Path(gt=0, le=2**63-1),
                     access: tuple = Depends(project_access), db: Session = Depends(get_db)):
    _require_export_role(access)
    job = export_query(db, project_id).options(defer(BackgroundJob.payload)).filter_by(id=job_id).first()
    return _download(job, request)


@router.put('/api/projects/{project_id}/export/baseline')
def set_baseline(project_id: int, body: ExportBaselineRequest, access: tuple = Depends(project_access),
                 db: Session = Depends(get_db)) -> ExportBaselineRequest:
    _begin_manager_write(db, project_id, access)
    try:
        job = require_baseline(db, project_id, body.job_id)
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from exc
    db.execute(sqlite_insert(ExportBaseline).values(
        project_id=project_id, source=job.export_source, job_id=job.id
    ).on_conflict_do_update(index_elements=['project_id', 'source'], set_={'job_id': job.id}))
    db.commit()
    return body


@router.get('/api/projects/{project_id}/export/history')
def export_history(project_id: int, request: Request,
                   source: Literal['manual', 'heuristic', 'all'] = 'manual',
                   offset: int = Query(0, ge=0, le=2**63-1), limit: int = Query(20, ge=1, le=100),
                   baseline_id: int | None = Query(None, gt=0, le=2**63-1),
                   access: tuple = Depends(project_access), db: Session = Depends(get_db)) -> ExportHistoryOut:
    _require_export_role(access)
    db.execute(text('BEGIN'))
    official = db.get(ExportBaseline, (project_id, source))
    official_id = official.job_id if official else None
    preview = baseline_id or official_id
    count = None
    if preview is not None:
        try:
            count = publication_query(db, project_id, source, None, preview).with_entities(func.count()).scalar()
        except ValueError as exc:
            raise HTTPException(400, detail=str(exc)) from exc
    query = export_query(db, project_id, source)
    total = query.with_entities(func.count(BackgroundJob.id)).scalar()
    jobs = (query.options(defer(BackgroundJob.payload)).order_by(BackgroundJob.id.desc())
            .offset(offset).limit(limit).all())
    legacy_ids = [job.id for job in jobs if not job.export_summary]
    legacy = dict(db.query(BackgroundJob.id, BackgroundJob.payload).filter(
        BackgroundJob.id.in_(legacy_ids)).all()) if legacy_ids else {}
    items = []
    for job in jobs:
        summary = job.export_summary or {}
        data = summary or legacy.get(job.id) or {}
        ids = data.get('submission_annotation_ids') or data.get('refs') or data.get('annotation_ids') or []
        items.append(ExportHistoryItem(
            id=job.id, status=job.status, created_at=job.created_at, source=source,
            purpose=summary.get('purpose'), operator=summary.get('operator'),
            category_ids=data.get('category_ids') or [], baseline_id=summary.get('baseline_id'),
            clip_count=summary.get('clip_count', len(ids)),
            all_categories=summary.get('all_categories', False), can_baseline=can_baseline(job),
            downloadable=_download_path(job, request) is not None))
    return ExportHistoryOut(items=items, total=total, official_baseline_id=official_id, increment_count=count)
