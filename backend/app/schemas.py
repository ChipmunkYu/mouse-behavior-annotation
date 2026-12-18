"""Pydantic 请求/响应模型。"""
from __future__ import annotations

from datetime import datetime
import re
from typing import Annotated, Any, Literal, Optional

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationInfo, field_serializer, field_validator, model_validator


StrictBusinessInt = Annotated[int, Field(strict=True)]
StrictPositiveBusinessInt = Annotated[int, Field(strict=True, gt=0)]
StrictNonNegativeBusinessInt = Annotated[int, Field(strict=True, ge=0)]


def _json_number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Input must be a JSON number")
    return float(value)


FiniteJsonNumber = Annotated[
    float,
    BeforeValidator(_json_number),
    Field(strict=True, allow_inf_nan=False),
]
_ABSOLUTE_PATH = re.compile(
    r"(?<![\w.])(?:\\\\[^\\/'\";\r\n]+[\\/][^'\";\r\n]+|[A-Za-z]:[\\/][^'\";\r\n]+|/[^'\";\r\n]+)"
)


def _sanitize_public_value(value: Any) -> Any:
    """Redact absolute filesystem paths from otherwise useful public diagnostics."""
    if isinstance(value, str):
        return _ABSOLUTE_PATH.sub("[path]", value)
    if isinstance(value, dict):
        return {key: _sanitize_public_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_public_value(item) for item in value]
    return value


# ---------- 认证 ----------
class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    created_at: datetime


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class StreamTicketResponse(BaseModel):
    url: str
    expires_at: datetime


# ---------- 项目 ----------
class ProjectOut(BaseModel):
    id: int
    name: str
    description: Optional[str] = None
    status: str
    created_at: datetime
    role: Literal["owner", "admin", "member"]
    membership_id: int
    can_review: bool
    category_scheme_version: int = 0
    category_scheme_locked_at: Optional[datetime] = None
    category_scheme_locked_by: Optional[int] = None


class MembershipOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    user_id: int
    username: str
    role: Literal["owner", "admin", "member"]
    can_review: bool
    status: str
    created_at: datetime


class MembershipUpdate(BaseModel):
    role: Optional[Literal["admin", "member"]] = None
    can_review: Optional[bool] = None


class InviteOut(BaseModel):
    invite_code: str


class JoinProjectRequest(BaseModel):
    invite_code: str = Field(min_length=20, max_length=64)


class AssigneeDirectoryItem(BaseModel):
    membership_id: int
    username: str


class AssigneeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: int
    project_id: int
    user_id: int
    username: str
    role: Literal["owner", "admin", "member"]
    can_review: bool = Field(validation_alias="effective_can_review")
    status: str
    created_at: datetime


# ---------- 行为类别 ----------
class RoleDefinitionOut(BaseModel):
    key: str
    name: str
    min_count: int
    max_count: Optional[int] = None
    role_sort_order: int


class RoleDefinitionIn(BaseModel):
    key: Optional[str] = None
    name: str
    min_count: int
    max_count: Optional[int] = None
    role_sort_order: int


class CategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    group: str
    color: Optional[str] = None
    sort_order: int
    is_active: bool
    # v0.6：参与小鼠数量范围（max 为 None 表示无固定上限）
    mouse_count_min: int = 1
    mouse_count_max: Optional[int] = None
    participant_mode: Literal["unordered", "role_based"] = "unordered"
    role_definitions: list[RoleDefinitionOut] = []


class CategorySchemeCategoryIn(BaseModel):
    id: Optional[StrictBusinessInt] = None
    name: str = Field(min_length=1, max_length=64)
    group: str = Field(min_length=1, max_length=64)
    color: Optional[str] = Field(default=None, max_length=32)
    sort_order: int = Field(ge=0, strict=True)
    is_active: bool = True
    participant_mode: Literal["unordered", "role_based"] = "unordered"
    role_definitions: list[RoleDefinitionIn] = []
    mouse_count_min: Optional[StrictPositiveBusinessInt] = None
    mouse_count_max: Optional[StrictPositiveBusinessInt] = None


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: Optional[str] = None
    categories: list[CategorySchemeCategoryIn] = Field(min_length=1)

    @model_validator(mode="after")
    def require_category_colors(self) -> "ProjectCreate":
        if any(category.color is None or not category.color.strip() for category in self.categories):
            raise ValueError("Every category requires a non-blank color when creating a project")
        return self


