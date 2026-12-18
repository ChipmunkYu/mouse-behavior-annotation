/**
 * 后端接口封装（路由与 backend/app/routers/* 一一对应）。
 */
import { apiFetch, apiRaw, ApiError, handleUnauthorized, uploadFile, type UploadProgress } from "./client";
import { assertValidVideoStreamUrl } from "./streamUrl";
import type { components, paths } from "./generated/schema";
import type {
  Annotation,
  AnnotationCreateInput,
  AnnotationPatchInput,
  Category,
  ClipCategoryCount,
  ClipListParams,
  ClipListResponse,
  ExportEvent,
  ExportRequestInput,
  ExportStatus,
  IdentityEdit as IdentityEditRecord,
  Job,
  LoginResponse,
  MediaStatus,
  Project,
  ProjectCreateInput,
  Review,
  ReviewCreateInput,
  User,
  Video,
  VideoClaimsInput,
  VideoClaimsResponse,
  VideoCreateInput,
  CorrectedTracksExport,
  CorrectedTracksParams,
  CorrectedTracksResponse,
  DetectionImport,
  DetectionReplacementConfirmed,
  DetectionReplacementPreview,
  DetectionReplacementResponse,
  DetectionSuppression,
  DetectionsResponse,
  IdentityEditCheckRequest,
  IdentityEditCheckResponse,
  IdentityEditCommitRequest,
  IdentityEditResult,
  ImportFileRole,
  SuppressionCreateRequest,
  SuppressionResult,
  VideoImportBatch,
  VideoImportCompletion,
  AssignmentStats,
  BehaviorStats,
  Membership,
  MembershipUpdateInput,
  Invite,
  VideoListParams,
  VideoPage,
  AssigneeDirectoryItem,
  CategoryScheme, CategorySchemePut, CategorySchemeLock, CategorySchemeAudit,
  StreamTicket,
  BehaviorReviewState,
  BehaviorDecisionInput,
  ReviewReopenInput,
  ReviewSubmissionContext,
  DistanceCalibration,
  DistanceCalibrationInput,
  DataSource, SourceScope, Judgment, JudgmentInput, JudgmentVersions,
} from "./types";

type JsonContent<T> = T extends { content: { "application/json": infer Body } } ? Body : never;
type OperationResult<Operation> = Operation extends { responses: infer Responses }
  ? JsonContent<Responses[keyof Responses & (200 | 201 | 202)]>
  : never;
type OperationBody<Operation> = Operation extends { requestBody: { content: { "application/json": infer Body } } }
  ? Body
  : never;

/** 将手写 transport 的响应泛型绑定到 OpenAPI operation。 */
function apiOperation<Operation>(
  path: string,
  options?: RequestInit
): Promise<OperationResult<Operation>> {
  return apiFetch<OperationResult<Operation>>(path, options);
}

function operationJson<Operation>(body: OperationBody<Operation>): string {
  return JSON.stringify(body);
}

// ---------- 认证 ----------
export function login(username: string, password: string): Promise<LoginResponse> {
  return apiFetch<LoginResponse>("/auth/login", {
    method: "POST",
    body: JSON.stringify({ username, password }),
  });
}

// ---------- 项目 ----------
export function listProjects(signal?: AbortSignal): Promise<Project[]> {
  return apiFetch<Project[]>("/projects", { signal });
}

export function createProject(input: ProjectCreateInput): Promise<Project> {
  return apiFetch<Project>("/projects", {
    method: "POST",
    body: JSON.stringify(input),
  });
}

export function joinProject(invite_code: string): Promise<Membership> {
  return apiFetch<Membership>("/projects/join", { method: "POST", body: JSON.stringify({ invite_code }) });
}
export function listMembers(projectId: number | string): Promise<Membership[]> {
  return apiFetch<Membership[]>(`/projects/${projectId}/members`);
}
export function listAssignees(projectId: number | string, signal?: AbortSignal): Promise<AssigneeDirectoryItem[]> {
  return apiFetch<AssigneeDirectoryItem[]>(`/projects/${projectId}/assignees`, { signal });
}
export function updateMember(projectId: number | string, membershipId: number, input: MembershipUpdateInput): Promise<Membership> {
  return apiFetch<Membership>(`/projects/${projectId}/members/${membershipId}`, { method: "PATCH", body: JSON.stringify(input) });
}
export function removeMember(projectId: number | string, membershipId: number): Promise<void> {
  return apiFetch<void>(`/projects/${projectId}/members/${membershipId}`, { method: "DELETE" });
}
export function getProjectInvite(projectId: number | string): Promise<Invite> {
  return apiFetch<Invite>(`/projects/${projectId}/invite`);
}
export function resetProjectInvite(projectId: number | string): Promise<Invite> {
  return apiFetch<Invite>(`/projects/${projectId}/invite/reset`, { method: "POST" });
}

