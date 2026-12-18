"""验收（批次 4）：精确片段重编码与缩略图后台任务。

覆盖契约：
- 媒体执行器：ffmpeg 命令构造（参数列表、无 shell、超时、音频映射、stderr 截断）。
- 自动入队：approved 审核提交后创建当前 video+revision 的 dedupe 任务与每条标注
  pending Clip 并调度；rejected 不入队；生成端点幂等/重试、仅 approved、角色门。
- 单任务：dedupe_key 唯一，重复触发不产生重复任务行。
- 进度 / 失败 / 重试：成功 100；部分失败对应 Clip failed + Job failed 记录摘要、
  成功片段保留，重试只处理 pending/failed。
- 重启恢复：running 视为中断 → 重排（attempts+1）或判失败（重试上限耗尽）。
- 修订隔离：处理前/每片/完成后校验 approved + revision；失效 → 任务 cancelled、
  清理本次产物、不复活已删除 Clip。
- 文件原子性：临时文件成功后原子替换、失败清理半成品；DB 存相对路径且位于
  clips_dir/thumbnails_dir 内；输入源安全限制在 videos_dir 内（越界/缺失拒绝）。
- 全部通过注入 FakeMediaProcessor + 同步 worker，不要求本机 ffmpeg。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
import threading
import time

import pytest

from app.media import FfmpegMediaProcessor, MediaCommandError, format_time
from app.media_jobs import (CLEANUP_INCOMPLETE_PREFIX, claim_and_render_submission_clip,
                            submission_media_dedupe_key)
from app.models import (Annotation, BackgroundJob, Clip, DetectionImport, ProjectMembership,
                        Submission, SubmissionAnnotation, User, Video)

from .conftest import FakeMediaProcessor, auth_headers


def _now():
    return datetime.utcnow()


# ---------- 辅助 ----------


def _setup(ctx, headers, *, annotations=1, start_times=None, storage_path="src.mp4", with_source=True):
    """创建项目 +（可选）源视频文件 + 元数据视频 + 标注；返回 (project, categories, video, anns)。"""
    project = ctx.client.post("/api/projects", json={"name": "媒体项目"}, headers=headers).json()
    categories = ctx.configure_and_lock_minimal_scheme(project["id"], headers)
    if with_source:
        src = ctx.app.state.settings.videos_dir / storage_path
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(b"FAKE-SOURCE-VIDEO")
    video = ctx.client.post(
        f"/api/projects/{project['id']}/videos",
        json={
            "filename": "src.mp4",
            "status": "uploaded",
            "duration": 30.0,
            "fps": 25.0,
        },
        headers=headers,
    ).json()
    with ctx.session_factory() as db:
        db.get(Video, video["id"]).storage_path = storage_path
        db.commit()
    anns = []
    times = start_times or [1.0, 4.0, 7.0]
    for i in range(annotations):
        cat = categories[i % len(categories)]
        resp = ctx.client.post(
            f"/api/projects/{project['id']}/videos/{video['id']}/annotations",
            json={
                "category_id": cat["id"],
                "mouse_ids": list(range(1, cat["mouse_count_min"] + 1)),
                "start_time": times[i],
                "end_time": times[i] + 2.0,
                "start_frame": int(times[i] * 25),
                "end_frame": int((times[i] + 2.0) * 25),
            },
            headers=headers,
        )
        assert resp.status_code == 201, resp.text
        anns.append(resp.json())
    with ctx.session_factory() as db:
        for ann in anns:
            a = db.get(Annotation, ann["id"])
            a.mouse_id_status = "valid"
        db.commit()
    return project, categories, video, anns


def _submit(ctx, project, video, headers=None):
    h = headers or auth_headers(ctx.client)
    return ctx.client.post(
        f"/api/projects/{project['id']}/videos/{video['id']}/submit", headers=h
    )


def _reviewer_headers(ctx, project_id, name=None):
    name = name or f"rev{project_id}"
    with ctx.session_factory() as db:
        user = db.query(User).filter(User.username == name).first()
    user_id = user.id if user is not None else ctx.create_user(name)
    ctx.add_member(project_id, user_id, role="reviewer")
    return auth_headers(ctx.client, name, "pw123")


def _review(ctx, project, video, result, headers):
    from tests.test_reviews import _review as review_with_context
    return review_with_context(ctx, headers, project, video, result, comment="c")


def _add_detection_import(ctx, video_id, project_id):
    """Idempotent: add minimal active detection import so submit works."""
    with ctx.session_factory() as db:
        video = db.get(Video, video_id)
        if video is None or video.detection_import_revision != 0:
            return
        imp = DetectionImport(
            video_id=video_id,
            revision=1,
            schema_version="1.0",
            status="imported",
            active=True,
            created_by=1,
            tracks_path="tracks.jsonl",
            tracks_sha256="a" * 64,
            metadata_path="metadata.json",
            metadata_sha256="a" * 64,
            width=1280,
            height=720,
            fps=25.0,
            frame_count=5,
            frame_range={"first_frame": 0, "last_frame": 4},
            detection_count=5,
        )
        db.add(imp)
        video.detection_import_revision = 1
        db.commit()


def _approve(ctx, project, video):
    """直接设置视频为 approved 状态（避开 submit 前置条件），然后入队媒体任务。"""
    _add_detection_import(ctx, video["id"], project["id"])
    with ctx.session_factory() as db:
        v = db.get(Video, video["id"])
        v.workflow_status = "approved"
        v.submitted_at = _now()
        v.approved_at = _now()
        v.approved_by = 1
        for ann in db.query(Annotation).filter(Annotation.video_id == video["id"]).all():
            ann.review_status = "approved"
            ann.mouse_ids = ann.mouse_ids or [1]
            ann.mouse_id_status = "valid"
        db.commit()
    enqueue_job_id = None
    with ctx.session_factory() as db:
        v_refreshed = db.get(Video, video["id"])
        from app.media_jobs import enqueue_media_job as _enq
        job = _enq(db, v_refreshed, ctx.app.state.settings)
        if job:
            enqueue_job_id = job.id
    if enqueue_job_id is not None:
        ctx.app.state.media_worker.start(recover=False)
    return None, None


def _generate(ctx, project, video, headers=None):
    h = headers or auth_headers(ctx.client)
    return ctx.client.post(
        f"/api/projects/{project['id']}/videos/{video['id']}/media/generate", headers=h
    )


def _media_status(ctx, project, video, headers=None):
    h = headers or auth_headers(ctx.client)
    return ctx.client.get(
        f"/api/projects/{project['id']}/videos/{video['id']}/media-status", headers=h
    )


def _clips(ctx, project_id=None) -> list[Clip]:
    with ctx.session_factory() as db:
        q = db.query(Clip).order_by(Clip.id)
        if project_id is not None:
            q = q.filter(Clip.project_id == project_id)
        return q.all()


def _jobs(ctx, project_id=None) -> list[BackgroundJob]:
    with ctx.session_factory() as db:
        q = db.query(BackgroundJob).order_by(BackgroundJob.id)
        if project_id is not None:
            q = q.filter(BackgroundJob.project_id == project_id)
        return q.all()


# ---------- 媒体执行器：命令构造 / 无 shell / 超时 / 音频 / stderr 截断 ----------


def _proc(**overrides) -> FfmpegMediaProcessor:
    kwargs = {
        "ffmpeg_path": "ffmpeg",
        "ffprobe_path": "ffprobe",
        "crf": 23,
        "preset": "veryfast",
        "timeout_seconds": 30,
        "map_audio": False,
    }
    kwargs.update(overrides)
    return FfmpegMediaProcessor(**kwargs)


def test_format_time():
    assert format_time(0.0) == "0"
    assert format_time(1.0) == "1"
    assert format_time(1.5) == "1.5"
    assert format_time(2.25) == "2.25"
    assert format_time(3.0) == "3"


def test_clip_command_is_argument_list_no_shell(monkeypatch, tmp_path):
    proc = _proc(crf=23, preset="veryfast", timeout_seconds=45)
    cmd = proc.build_clip_command("C:/in.mp4", 1.5, 45, "C:/out.mp4", fps=25.0)
    assert cmd[0] == "ffmpeg"
    assert "-y" in cmd
    assert cmd[cmd.index("-ss") + 1] == "1.5"
    assert "-to" not in cmd
    assert "-t" not in cmd  # 帧数为权威，绝不按时间裁剪
    assert cmd[cmd.index("-frames:v") + 1] == "45"
    assert cmd[cmd.index("-i") + 1] == "C:/in.mp4"
    assert "-c:v" in cmd and "libx264" in cmd[cmd.index("-c:v") + 1]
    assert "veryfast" in cmd
    assert "23" in cmd
    assert "-pix_fmt" in cmd and "yuv420p" in cmd[cmd.index("-pix_fmt") + 1]
    assert "-movflags" in cmd and "+faststart" in cmd[cmd.index("-movflags") + 1]
    assert cmd[-3:] == ["-f", "mp4", "C:/out.mp4"]
    assert "-an" in cmd

    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        import subprocess as sp

        stdout = '{"frames":[{"best_effort_timestamp_time":"0"}]}' if cmd[0] == "ffprobe" else ""
        return sp.CompletedProcess(cmd, 0, stdout, "")

    monkeypatch.setattr("app.media.subprocess.run", fake_run)
    source = tmp_path / "in.mp4"; source.write_bytes(b"x")
    proc.render_clip(input_path=str(source), start_frame=0, frames=25, output_path="out.mp4", fps=25.0)
    assert captured["kwargs"]["shell"] is False
    assert captured["kwargs"]["timeout"] == 45
    assert isinstance(captured["cmd"], list)
    assert all(isinstance(x, str) for x in captured["cmd"])


def test_frame_timestamp_probe_selection_cache_and_file_identity(monkeypatch, tmp_path):
    proc = _proc()
    source = tmp_path / "vfr.mp4"
    source.write_bytes(b"one")
    calls = []

    def fake_run(cmd, **kwargs):
        import subprocess as sp

        calls.append(cmd)
        assert cmd[:6] == ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_frames"]
        assert cmd[cmd.index("-show_entries") + 1] == "frame=best_effort_timestamp_time"
        return sp.CompletedProcess(cmd, 0, json.dumps({"frames": [
            {"best_effort_timestamp_time": "0.000000"},
            {"best_effort_timestamp_time": "0.041700"},
            {"best_effort_timestamp_time": "0.083100"},
        ]}), "")

    monkeypatch.setattr("app.media.subprocess.run", fake_run)
    assert proc._frame_timestamp(str(source), 1) == pytest.approx(0.0417)
    assert proc._frame_timestamp(str(source), 2) == pytest.approx(0.0831)
    assert len(calls) == 1

    source.write_bytes(b"changed-size")
    assert proc._frame_timestamp(str(source), 1) == pytest.approx(0.0417)
    assert len(calls) == 2


def test_render_clip_seeks_to_exact_probed_frame_pts(monkeypatch, tmp_path):
    import subprocess as sp

    source = tmp_path / "vfr.mp4"; source.write_bytes(b"x")
    commands = []

    def fake_run(cmd, **kwargs):
        commands.append(cmd)
        document = {"frames": [
            {"best_effort_timestamp_time": "0.000000"},
            {"best_effort_timestamp_time": "0.041700"},
            {"best_effort_timestamp_time": "0.083100"},
        ]}
        return sp.CompletedProcess(cmd, 0, json.dumps(document) if cmd[0] == "ffprobe" else "", "")

    monkeypatch.setattr("app.media.subprocess.run", fake_run)
    _proc().render_clip(input_path=str(source), start_frame=2, frames=1,
                        output_path="out.mp4", fps=25.0)
    ffmpeg_command = commands[-1]
    assert ffmpeg_command[0] == "ffmpeg"
    assert ffmpeg_command[ffmpeg_command.index("-ss") + 1] == "0.0831"


@pytest.mark.parametrize("document", [{}, {"frames": []}, {"frames": [{}]},
                                       {"frames": [{"best_effort_timestamp_time": "nan"}]},
                                       {"frames": [{"best_effort_timestamp_time": "0.1"},
                                                   {"best_effort_timestamp_time": "0.1"}]}])
def test_frame_timestamp_probe_rejects_invalid_data(monkeypatch, tmp_path, document):
    import subprocess as sp

    source = tmp_path / "bad.mp4"; source.write_bytes(b"x")
    monkeypatch.setattr("app.media.subprocess.run", lambda cmd, **kwargs:
                        sp.CompletedProcess(cmd, 0, json.dumps(document), ""))
    with pytest.raises(MediaCommandError, match="invalid frame timestamps"):
        _proc()._frame_timestamp(str(source), 0)


def test_thumbnail_command_is_argument_list():
    proc = _proc()
    cmd = proc.build_thumbnail_command("in.mp4", 2.0, "th.jpg")
    assert cmd[0] == "ffmpeg"
    assert cmd[cmd.index("-ss") + 1] == "2"
    assert "-frames:v" in cmd and cmd[cmd.index("-frames:v") + 1] == "1"
    assert "-q:v" in cmd
    assert cmd[-3:] == ["-f", "image2", "th.jpg"]


def test_optional_audio_mapping():
    proc = _proc(map_audio=True)
    cmd = proc.build_clip_command("in.mp4", 0.0, 25, "out.mp4", fps=25.0)
    assert cmd.count("-map") == 2
    assert "0:v:0" in cmd and "0:a:0?" in cmd
    assert "-c:a" in cmd and "aac" in cmd[cmd.index("-c:a") + 1]
    assert "-an" not in cmd
    # 默认不映射音频
    assert _proc().build_clip_command("in.mp4", 0.0, 25, "out.mp4", fps=25.0).count("-map") == 1
    assert "-an" in _proc().build_clip_command("in.mp4", 0.0, 25, "out.mp4", fps=25.0)


def test_part_outputs_have_explicit_muxers_and_duration():
    clip = _proc().build_clip_command("in.mp4", 1.25, 45, ".clip.mp4.part", fps=25.0)
    thumb = _proc().build_thumbnail_command("in.mp4", 2.0, ".thumb.jpg.part")
    assert clip[-3:] == ["-f", "mp4", ".clip.mp4.part"]
    assert "-t" not in clip and clip[clip.index("-frames:v") + 1] == "45"
    assert thumb[-3:] == ["-f", "image2", ".thumb.jpg.part"]


@pytest.mark.parametrize("frames", [1, 10, 30, 238])
def test_clip_command_frame_count_is_authoritative(frames):
    cmd = _proc().build_clip_command("in.mp4", 1.5, frames, "out.mp4", fps=25.0)
    assert "-t" not in cmd
    assert cmd[cmd.index("-frames:v") + 1] == str(frames)


def test_clip_command_pins_declared_non_integer_fps_and_keeps_frame_limit():
    """生产根因回归：非整数源 fps 必须显式声明且不补/丢帧，精确帧数不受影响。"""
    fps = 30.012237198451
    cmd = _proc().build_clip_command("in.mp4", 1.5, 45, "out.mp4", fps=fps)
    assert cmd[cmd.index("-r") + 1] == "30.012237198451"
    assert cmd[cmd.index("-vsync") + 1] == "0"  # cfr would pad/drop frames on VFR sources
    assert cmd[cmd.index("-frames:v") + 1] == "45"
    assert "-t" not in cmd


@pytest.mark.parametrize("crop", [None, (10, 12, 300, 200)])
def test_clip_command_pins_canonical_frame_timeline(crop):
    """生产根因回归：setpts 把第 0 帧 PTS 归零、间隔钉为 1/fps，容器时长不随源 PTS 漂移。"""
    fps = 30.012442789554914
    cmd = _proc().build_clip_command("in.mp4", 1.5, 55, "out.mp4", fps=fps, crop=crop)
    filters = cmd[cmd.index("-vf") + 1].split(",")
    assert filters[-1] == f"setpts=N/({repr(float(fps))}*TB)"
    assert filters[:-1] == (["crop=300:200:10:12"] if crop else [])
    assert cmd[cmd.index("-vsync") + 1] == "0"
    assert cmd[cmd.index("-frames:v") + 1] == "55"
    assert "-t" not in cmd


@pytest.mark.parametrize("fps", [0, -1, True, "30", float("nan"), float("inf")])
def test_clip_command_rejects_non_positive_or_nonfinite_fps(fps):
    with pytest.raises(ValueError):
        _proc().build_clip_command("in.mp4", 0.0, 25, "out.mp4", fps=fps)


@pytest.mark.parametrize("frames", [0, -1, 1.5, True, "10"])
def test_clip_command_rejects_non_positive_or_non_integer_frames(frames):
    with pytest.raises(ValueError):
        _proc().build_clip_command("in.mp4", 0.0, frames, "out.mp4", fps=25.0)


def test_sqlite_engine_enables_wal_and_busy_timeout(tmp_path):
    from app import database as db_mod

    url = f"sqlite:///{(tmp_path / 'pragma.db').as_posix()}"
    engine = db_mod.configure_engine(url)
    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
        assert connection.exec_driver_sql("PRAGMA busy_timeout").scalar() == 15000


def test_media_error_does_not_expose_stderr(monkeypatch, tmp_path):
    proc = _proc()

    def fake_run(cmd, **kwargs):
        import subprocess as sp

        if cmd[1:] == ["-version"]:
            return sp.CompletedProcess(cmd, 0, "ffmpeg version test", "")
        if cmd[0] == "ffprobe":
            return sp.CompletedProcess(cmd, 0, '{"frames":[{"best_effort_timestamp_time":"0"}]}', "")
        return sp.CompletedProcess(cmd, 1, "", "E" * 10000)

    monkeypatch.setattr("app.media.subprocess.run", fake_run)
    source = tmp_path / "in.mp4"; source.write_bytes(b"x")
    with pytest.raises(MediaCommandError) as exc:
        proc.render_clip(input_path=str(source), start_frame=0, frames=25, output_path="out.mp4", fps=25.0)
    msg = str(exc.value)
    assert "Media command failed (exit 1)" in msg
    assert "E" * 10 not in msg
    assert len(msg) < 200


def test_media_command_timeout(monkeypatch, tmp_path):
    proc = _proc(timeout_seconds=5)

    def fake_run(cmd, **kwargs):
        import subprocess as sp

        raise sp.TimeoutExpired(cmd, timeout=kwargs["timeout"])

    monkeypatch.setattr("app.media.subprocess.run", fake_run)
    source = tmp_path / "in.mp4"; source.write_bytes(b"x")
    with pytest.raises(MediaCommandError, match="timed out after 5s"):
        proc.render_clip(input_path=str(source), start_frame=0, frames=25, output_path="out.mp4", fps=25.0)


def test_missing_executable_reports_clearly(tmp_path):
    proc = _proc(ffmpeg_path="definitely-not-a-real-ffmpeg-binary-xyz123")
    proc.ffprobe = proc.ffmpeg
    source = tmp_path / "in.mp4"; source.write_bytes(b"x")
    with pytest.raises(MediaCommandError, match="media_dependency_unavailable"):
        proc.render_clip(input_path=str(source), start_frame=0, frames=25, output_path="out.mp4", fps=25.0)


# ---------- 自动入队 / 生成 / 状态 ----------


def test_approval_auto_enqueues_and_generates_clips(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, anns = _setup(ctx, headers, annotations=1)

    _approve(ctx, project, video)

    jobs = _jobs(ctx, project["id"])
    assert len(jobs) == 1  # 单任务
    job = jobs[0]
    assert job.job_type == "media"
    assert job.status == "succeeded"
    assert job.progress == 100
    with ctx.session_factory() as db:
        current_revision = db.get(Video, video["id"]).media_revision
    assert job.dedupe_key == f"media:video:{video['id']}:rev:{current_revision}"
    assert job.payload == {
        "video_id": video["id"],
        "project_id": project["id"],
        "revision": current_revision,
    }

    clips = _clips(ctx, project["id"])
    assert len(clips) == 1
    clip = clips[0]
    assert clip.status == "ready"
    assert clip.source_revision == current_revision
    assert clip.clip_path == f"clip_{clip.annotation_id}_rev{current_revision}.mp4"
    assert clip.thumbnail_path == f"clip_{clip.annotation_id}_rev{current_revision}.jpg"
    assert clip.error is None
    # 实体文件已生成（相对路径位于 clips_dir/thumbnails_dir 内）
    clips_dir = ctx.app.state.settings.clips_dir
    thumbs_dir = ctx.app.state.settings.thumbnails_dir
    assert (clips_dir / clip.clip_path).is_file()
    assert (thumbs_dir / clip.thumbnail_path).is_file()
    assert (clips_dir / clip.clip_path).resolve().is_relative_to(clips_dir.resolve())
    assert (thumbs_dir / clip.thumbnail_path).resolve().is_relative_to(thumbs_dir.resolve())
    # 帧区间为闭区间：25-75 @ 25fps → [1.0, 3.04)，中点为 2.02。
    _input, at, _out = ctx.processor.thumb_calls[0]
    expected_start = anns[0]["start_frame"] / video["fps"]
    expected_end = (anns[0]["end_frame"] + 1) / video["fps"]
    assert at == pytest.approx((expected_start + expected_end) / 2)


def test_rejected_review_does_not_enqueue(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, _anns = _setup(ctx, headers, annotations=1)
    _add_detection_import(ctx, video["id"], project["id"])
    with ctx.session_factory() as db:
        v = db.get(Video, video["id"])
        v.workflow_status = "rejected"
        v.submitted_at = _now()
        db.commit()

    assert _jobs(ctx, project["id"]) == []
    assert _clips(ctx, project["id"]) == []
    body = _media_status(ctx, project, video).json()
    assert body["total"] == 0
    assert body["latest_job"] is None


def test_generate_idempotent_returns_same_job(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, _anns = _setup(ctx, headers, annotations=1)
    _approve(ctx, project, video)
    job_id = _jobs(ctx, project["id"])[0].id

    resp = _generate(ctx, project, video)
    assert resp.status_code == 200
    assert resp.json()["id"] == job_id  # 幂等：同一任务
    assert resp.json()["status"] == "succeeded"
    assert len(_jobs(ctx, project["id"])) == 1  # 不产生重复任务


def test_generate_after_failure_requeues_same_job(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, anns = _setup(ctx, headers, annotations=1)
    ctx.processor.fail_clips.add(anns[0]["id"])
    _approve(ctx, project, video)
    job = _jobs(ctx, project["id"])[0]
    assert job.status == "failed"
    job_id = job.id

    # 修复后重试：同一任务行回到 queued → succeeded
    ctx.processor.fail_clips.clear()
    resp = _generate(ctx, project, video)
    assert resp.status_code == 200
    assert resp.json()["id"] == job_id
    after = _jobs(ctx, project["id"])
    assert len(after) == 1
    assert after[0].status == "succeeded"
    assert _clips(ctx, project["id"])[0].status == "ready"


def test_generate_requires_approved(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, _anns = _setup(ctx, headers, annotations=1)

    # draft → 400
    assert _generate(ctx, project, video).status_code == 400
    # submitted → 400
    with ctx.session_factory() as db:
        v = db.get(Video, video["id"])
        v.workflow_status = "submitted"
        v.submitted_at = _now()
        db.commit()
    assert _generate(ctx, project, video).status_code == 400
    # rejected → 400
    with ctx.session_factory() as db:
        v = db.get(Video, video["id"])
        v.workflow_status = "rejected"
        db.commit()
    assert _generate(ctx, project, video).status_code == 400


def test_generate_role_gate(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, _anns = _setup(ctx, headers, annotations=1)
    _approve(ctx, project, video)

    # annotator → 403
    uid = ctx.create_user("ann_only")
    ctx.add_member(project["id"], uid, role="annotator")
    assert _generate(ctx, project, video, auth_headers(ctx.client, "ann_only", "pw123")).status_code == 403
    # 非成员 → 403
    ctx.create_user("outsider_g")
    assert _generate(ctx, project, video, auth_headers(ctx.client, "outsider_g", "pw123")).status_code == 403
    # owner → 200（幂等返回已成功任务）
    assert _generate(ctx, project, video).status_code == 200


def test_media_status_success_and_counts(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, _anns = _setup(ctx, headers, annotations=2)
    _approve(ctx, project, video)

    resp = _media_status(ctx, project, video)
    assert resp.status_code == 200
    body = resp.json()
    assert body["video_id"] == video["id"]
    with ctx.session_factory() as db:
        assert body["revision"] == db.get(Video, video["id"]).media_revision
    assert body["workflow_status"] == "approved"
    assert body["total"] == 2
    assert body["ready"] == 2
    assert body["processing"] == 0
    assert body["failed"] == 0
    assert body["pending"] == 0
    assert body["latest_job"]["status"] == "succeeded"
    assert body["latest_job"]["progress"] == 100


def test_media_status_permissions(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, _anns = _setup(ctx, headers, annotations=1)
    _approve(ctx, project, video)

    # 项目成员（annotator）可读
    uid = ctx.create_user("member_ann")
    ctx.add_member(project["id"], uid, role="annotator")
    assert _media_status(ctx, project, video, auth_headers(ctx.client, "member_ann", "pw123")).status_code == 200
    # 非成员 → 403
    ctx.create_user("outsider_s")
    assert _media_status(ctx, project, video, auth_headers(ctx.client, "outsider_s", "pw123")).status_code == 403
    # 跨项目视频 → 404
    other = ctx.client.post("/api/projects", json={"name": "其他项目"}, headers=headers).json()
    assert ctx.client.get(
        f"/api/projects/{other['id']}/videos/{video['id']}/media-status", headers=headers
    ).status_code == 404


def test_inactive_member_cannot_access_media_export_or_jobs(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, _anns = _setup(ctx, headers, annotations=1)
    _approve(ctx, project, video)
    job_id = _jobs(ctx, project["id"])[0].id
    user_id = ctx.create_user("inactive-owner")
    ctx.add_member(project["id"], user_id, role="owner")
    with ctx.session_factory() as db:
        membership = db.query(ProjectMembership).filter_by(
            project_id=project["id"], user_id=user_id
        ).one()
        membership.status = "inactive"
        db.commit()
    inactive = auth_headers(ctx.client, "inactive-owner", "pw123")
    urls = [
        f"/api/projects/{project['id']}/videos/{video['id']}/media-status",
        f"/api/projects/{project['id']}/jobs/{job_id}",
        f"/api/projects/{project['id']}/export/status",
        f"/api/projects/{project['id']}/export/download",
        f"/api/projects/{project['id']}/export/history?source=manual",
        f"/api/projects/{project['id']}/export/history/{job_id}/download",
    ]
    assert all(ctx.client.get(url, headers=inactive).status_code == 403 for url in urls)
    assert _generate(ctx, project, video, inactive).status_code == 403
    assert ctx.client.put(
        f"/api/projects/{project['id']}/export/baseline", json={"job_id": job_id}, headers=inactive
    ).status_code == 403
    assert ctx.client.post(
        f"/api/projects/{project['id']}/export", json={"purpose": "权限回归"}, headers=inactive
    ).status_code == 403


def test_missing_ready_entity_is_reported_and_regenerated(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, _anns = _setup(ctx, headers, annotations=1)
    _approve(ctx, project, video)
    clip = _clips(ctx, project["id"])[0]
    (ctx.app.state.settings.thumbnails_dir / clip.thumbnail_path).unlink()
    calls_before = len(ctx.processor.clip_calls)

    status = _media_status(ctx, project, video).json()
    assert status["ready"] == 0
    assert status["pending"] == 1
    response = _generate(ctx, project, video)
    assert response.status_code == 200
    assert response.json()["status"] == "succeeded"
    assert len(ctx.processor.clip_calls) == calls_before + 1
    rebuilt = _clips(ctx, project["id"])[0]
    assert rebuilt.status == "ready"
    assert (ctx.app.state.settings.clips_dir / rebuilt.clip_path).is_file()
    assert (ctx.app.state.settings.thumbnails_dir / rebuilt.thumbnail_path).is_file()


def test_get_job_endpoint(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, _anns = _setup(ctx, headers, annotations=1)
    _approve(ctx, project, video)
    job_id = _jobs(ctx, project["id"])[0].id

    resp = ctx.client.get(f"/api/projects/{project['id']}/jobs/{job_id}", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == job_id
    assert body["job_type"] == "media"
    assert body["status"] == "succeeded"
    assert body["project_id"] == project["id"]
    # 跨项目 → 404；非成员 → 403；不存在 → 404
    other = ctx.client.post("/api/projects", json={"name": "任务其他项目"}, headers=headers).json()
    assert ctx.client.get(f"/api/projects/{other['id']}/jobs/{job_id}", headers=headers).status_code == 404
    ctx.create_user("outsider_j")
    assert ctx.client.get(
        f"/api/projects/{project['id']}/jobs/{job_id}",
        headers=auth_headers(ctx.client, "outsider_j", "pw123"),
    ).status_code == 403
    assert ctx.client.get(
        f"/api/projects/{project['id']}/jobs/999999", headers=headers
    ).status_code == 404


# ---------- 进度 / 失败 / 重试 ----------


def test_progress_tracks_partial_completion(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, anns = _setup(ctx, headers, annotations=3)
    ctx.processor.fail_clips.add(anns[1]["id"])
    _approve(ctx, project, video)

    job = _jobs(ctx, project["id"])[0]
    assert job.status == "failed"
    assert job.progress == 33  # 1/3 就绪
    with ctx.session_factory() as db:
        assert db.query(Clip).filter(Clip.status == "ready").count() == 1
        assert db.query(Clip).filter(Clip.status == "failed").count() == 1
        assert db.query(Clip).filter(Clip.status == "pending").count() == 1


def test_partial_failure_keeps_successful_and_retry_completes(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, anns = _setup(ctx, headers, annotations=2)
    ctx.processor.fail_clips.add(anns[1]["id"])
    _approve(ctx, project, video)

    job = _jobs(ctx, project["id"])[0]
    assert job.status == "failed"
    assert "1 clip(s) failed" in job.error
    clips = _clips(ctx, project["id"])
    assert clips[0].status == "ready"  # 成功片段保留
    assert clips[1].status == "failed"
    clips_dir = ctx.app.state.settings.clips_dir
    assert len(list(clips_dir.glob("*.mp4"))) == 1  # 仅成功的那片落盘

    # 重试：只处理 failed（成功片段跳过）
    calls_before = len(ctx.processor.clip_calls)
    ctx.processor.fail_clips.clear()
    resp = _generate(ctx, project, video)
    assert resp.status_code == 200
    job = _jobs(ctx, project["id"])[0]
    assert job.status == "succeeded"
    assert job.progress == 100
    assert [c.status for c in _clips(ctx, project["id"])] == ["ready", "ready"]
    assert len(ctx.processor.clip_calls) == calls_before + 1  # 只重试失败的那片


def test_processor_receives_resolved_input_and_times(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, anns = _setup(ctx, headers, annotations=1, start_times=[1.0])
    _approve(ctx, project, video)

    input_path, start_frame, frames, _out = ctx.processor.clip_calls[0]
    videos_dir = ctx.app.state.settings.videos_dir.resolve()
    assert Path(input_path).is_relative_to(videos_dir)  # 输入限制在 videos_dir 内
    assert Path(input_path) == (videos_dir / "src.mp4").resolve()
    assert start_frame == anns[0]["start_frame"]
    assert frames == anns[0]["end_frame"] - anns[0]["start_frame"] + 1
    assert ctx.processor.clip_fps[0] == video["fps"]  # 普通视频路径钉住 video.fps


def test_render_submission_clip_files_passes_inclusive_frame_count(tmp_path):
    from types import SimpleNamespace

    from app.media_jobs import render_submission_clip_files

    processor = FakeMediaProcessor()
    settings = SimpleNamespace(clips_dir=tmp_path / "clips", thumbnails_dir=tmp_path / "thumbs")
    snapshot_fps = 30.012237198451
    snapshot = SimpleNamespace(fps=snapshot_fps, frame_count=100, width=1280, height=720)
    submission = SimpleNamespace(id=7, detection_snapshot=snapshot, video=SimpleNamespace(source="manual"))
    annotation = SimpleNamespace(id=9, submission_id=7, start_time=1.0, end_time=3.0,
                                 start_frame=25, end_frame=74, crop_region=None)
    clip = SimpleNamespace(annotation_id=None, source_revision=None, clip_path=None,
                           thumbnail_path=None, status="pending", error=None,
                           generated_at=None, updated_at=None)

    created = render_submission_clip_files(processor, settings, submission, annotation, clip,
                                           input_path=tmp_path / "in.mp4")

    _input, start_frame, frames, _output = processor.clip_calls[0]
    assert start_frame == 25
    assert frames == 74 - 25 + 1  # inclusive frame range
    assert processor.clip_fps[0] == snapshot_fps  # submission 路径钉住 snapshot.fps
    assert clip.status == "ready" and len(created) == 2


# ---------- 文件原子性 / 路径安全 ----------


def test_success_atomic_no_temp_left(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, _anns = _setup(ctx, headers, annotations=1)
    _approve(ctx, project, video)

    clips_dir = ctx.app.state.settings.clips_dir
    thumbs_dir = ctx.app.state.settings.thumbnails_dir
    assert list(clips_dir.glob("*.part")) == []
    assert list(thumbs_dir.glob("*.part")) == []
    assert len(list(clips_dir.glob("*.mp4"))) == 1
    assert len(list(thumbs_dir.glob("*.jpg"))) == 1


def test_failure_cleans_partial_outputs(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, anns = _setup(ctx, headers, annotations=2)
    ctx.processor.fail_thumbnails.add(anns[0]["id"])  # 视频成功、缩略图失败 → 半成品清理
    _approve(ctx, project, video)

    clips_dir = ctx.app.state.settings.clips_dir
    thumbs_dir = ctx.app.state.settings.thumbnails_dir
    assert list(clips_dir.glob("*.mp4")) == []
    assert list(clips_dir.glob("*.part")) == []
    assert list(thumbs_dir.glob("*.jpg")) == []
    assert list(thumbs_dir.glob("*.part")) == []
    with ctx.session_factory() as db:
        clip = db.query(Clip).filter(Clip.annotation_id == anns[0]["id"]).one()
        assert clip.status == "failed"
        assert clip.clip_path is None
        assert clip.thumbnail_path is None
        assert "thumbnail failed" in (clip.error or "")


def _queued_media_cleanup_job(ctx):
    headers = auth_headers(ctx.client)
    project, _categories, video, anns = _setup(ctx, headers, annotations=1)
    with ctx.session_factory() as db:
        current = db.get(Video, video["id"])
        current.workflow_status = "approved"
        clip = Clip(project_id=project["id"], annotation_id=anns[0]["id"],
                    source_revision=current.media_revision, status="pending")
        job = BackgroundJob(
            project_id=project["id"], job_type="media", status="queued",
            dedupe_key=f"media:video:{video['id']}:cleanup-test",
            payload={"video_id": video["id"], "project_id": project["id"],
                     "revision": current.media_revision},
        )
        db.add_all([clip, job]); db.commit()
        return job.id, clip.id


def test_temp_cleanup_failure_keeps_media_job_running_without_terminal_hook(media_ctx, monkeypatch):
    ctx = media_ctx
    job_id, _clip_id = _queued_media_cleanup_job(ctx)
    worker = ctx.app.state.media_worker
    terminal_calls = []
    worker.before_terminal_hook = lambda: terminal_calls.append(True)
    real_unlink = Path.unlink

    def deny_temp_cleanup(path, *args, **kwargs):
        if path.name.endswith(".part"):
            raise OSError("injected temp cleanup denial")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", deny_temp_cleanup)
    try:
        worker._run_job(job_id)
        with ctx.session_factory() as db:
            job = db.get(BackgroundJob, job_id)
            assert job.status == "running" and job.finished_at is None
            assert job.error.startswith(CLEANUP_INCOMPLETE_PREFIX)
            assert "temp cleanup denial" in job.error
        assert terminal_calls == []
    finally:
        worker.before_terminal_hook = None


def test_final_rollback_cleanup_failure_keeps_media_job_running(media_ctx, monkeypatch):
    ctx = media_ctx
    job_id, _clip_id = _queued_media_cleanup_job(ctx)
    real_replace = __import__("app.media_jobs", fromlist=["os"]).os.replace
    real_unlink = Path.unlink

    def fail_thumbnail_publish(source, target):
        if str(target).endswith(".jpg"):
            raise OSError("injected thumbnail publish failure")
        return real_replace(source, target)

    def deny_final_rollback(path, *args, **kwargs):
        if path.name.endswith(".mp4") and not path.name.startswith("."):
            raise OSError("injected final rollback denial")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr("app.media_jobs.os.replace", fail_thumbnail_publish)
    monkeypatch.setattr(Path, "unlink", deny_final_rollback)
    ctx.app.state.media_worker._run_job(job_id)
    with ctx.session_factory() as db:
        job = db.get(BackgroundJob, job_id)
        assert job.status == "running" and job.finished_at is None
        assert job.error.startswith(CLEANUP_INCOMPLETE_PREFIX)
        assert "final rollback denial" in job.error
    assert len(list(ctx.app.state.settings.clips_dir.glob("*.mp4"))) == 1


def test_produced_cleanup_failure_blocks_invalidation_terminal_state(media_ctx, monkeypatch):
    ctx = media_ctx
    job_id, _clip_id = _queued_media_cleanup_job(ctx)
    worker = ctx.app.state.media_worker
    original_process_clip = worker._process_clip
    real_unlink = Path.unlink
    terminal_calls = []
    worker.before_terminal_hook = lambda: terminal_calls.append(True)

    def invalidate_after_render(db, video, clip):
        produced = original_process_clip(db, video, clip)
        db.get(Video, video.id).workflow_status = "draft"
        db.commit()
        return produced

    def deny_produced_cleanup(path, *args, **kwargs):
        if path.suffix in {".mp4", ".jpg"} and not path.name.startswith("."):
            raise OSError("injected produced cleanup denial")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(worker, "_process_clip", invalidate_after_render)
    monkeypatch.setattr(Path, "unlink", deny_produced_cleanup)
    try:
        worker._run_job(job_id)
        with ctx.session_factory() as db:
            job = db.get(BackgroundJob, job_id)
            assert job.status == "running" and job.finished_at is None
            assert job.error.startswith(CLEANUP_INCOMPLETE_PREFIX)
            assert "produced cleanup denial" in job.error
        assert terminal_calls == []
    finally:
        worker.before_terminal_hook = None


def test_submission_staging_cleanup_failure_keeps_media_job_running(media_ctx, monkeypatch):
    ctx = media_ctx
    from tests.test_project_export import _approved

    _approved(ctx)
    worker = ctx.app.state.media_worker
    with ctx.session_factory() as db:
        job = db.query(BackgroundJob).filter(
            BackgroundJob.job_type == "media",
            BackgroundJob.payload["submission_id"].as_integer().is_not(None),
        ).one()
        clip = db.query(Clip).filter(Clip.submission_annotation_id.is_not(None)).one()
        for stored, root in ((clip.clip_path, ctx.app.state.settings.clips_dir),
                             (clip.thumbnail_path, ctx.app.state.settings.thumbnails_dir)):
            if stored:
                (root / stored).unlink(missing_ok=True)
        clip.status, clip.clip_path, clip.thumbnail_path = "pending", None, None
        job.status, job.error, job.finished_at = "queued", None, None
        db.commit(); job_id = job.id

    real_unlink = Path.unlink
    terminal_calls = []
    worker.before_terminal_hook = lambda: terminal_calls.append(True)

    def deny_staging_cleanup(path, *args, **kwargs):
        if path.name.startswith(".submission-media-job-") and path.name.endswith(".staging"):
            raise OSError("injected staging cleanup denial")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", deny_staging_cleanup)
    try:
        worker._run_job(job_id)
        with ctx.session_factory() as db:
            job = db.get(BackgroundJob, job_id)
            assert job.status == "running" and job.finished_at is None
            assert job.error.startswith(CLEANUP_INCOMPLETE_PREFIX)
            assert "staging cleanup denial" in job.error
        assert terminal_calls == []
    finally:
        worker.before_terminal_hook = None


def test_path_escape_rejected(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    outside = ctx.app.state.settings.data_dir / "outside.mp4"
    outside.write_bytes(b"SECRET-ORIGINAL")
    project, _categories, video, _anns = _setup(
        ctx, headers, annotations=1, storage_path="../outside.mp4", with_source=False
    )
    _approve(ctx, project, video)

    job = _jobs(ctx, project["id"])[0]
    assert job.status == "failed"
    assert "escapes" in job.error
    with ctx.session_factory() as db:
        clip = db.query(Clip).one()
        assert clip.status == "failed"
        assert "escapes" in (clip.error or "")
    assert outside.read_bytes() == b"SECRET-ORIGINAL"  # 越界文件绝不被触碰
    assert list(ctx.app.state.settings.clips_dir.glob("*")) == []


def test_absolute_storage_path_within_videos_dir_ok(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    src = ctx.app.state.settings.videos_dir / "abs.mp4"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_bytes(b"X")
    project = ctx.client.post("/api/projects", json={"name": "绝对路径项目"}, headers=headers).json()
    categories = ctx.configure_and_lock_minimal_scheme(project["id"], headers)
    video = ctx.client.post(
        f"/api/projects/{project['id']}/videos",
        json={
            "filename": "abs.mp4",
            "status": "uploaded",
            "duration": 30.0,
            "fps": 25.0,
        },
        headers=headers,
    ).json()
    with ctx.session_factory() as db:
        db.get(Video, video["id"]).storage_path = str(src)
        db.commit()
    resp = ctx.client.post(
        f"/api/projects/{project['id']}/videos/{video['id']}/annotations",
        json={
            "category_id": categories[0]["id"],
            "mouse_ids": list(range(1, categories[0]["mouse_count_min"] + 1)),
            "start_time": 1.0,
            "end_time": 3.0,
            "start_frame": 25,
            "end_frame": 75,
        },
        headers=headers,
    )
    assert resp.status_code == 201
    _approve(ctx, project, video)
    assert _jobs(ctx, project["id"])[0].status == "succeeded"
    assert _clips(ctx, project["id"])[0].status == "ready"


def test_missing_source_file_fails_job(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, _anns = _setup(
        ctx, headers, annotations=1, storage_path="missing.mp4", with_source=False
    )
    _approve(ctx, project, video)
    assert _jobs(ctx, project["id"])[0].status == "failed"
    with ctx.session_factory() as db:
        assert db.query(Clip).one().status == "failed"
        assert "missing on disk" in db.query(Clip).one().error


def test_submission_clip_cas_waiter_does_not_overwrite_processing_owner(media_ctx):
    """Media/export callers share one CAS claim; a waiter never steals processing ownership."""
    ctx = media_ctx
    from tests.test_project_export import _approved

    _approved(ctx)
    entered, release = threading.Event(), threading.Event()
    original = ctx.processor.render_clip
    results, errors = [], []
    with ctx.session_factory() as db:
        submission = db.query(Submission).filter_by(status="approved").one()
        annotation = db.query(SubmissionAnnotation).filter_by(submission_id=submission.id).one()
        clip = db.query(Clip).filter_by(submission_annotation_id=annotation.id).one()
        for stored, root in ((clip.clip_path, ctx.app.state.settings.clips_dir),
                             (clip.thumbnail_path, ctx.app.state.settings.thumbnails_dir)):
            if stored:
                (root / stored).unlink(missing_ok=True)
        clip.status, clip.clip_path, clip.thumbnail_path = "pending", None, None
        db.commit()
        submission_id, annotation_id, clip_id = submission.id, annotation.id, clip.id
        input_path = ctx.app.state.settings.videos_dir / submission.source_storage_key

    def blocking_render(**kwargs):
        entered.set()
        assert release.wait(5)
        return original(**kwargs)

    ctx.processor.render_clip = blocking_render

    def call():
        try:
            with ctx.session_factory() as db:
                results.append(claim_and_render_submission_clip(
                    db, ctx.processor, ctx.app.state.settings, submission_id, annotation_id,
                    clip_id, input_path=input_path, wait_seconds=3, poll_seconds=.005))
        except Exception as exc:  # pragma: no cover - asserted below
            errors.append(exc)

    owner = threading.Thread(target=call); waiter = threading.Thread(target=call)
    owner.start(); assert entered.wait(5)
    waiter.start(); time.sleep(.05)
    with ctx.session_factory() as db:
        processing = db.get(Clip, clip_id)
        assert processing.status == "processing"
        assert processing.clip_path is None and processing.thumbnail_path is None
    release.set(); owner.join(5); waiter.join(5)
    assert not owner.is_alive() and not waiter.is_alive()
    assert errors == [] and len(results) == 2
    assert len(ctx.processor.clip_calls) == 2  # one approval render + one shared-owner render


# ---------- 重启恢复 ----------


def test_restart_requeues_interrupted_running_job(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, anns = _setup(ctx, headers, annotations=1)
    with ctx.session_factory() as db:
        v = db.get(Video, video["id"])
        v.workflow_status = "approved"
        revision = v.media_revision
        db.commit()
        db.add(
            Clip(
                project_id=project["id"],
                annotation_id=anns[0]["id"],
                source_revision=revision,
                status="processing",  # 模拟任务领取 Clip 后进程崩溃
            )
        )
        job = BackgroundJob(
            project_id=project["id"],
            job_type="media",
            status="running",  # 模拟崩溃遗留
            progress=0,
            dedupe_key=f"media:video:{video['id']}:rev:{revision}",
            payload={"video_id": video["id"], "project_id": project["id"], "revision": revision},
        )
        db.add(job)
        db.commit()
        job_id = job.id

    # 模拟重启：worker 重新启动
    ctx.app.state.media_worker.start()
    with ctx.session_factory() as db:
        job = db.get(BackgroundJob, job_id)
        assert job.status == "succeeded"  # 中断 → 重排 → 处理完成
        assert job.attempts == 1  # recovery 只重排；实际领取恰好 +1
        assert db.query(Clip).one().status == "ready"


def test_restart_exhausted_job_releases_processing_clip_for_retry(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, anns = _setup(ctx, headers, annotations=1)
    with ctx.session_factory() as db:
        v = db.get(Video, video["id"])
        v.workflow_status = "approved"
        revision = v.media_revision
        db.commit()
        job = BackgroundJob(
            project_id=project["id"],
            job_type="media",
            status="running",
            attempts=3,  # 已达重试上限（media_max_attempts=3）
            dedupe_key=f"media:video:{video['id']}:rev:{revision}",
            payload={"video_id": video["id"], "project_id": project["id"], "revision": revision},
        )
        db.add_all([
            Clip(project_id=project["id"], annotation_id=anns[0]["id"],
                 source_revision=revision, status="processing"),
            job,
        ])
        db.commit()
        job_id = job.id

    ctx.app.state.media_worker.start()
    with ctx.session_factory() as db:
        job = db.get(BackgroundJob, job_id)
        assert job.status == "failed"
        assert "retry limit" in job.error
        assert db.query(Clip).one().status == "pending"

    # The failed job can be explicitly requeued and the released Clip claimed again.
    response = ctx.client.post(
        f"/api/projects/{project['id']}/videos/{video['id']}/media/generate", headers=headers)
    assert response.status_code == 200
    assert response.json()["status"] == "succeeded"
    with ctx.session_factory() as db:
        assert db.get(BackgroundJob, job_id).status == "succeeded"
        assert db.query(Clip).one().status == "ready"


def test_recover_interrupted_releases_leftover_processing_clip(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, anns = _setup(ctx, headers, annotations=1)
    with ctx.session_factory() as db:
        v = db.get(Video, video["id"])
        v.workflow_status = "approved"
        revision = v.media_revision
        db.commit()
        job = BackgroundJob(
            project_id=project["id"], job_type="media", status="running", attempts=1,
            dedupe_key=f"media:video:{video['id']}:rev:{revision}",
            payload={"video_id": video["id"], "project_id": project["id"], "revision": revision},
        )
        db.add_all([
            Clip(project_id=project["id"], annotation_id=anns[0]["id"],
                 source_revision=revision, status="processing"),
            job,
        ])
        db.commit()
        # Advance the revision so the per-job reset no longer matches this clip; only the
        # startup-wide sweep can release this stale claim.
        v.media_revision = revision + 1
        db.commit()
        job_id = job.id

    ctx.app.state.media_worker._recover_interrupted()
    with ctx.session_factory() as db:
        assert db.get(BackgroundJob, job_id).status == "queued"
        assert db.query(Clip).one().status == "pending"


def test_restart_does_not_requeue_cleanup_incomplete_media_job(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, _anns = _setup(ctx, headers, annotations=0)
    with ctx.session_factory() as db:
        job = BackgroundJob(
            project_id=project["id"], job_type="media", status="running", attempts=1,
            dedupe_key=f"media:video:{video['id']}:cleanup-incomplete",
            payload={"video_id": video["id"], "project_id": project["id"], "revision": 1},
            error=f"{CLEANUP_INCOMPLETE_PREFIX}injected final rollback denial",
        )
        db.add(job); db.commit(); job_id = job.id

    ctx.app.state.media_worker.start()
    with ctx.session_factory() as db:
        job = db.get(BackgroundJob, job_id)
        assert job.status == "running"
        assert job.attempts == 1
        assert job.error == f"{CLEANUP_INCOMPLETE_PREFIX}injected final rollback denial"


# ---------- 修订隔离 / 失效竞态 ----------


def test_stale_job_cancelled_on_invalidation_without_resurrecting_clips(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, anns = _setup(ctx, headers, annotations=1)
    # 构造 rejected 视频遗留的 pending Clip + queued 任务；普通编辑仍可失效。
    with ctx.session_factory() as db:
        v = db.get(Video, video["id"])
        v.workflow_status = "rejected"
        revision = v.media_revision
        db.commit()
        db.add(
            Clip(
                project_id=project["id"],
                annotation_id=anns[0]["id"],
                source_revision=revision,
                status="pending",
            )
        )
        job = BackgroundJob(
            project_id=project["id"],
            job_type="media",
            status="queued",
            dedupe_key=f"media:video:{video['id']}:rev:{revision}",
            payload={"video_id": video["id"], "project_id": project["id"], "revision": revision},
        )
        db.add(job)
        db.commit()
        job_id = job.id

    # 失效：以权威 end_frame 修改标注 → draft rev2，Clip 行删除
    resp = ctx.client.patch(
        f"/api/projects/{project['id']}/videos/{video['id']}/annotations/{anns[0]['id']}",
        json={"end_frame": 225},
        headers=headers,
    )
    assert resp.status_code == 200
    assert _clips(ctx, project["id"]) == []

    # 处理遗留任务 → 取消；不复活已删除 Clip，不产生新实体文件
    ctx.app.state.media_worker.start()
    clips_dir = ctx.app.state.settings.clips_dir
    thumbs_dir = ctx.app.state.settings.thumbnails_dir
    with ctx.session_factory() as db:
        job = db.get(BackgroundJob, job_id)
        assert job.status == "cancelled"
        assert "not 'approved'" in job.error
        assert db.query(Clip).count() == 0  # 不复活已删除的 Clip
    assert list(clips_dir.glob("*")) == []
    assert list(thumbs_dir.glob("*")) == []


def test_stale_job_cancelled_on_revision_mismatch(media_ctx):
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, anns = _setup(ctx, headers, annotations=1)
    with ctx.session_factory() as db:
        v = db.get(Video, video["id"])
        v.workflow_status = "approved"
        revision = v.media_revision
        db.commit()
        db.add(
            Clip(
                project_id=project["id"],
                annotation_id=anns[0]["id"],
                source_revision=revision,
                status="pending",
            )
        )
        job = BackgroundJob(
            project_id=project["id"],
            job_type="media",
            status="queued",
            dedupe_key=f"media:video:{video['id']}:rev:{revision}",
            payload={"video_id": video["id"], "project_id": project["id"], "revision": revision},
        )
        db.add(job)
        db.commit()
        job_id = job.id
        # 媒体修订前进到 2（仍 approved）：遗留任务修订不匹配
        v = db.get(Video, video["id"])
        v.media_revision = revision + 1
        db.commit()

    ctx.app.state.media_worker.start()
    with ctx.session_factory() as db:
        job = db.get(BackgroundJob, job_id)
        assert job.status == "cancelled"
        assert "revision mismatch" in job.error
        # 不复活：clip 行保持未处理但绝不新生成
        assert db.query(Clip).count() == 1
        assert db.query(Clip).one().status == "pending"
    assert list(ctx.app.state.settings.clips_dir.glob("*")) == []


def test_worker_never_creates_clips_for_deleted_annotations(media_ctx):
    """worker 只处理已存在的 Clip 行；标注被删除后任务真空完成而非重建片段。"""
    ctx = media_ctx
    headers = auth_headers(ctx.client)
    project, _categories, video, anns = _setup(ctx, headers, annotations=1)
    with ctx.session_factory() as db:
        v = db.get(Video, video["id"])
        v.workflow_status = "approved"
        revision = v.media_revision
        db.commit()
        job = BackgroundJob(
            project_id=project["id"],
            job_type="media",
            status="queued",
            dedupe_key=f"media:video:{video['id']}:rev:{revision}",
            payload={"video_id": video["id"], "project_id": project["id"], "revision": revision},
        )
        db.add(job)
        db.commit()
        job_id = job.id
        # 标注已删除（无 Clip 行；模拟并发窗口：视频仍 approved、修订未前进）
        db.delete(db.get(Annotation, anns[0]["id"]))
        db.commit()

    ctx.app.state.media_worker.start()
    with ctx.session_factory() as db:
        job = db.get(BackgroundJob, job_id)
        assert job.status == "succeeded"  # 无 Clip 行可处理 → 真空成功
        assert db.query(Clip).count() == 0  # 绝不复活/重建 Clip
    assert list(ctx.app.state.settings.clips_dir.glob("*")) == []


# ---------- 终局 rejected 的已发布 approved 子集 ----------


def _published_setup(media_ctx, *, annotations=2):
    from tests.test_reviews import _annotate_with_mouse, _setup_video_with_import
    ctx = media_ctx
    login = lambda username="demo", password="demo123": auth_headers(ctx.client, username, password)
    headers, project, categories, video = _setup_video_with_import(ctx, login)
    category = next(c for c in categories if c["mouse_count_min"] == c["mouse_count_max"] == 1)
    created = [_annotate_with_mouse(ctx, headers, project, video, category["id"],
                                    start_time=index * 0.04, mouse_ids=[index + 1])
               for index in range(annotations)]
    reviewer = _reviewer_headers(ctx, project["id"])
    assert _submit(ctx, project, video, headers).status_code == 200
    return headers, reviewer, project, video, created


def _decide_behavior(ctx, reviewer, project, video, state, index, status, feedback=None):
    return ctx.client.put(
        f"/api/projects/{project['id']}/videos/{video['id']}/submissions/"
        f"{state['submission_id']}/annotations/{state['annotations'][index]['id']}/decision",
        json={"status": status, "feedback": feedback,
              "expected_decision_revision": state["decision_revision"]}, headers=reviewer).json()


def test_rejected_publish_renders_published_subset(media_ctx):
    ctx = media_ctx
    headers, reviewer, project, video, _annotations = _published_setup(media_ctx)
    base = f"/api/projects/{project['id']}/videos/{video['id']}"
    state = ctx.client.get(base + "/review-state", headers=reviewer).json()
    state = _decide_behavior(ctx, reviewer, project, video, state, 0, "approved")
    state = _decide_behavior(ctx, reviewer, project, video, state, 1, "rejected", "fix")
    resp = ctx.client.post(base + "/review", json={"result": "rejected",
        "expected_submission_id": state["submission_id"],
        "expected_decision_revision": state["decision_revision"]}, headers=reviewer)
    assert resp.status_code == 200, resp.text

    with ctx.session_factory() as db:
        submission = db.query(Submission).one()
        assert submission.status == "rejected"
        clips = db.query(Clip).all()
        assert len(clips) == 1 and clips[0].status == "ready"
        job = db.query(BackgroundJob).filter_by(
            dedupe_key=submission_media_dedupe_key(submission.id)).one()
        assert job.status == "succeeded"

    body = _media_status(ctx, project, video).json()
    assert body["workflow_status"] == "rejected"
    assert body["total"] == 1 and body["ready"] == 1
    assert _generate(ctx, project, video).status_code == 200


def test_rejected_publish_with_empty_subset_creates_no_job(media_ctx):
    ctx = media_ctx
    headers, reviewer, project, video, _annotations = _published_setup(media_ctx, annotations=1)
    base = f"/api/projects/{project['id']}/videos/{video['id']}"
    state = ctx.client.get(base + "/review-state", headers=reviewer).json()
    state = _decide_behavior(ctx, reviewer, project, video, state, 0, "rejected", "fix")
    resp = ctx.client.post(base + "/review", json={"result": "rejected",
        "expected_submission_id": state["submission_id"],
        "expected_decision_revision": state["decision_revision"]}, headers=reviewer)
    assert resp.status_code == 200, resp.text
    with ctx.session_factory() as db:
        assert db.query(Clip).count() == 0
        assert db.query(BackgroundJob).count() == 0
    assert _generate(ctx, project, video).status_code == 400


# ---------- canonical 资产可用性：只补生成尚未生成的已通过行为 ----------


def _publish_rejected_with_approved_subset(ctx, headers, reviewer, project, video):
    """Approve behavior 0, reject behavior 1, then publish rejected. Returns the state."""
    base = f"/api/projects/{project['id']}/videos/{video['id']}"
    state = ctx.client.get(base + "/review-state", headers=reviewer).json()
    state = _decide_behavior(ctx, reviewer, project, video, state, 0, "approved")
    state = _decide_behavior(ctx, reviewer, project, video, state, 1, "rejected", "fix")
    resp = ctx.client.post(base + "/review", json={"result": "rejected",
        "expected_submission_id": state["submission_id"],
        "expected_decision_revision": state["decision_revision"]}, headers=reviewer)
    assert resp.status_code == 200, resp.text
    return state


def _carry_and_publish_approved(ctx, headers, reviewer, project, video, annotations):
    """Materially fix behavior 1, resubmit (behavior 0 carried), then publish approved."""
    base = f"/api/projects/{project['id']}/videos/{video['id']}"
    assert ctx.client.patch(base + f"/annotations/{annotations[1]['id']}",
                            json={"confidence": "uncertain"}, headers=headers).status_code == 200
    assert _submit(ctx, project, video, headers).status_code == 200
    state = ctx.client.get(base + "/review-state", headers=reviewer).json()
    assert state["annotations"][0]["decision"]["origin"] == "carried"
    state = _decide_behavior(ctx, reviewer, project, video, state, 1, "approved")
    resp = ctx.client.post(base + "/review", json={"result": "approved",
        "expected_submission_id": state["submission_id"],
        "expected_decision_revision": state["decision_revision"]}, headers=reviewer)
    assert resp.status_code == 200, resp.text
    return state


def _owner_job(db, submission_id):
    return db.query(BackgroundJob).filter_by(
        dedupe_key=submission_media_dedupe_key(submission_id)).one()


def test_publish_reuses_ready_canonical_asset_without_transcode(media_ctx):
    ctx = media_ctx
    headers, reviewer, project, video, annotations = _published_setup(media_ctx)
    state = _publish_rejected_with_approved_subset(ctx, headers, reviewer, project, video)
    approved_snapshot_id = state["annotations"][0]["id"]
    with ctx.session_factory() as db:
        first = db.query(Submission).one()
        first_id, first_job_id = first.id, _owner_job(db, first.id).id
        job = db.get(BackgroundJob, first_job_id)
        assert job.status == "succeeded"
        attempts_before = job.attempts
    calls_before = len(ctx.processor.clip_calls)

    published = _carry_and_publish_approved(ctx, headers, reviewer, project, video, annotations)

    new_names = [Path(call[3]).name for call in ctx.processor.clip_calls[calls_before:]]
    assert not any(f"clip_{approved_snapshot_id}_revsub" in name for name in new_names)
    with ctx.session_factory() as db:
        assert db.query(Clip).count() == 2  # carried reused, changed behavior new
        first_job = db.get(BackgroundJob, first_job_id)
        assert first_job.status == "succeeded" and first_job.attempts == attempts_before
        second = db.query(Submission).order_by(Submission.attempt_no.desc()).first()
        assert second.id != first_id
        assert _owner_job(db, second.id).payload["submission_annotation_ids"] == [
            published["annotations"][1]["id"]]


def test_publish_regenerates_failed_canonical_asset(media_ctx):
    ctx = media_ctx
    headers, reviewer, project, video, annotations = _published_setup(media_ctx)
    state = _publish_rejected_with_approved_subset(ctx, headers, reviewer, project, video)
    with ctx.session_factory() as db:
        first = db.query(Submission).one()
        first_id = first.id
        clip = db.query(Clip).one()
        assert clip.status == "ready"
        clip_id = clip.id
        clip.status, clip.clip_path, clip.thumbnail_path, clip.error = "failed", None, None, "injected"
        db.commit()

    _carry_and_publish_approved(ctx, headers, reviewer, project, video, annotations)

    with ctx.session_factory() as db:
        assert db.query(Clip).count() == 2  # reused row regenerated, no duplicate
        regenerated = db.get(Clip, clip_id)
        assert regenerated.status == "ready" and regenerated.clip_path is not None
        assert db.get(BackgroundJob, _owner_job(db, first_id).id).status == "succeeded"


def test_publish_merges_pending_id_into_queued_owner_job(media_ctx, monkeypatch):
    ctx = media_ctx
    headers, reviewer, project, video, annotations = _published_setup(media_ctx)
    # Freeze the worker so the first publish's job stays queued for the second publish.
    monkeypatch.setattr(ctx.app.state.media_worker, "schedule", lambda _job_id: None)
    state = _publish_rejected_with_approved_subset(ctx, headers, reviewer, project, video)
    owner_snapshot_id = state["annotations"][0]["id"]
    with ctx.session_factory() as db:
        first_id = db.query(Submission).one().id
        clip = db.query(Clip).one()
        clip_id = clip.id
        clip.status, clip.clip_path, clip.thumbnail_path, clip.error = "failed", None, None, "injected"
        job = _owner_job(db, first_id)
        job_id = job.id
        # Simulate the window: a queued job still holding an older (pre-reset) subset.
        job.payload = {"submission_id": first_id, "submission_annotation_ids": []}
        job.status = "queued"
        db.commit()

    _carry_and_publish_approved(ctx, headers, reviewer, project, video, annotations)

    with ctx.session_factory() as db:
        job = db.get(BackgroundJob, job_id)
        assert job.status == "queued"
        assert job.payload["submission_annotation_ids"] == [owner_snapshot_id]
    # The merged queued job can still regenerate the reused asset row.
    ctx.app.state.media_worker._run_job(job_id)
    with ctx.session_factory() as db:
        assert db.get(Clip, clip_id).status == "ready"


def test_upsert_submission_job_does_not_rewrite_running_payload(media_ctx):
    from app.media_jobs import _upsert_submission_job
    ctx = media_ctx
    project_id = ctx.make_project_with_video()["project"]["id"]
    with ctx.session_factory() as db:
        job = _upsert_submission_job(db, 4242, project_id, {1})
        db.commit()
        job_id = job.id
    with ctx.session_factory() as db:
        job = db.get(BackgroundJob, job_id)
        job.status = "running"
        job.payload = {"submission_id": 4242, "submission_annotation_ids": [1]}
        db.commit()
    with ctx.session_factory() as db:
        job = _upsert_submission_job(db, 4242, project_id, {2})
        db.commit()
        assert job.status == "running"
        assert job.payload["submission_annotation_ids"] == [1]


def test_publish_regenerates_ready_canonical_asset_with_missing_files(media_ctx):
    ctx = media_ctx
    headers, reviewer, project, video, annotations = _published_setup(media_ctx)
    state = _publish_rejected_with_approved_subset(ctx, headers, reviewer, project, video)
    with ctx.session_factory() as db:
        first = db.query(Submission).one()
        first_id = first.id
        clip = db.query(Clip).one()
        assert clip.status == "ready"
        clip_id = clip.id
        clip_path = ctx.app.state.settings.clips_dir / clip.clip_path
        thumb_path = ctx.app.state.settings.thumbnails_dir / clip.thumbnail_path
    clip_path.unlink()
    thumb_path.unlink()

    _carry_and_publish_approved(ctx, headers, reviewer, project, video, annotations)

    with ctx.session_factory() as db:
        assert db.query(Clip).count() == 2
        regenerated = db.get(Clip, clip_id)
        assert regenerated.status == "ready"
        assert (ctx.app.state.settings.clips_dir / regenerated.clip_path).is_file()
        assert db.get(BackgroundJob, _owner_job(db, first_id).id).status == "succeeded"


def test_submission_render_failure_leaves_no_processing_clip(media_ctx):
    ctx = media_ctx
    from tests.test_project_export import _approved

    _approved(ctx)
    with ctx.session_factory() as db:
        job = db.query(BackgroundJob).filter(
            BackgroundJob.job_type == "media",
            BackgroundJob.payload["submission_id"].as_integer().is_not(None),
        ).one()
        clip = db.query(Clip).filter(Clip.submission_annotation_id.is_not(None)).one()
        annotation_id = clip.submission_annotation_id
        for stored, root in ((clip.clip_path, ctx.app.state.settings.clips_dir),
                             (clip.thumbnail_path, ctx.app.state.settings.thumbnails_dir)):
            if stored:
                (root / stored).unlink(missing_ok=True)
        clip.status, clip.clip_path, clip.thumbnail_path = "pending", None, None
        job.status, job.error, job.finished_at = "queued", None, None
        db.commit()
        job_id = job.id

    ctx.processor.fail_clips.add(annotation_id)
    ctx.app.state.media_worker._run_job(job_id)
    with ctx.session_factory() as db:
        assert db.get(BackgroundJob, job_id).status == "failed"
        assert db.query(Clip).filter(Clip.status == "processing").count() == 0
        assert db.query(Clip).one().status == "failed"