class CategorySchemePut(BaseModel):
    expected_version: StrictNonNegativeBusinessInt
    categories: list[CategorySchemeCategoryIn]


class CategorySchemeLock(BaseModel):
    expected_version: StrictNonNegativeBusinessInt


class CategorySchemeOut(BaseModel):
    project_id: int
    category_scheme_version: int
    category_scheme_locked_at: Optional[datetime] = None
    category_scheme_locked_by: Optional[int] = None
    categories: list[CategoryOut]


class CategorySchemeAuditOut(BaseModel):
    id: int
    project_id: int
    actor_id: int
    action: Literal["replace", "lock"]
    scheme_version: int
    before_json: Optional[dict[str, Any]] = None
    after_json: dict[str, Any]
    scheme_hash: str
    created_at: datetime


# ---------- 视频 ----------
class DistanceCalibrationPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    x: FiniteJsonNumber
    y: FiniteJsonNumber


class DistanceCalibrationPut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    point_a: DistanceCalibrationPoint
    point_b: DistanceCalibrationPoint
    distance_cm: FiniteJsonNumber = Field(gt=0)


class DistanceCalibrationOut(DistanceCalibrationPut):
    cm_per_pixel: float


class SubmissionAnnotationSnapshotOut(BaseModel):
    id: int
    source_annotation_id: Optional[int] = None
    category_id: int
    category_name: str
    category_group: Optional[str] = None
    category_participant_mode: Literal["unordered", "role_based"] = "unordered"
    role_definitions: list[RoleDefinitionOut] = []
    participant_roles: dict[str, list[int]] = {}
    mouse_ids: list[int] = []
    start_time: float
    end_time: float
    start_frame: int
    end_frame: int
    confidence: str
    crop_region: Optional[dict[str, Any]] = None