// ---------- 类别 ----------
export function listCategories(projectId: number | string): Promise<Category[]> {
  return apiFetch<Category[]>(`/projects/${projectId}/categories`);
}
export function getCategoryScheme(projectId: number | string): Promise<CategoryScheme> {
  return apiFetch<CategoryScheme>(`/projects/${projectId}/category-scheme`);
}
export function putCategoryScheme(projectId: number | string, input: CategorySchemePut): Promise<CategoryScheme> {
  return apiFetch<CategoryScheme>(`/projects/${projectId}/category-scheme`, { method: "PUT", body: JSON.stringify(input) });
}
export function lockCategoryScheme(projectId: number | string, input: CategorySchemeLock): Promise<CategoryScheme> {
  return apiFetch<CategoryScheme>(`/projects/${projectId}/category-scheme/lock`, { method: "POST", body: JSON.stringify(input) });
}
export function listCategorySchemeAudit(projectId: number | string): Promise<CategorySchemeAudit[]> {
  return apiFetch<CategorySchemeAudit[]>(`/projects/${projectId}/category-scheme/audit`);
}

// ---------- 视频 ----------
export function getVideo(projectId: number | string, videoId: number | string): Promise<Video> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}"]["get"]>(`/projects/${projectId}/videos/${videoId}`);
}

export function listVideos(projectId: number | string, params: VideoListParams = {}): Promise<Video[]> {
  const qs = new URLSearchParams();
  if (params.source) qs.set("source", params.source);
  if (params.view) qs.set("view", params.view);
  if (params.workflow_status) qs.set("workflow_status", params.workflow_status);
  if (params.assignee_membership_id != null) qs.set("assignee_membership_id", String(params.assignee_membership_id));
  return apiOperation<paths["/api/projects/{project_id}/videos"]["get"]>(`/projects/${projectId}/videos${qs.size ? `?${qs}` : ""}`);
}

export function listVideoPage(projectId: number | string, params: VideoListParams & { page: number; q?: string }, signal?: AbortSignal): Promise<VideoPage> {
  const qs = new URLSearchParams({ page: String(params.page), page_size: "50" });
  if (params.source) qs.set("source", params.source);
  if (params.view) qs.set("view", params.view);
  if (params.workflow_status) qs.set("workflow_status", params.workflow_status);
  if (params.assignee_membership_id != null) qs.set("assignee_membership_id", String(params.assignee_membership_id));
  if (params.q) qs.set("q", params.q);
  return apiFetch<VideoPage>(`/projects/${projectId}/videos/page?${qs}`, { signal });
}

/** 同步硬删除单个视频；成功时后端返回 204，所有权限与状态门禁以后端为准。 */
export function deleteVideo(projectId: number | string, videoId: number | string): Promise<void> {
  return apiFetch<void>(`/projects/${projectId}/videos/${videoId}`, { method: "DELETE" });
}

export async function putDistanceCalibration(
  projectId: number | string,
  videoId: number | string,
  input: DistanceCalibrationInput,
): Promise<DistanceCalibration> {
  const video = await apiFetch<Video>(`/projects/${projectId}/videos/${videoId}/distance-calibration`, {
    method: "PUT",
    body: JSON.stringify(input),
  });
  if (!video.distance_calibration) throw new Error("距离标定保存成功，但响应中缺少 distance_calibration");
  return video.distance_calibration;
}

export function deleteDistanceCalibration(projectId: number | string, videoId: number | string): Promise<Video> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/distance-calibration"]["delete"]>(`/projects/${projectId}/videos/${videoId}/distance-calibration`, { method: "DELETE" });
}

