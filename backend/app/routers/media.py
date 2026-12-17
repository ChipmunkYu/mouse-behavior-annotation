"""媒体任务接口（批次 4）：媒体生成状态查询 / 触发生成（幂等或重试）/ 任务查询。

- `GET  .../media-status`：项目成员可读当前修订的片段生成进度与最近任务。
- `POST .../media/generate`：仅 owner/admin/reviewer，仅 approved 视频可触发；
  幂等（已有 queued/running/succeeded 返回同一任务）或重试（failed 重置回 queued）。
- `GET  .../jobs/{job_id}`：项目成员可查本项目内任务详情。
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func
from sqlalchemy.orm import Session, defer

from ..database import get_db
from ..deps import project_access
from ..media_jobs import (clip_entities_ready, enqueue_media_job, enqueue_submission_media,
                          media_dedupe_key, submission_media_dedupe_key)
from ..models import Annotation, BackgroundJob, Clip, Submission, SubmissionAnnotation, Video
from ..permissions import can_review, is_manager
from ..schemas import JobOut, MediaStatusOut
from ..video_operation_dependency import require_video_operation_gate

router = APIRouter(tags=["media"])
logger = logging.getLogger(__name__)

# 触发生成角色：与审核角色一致（reviewer 只可审核与触发，不可改标注）


def _get_video_in_project(db: Session, project_id: int, video_id: int) -> Video:
    video = db.get(Video, video_id)
    if video is None or video.project_id != project_id:
        raise HTTPException(status_code=404, detail="Video not found in this project")
    return video


def _published_submission(db: Session, video_id: int) -> Submission | None:
    """Latest attempt when it is a terminal publish result (approved or rejected).

    A rejected submission may own published assets for its approved subset, so the
    media surface must not be limited to final approvals.
    """
    latest = (db.query(Submission).filter_by(video_id=video_id)
              .order_by(Submission.attempt_no.desc()).first())
    return latest if latest is not None and latest.status in {"approved", "rejected"} else None


def media_status_for_videos(db: Session, videos: list[Video], settings) -> dict[int, MediaStatusOut]:
    """同一批视频固定次数读取；单视频详情与列表共用相同发布/就绪规则。"""
    if not videos:
        return {}
    ids = [video.id for video in videos]
    latest = db.query(Submission.video_id, func.max(Submission.attempt_no).label("attempt_no")).filter(
        Submission.video_id.in_(ids)).group_by(Submission.video_id).subquery()
    attempts = {row.video_id: row for row in db.query(
        Submission.video_id, Submission.id, Submission.status, Submission.source_media_revision
    ).join(latest, (Submission.video_id == latest.c.video_id)
           & (Submission.attempt_no == latest.c.attempt_no)).all()}
    published, legacy = {}, []
    for video in videos:
        attempt = attempts.get(video.id)
        if attempt is not None and (attempt.status not in {"approved", "rejected"} or
                video.source == "heuristic" and (video.workflow_status != "approved"
                or video.judgment_status != "usable" or attempt.status != "approved")):
            attempt = None
        if attempt is None:
            legacy.append(video.id)
        else:
            published[video.id] = attempt
    clips = {video.id: [] for video in videos}
    if published:
        owners = {attempt.id: vid for vid, attempt in published.items()}
        for sid, clip in db.query(SubmissionAnnotation.submission_id, Clip).join(
                Clip, Clip.submission_annotation_id == SubmissionAnnotation.id).filter(
                SubmissionAnnotation.submission_id.in_(owners), Clip.retired_at.is_(None)).all():
            clips[owners[sid]].append(clip)
    if legacy:
        for vid, clip in db.query(Annotation.video_id, Clip).join(
                Clip, Clip.annotation_id == Annotation.id).join(Video, Video.id == Annotation.video_id).filter(
                Video.id.in_(legacy), Clip.source_revision == Video.media_revision,
                Clip.retired_at.is_(None)).all():
            clips[vid].append(clip)
    keys = {video.id: submission_media_dedupe_key(published[video.id].id) if video.id in published
            else media_dedupe_key(video.id, video.media_revision) for video in videos}
    jobs = {job.dedupe_key: job for job in db.query(BackgroundJob).options(
        defer(BackgroundJob.payload, raiseload=True)).filter(
        BackgroundJob.dedupe_key.in_(list(keys.values()))).all()}
    result = {}
    for video in videos:
        counts = {"total": len(clips[video.id]), "ready": 0, "processing": 0, "failed": 0, "pending": 0}
        for clip in clips[video.id]:
            status = clip.status
            if status == "ready" and not clip_entities_ready(clip, settings):
                status = "pending"
            counts[status] = counts.get(status, 0) + 1
        job = jobs.get(keys[video.id])
        result[video.id] = MediaStatusOut(video_id=video.id,
            revision=published[video.id].source_media_revision if video.id in published else video.media_revision,
            workflow_status=video.workflow_status, **{k: counts[k] for k in
                ("total", "ready", "processing", "failed", "pending")},
            latest_job=_to_job_out(job) if job is not None else None)
    return result


def _to_job_out(job: BackgroundJob) -> JobOut:
    return JobOut(
        id=job.id,
        project_id=job.project_id,
        job_type=job.job_type,
        status=job.status,
        progress=job.progress,
        error=job.error,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        expires_at=job.expires_at,
    )


@router.get(
    "/api/projects/{project_id}/videos/{video_id}/media-status",
    response_model=MediaStatusOut,
)
def media_status(
    project_id: int,
    video_id: int,
    request: Request,
    access: tuple = Depends(project_access),
    db: Session = Depends(get_db),
) -> MediaStatusOut:
    """项目成员可读：当前修订的片段生成进度与该视频对应任务。"""
    video = _get_video_in_project(db, project_id, video_id)
    return media_status_for_videos(db, [video], request.app.state.settings)[video.id]


@router.post(
    "/api/projects/{project_id}/videos/{video_id}/media/generate",
    response_model=JobOut,
    dependencies=[Depends(require_video_operation_gate)],
)
def generate_media(
    project_id: int,
    video_id: int,
    request: Request,
    access: tuple = Depends(project_access),
    db: Session = Depends(get_db),
) -> JobOut:
    """已发布资产（含终局 rejected 的 approved 子集）可触发；幂等或重试。"""
    membership = access[1]
    if not can_review(membership):
        raise HTTPException(
            status_code=403,
            detail="Only owner/admin/reviewer can generate media",
        )
    video = _get_video_in_project(db, project_id, video_id)
    submission = _published_submission(db, video.id)
    if video.source == "heuristic" and (video.workflow_status != "approved" or video.judgment_status != "usable"
                                        or submission is None or submission.status != "approved"):
        raise HTTPException(409, detail={"code": "heuristic_final_approval_required"})
    if submission is not None:
        jobs = enqueue_submission_media(db, submission, request.app.state.settings)
        if not jobs:
            raise HTTPException(status_code=400, detail="No published assets require media generation")
        db.commit()
        for item in jobs:
            db.refresh(item)
        job = next((item for item in jobs
                    if item.dedupe_key == submission_media_dedupe_key(submission.id)), jobs[0])
    elif video.workflow_status == "approved":
        job = enqueue_media_job(db, video, request.app.state.settings)
        if job is None:
            raise HTTPException(status_code=400, detail="No media generation is required")
        jobs = [job]
    else:
        raise HTTPException(
            status_code=400,
            detail="Only approved videos or published assets can generate media",
        )
    for item in jobs:
        try:
            request.app.state.media_worker.schedule(item.id)
        except Exception:
            logger.exception("Schedule media job %s failed; queued row remains recoverable", item.id)
    db.refresh(job)
    return _to_job_out(job)


@router.get("/api/projects/{project_id}/jobs/{job_id}", response_model=JobOut)
def get_job(
    project_id: int,
    job_id: int,
    access: tuple = Depends(project_access),
    db: Session = Depends(get_db),
) -> JobOut:
    """项目任务隔离查询；导出任务仅 owner/admin，其他任务保持成员可读。"""
    job = db.get(BackgroundJob, job_id)
    if job is None or job.project_id != project_id:
        raise HTTPException(status_code=404, detail="Job not found in this project")
    if job.job_type == "export" and not is_manager(access[1]):
        raise HTTPException(status_code=403, detail="Only owner/admin can view export jobs")
    return _to_job_out(job)