class VideoCreate(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    duration: Optional[float] = Field(default=None, ge=0)
    fps: Optional[float] = Field(default=None, ge=0)
    width: Optional[int] = Field(default=None, ge=0)
    height: Optional[int] = Field(default=None, ge=0)
    status: Optional[str] = None
    assignee_membership_id: Optional[StrictPositiveBusinessInt] = None


class VideoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    filename: str
    source: Literal["manual", "heuristic"] = "manual"
    judgment_status: Optional[Literal["pending", "usable", "unusable"]] = None
    duration: Optional[float] = None
    fps: Optional[float] = None
    width: Optional[int] = None
    height: Optional[int] = None
    distance_calibration: Optional[DistanceCalibrationOut] = None
    playback_status: Literal["ready", "pending", "failed", "unavailable"]
    status: str
    # 审核工作流字段（新增；旧数据迁移后由 DB 默认值填充）
    workflow_status: str = "draft"
    annotation_revision: int = 1
    detection_import_revision: int = 0
    identity_revision: int = 0
    submitted_at: Optional[datetime] = None
    approved_at: Optional[datetime] = None
    approved_by: Optional[int] = None
    assignee_membership_id: Optional[int] = None
    assignee: Optional[AssigneeOut] = None
    created_at: datetime
    submission_annotations: list[SubmissionAnnotationSnapshotOut] = []

    @model_validator(mode="before")
    @classmethod
    def derive_playback_status(cls, value, info: ValidationInfo):
        """Accept only the status supplied by the authoritative endpoint resolver."""
        if isinstance(value, dict):
            data = dict(value)
        else:
            data = {
                name: item for name in cls.model_fields
                if (item := getattr(value, name, None)) is not None
            }
        supplied = (info.context or {}).get("playback_status")
        data["playback_status"] = supplied or data.get("playback_status", "unavailable")
        return data


class AssignmentBatchRequest(BaseModel):
    video_ids: list[StrictBusinessInt] = Field(min_length=1)
    assignee_membership_id: Optional[StrictPositiveBusinessInt] = None


class VideoClaimsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    video_ids: list[StrictPositiveBusinessInt] = Field(min_length=1, max_length=200)

    @field_validator("video_ids")
    @classmethod
    def video_ids_must_be_unique(cls, value: list[int]) -> list[int]:
        if len(value) != len(set(value)):
            raise ValueError("video_ids must be unique")
        return value


class VideoClaimsResponse(BaseModel):
    claimed_count: int
    videos: list[VideoOut]


class AssignmentStatsItem(BaseModel):
    assignee_membership_id: int
    username: str
    total: int
    draft: int
    submitted: int
    approved: int
    rejected: int


class AssignmentStatsOut(BaseModel):
    total: int
    draft: int
    submitted: int
    approved: int
    rejected: int
    unassigned: int
    claimable: int
    by_assignee: list[AssignmentStatsItem]


class BehaviorStatsItem(BaseModel):
    category_id: int
    category_name: str
    category_group: str
    approved: int
    pending: int
    rejected: int
    possible_total: int


class BehaviorStatsOut(BaseModel):
    items: list[BehaviorStatsItem]


# ---------- 标注 ----------
class AnnotationCreate(BaseModel):
    category_id: StrictBusinessInt
    # Compatibility inputs only; the service derives persisted times from frames and FPS.
    start_time: Optional[float] = Field(default=None, ge=0)
    end_time: Optional[float] = Field(default=None, ge=0)
    start_frame: int = Field(ge=0)
    end_frame: int = Field(ge=0)
    confidence: str = "certain"
    crop_region: Optional[dict[str, Any]] = None
    # v0.6：参与小鼠 ID + 修订号
    mouse_ids: Optional[list[StrictNonNegativeBusinessInt]] = None
    participant_roles: Optional[dict[str, Any]] = None
    detection_import_revision: Optional[int] = None
    identity_revision: Optional[int] = None
    # review_status 不作为有效输入：创建固定 pending；显式传入非 pending 值 → 422
    review_status: Optional[str] = None

    @field_validator("review_status")
    @classmethod
    def _reject_direct_review_status(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v != "pending":
            raise ValueError(
                "review_status cannot be set on create; annotations are created as 'pending'"
            )
        return v


class AnnotationUpdate(BaseModel):
    category_id: Optional[StrictBusinessInt] = None
    start_time: Optional[float] = Field(default=None, ge=0)
    end_time: Optional[float] = Field(default=None, ge=0)
    start_frame: Optional[int] = Field(default=None, ge=0)
    end_frame: Optional[int] = Field(default=None, ge=0)
    confidence: Optional[str] = None
    crop_region: Optional[dict[str, Any]] = None
    # v0.6：参与小鼠 ID + 修订号
    mouse_ids: Optional[list[StrictNonNegativeBusinessInt]] = None
    participant_roles: Optional[dict[str, Any]] = None
    detection_import_revision: Optional[int] = None
    identity_revision: Optional[int] = None
    # 禁止用户直接写 review_status：审核状态只能通过审核 API（review）流转
    review_status: Optional[str] = None

    @field_validator("review_status")
    @classmethod
    def _reject_direct_review_status(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            raise ValueError("review_status cannot be set directly; use the review API")
        return v


class AnnotationOut(BaseModel):
    id: int
    video_id: int
    annotator_id: int
    category_id: int
    start_time: float
    end_time: float
    start_frame: int
    end_frame: int
    confidence: str
    review_status: str
    crop_region: Optional[dict[str, Any]] = None
    # v0.6：参与小鼠 ID 与状态
    mouse_ids: list[int] = []
    participant_roles: dict[str, list[int]] = {}
    participant_status: Literal["valid", "needs_participants"] = "valid"
    mouse_id_status: Literal["valid", "needs_mouse_ids"] = "needs_mouse_ids"
    detection_import_revision: int = 0
    identity_revision: int = 0
    created_at: datetime
    updated_at: datetime
    # 便捷字段：标注者用户名 / 类别名
    annotator: Optional[str] = None
    category_name: Optional[str] = None


# ---------- 审核 ----------
class ReviewCreate(BaseModel):
    result: Literal["approved", "rejected", "unusable"]
    comment: Optional[str] = None
    expected_submission_id: int = Field(gt=0)
    expected_decision_revision: int = Field(ge=0)


class BehaviorDecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["pending", "approved", "rejected"]
    feedback: Optional[str] = None
    expected_decision_revision: int = Field(ge=0)

    @model_validator(mode="after")
    def rejected_requires_feedback(self):
        if self.status == "rejected" and not (self.feedback or "").strip():
            raise ValueError("rejected decision requires feedback")
        return self


class BehaviorReopenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Optional[str] = None


class ReviewSubmissionContextIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_submission_id: Optional[StrictPositiveBusinessInt] = None
    expected_decision_revision: Optional[StrictNonNegativeBusinessInt] = None
    expected_annotation_revision: Optional[StrictPositiveBusinessInt] = None
    base_detection_import_revision: Optional[StrictPositiveBusinessInt] = None
    base_identity_revision: Optional[StrictNonNegativeBusinessInt] = None


class JudgmentSelectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category_id: StrictPositiveBusinessInt
    mouse_ids: Optional[list[StrictNonNegativeBusinessInt]] = None
    participant_roles: dict[str, list[StrictNonNegativeBusinessInt]] = Field(default_factory=dict)


class JudgmentPut(ReviewSubmissionContextIn):
    start_frame: Optional[StrictNonNegativeBusinessInt] = None
    end_frame: Optional[StrictNonNegativeBusinessInt] = None
    judgment_status: Literal["usable", "unusable"]
    expected_annotation_revision: StrictPositiveBusinessInt
    base_detection_import_revision: StrictPositiveBusinessInt
    base_identity_revision: StrictNonNegativeBusinessInt
    expected_submission_id: Optional[StrictPositiveBusinessInt]
    expected_decision_revision: Optional[StrictNonNegativeBusinessInt]
    category_id: Optional[StrictPositiveBusinessInt] = None
    mouse_ids: Optional[list[StrictNonNegativeBusinessInt]] = None
    participant_roles: Optional[dict[str, list[StrictNonNegativeBusinessInt]]] = None

    @model_validator(mode="after")
    def selection_for_usable(self):
        frames = {"start_frame", "end_frame"}
        if frames & self.model_fields_set and (self.start_frame is None or self.end_frame is None):
            raise ValueError("Both frame endpoints are required")
        selection_fields = {"category_id", "mouse_ids", "participant_roles"} | frames
        if self.judgment_status == "unusable" and selection_fields & self.model_fields_set:
            raise ValueError("unusable does not accept a selection")
        if self.judgment_status == "usable" and self.category_id is None:
            raise ValueError("usable requires category_id")
        return self


class JudgmentSelectionOut(BaseModel):
    start_frame: int
    end_frame: int
    annotation_id: int
    category_id: int
    mouse_ids: list[int]
    participant_roles: dict[str, list[int]]


class JudgmentFrameRangeOut(BaseModel):
    start: int
    end: int


class JudgmentTimeRangeOut(BaseModel):
    start: float
    end: float


class JudgmentSuggestionOut(BaseModel):
    frame_count: int
    behavior: Optional[str] = None
    canonical_behavior: Optional[str] = None
    confidence: Optional[str] = None
    mouse_ids: Optional[list[int]] = None
    participants: Optional[list[Any]] = None
    actor_id: Optional[int] = None
    target_id: Optional[int] = None
    frame_range: JudgmentFrameRangeOut
    time_range: JudgmentTimeRangeOut


class JudgmentOut(BaseModel):
    video_id: int
    source: Literal["heuristic"] = "heuristic"
    workflow_status: str
    judgment_status: Literal["pending", "usable", "unusable"]
    annotation_revision: int
    detection_import_revision: int
    identity_revision: int
    input: JudgmentSuggestionOut
    selection: Optional[JudgmentSelectionOut] = None
    submission_id: Optional[int] = None
    decision_revision: int = 0


class BehaviorReviewDecisionOut(BaseModel):
    status: Literal["pending", "approved", "rejected"]
    feedback: Optional[str] = None
    decision_id: Optional[int] = None
    sequence: Optional[int] = None
    reviewer_id: Optional[int] = None
    reviewer: Optional[str] = None
    decided_at: Optional[datetime] = None
    origin: Optional[str] = None
    carried_from_decision_id: Optional[int] = None


class BehaviorReviewAnnotationOut(SubmissionAnnotationSnapshotOut):
    decision: BehaviorReviewDecisionOut


class BehaviorReviewCountsOut(BaseModel):
    pending: int
    approved: int
    rejected: int


class BehaviorReviewFeedbackItemOut(BaseModel):
    submission_annotation_id: int
    source_annotation_id: Optional[int] = None
    comparison: Literal["unchanged", "modified", "deleted", "reverted"]
    feedback: Optional[str] = None
    baseline: SubmissionAnnotationSnapshotOut
    current: Optional[AnnotationOut] = None
    reviewer: Optional[str] = None
    decided_at: Optional[datetime] = None
    # Per-snapshot "标记已修改" state; missing mark (old data) defaults to unmarked.
    marked: bool = False
    marked_at: Optional[datetime] = None


class BehaviorReviewStateOut(BaseModel):
    submission_id: Optional[int] = None
    # Owning attempt of ``feedback_items`` when it differs from ``submission_id``
    # (e.g. after a resubmission); mark feedback against this id.
    rejected_submission_id: Optional[int] = None
    attempt_no: Optional[int] = None
    submission_status: Optional[str] = None
    decision_revision: int = 0
    counts: BehaviorReviewCountsOut
    can_finalize_approval: bool
    annotations: list[BehaviorReviewAnnotationOut]
    feedback_items: list[BehaviorReviewFeedbackItemOut]
    locked_annotation_ids: list[int]
    can_reopen: bool


class ReviewOut(BaseModel):
    id: int
    project_id: int
    video_id: int
    reviewer_id: Optional[int] = None
    result: Literal["approved", "rejected", "unusable"]
    comment: Optional[str] = None
    annotation_revision: int
    detection_import_revision: int = 0
    identity_revision: int = 0
    created_at: datetime
    # 便捷字段：审核人用户名
    reviewer: Optional[str] = None
    submission_id: Optional[int] = None
    submission_annotations: list[SubmissionAnnotationSnapshotOut] = []


# ---------- 后台任务 / 媒体状态（批次 4） ----------
class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: Optional[int] = None
    job_type: Literal["media", "export", "cleanup", "display_proxy", "context_prewarm"]
    status: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    progress: int
    error: Optional[Literal["processing_failed"]] = None
    phase: Optional[Literal["queued", "building", "validating", "publishing", "cleanup", "completed", "failed", "cancelled"]] = None
    error_code: Optional[Literal["storage_insufficient", "processing_failed", "cleanup_incomplete"]] = None
    created_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None

    @model_validator(mode="before")
    @classmethod
    def normalize_error(cls, value):
        if isinstance(value, dict):
            data = dict(value)
        else:
            data = {name: getattr(value, name, None) for name in cls.model_fields}
        error = data.get("error")
        data["error_code"] = ("cleanup_incomplete" if str(error or "").startswith("Worker cleanup incomplete:") else
                              "storage_insufficient" if str(error or "").startswith("storage_insufficient:") else
                              "processing_failed" if error else None)
        payload = value.get("payload", {}) if isinstance(value, dict) else getattr(value, "payload", {})
        # Legacy jobs have no phase marker; do not invent a stage for their old progress.
        if data.get("job_type") == "export" and (payload or {}).get("preparation_version") == 1:
            status, progress = data.get("status"), data.get("progress") or 0
            data["phase"] = ({"queued": "queued", "succeeded": "completed", "failed": "failed",
                              "cancelled": "cancelled"}.get(status) or
                             ("cleanup" if progress >= 97 else "publishing" if progress >= 94 else
                              "validating" if progress >= 90 else "building"))
        data["error"] = "processing_failed" if error else None
        return data


class MediaStatusOut(BaseModel):
    video_id: int
    revision: int
    workflow_status: str
    total: int
    ready: int
    processing: int
    failed: int
    pending: int
    latest_job: Optional[JobOut] = None


class VideoPageItemOut(VideoOut):
    media_status: Optional[MediaStatusOut] = None


class VideoPageOut(BaseModel):
    items: list[VideoPageItemOut]
    total: int
    page: int
    page_size: int


# ---------- 跨视频片段库（批次 5） ----------
class ClipItem(BaseModel):
    """库中的一条审核通过标注及其不透明媒体资源键。"""

    item_key: str
    clip_id: Optional[int] = None
    annotation_id: int
    video_id: int
    source: Literal["manual", "heuristic"] = "manual"
    video_filename: str
    category_id: int
    category_name: str
    start_time: float
    end_time: float
    start_frame: int
    end_frame: int
    confidence: str
    media_status: Literal["pending", "processing", "ready", "failed", "stale"]
    annotator_name: Optional[str] = None
    review_status: str
    created_at: datetime
    category_group: Optional[str] = None
    category_participant_mode: Literal["unordered", "role_based"] = "unordered"
    role_definitions: list[RoleDefinitionOut] = []
    participant_roles: dict[str, list[int]] = {}
    mouse_ids: list[int] = []


class ClipPageOut(BaseModel):
    items: list[ClipItem]
    total: int
    pages: int


class ClipCategoryCount(BaseModel):
    """分类筛选 chip：类别 + 审核通过片段计数。"""

    category_id: int
    category_name: str
    count: int


# ---------- 全项目分类导出（批次 6） ----------
class ExportRequest(BaseModel):
    """指定 baseline_id 时仅支持单来源、全部类别增量。"""

    purpose: str = Field(min_length=1, max_length=500)
    baseline_id: StrictBusinessInt | None = Field(default=None, gt=0, le=2**63 - 1)
    category_ids: Optional[list[StrictBusinessInt]] = None
    source: Literal["manual", "heuristic", "all"] = "manual"

    @field_validator("purpose", mode="before")
    @classmethod
    def trim_purpose(cls, value):
        return value.strip() if isinstance(value, str) else value


class ExportBaselineRequest(BaseModel):
    job_id: StrictBusinessInt = Field(gt=0, le=2**63 - 1)


class ExportHistoryItem(BaseModel):
    id: int
    status: str
    created_at: datetime
    source: Literal["manual", "heuristic", "all"]
    purpose: str | None
    operator: str | None
    category_ids: list[int]
    clip_count: int
    baseline_id: int | None
    can_baseline: bool
    downloadable: bool
    all_categories: bool


class ExportHistoryOut(BaseModel):
    items: list[ExportHistoryItem]
    total: int
    official_baseline_id: int | None
    increment_count: int | None


class MissingClipOut(BaseModel):
    """状态接口中缺失（未 ready）片段的标注信息。"""

    annotation_id: int
    category_name: str
    video_filename: str


class ExportPreparationOut(BaseModel):
    state: Literal["empty", "pending", "preparing", "partial", "ready", "failed"] = "empty"
    total_count: int = 0
    ready_count: int = 0
    failed_count: int = 0
    deferred_count: int = 0


class ExportStatusOut(BaseModel):
    """导出状态：最近任务 + 可导出/已就绪/缺失计数与缺失明细。"""

    latest_job: Optional[JobOut] = None
    preparation: ExportPreparationOut = Field(default_factory=ExportPreparationOut)
    source: Literal["manual", "heuristic", "all"] = "manual"
    category_ids: Optional[list[int]] = None
    exportable_count: int
    ready_count: int
    missing_count: int
    missing_clips: list[MissingClipOut]


# ---------- 身份编辑（Phase 2） ----------

class IdentityEditCheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_annotation_revision: Optional[StrictPositiveBusinessInt] = None
    expected_submission_id: Optional[StrictPositiveBusinessInt] = None
    expected_decision_revision: Optional[StrictNonNegativeBusinessInt] = None
    operation: Literal["split", "merge"]
    track_ids: list[StrictNonNegativeBusinessInt] = Field(min_length=1)
    frame: Optional[StrictNonNegativeBusinessInt] = None
    base_identity_revision: StrictNonNegativeBusinessInt
    base_detection_import_revision: StrictPositiveBusinessInt


class IdentityEditCommitRequest(IdentityEditCheckRequest):
    confirmed_selection: Optional[JudgmentSelectionIn] = None


class IdentityEditRevertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_annotation_revision: Optional[StrictPositiveBusinessInt] = None
    expected_submission_id: Optional[StrictPositiveBusinessInt] = None
    expected_decision_revision: Optional[StrictNonNegativeBusinessInt] = None
    base_identity_revision: StrictNonNegativeBusinessInt
    base_detection_import_revision: StrictPositiveBusinessInt


# ---------- 检测抑制（Phase 2） ----------

class SuppressionCreateRequest(BaseModel):
    scope: Literal["corrected_track"]
    track_id: int
    base_identity_revision: int = Field(ge=0)
    base_detection_import_revision: int = Field(ge=1)


class SuppressionRevertRequest(BaseModel):
    base_identity_revision: int = Field(ge=0)
    base_detection_import_revision: int = Field(ge=1)


# ---------- 检测导入与身份修正（Phase 1A 占位，未接入任何路由） ----------
class VideoImportBatchOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source: Literal["manual", "heuristic"] = "manual"
    annotation_upload_state: str = "pending"
    project_id: int
    created_by: Optional[int] = None
    status: str
    validation_errors: Optional[Any] = None
    video_upload_state: str
    tracks_upload_state: str
    metadata_upload_state: str
    video_filename: Optional[str] = None
    created_video_id: Optional[int] = None
    created_at: datetime
    updated_at: datetime

    @field_serializer("validation_errors")
    def sanitize_validation_errors(self, value: Any) -> Any:
        return _sanitize_public_value(value)


class DetectionImportOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    video_id: int
    revision: int
    schema_version: str
    tracks_sha256: Optional[str] = None
    metadata_sha256: Optional[str] = None
    model: Optional[str] = Field(default=None, validation_alias="model_name")
    model_weights_sha256: Optional[str] = None
    tracker: Optional[str] = Field(default=None, validation_alias="tracker_name")
    tracker_params: Optional[dict[str, Any]] = None
    width: Optional[int] = None
    height: Optional[int] = None
    fps: Optional[float] = None
    frame_count: Optional[int] = None
    frame_range: Optional[dict[str, Any]] = None
    detection_count: Optional[int] = None
    status: str
    error: Optional[Literal["import_failed"]] = None
    active: bool
    created_by: Optional[int] = None
    created_at: datetime

    @model_validator(mode="before")
    @classmethod
    def normalize_error(cls, value):
        if isinstance(value, dict):
            data = dict(value)
        else:
            data = {name: getattr(value, name, None) for name in cls.model_fields}
        data["error"] = "import_failed" if data.get("error") else None
        return data


class RawDetectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    detection_import_id: int
    frame_index: int
    frame_detection_index: int
    raw_track_id: int
    box: Optional[dict[str, Any]] = None
    keypoints: Optional[list[Any]] = None
    confidence: Optional[float] = Field(default=None, validation_alias="detection_confidence")
    class_id: Optional[int] = None


class CorrectedTrackOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    detection_import_id: int
    display_track_id: int
    first_frame: Optional[int] = None
    last_frame: Optional[int] = None
    effective_detection_count: int
    created_identity_revision: int
    active: bool
    merged_into_id: Optional[int] = None


class CorrectedDetectionAssignmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    raw_detection_id: int
    corrected_track_id: int
    identity_revision: int


class IdentityEditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    video_id: int
    detection_import_id: int
    operation: str
    base_identity_revision: int
    result_identity_revision: int
    params: Optional[dict[str, Any]] = None
    affected_detections: Optional[list[Any]] = None
    affected_annotations: Optional[list[Any]] = None
    operator_id: Optional[int] = None
    created_at: datetime
    reverted_edit_id: Optional[int] = None


class DetectionSuppressionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    video_id: int
    detection_import_id: int
    base_identity_revision: int
    result_identity_revision: int
    scope: str
    operator_id: Optional[int] = None
    created_at: datetime
    reverted_suppression_id: Optional[int] = None


# ---------- 检测导入 Phase 1B 响应模型 ----------

class BatchStatusOut(BaseModel):
    """批次状态（含文件上传状态与已创建视频 ID）。"""
    id: int
    source: Literal["manual", "heuristic"] = "manual"
    annotation_upload_state: str = "pending"
    project_id: int
    created_by: Optional[int] = None
    status: str
    validation_errors: Optional[Any] = None
    video_upload_state: str
    tracks_upload_state: str
    metadata_upload_state: str
    video_filename: Optional[str] = None
    created_video_id: Optional[int] = None
    created_at: datetime
    updated_at: datetime

    @field_serializer("validation_errors")
    def sanitize_validation_errors(self, value: Any) -> Any:
        return _sanitize_public_value(value)


class VideoImportCompletionOut(BaseModel):
    batch_id: int
    source: Literal["manual", "heuristic"] = "manual"
    judgment_status: Optional[Literal["pending", "usable", "unusable"]] = None
    video_id: Optional[int] = None
    created_video_id: Optional[int] = None
    detection_import_id: Optional[int] = None
    revision: Optional[int] = None
    detection_count: Optional[int] = None
    status: Literal["ready", "video_only", "failed"]
    validation_errors: Optional[Any] = None
    message: str

    @field_serializer("validation_errors")
    def sanitize_validation_errors(self, value: Any) -> Any:
        return _sanitize_public_value(value)


class DetectionImportCurrentOut(BaseModel):
    """当前活动 DetectionImport 摘要。"""
    id: int
    revision: int
    schema_version: str
    model: Optional[str] = Field(default=None, validation_alias="model_name")
    tracker: Optional[str] = Field(default=None, validation_alias="tracker_name")
    frame_range: Optional[dict[str, Any]] = None
    detection_count: Optional[int] = None
    status: str
    fps: Optional[float] = None
    width: Optional[int] = None
    height: Optional[int] = None


class DetectionWithTrackOut(BaseModel):
    """detections 端点：带 display_track_id 与修订号的检测条目。"""
    detection_id: int
    frame_index: int
    raw_track_id: int
    display_track_id: int
    box_xyxy_px: Optional[list[int | float]] = None
    keypoints: Optional[list[Any]] = None
    confidence: Optional[float] = None
    import_revision: int
    identity_revision: int


class CorrectedTrackSummaryOut(BaseModel):
    """corrected-tracks 端点：轨迹摘要与当前帧可见性。"""
    display_track_id: int
    first_frame: Optional[int] = None
    last_frame: Optional[int] = None
    detection_count: int
    visible_in_current_frame: Optional[bool] = None


class DetectionsOut(BaseModel):
    detections: list[DetectionWithTrackOut]
    total: int


class CorrectedTracksOut(BaseModel):
    items: list[CorrectedTrackSummaryOut]
    total: int
    page: int
    page_size: int
    pages: int


class CorrectedTracksExportOut(BaseModel):
    tracks_corrected: list[str]
    manifest: dict[str, Any]


class TrackRoleConflictOut(BaseModel):
    annotation_id: int
    start_time: float
    end_time: float
    start_frame: int
    end_frame: int
    role_key: str
    role_name: Optional[str] = None
    track_id: int


class IdentityEditCheckOut(BaseModel):
    participant_confirmation_required: bool = False
    proposed_selection: Optional[dict[str, Any]] = None
    operation: Literal["split", "merge"]
    old_display_track_id: Optional[int] = None
    new_display_track_id: Optional[int] = None
    split_frame: Optional[int] = None
    detections_before: Optional[int] = None
    detections_after: Optional[int] = None
    retained_display_track_id: Optional[int] = None
    merged_display_track_ids: Optional[list[int]] = None
    affected_detection_count: Optional[int] = None
    conflict_frames: Optional[list[int]] = None
    message: Optional[str] = None
    conflicts: Optional[list[TrackRoleConflictOut]] = None


class IdentityEditResultOut(BaseModel):
    annotation_revision: Optional[int] = None
    selection: Optional[dict[str, Any]] = None
    submission_id: Optional[int] = None
    decision_revision: int = 0
    identity_revision: int
    edit_id: Optional[int] = None
    suppression_id: Optional[int] = None
    reverted_edit_id: Optional[int] = None
    old_display_track_id: Optional[int] = None
    new_display_track_id: Optional[int] = None
    retained_display_track_id: Optional[int] = None
    merged_display_track_ids: Optional[list[int]] = None
    affected_detection_count: Optional[int] = None
    affected_annotation_count: Optional[int] = None
    frozen_detection_count: Optional[int] = None
    freed_detection_count: Optional[int] = None
    affected_track_ids: Optional[list[int]] = None
    needs_mouse_ids_annotation_ids: Optional[list[int]] = None
    message: Optional[str] = None


class IdentityEditHistoryOut(BaseModel):
    id: int
    video_id: int
    detection_import_id: int
    operation: str
    base_identity_revision: int
    result_identity_revision: int
    params: Optional[dict[str, Any]] = None
    affected_detections: Optional[list[Any]] = None
    affected_annotations: Optional[list[Any]] = None
    operator_id: Optional[int] = None
    created_at: datetime
    reverted_edit_id: Optional[int] = None


class DetectionSuppressionSummaryOut(BaseModel):
    id: int
    scope: Literal["corrected_track"]
    result_identity_revision: int
    created_at: datetime
    frozen_detection_count: int


class DetectionImportReplacementPreviewOut(BaseModel):
    """检测替换确认前的结构化影响预览，不预测 role-based 最终状态。"""
    preview: Literal[True]
    message: str
    current_revision: int
    new_revision: int
    affected_annotations_count: int
    unordered_force_reselection_count: int
    role_based_revalidation_count: int
    detection_count: int
    unique_track_count: int


class DetectionImportReplacementConfirmedOut(BaseModel):
    """检测替换完成摘要；标注状态必须通过标注列表重新获取。"""
    preview: Literal[False] = False
    id: int
    video_id: int
    revision: int
    detection_count: int
    track_count: int
    status: str
    affected_annotations_count: int
    annotations_must_be_refetched: Literal[True]
    message: str


class PageOut(BaseModel):
    """通用分页包装。"""
    items: list[Any]
    total: int
    page: int
    page_size: int
    pages: int


class VideoImportBatchCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["manual", "heuristic"] = "manual"