export function claimVideo(projectId: number | string, videoId: number): Promise<Video> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/claim"]["post"]>(`/projects/${projectId}/videos/${videoId}/claim`, { method: "POST" });
}
export function claimVideos(projectId: number | string, input: VideoClaimsInput): Promise<VideoClaimsResponse> {
  return apiOperation<paths["/api/projects/{project_id}/videos/claims"]["post"]>(`/projects/${projectId}/videos/claims`, { method: "POST", body: operationJson<paths["/api/projects/{project_id}/videos/claims"]["post"]>(input) });
}
export function releaseVideo(projectId: number | string, videoId: number): Promise<Video> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/release"]["post"]>(`/projects/${projectId}/videos/${videoId}/release`, { method: "POST" });
}
export function batchAssignVideos(projectId: number | string, video_ids: number[], assignee_membership_id: number | null): Promise<Video[]> {
  return apiOperation<paths["/api/projects/{project_id}/videos/assignments"]["post"]>(`/projects/${projectId}/videos/assignments`, { method: "POST", body: operationJson<paths["/api/projects/{project_id}/videos/assignments"]["post"]>({ video_ids, assignee_membership_id }) });
}
export function getAssignmentStats(projectId: number | string, signal?: AbortSignal): Promise<AssignmentStats> {
  // 响应同时包含 unassigned（全部未分配）与 claimable（未分配草稿）。
  return apiFetch<AssignmentStats>(`/projects/${projectId}/assignment-stats`, { signal });
}

export function getBehaviorStats(projectId: number | string): Promise<BehaviorStats> {
  // 行为级审核统计：每个类别一行，possible_total = approved + pending。
  return apiFetch<BehaviorStats>(`/projects/${projectId}/behavior-stats`);
}

export function createVideo(projectId: number | string, input: VideoCreateInput): Promise<Video> {
  return apiOperation<paths["/api/projects/{project_id}/videos"]["post"]>(`/projects/${projectId}/videos`, {
    method: "POST",
    body: operationJson<paths["/api/projects/{project_id}/videos"]["post"]>(input),
  });
}

/**
 * 上传视频文件：POST /api/projects/:projectId/videos/upload（multipart field "file"）。
 * - 201 返回 Video；不兼容格式时后端可能返回 status = "needs_transcode"
 * - 通过 signal 取消上传（xhr.abort），取消时以 AbortError 拒绝
 * - 507 磁盘不足等错误统一为 ApiError（带可读信息）
 */
export function uploadVideo(
  projectId: number | string,
  file: File,
  options: { onProgress?: (p: UploadProgress) => void; signal?: AbortSignal; assigneeMembershipId?: number | null }
): Promise<Video> {
  return uploadFile<OperationResult<paths["/api/projects/{project_id}/videos/upload"]["post"]>>(`/projects/${projectId}/videos/upload`, file, {
    field: "file",
    filename: file.name,
    onProgress: options.onProgress,
    signal: options.signal,
    fields: options.assigneeMembershipId != null ? { assignee_membership_id: String(options.assigneeMembershipId) } : undefined,
  });
}

// ---------- YOLO 三文件导入 ----------
export function createImportBatch(projectId: number | string, signal?: AbortSignal, source: DataSource = "manual"): Promise<VideoImportBatch> {
  return apiFetch<VideoImportBatch>(`/projects/${projectId}/video-import-batches`, { method: "POST", signal, body: JSON.stringify({ source }) });
}

export function uploadBatchFile(
  projectId: number | string,
  batchId: number,
  role: ImportFileRole,
  file: File,
  options: { onProgress?: (p: UploadProgress) => void; signal?: AbortSignal } = {}
): Promise<VideoImportBatch> {
  return uploadFile<OperationResult<paths["/api/projects/{project_id}/video-import-batches/{batch_id}/files/{role}"]["put"]>>(`/projects/${projectId}/video-import-batches/${batchId}/files/${role}`, file, {
    ...options, method: "PUT", field: "file", filename: file.name,
  });
}

export function completeImportBatch(projectId: number | string, batchId: number, assigneeMembershipId?: number | null, signal?: AbortSignal): Promise<VideoImportCompletion> {
  const qs = assigneeMembershipId != null ? `?assignee_membership_id=${assigneeMembershipId}` : "";
  return apiOperation<paths["/api/projects/{project_id}/video-import-batches/{batch_id}/complete"]["post"]>(`/projects/${projectId}/video-import-batches/${batchId}/complete${qs}`, { method: "POST", signal });
}

/** 取消未完成批次并删除服务端已接收的批次文件。 */
export function cancelImportBatch(projectId: number | string, batchId: number, signal?: AbortSignal): Promise<void> {
  return apiFetch<void>(`/projects/${projectId}/video-import-batches/${batchId}`, { method: "DELETE", signal });
}

export function getImportBatch(projectId: number | string, batchId: number, signal?: AbortSignal): Promise<VideoImportBatch> {
  return apiOperation<paths["/api/projects/{project_id}/video-import-batches/{batch_id}"]["get"]>(`/projects/${projectId}/video-import-batches/${batchId}`, { signal });
}

export function replaceDetectionImport(
  projectId: number | string, videoId: number | string, tracks: File, metadata: File, confirm: true
): Promise<DetectionReplacementConfirmed>;
export function replaceDetectionImport(
  projectId: number | string, videoId: number | string, tracks: File, metadata: File, confirm?: false
): Promise<DetectionReplacementPreview>;
export function replaceDetectionImport(
  projectId: number | string, videoId: number | string, tracks: File, metadata: File, confirm: boolean
): Promise<DetectionReplacementResponse>;
export function replaceDetectionImport(
  projectId: number | string, videoId: number | string, tracks: File, metadata: File, confirm = false
): Promise<DetectionReplacementResponse> {
  const form = new FormData();
  form.append("tracks_file", tracks, tracks.name);
  form.append("metadata_file", metadata, metadata.name);
  return apiRaw(`/projects/${projectId}/videos/${videoId}/detection-imports?confirm=${confirm}`, { method: "POST", body: form })
    .then(async (res): Promise<OperationResult<paths["/api/projects/{project_id}/videos/{video_id}/detection-imports"]["post"]>> => {
      if (!res.ok) throw new ApiError(res.status, (await res.json().catch(() => ({})) as { detail?: string }).detail ?? "替换检测数据失败");
      return await res.json() as OperationResult<paths["/api/projects/{project_id}/videos/{video_id}/detection-imports"]["post"]>;
    });
}

export function getCurrentDetectionImport(projectId: number | string, videoId: number | string): Promise<DetectionImport> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/detection-imports/current"]["get"]>(`/projects/${projectId}/videos/${videoId}/detection-imports/current`);
}

export function getDetections(projectId: number | string, videoId: number | string, startFrame: number, endFrame: number, signal?: AbortSignal): Promise<DetectionsResponse> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/detections"]["get"]>(`/projects/${projectId}/videos/${videoId}/detections?start_frame=${startFrame}&end_frame=${endFrame}`, { signal });
}

export function getCorrectedTracks(projectId: number | string, videoId: number | string, params: CorrectedTracksParams = {}, signal?: AbortSignal): Promise<CorrectedTracksResponse> {
  const qs = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => { if (value != null && value !== "") qs.set(key, String(value)); });
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/corrected-tracks"]["get"]>(`/projects/${projectId}/videos/${videoId}/corrected-tracks${qs.size ? `?${qs}` : ""}`, { signal });
}

export function checkIdentityEdit(projectId: number | string, videoId: number | string, input: IdentityEditCheckRequest): Promise<IdentityEditCheckResponse> {
  return apiFetch<IdentityEditCheckResponse>(`/projects/${projectId}/videos/${videoId}/identity-edits/check`, { method: "POST", body: operationJson<paths["/api/projects/{project_id}/videos/{video_id}/identity-edits/check"]["post"]>(input) });
}

export function commitIdentityEdit(projectId: number | string, videoId: number | string, input: IdentityEditCommitRequest): Promise<IdentityEditResult> {
  return apiFetch<IdentityEditResult>(`/projects/${projectId}/videos/${videoId}/identity-edits`, { method: "POST", body: operationJson<paths["/api/projects/{project_id}/videos/{video_id}/identity-edits"]["post"]>(input) });
}

export function revertIdentityEdit(projectId: number | string, videoId: number | string, editId: number, base: { base_identity_revision: number; base_detection_import_revision: number } & Partial<JudgmentVersions>): Promise<IdentityEditResult> {
  return apiFetch<IdentityEditResult>(`/projects/${projectId}/videos/${videoId}/identity-edits/${editId}/revert`, { method: "POST", body: operationJson<paths["/api/projects/{project_id}/videos/{video_id}/identity-edits/{edit_id}/revert"]["post"]>(base) });
}

export function getIdentityEditHistory(projectId: number | string, videoId: number | string, limit = 1): Promise<IdentityEditRecord[]> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/identity-edits/history"]["get"]>(`/projects/${projectId}/videos/${videoId}/identity-edits/history?limit=${limit}`);
}

export function createSuppression(projectId: number | string, videoId: number | string, input: SuppressionCreateRequest): Promise<SuppressionResult> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/detection-suppressions"]["post"]>(`/projects/${projectId}/videos/${videoId}/detection-suppressions`, { method: "POST", body: operationJson<paths["/api/projects/{project_id}/videos/{video_id}/detection-suppressions"]["post"]>(input) });
}

export function listDetectionSuppressions(projectId: number | string, videoId: number | string): Promise<DetectionSuppression[]> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/detection-suppressions"]["get"]>(`/projects/${projectId}/videos/${videoId}/detection-suppressions`);
}

export function revertSuppression(projectId: number | string, videoId: number | string, suppressionId: number, base: { base_identity_revision: number; base_detection_import_revision: number }): Promise<SuppressionResult> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/detection-suppressions/{suppression_id}/revert"]["post"]>(`/projects/${projectId}/videos/${videoId}/detection-suppressions/${suppressionId}/revert`, { method: "POST", body: operationJson<paths["/api/projects/{project_id}/videos/{video_id}/detection-suppressions/{suppression_id}/revert"]["post"]>(base) });
}

export function getCorrectedTracksExport(projectId: number | string, videoId: number | string): Promise<CorrectedTracksExport> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/detections/export"]["get"]>(`/projects/${projectId}/videos/${videoId}/detections/export`);
}

export interface VideoStreamBlob {
  blob: Blob;
  /** 响应声明的完整字节数；缺失或无效时为 null。 */
  contentLength: number | null;
}

export interface VideoStreamProgress {
  loaded: number;
  total: number | null;
}

/** 用一次带 Bearer 认证的完整 GET 下载媒体；object URL 由媒体控制器统一管理。 */
export async function fetchVideoStreamBlob(
  videoId: number | string,
  signal?: AbortSignal,
  onProgress?: (progress: VideoStreamProgress) => void,
): Promise<VideoStreamBlob> {
  const res = await apiRaw(`/videos/${videoId}/stream`, { credentials: "omit", signal });
  if (res.status === 401) {
    // 与 apiFetch 一致：清除登录态并广播登出，避免 blob 请求 401 后界面仍停留在标注页
    handleUnauthorized();
    throw new ApiError(401, "登录已过期，请重新登录");
  }
  if (!res.ok) {
    let detail: unknown;
    try {
      const body = await res.json() as { detail?: unknown };
      detail = body.detail;
    } catch {
      // 非 JSON 错误响应按状态码分类。
    }
    throw new ApiError(res.status, `视频流不可用（HTTP ${res.status}）`, detail);
  }
  const rawLength = res.headers.get("Content-Length");
  const parsedLength = rawLength == null ? NaN : Number(rawLength);
  const contentLength = Number.isSafeInteger(parsedLength) && parsedLength >= 0 ? parsedLength : null;
  onProgress?.({ loaded: 0, total: contentLength });

  let blob: Blob;
  if (res.body) {
    const reader = res.body.getReader();
    const chunks: Uint8Array[] = [];
    let loaded = 0;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!value) continue;
      chunks.push(value);
      loaded += value.byteLength;
      onProgress?.({ loaded, total: contentLength });
    }
    blob = new Blob(chunks, { type: res.headers.get("Content-Type") ?? "" });
  } else {
    blob = await res.blob();
    onProgress?.({ loaded: blob.size, total: contentLength });
  }
  if (blob.size === 0) {
    throw new ApiError(404, "视频文件为空");
  }
  if (contentLength !== null && blob.size !== contentLength) {
    throw new ApiError(502, "视频下载不完整，请重试");
  }
  return { blob, contentLength };
}

/** 获取供原生 <video> 使用的短期同源地址；响应仅暴露白名单字段。 */
export async function fetchVideoStreamTicket(
  videoId: number | string,
  signal?: AbortSignal
): Promise<StreamTicket> {
  try {
    // Reject non-canonical IDs before they can be interpolated into a request path.
    assertValidVideoStreamUrl(videoId, `/api/videos/${videoId}/stream`);
    const data = await apiFetch<unknown>(`/videos/${videoId}/stream-ticket`, {
      method: "POST",
      credentials: "same-origin",
      signal,
    });
    if (!data || typeof data !== "object") throw new ApiError(502, "媒体地址响应无效，请重试");
    const { url, expires_at } = data as Record<string, unknown>;
    if (typeof url !== "string" || typeof expires_at !== "string") {
      throw new ApiError(502, "媒体地址响应无效，请重试");
    }
    assertValidVideoStreamUrl(videoId, url);
    return { url, expires_at };
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    const status = error instanceof ApiError ? error.status : 0;
    throw new ApiError(status, "无法准备视频播放，请稍后重试");
  }
}

// ---------- 标注 ----------
export function getJudgment(projectId: number | string, videoId: number | string): Promise<Judgment> {
  return apiFetch<Judgment>(`/projects/${projectId}/videos/${videoId}/judgment`);
}

export function putJudgment(projectId: number | string, videoId: number | string, input: JudgmentInput): Promise<Judgment> {
  return apiFetch<Judgment>(`/projects/${projectId}/videos/${videoId}/judgment`, { method: "PUT", body: JSON.stringify(input) });
}

export function withdrawVideo(projectId: number | string, videoId: number | string, context: Pick<JudgmentVersions, "expected_submission_id" | "expected_decision_revision">): Promise<Video> {
  return apiFetch<Video>(`/projects/${projectId}/videos/${videoId}/withdraw`, { method: "POST", body: JSON.stringify(context) });
}
export function listAnnotations(
  projectId: number | string,
  videoId: number | string
): Promise<Annotation[]> {
  return apiFetch<Annotation[]>(`/projects/${projectId}/videos/${videoId}/annotations`);
}

export function createAnnotation(
  projectId: number | string,
  videoId: number | string,
  input: AnnotationCreateInput
): Promise<Annotation> {
  return apiFetch<Annotation>(`/projects/${projectId}/videos/${videoId}/annotations`, {
    method: "POST",
    body: JSON.stringify(input),
  });
}

export function updateAnnotation(
  projectId: number | string,
  videoId: number | string,
  annotationId: number,
  patch: AnnotationPatchInput
): Promise<Annotation> {
  return apiFetch<Annotation>(
    `/projects/${projectId}/videos/${videoId}/annotations/${annotationId}`,
    {
      method: "PATCH",
      body: JSON.stringify(patch),
    }
  );
}

export function deleteAnnotation(
  projectId: number | string,
  videoId: number | string,
  annotationId: number
): Promise<void> {
  return apiFetch<void>(
    `/projects/${projectId}/videos/${videoId}/annotations/${annotationId}`,
    { method: "DELETE" }
  );
}

export function exportAnnotations(
  projectId: number | string,
  videoId: number | string
): Promise<ExportEvent[]> {
  return apiFetch<ExportEvent[]>(`/projects/${projectId}/videos/${videoId}/annotations/export`);
}

// ---------- 审核工作流 ----------

/**
 * 提交视频审核：POST /api/projects/:pid/videos/:vid/submit。
 * 要求至少有标注；成功返回更新后的 Video（workflow_status = "submitted"）。
 */
export function submitVideoForReview(
  projectId: number | string,
  videoId: number | string,
  context?: Partial<ReviewSubmissionContext>,
): Promise<Video> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/submit"]["post"]>(`/projects/${projectId}/videos/${videoId}/submit`, {
    method: "POST",
    body: JSON.stringify(context ?? {}),
  });
}

/** 审核队列：GET /api/projects/:pid/reviews/queue -> Video[]（仅待审核视频）。 */
export function listReviewQueue(projectId: number | string): Promise<Video[]> {
  return apiOperation<paths["/api/projects/{project_id}/reviews/queue"]["get"]>(`/projects/${projectId}/reviews/queue`);
}

/** 视频审核历史：GET /api/projects/:pid/videos/:vid/reviews -> Review[]。 */
export function listVideoReviews(
  projectId: number | string,
  videoId: number | string
): Promise<Review[]> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/reviews"]["get"]>(`/projects/${projectId}/videos/${videoId}/reviews`);
}

/** 提交审核结论：POST /api/projects/:pid/videos/:vid/review -> Review。 */
export function createVideoReview(
  projectId: number | string,
  videoId: number | string,
  input: ReviewCreateInput
): Promise<Review> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/review"]["post"]>(`/projects/${projectId}/videos/${videoId}/review`, {
    method: "POST",
    body: operationJson<paths["/api/projects/{project_id}/videos/{video_id}/review"]["post"]>(input),
  });
}

export function getBehaviorReviewState(projectId: number | string, videoId: number | string): Promise<BehaviorReviewState> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/review-state"]["get"]>(`/projects/${projectId}/videos/${videoId}/review-state`);
}

export function putBehaviorDecision(projectId: number | string, videoId: number | string, submissionId: number, snapshotId: number, input: BehaviorDecisionInput): Promise<BehaviorReviewState> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/submissions/{submission_id}/annotations/{snapshot_id}/decision"]["put"]>(`/projects/${projectId}/videos/${videoId}/submissions/${submissionId}/annotations/${snapshotId}/decision`, { method: "PUT", body: operationJson<paths["/api/projects/{project_id}/videos/{video_id}/submissions/{submission_id}/annotations/{snapshot_id}/decision"]["put"]>(input) });
}

export function reopenBehaviorReview(projectId: number | string, videoId: number | string, submissionId: number, input: ReviewReopenInput): Promise<BehaviorReviewState> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/submissions/{submission_id}/reopen"]["post"]>(`/projects/${projectId}/videos/${videoId}/submissions/${submissionId}/reopen`, { method: "POST", body: operationJson<paths["/api/projects/{project_id}/videos/{video_id}/submissions/{submission_id}/reopen"]["post"]>(input) });
}

/**
 * 幂等标记某条被拒反馈为「已修改」：PUT .../feedback-mark -> BehaviorReviewState。
 * `submissionId` 必须是该 feedback item 的归属提交，即 `review-state.rejected_submission_id`
 * （重新提交后它与 `submission_id` 不同）。
 */
export function markFeedbackModified(projectId: number | string, videoId: number | string, submissionId: number, submissionAnnotationId: number): Promise<BehaviorReviewState> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/submissions/{submission_id}/annotations/{snapshot_id}/feedback-mark"]["put"]>(`/projects/${projectId}/videos/${videoId}/submissions/${submissionId}/annotations/${submissionAnnotationId}/feedback-mark`, { method: "PUT" });
}

// ---------- 媒体（片段）生成（批次 4） ----------

/**
 * 媒体（片段）生成状态汇总：
 * GET /api/projects/:pid/videos/:vid/media-status -> MediaStatus。
 * 仅 approved 视频有实际统计；非 approved 仅返回工作流信息。
 */
export function getMediaStatus(
  projectId: number | string,
  videoId: number | string
): Promise<MediaStatus> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/media-status"]["get"]>(`/projects/${projectId}/videos/${videoId}/media-status`);
}

/** 触发片段生成：POST /api/projects/:pid/videos/:vid/media/generate -> Job。 */
export function generateMedia(
  projectId: number | string,
  videoId: number | string
): Promise<Job> {
  return apiOperation<paths["/api/projects/{project_id}/videos/{video_id}/media/generate"]["post"]>(`/projects/${projectId}/videos/${videoId}/media/generate`, {
    method: "POST",
  });
}

/** 查询后台任务：GET /api/projects/:pid/jobs/:jobId -> Job。 */
export function getJob(projectId: number | string, jobId: number | string): Promise<Job> {
  return apiOperation<paths["/api/projects/{project_id}/jobs/{job_id}"]["get"]>(`/projects/${projectId}/jobs/${jobId}`);
}

// ---------- 片段库（批次 5） ----------

/**
 * 片段列表（分页 + 类别/视频筛选 + 关键词搜索）：
 * GET /api/projects/:pid/clips?category_id=&video_id=&search=&page=&page_size= -> ClipListResponse。
 * 仅发送已声明的查询参数，过滤参数与分页全部类型化（ClipListParams）。
 * 注：片段库只含审核通过（review_status=approved）的标注；search 由服务端匹配类别名/视频文件名。
 */
export function listClips(projectId: number | string, params: ClipListParams): Promise<ClipListResponse> {
  const qs = new URLSearchParams();
  if (params.source) qs.set("source", params.source);
  if (params.category_id != null) qs.set("category_id", String(params.category_id));
  if (params.video_id != null) qs.set("video_id", String(params.video_id));
  if (params.search && params.search.trim().length > 0) qs.set("search", params.search.trim());
  qs.set("page", String(params.page));
  qs.set("page_size", String(params.page_size));
  return apiOperation<paths["/api/projects/{project_id}/clips"]["get"]>(`/projects/${projectId}/clips?${qs.toString()}`);
}

/** 片段类别计数：GET /api/projects/:pid/clips/categories -> ClipCategoryCount[]。 */
export function listClipCategories(projectId: number | string, source: SourceScope = "all"): Promise<ClipCategoryCount[]> {
  return apiFetch<ClipCategoryCount[]>(`/projects/${projectId}/clips/categories?source=${source}`);
}

/** 通过不透明 Clip ID 获取缩略图；前端不接收或拼接服务端文件名。 */
export async function fetchClipThumbnailUrl(
  projectId: paths["/api/projects/{project_id}/clips/{clip_id}/thumbnail"]["get"]["parameters"]["path"]["project_id"],
  clipId: paths["/api/projects/{project_id}/clips/{clip_id}/thumbnail"]["get"]["parameters"]["path"]["clip_id"]
): Promise<string | null> {
  try {
    const res = await apiRaw(`/projects/${projectId}/clips/${clipId}/thumbnail`);
    if (res.status === 401) {
      handleUnauthorized();
      return null;
    }
    if (!res.ok) return null;
    const blob = await res.blob();
    if (blob.size === 0) return null;
    return URL.createObjectURL(blob);
  } catch {
    return null;
  }
}

export type { User, StreamTicket };

// ---------- 导出（批次 6） ----------

/**
 * 发起导出任务：POST /api/projects/:pid/export -> Job。
 * body 传 ExportRequestInput（category_ids 为空 / 缺省 = 导出全部类别）。
 * 409 表示上一个导出仍在进行中，由调用方提示「上一个导出仍在进行中」。
 */
export function createExport(
  projectId: number | string,
  input: ExportRequestInput
): Promise<Job> {
  return apiOperation<paths["/api/projects/{project_id}/export"]["post"]>(`/projects/${projectId}/export`, {
    method: "POST",
    body: JSON.stringify({ ...input, purpose: input.purpose.trim(), source: input.source ?? "manual", category_ids: input.category_ids ?? [] }),
  });
}

/**
 * 导出状态汇总：GET /api/projects/:pid/export/status -> ExportStatus。
 * 含最近任务（latest_job）与可导出 / 就绪 / 缺失计数，导出中按任务状态轮询本接口。
 */
export type ExportPreparation = components["schemas"]["ExportPreparationOut"];
export type ExportJob = Job;
export type PreparedExportStatus = ExportStatus;

export function getExportStatus(projectId: number | string, source: SourceScope = "manual"): Promise<PreparedExportStatus> {
  return apiFetch<PreparedExportStatus>(`/projects/${projectId}/export/status?source=${source}`);
}

export type ExportHistoryItem = Pick<Job, "id" | "status" | "created_at"> & {
  source: SourceScope; purpose: string | null; operator: string | null;
  category_ids: number[]; clip_count: number; baseline_id: number | null;
  can_baseline: boolean; downloadable: boolean; all_categories: boolean;
};
export type ExportHistory = {
  items: ExportHistoryItem[]; total: number;
  official_baseline_id: number | null; increment_count: number | null;
};

export const HISTORY_LIMIT = 20;
export function getExportHistory(pid: number, source: SourceScope, offset = 0, baselineId?: number) {
  const query = new URLSearchParams({ source, offset: String(offset), limit: String(HISTORY_LIMIT) });
  if (baselineId != null) query.set("baseline_id", String(baselineId));
  return apiFetch<ExportHistory>(`/projects/${pid}/export/history?${query}`);
}

export async function setExportBaseline(pid: number, jobId: number) {
  const res = await apiRaw(`/projects/${pid}/export/baseline`, {
    method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ job_id: jobId }),
  });
  if (res.status === 401) handleUnauthorized();
  if (!res.ok) throw new ApiError(res.status, "设置正式基线失败");
}

/** 从 Content-Disposition 解析文件名（优先 RFC 5987 filename*，其次 filename=）。 */
function parseContentDisposition(value: string | null): string | null {
  if (!value) return null;
  const star = /filename\*=UTF-8''([^;]+)/i.exec(value);
  if (star) {
    try {
      return decodeURIComponent(star[1]);
    } catch {
      // 解码失败回退到普通 filename
    }
  }
  const plain = /filename="?([^";]+)"?/i.exec(value);
  return plain ? plain[1] : null;
}

/**
 * 导出包下载：GET /api/projects/:pid/export/download -> blob ZIP。
 * ZIP 需要 Bearer 认证，与视频流同理用带 token 的请求拉取 blob 并生成 object URL；
 * 文件名以后端 Content-Disposition 为准，缺失时回退到默认名（供下载提示）。
 */
export async function fetchExportDownload(
  projectId: number | string, source: SourceScope = "manual", jobId?: number
): Promise<{ blob: Blob; filename: string }> {
  const path = jobId == null ? `download?source=${source}` : `history/${jobId}/download`;
  const res = await apiRaw(`/projects/${projectId}/export/${path}`);
  if (res.status === 401) {
    // 与 apiFetch 一致：清除登录态并广播登出，避免 blob 请求 401 后界面停留
    handleUnauthorized();
    throw new ApiError(401, "登录已过期，请重新登录");
  }
  if (!res.ok) {
    let detail = `导出包下载失败（HTTP ${res.status}）`;
    try {
      const data: unknown = await res.json();
      const d = data && typeof data === "object" ? (data as { detail?: unknown }).detail : null;
      if (typeof d === "string" && d.length > 0) detail = d;
    } catch {
      // 响应体不是 JSON，保留默认错误信息
    }
    throw new ApiError(res.status, detail);
  }
  const blob = await res.blob();
  if (blob.size === 0) {
    throw new ApiError(404, "导出包文件为空或已过期，请重新发起导出");
  }
  const filename =
    parseContentDisposition(res.headers.get("Content-Disposition")) ??
    `project-${projectId}-export.zip`;
  return { blob, filename };
}
