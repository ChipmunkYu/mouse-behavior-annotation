import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type MouseEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { batchAssignVideos, claimVideo, claimVideos, createVideo, deleteVideo, getAssignmentStats, listAssignees, listProjects, listVideoPage, releaseVideo } from "../api";
import type { AssigneeDirectoryItem, AssignmentStats, Project, SourceScope, Video, VideoPageItem, VideoView } from "../api/types";
import { ROLE_LABELS } from "../api/types";
import { useConfirm } from "../components/ConfirmDialog";
import { Card, EmptyState, ErrorBox, Loading, StatusBadge, WorkflowBadge } from "../components/ui";
import VideoUploadPanel from "../components/VideoUploadPanel";
import { MediaStatusSummary } from "../components/MediaStatusPanel";
import VideoPreviewDialog from "../components/VideoPreviewDialog";
import { ApiError, operationalErrorDetail } from "../api/client";
import { useVideoMarqueeSelection } from "../hooks/useVideoMarqueeSelection";
import { formatDate, formatDuration } from "../utils/format";
import { useProjectUploadVersion } from "../upload/UploadManagerContext";
import { canPlayVideo, playbackStatusLabel } from "../api/mediaCapabilities";

const VIEWS: { key: VideoView; label: string; hint: string }[] = [
  { key: "mine", label: "我的任务", hint: "由你负责的视频" },
  { key: "unassigned", label: "待领取", hint: "尚无负责人的视频" },
  { key: "all", label: "全部", hint: "项目内全部视频" },
];
const EMPTY_VIDEOS: VideoPageItem[] = [];
const PAGE_SIZE = 50;

interface VideoFormState {
  filename: string;
  duration: string;
  fps: string;
  width: string;
  height: string;
  status: string;
}

const EMPTY_FORM: VideoFormState = {
  filename: "",
  duration: "",
  fps: "",
  width: "",
  height: "",
  status: "",
};

export function actionError(err: unknown): string {
  const code = operationalErrorDetail(err)?.code;
  if (code === "video_release_not_allowed") return "只有当前负责人可以释放草稿视频，列表已刷新。";
  if (code === "video_assignment_conflict") return "批量改派发生冲突：部分视频已被删除、移出项目或进入待审核/已通过状态。列表已刷新，请重新选择。";
  const text = err instanceof Error ? err.message : "操作失败";
  return text;
}

interface BatchDeleteOutcome {
  deleted: number;
  alreadyMissing: number;
  skipped: number;
  failures: Array<{ filename: string; message: string }>;
}

export function deleteError(err: unknown): string {
  if (!(err instanceof ApiError)) return err instanceof Error ? `删除失败：${err.message}` : "删除失败，请稍后重试。";
  const code = operationalErrorDetail(err)?.code;
  if (code === "video_delete_related_job_conflict") return "无法删除：关联任务仍在排队或运行。系统没有取消任务，请联系管理员处理后再重试。";
  if (code === "video_delete_workflow_conflict") return "无法删除：视频状态已经变化。请刷新列表；只有草稿或已退回视频可以删除。";
  if (code === "video_delete_cleanup_incomplete") return "删除过程未完整结束，业务记录可能已经移除。请勿反复重试，并联系管理员完成残留清理。";
  const message = err.message;
  if (err.status === 409) {
    if (/queued|running|active job|unknown job|关联任务|排队|运行中|任务状态/i.test(message)) {
      return "无法删除：关联任务仍在排队或运行。系统没有取消任务，请联系管理员处理后再重试。";
    }
    if (/workflow|submitted|approved|工作流|待审核|审核通过|only.*draft|draft.*rejected/i.test(message)) {
      return "无法删除：视频状态已经变化。请刷新列表；只有草稿或已退回视频可以删除。";
    }
    return "服务器暂时拒绝删除，视频可能正在被其他操作占用。请刷新后重试；若持续出现，请联系管理员。";
  }
  if (err.status === 403) return "你当前无权删除此视频。请确认仍是该项目的所有者或管理员。";
  if (err.status === 404) return "该视频已不存在，列表将刷新。";
  if (err.status >= 500 && /已删除|残留|恢复|cleanup|recovery/i.test(message)) {
    return "删除过程未完整结束，业务记录可能已经移除。请勿反复重试，并联系管理员完成残留清理。";
  }
  if (err.status >= 500) return "服务器未能完成删除。该视频会保留在选择中，请稍后重试；若持续失败，请联系管理员。";
  return `无法删除：${message}`;
}

export default function VideosPage() {
  const pid = Number(useParams<{ projectId: string }>().projectId);
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const [project, setProject] = useState<Project | null>(null);
  const [assignees, setAssignees] = useState<AssigneeDirectoryItem[]>([]);
  const [stats, setStats] = useState<AssignmentStats | null>(null);
  const [videos, setVideos] = useState<VideoPageItem[] | null>(null);
  const view: VideoView = VIEWS.some((item) => item.key === searchParams.get("view")) ? searchParams.get("view") as VideoView : "mine";
  const workflow = searchParams.get("workflow") ?? "";
  const source: SourceScope = ["manual", "heuristic"].includes(searchParams.get("source") ?? "") ? searchParams.get("source") as SourceScope : "all";
  const assigneeFilter = searchParams.get("assignee") ?? "";
  const searchQuery = searchParams.get("q") ?? "";
  const rawPage = Number(searchParams.get("page") ?? 1);
  const page = Number.isInteger(rawPage) && rawPage >= 1 && rawPage <= 1000000 ? rawPage : 1;
  const [query, setQuery] = useState(searchQuery);
  const [loadedKey, setLoadedKey] = useState("");
  const [total, setTotal] = useState<number | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [metadataError, setMetadataError] = useState<string | null>(null);
  const requestKey = JSON.stringify([pid, view, source, workflow, assigneeFilter, searchQuery, page]);
  const visibleVideos = loadedKey === requestKey && query.trim() === searchQuery ? videos : null;
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [batchSelectionSize, setBatchSelectionSize] = useState(10);
  const [batchAssignee, setBatchAssignee] = useState("");
  const [busy, setBusy] = useState(false);
  const [actionId, setActionId] = useState<number | null>(null);
  const [batchDeleting, setBatchDeleting] = useState(false);
  const [batchDeleteOutcome, setBatchDeleteOutcome] = useState<BatchDeleteOutcome | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [selectionAnnouncement, setSelectionAnnouncement] = useState("");
  const [uploadOpen, setUploadOpen] = useState(false);
  const [previewVideo, setPreviewVideo] = useState<Video | null>(null);
  // 开发用 Mock 元数据表单（折叠区，不参与真实上传）
  const [devOpen, setDevOpen] = useState(false);
  const [form, setForm] = useState<VideoFormState>(EMPTY_FORM);
  const [formError, setFormError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [confirmDialog, confirm] = useConfirm();
  const uploadSuccessVersion = useProjectUploadVersion(pid);
  const uploadSuccessVersionRef = useRef(uploadSuccessVersion);
  const loadGeneration = useRef(0);
  const latestLoad = useRef<() => Promise<Video[]>>(async () => []);
  const listAbort = useRef<AbortController | null>(null);
  const metadataAbort = useRef<AbortController | null>(null);
  const metadataProject = useRef(pid);
  metadataProject.current = pid;
  const marqueeOwner = useRef<ReturnType<typeof useVideoMarqueeSelection> | null>(null);
  const selectAllRef = useRef<HTMLInputElement>(null);
  const noticeRef = useRef<HTMLDivElement>(null);
  const batchDeleteResultRef = useRef<HTMLDivElement>(null);
  const membershipActive = Boolean(project && assignees.some((member) => member.membership_id === project.membership_id));
  const canManage = membershipActive && (project?.role === "owner" || project?.role === "admin");
  const canSelect = Boolean(project && (canManage || view === "unassigned"));
  const memberClaimMode = Boolean(project?.role === "member" && view === "unassigned");
  const selectionLocked = busy || batchDeleting || actionId !== null || visibleVideos === null || listError !== null;

  const changeListParams = useCallback((patch: Record<string, string | null>, replace = false) => {
    listAbort.current?.abort();
    setSearchParams((old) => {
      const next = new URLSearchParams(old);
      next.set("page", "1");
      Object.entries(patch).forEach(([key, value]) => value ? next.set(key, value) : next.delete(key));
      return next;
    }, { replace });
  }, [setSearchParams]);
  const setView = (value: VideoView) => changeListParams({ view: value,
    ...(value === "unassigned" ? { workflow: null } : {}), ...(value !== "all" ? { assignee: null } : {}) });
  const setWorkflow = (value: string) => changeListParams({ workflow: value || null });
  const setSource = (value: SourceScope) => changeListParams({ source: value });
  const setAssigneeFilter = (value: string) => changeListParams({ assignee: value || null });
  const setPage = (value: number) => changeListParams({ page: String(value) });

  useEffect(() => { setQuery(searchQuery); }, [searchQuery]);
  useEffect(() => {
    if (query.trim() === searchQuery) return;
    const timer = window.setTimeout(() => changeListParams({ q: query.trim() || null }, true), 300);
    return () => window.clearTimeout(timer);
  }, [query, searchQuery, changeListParams]);

  const refreshMetadata = useCallback(async () => {
    metadataAbort.current?.abort();
    const controller = new AbortController();
    metadataAbort.current = controller;
    try {
      const [projects, assigneeRows, assignmentStats] = await Promise.all([
        listProjects(controller.signal), listAssignees(pid, controller.signal), getAssignmentStats(pid, controller.signal),
      ]);
      if (controller.signal.aborted) return;
      setProject(projects.find((p) => p.id === pid) ?? null);
      setAssignees(assigneeRows); setStats(assignmentStats); setMetadataError(null);
    } catch (err) {
      if (!controller.signal.aborted) setMetadataError(err instanceof Error ? err.message : "加载项目资料失败");
    }
  }, [pid]);
  useEffect(() => {
    setProject(null); setAssignees([]); setStats(null);
    void refreshMetadata();
    return () => metadataAbort.current?.abort();
  }, [refreshMetadata]);
  const refreshCounts = useCallback(() => {
    const owner = metadataAbort.current;
    void getAssignmentStats(pid).then((value) => {
      if (pid === metadataProject.current && owner === metadataAbort.current && !owner?.signal.aborted) setStats(value);
    }).catch(() => {});
  }, [pid]);

  const loadPage = useCallback(async () => {
    if (!pid) return [] as Video[];
    marqueeOwner.current?.cancelGesture();
    listAbort.current?.abort();
    const controller = new AbortController();
    listAbort.current = controller;
    const generation = ++loadGeneration.current;
    setVideos(null); setListError(null);
    try {
      const params = { source, view, workflow_status: view === "unassigned" ? undefined : workflow || undefined, assignee_membership_id: assigneeFilter ? Number(assigneeFilter) : undefined };
      const result = await listVideoPage(pid, { ...params, page, q: searchQuery }, controller.signal);
      if (controller.signal.aborted || generation !== loadGeneration.current) return [];
      if (!result.items.length && result.total > 0 && page > Math.ceil(result.total / PAGE_SIZE)) {
        changeListParams({ page: String(Math.max(1, Math.ceil(result.total / PAGE_SIZE))) }, true);
        return [];
      }
      const videoRows = result.items;
      setVideos(videoRows); setTotal(result.total); setLoadedKey(requestKey);
      setSelected((old) => new Set([...old].filter((id) => videoRows.some((v) => v.id === id && (view === "all" || ["draft", "rejected"].includes(v.workflow_status))))));
      return videoRows;
    } catch (err) {
      if (!controller.signal.aborted && generation === loadGeneration.current) {
        setListError(err instanceof Error ? err.message : "加载视频失败");
        setVideos([]); setTotal(null); setSelected(new Set()); setLoadedKey(requestKey);
      }
      return [] as Video[];
    }
  }, [pid, view, workflow, assigneeFilter, source, page, searchQuery, requestKey, changeListParams]);
  latestLoad.current = loadPage;
  const load = useCallback(() => latestLoad.current(), []);
  useEffect(() => { void loadPage(); return () => listAbort.current?.abort(); }, [loadPage]);
  useEffect(() => { setSelected(new Set()); setPreviewVideo(null); setBatchDeleteOutcome(null); }, [requestKey]);
  useEffect(() => {
    if (uploadSuccessVersion === uploadSuccessVersionRef.current) return;
    uploadSuccessVersionRef.current = uploadSuccessVersion;
    void load();
  }, [uploadSuccessVersion, load]);
  useEffect(() => { if (view !== "all") setPreviewVideo(null); }, [view]);

  const displayed = visibleVideos ?? EMPTY_VIDEOS;
  const selectable = useMemo(() => canSelect
    ? displayed.filter((video) => view === "all" ? true : view === "unassigned" ? video.workflow_status === "draft" : ["draft", "rejected"].includes(video.workflow_status))
    : [], [canSelect, displayed, view]);
  const visibleSelectedCount = selectable.reduce((count, video) => count + (selected.has(video.id) ? 1 : 0), 0);
  const selectedVideos = useMemo(() => (videos ?? []).filter((video) => selected.has(video.id)), [selected, videos]);
  const reassignEligibleVideos = useMemo(() => selectedVideos.filter((video) => ["draft", "rejected"].includes(video.workflow_status)), [selectedVideos]);
  const deleteEligibleVideos = useMemo(() => canManage
    ? selectedVideos.filter((video) => video.source !== "heuristic" && ["draft", "rejected"].includes(video.workflow_status))
    : [], [canManage, selectedVideos]);
  const deleteSkippedCount = Math.max(0, selected.size - deleteEligibleVideos.length);
  const announceSelection = useCallback((message: string) => { setSelectionAnnouncement(message); setBatchDeleteOutcome(null); }, []);
  const marquee = useVideoMarqueeSelection({ enabled: canSelect && !selectionLocked, selected, setSelected, onAnnounce: announceSelection });
  marqueeOwner.current = marquee;

  useEffect(() => {
    const visibleIds = new Set(selectable.map((video) => video.id));
    setSelected((old) => {
      const next = new Set([...old].filter((id) => visibleIds.has(id)));
      if (next.size === old.size) return old;
      setSelectionAnnouncement(next.size ? `筛选后保留 ${next.size} 个已选视频` : "筛选后已清除隐藏选择");
      return next;
    });
  }, [selectable]);

  useEffect(() => {
    if (selectAllRef.current) selectAllRef.current.indeterminate = visibleSelectedCount > 0 && visibleSelectedCount < selectable.length;
  }, [selectable.length, visibleSelectedCount]);

  async function perform(id: number, kind: "claim" | "release") {
    setActionId(id); setError(null); setNotice(null);
    try {
      if (kind === "claim") {
        await claimVideo(pid, id);
        setSelected((old) => { const next = new Set(old); next.delete(id); return next; });
        setNotice("已领取 1 个视频，已加入「我的任务」。");
        setSelectionAnnouncement("已领取 1 个视频，已加入我的任务");
      } else {
        await releaseVideo(pid, id);
        setNotice("已释放视频，其他成员现在可以领取。");
      }
      await load();
    }
    catch (err) {
      const message = kind === "claim" && err instanceof ApiError && err.status === 409
        ? "该视频已被其他成员领取，或已不再是草稿，列表已刷新。"
        : actionError(err);
      await load();
      setError(message);
    } finally { setActionId(null); refreshCounts(); }
  }

  async function handleBatchDelete() {
    if (batchDeleting || deleteEligibleVideos.length === 0) return;
    const targets = [...deleteEligibleVideos];
    const skipped = deleteSkippedCount;
    const ok = await confirm({
      title: `永久删除 ${targets.length} 个视频？`,
      message: <div className="video-delete-confirm">
        <p>当前选中 <b>{selected.size}</b> 个视频，其中 <b>{targets.length}</b> 个符合删除条件，<b>{skipped}</b> 个将跳过并保留。</p>
        <p>系统会逐个删除符合条件的视频；单项失败不会回滚已经成功的删除，也不会影响跳过项。</p>
        <p className="video-delete-warning"><b>删除不可恢复。</b>对应的源视频、检测数据、标注、审核、片段和相关导出将永久删除。</p>
      </div>,
      confirmLabel: `永久删除 ${targets.length} 个`,
      danger: true,
    });
    if (!ok) return;

    setBatchDeleting(true);
    setBatchDeleteOutcome(null);
    setError(null);
    setNotice(null);
    let deleted = 0;
    let alreadyMissing = 0;
    const failures: BatchDeleteOutcome["failures"] = [];
    try {
      for (const video of targets) {
        try {
          await deleteVideo(pid, video.id);
          deleted += 1;
          setVideos((current) => current?.filter((item) => item.id !== video.id) ?? current);
          setSelected((current) => { const next = new Set(current); next.delete(video.id); return next; });
          setPreviewVideo((current) => current?.id === video.id ? null : current);
        } catch (err) {
          if (err instanceof ApiError && err.status === 404) {
            alreadyMissing += 1;
            setVideos((current) => current?.filter((item) => item.id !== video.id) ?? current);
            setSelected((current) => { const next = new Set(current); next.delete(video.id); return next; });
          } else {
            failures.push({ filename: video.filename, message: deleteError(err) });
          }
        }
      }
      const outcome = { deleted, alreadyMissing, skipped, failures };
      setBatchDeleteOutcome(outcome);
      setSelectionAnnouncement(`批量删除结束：已删除 ${deleted} 个，跳过 ${skipped} 个，未删除 ${failures.length} 个`);
      try { setStats(await getAssignmentStats(pid)); } catch { /* 删除结果不因统计刷新失败而改变 */ }
    } finally {
      await load();
      setBatchDeleting(false);
      window.requestAnimationFrame(() => batchDeleteResultRef.current?.focus());
    }
  }

  async function applyBatch() {
    if (selectionLocked) return;
    const ids = view === "all" ? reassignEligibleVideos.map((video) => video.id) : [...selected]; if (!ids.length) return;
    const target = batchAssignee ? assignees.find((m) => m.membership_id === Number(batchAssignee))?.username : "未分配";
    const assigning = view === "unassigned";
    if (!await confirm({ title: assigning ? "确认批量分配" : "确认批量改派", message: `将 ${ids.length} 个视频的负责人改为「${target}」。只有草稿或已退回视频可以操作。`, confirmLabel: batchAssignee ? (assigning ? "确认分配" : "确认改派") : "清空负责人", danger: !batchAssignee })) return;
    setBusy(true); setBatchDeleteOutcome(null); setError(null); setNotice(null);
    try { await batchAssignVideos(pid, ids, batchAssignee ? Number(batchAssignee) : null); setSelected(new Set()); setNotice(`已更新 ${ids.length} 个视频的负责人。`); await load(); }
    catch (err) { const message = actionError(err); await load(); setError(message); } finally { setBusy(false); refreshCounts(); }
  }

  async function applyBatchClaim() {
    if (selectionLocked) return;
    const ids = [...selected]; if (!ids.length) return;
    if (ids.length > 200) { setError("一次最多领取 200 个视频，请减少选择后重试。"); return; }
    if (!await confirm({ title: "确认批量领取", message: `领取所选 ${ids.length} 个视频，并将你设为负责人。`, confirmLabel: "确认领取" })) return;
    setBusy(true); setBatchDeleteOutcome(null); setError(null); setNotice(null);
    try {
      const result = await claimVideos(pid, { video_ids: ids });
      setSelected(new Set());
      setNotice(`已领取 ${result.claimed_count} 个视频，已加入「我的任务」。`);
      setSelectionAnnouncement(`已领取 ${result.claimed_count} 个视频，已加入我的任务`);
      await load();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        const rows = await load();
        const normalizedQuery = query.trim().toLowerCase();
        const remaining = ids.filter((id) => rows.some((video) => video.id === id && video.workflow_status === "draft" && (!normalizedQuery || video.filename.toLowerCase().includes(normalizedQuery))));
        setSelected(new Set(remaining));
        setError("部分视频已被领取或不再是草稿，本次所选视频均未领取；列表已刷新。");
        setSelectionAnnouncement(`批量领取发生冲突，本次所选视频均未领取；刷新后仍选择 ${remaining.length} 个可领取视频`);
      } else {
        setError(err instanceof Error ? err.message : "批量领取失败");
      }
    } finally { setBusy(false); refreshCounts(); }
  }

  function updateField(key: keyof VideoFormState, value: string) {
    setForm((current) => ({ ...current, [key]: value }));
  }

  function parseNum(value: string): number | null {
    if (value.trim() === "") return null;
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
  }

  async function handleCreate(event: FormEvent) {
    event.preventDefault();
    setFormError(null);
    const filename = form.filename.trim();
    if (!filename) {
      setFormError("文件名（filename）不能为空");
      return;
    }
    const duration = parseNum(form.duration);
    const fps = parseNum(form.fps);
    const width = parseNum(form.width);
    const height = parseNum(form.height);
    if (duration !== null && duration < 0) {
      setFormError("时长 duration 必须 ≥ 0");
      return;
    }
    if (width !== null && height !== null && (width < 0 || height < 0)) {
      setFormError("分辨率必须 ≥ 0");
      return;
    }

    setCreating(true);
    try {
      await createVideo(pid, {
        filename,
        duration,
        fps,
        width,
        height,
        status: form.status.trim() || "metadata",
      });
      await load();
      setDevOpen(false);
      refreshCounts();
      setForm(EMPTY_FORM);
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "创建视频失败");
    } finally {
      setCreating(false);
    }
  }

  function toggleAll() {
    if (selectionLocked) return;
    const next = visibleSelectedCount === selectable.length && selectable.length ? new Set<number>() : new Set(selectable.map((v) => v.id));
    setSelected(next);
    setBatchDeleteOutcome(null);
    setSelectionAnnouncement(`已选择 ${next.size} 个视频`);
  }

  function clearSelection(message = "已清除选择") {
    if (selectionLocked) return;
    marquee.cancelGesture();
    setSelected(new Set());
    setBatchDeleteOutcome(null);
    setSelectionAnnouncement(message);
  }

  function toggleOne(videoId: number) {
    if (selectionLocked) return;
    setSelected((old) => {
      const next = new Set(old);
      next.has(videoId) ? next.delete(videoId) : next.add(videoId);
      setSelectionAnnouncement(`已选择 ${next.size} 个视频`);
      return next;
    });
    setBatchDeleteOutcome(null);
  }

  function selectBatch() {
    if (selectionLocked) return;
    const ids = selectable.slice(0, batchSelectionSize).map((video) => video.id);
    setSelected(new Set(ids));
    announceSelection(`已选择 ${ids.length} 个视频，可调整后点击领取所选`);
  }

  function selectCard(videoId: number, event: MouseEvent<HTMLElement>) {
    if (selectionLocked) return;
    const target = event.target;
    if (!(target instanceof Element)) return;
    if (target.closest("button, a, input, select, textarea, label, [data-selection-interactive], [data-selection-copy]")) return;
    marquee.selectCard(videoId, event);
  }

  const selectAllLabel = memberClaimMode ? "全选本页待领取视频" : view === "unassigned" ? "全选本页可分配视频" : view === "all" ? "全选本页视频" : "全选本页可改派视频";
  const selectAllAriaLabel = memberClaimMode
    ? "全选本页待领取视频"
    : view === "unassigned"
      ? "全选本页可分配草稿视频"
      : view === "all" ? "全选本页视频" : "全选本页可改派草稿或已退回视频";
  const cardSelectionVerb = memberClaimMode ? "选择领取" : view === "unassigned" ? "选择分配" : view === "all" ? "选择操作" : "选择改派";

  return <div className="container videos-page">
    {confirmDialog}
    {previewVideo ? <VideoPreviewDialog video={previewVideo} onClose={() => setPreviewVideo(null)} /> : null}
    <div className="page-header"><div><div className="breadcrumb"><Link to="/projects">项目</Link> / {project?.name ?? `#${pid}`}{project ? ` · ${ROLE_LABELS[project.role]}` : ""}</div><h1>视频库</h1></div><div className="page-header-actions">{project?.can_review ? <Link className="btn btn-sm" to={`/projects/${pid}/review`}>审核工作台</Link> : null}<button className="btn btn-primary" onClick={() => setUploadOpen((x) => !x)}>{uploadOpen ? "收起上传" : "↑ 上传视频"}</button></div></div>
    {uploadOpen && project ? <VideoUploadPanel projectId={pid} projectName={project.name} canManage={canManage} assignees={assignees} /> : null}
    {error ? <ErrorBox message={error} /> : null}{listError ? <ErrorBox message={listError} /> : null}{metadataError ? <ErrorBox message={metadataError} /> : null}{notice ? <div ref={noticeRef} className="ok-box" role="status" tabIndex={-1}>✓ {notice}</div> : null}
    <div className="assignment-summary"><span><b>{stats?.total ?? 0}</b> 个视频</span><span className={(stats?.unassigned ?? 0) ? "warn" : ""}><b>{stats?.unassigned ?? 0}</b> 个未分配</span>{canManage ? <Link to={`/projects/${pid}/manage`}>查看分配统计 →</Link> : null}</div>
    <div className="view-tabs" role="tablist" aria-label="视频视图">{VIEWS.map((item) => <button key={item.key} role="tab" aria-selected={view === item.key} className={view === item.key ? "active" : ""} disabled={batchDeleting} title={item.hint} onClick={() => { setView(item.key); clearSelection("切换视图后已清除选择"); }}>{item.label}{item.key === "unassigned" && (stats?.claimable ?? 0) > 0 ? <span title="可领取数">{stats?.claimable}</span> : null}</button>)}</div>
    <div className="video-toolbar">
      <input className="input search" type="search" maxLength={200} value={query} disabled={batchDeleting} onChange={(e) => { setQuery(e.target.value); clearSelection("搜索变化后已清除选择"); }} placeholder="搜索全部匹配视频…" aria-label="按文件名搜索"/>
      <select id="videos-data-source" className="select source-filter" aria-label="数据来源" value={source} disabled={batchDeleting} onChange={(event) => { setSource(event.target.value as SourceScope); clearSelection(); }}><option value="all">全部来源</option><option value="manual">人工</option><option value="heuristic">启发式</option></select>
      {view === "unassigned" ? <span className="fixed-filter" aria-label="工作流状态固定为草稿">工作流：草稿</span> : <select className="select workflow-filter" value={workflow} disabled={batchDeleting} onChange={(e) => { setWorkflow(e.target.value); clearSelection("筛选变化后已清除选择"); }} aria-label="工作流状态"><option value="">全部工作流状态</option><option value="draft">草稿</option><option value="submitted">待审核</option><option value="approved">审核通过</option><option value="rejected">已退回</option></select>}{view === "all" ? <select className="select assignee-filter" value={assigneeFilter} disabled={batchDeleting} onChange={(e) => { clearSelection("筛选变化后已清除选择"); if (e.target.value === "unassigned") setView("unassigned"); else setAssigneeFilter(e.target.value); }} aria-label="负责人"><option value="">全部负责人</option><option value="unassigned">未分配</option>{assignees.map((m) => <option key={m.membership_id} value={m.membership_id}>{m.username}</option>)}</select> : null}
      {memberClaimMode ? <><button type="button" className="btn btn-sm" disabled={selectionLocked || selectable.length === 0} onClick={selectBatch}>批量选中</button><select className="select batch-size-select" aria-label="每批选中数量" value={batchSelectionSize} disabled={selectionLocked} onChange={(event) => setBatchSelectionSize(Number(event.target.value))}>{[5, 10, 20].map((size) => <option key={size} value={size}>每批 {size} 个</option>)}</select></> : null}
      <span className="flex-spacer"/><button className="btn btn-sm toolbar-refresh" disabled={batchDeleting} onClick={() => { setError(null); void load(); void refreshMetadata(); }}>刷新</button></div>
    {visibleVideos !== null && !listError ? <nav className="video-toolbar" aria-label="视频分页"><span>共 {total ?? 0} 个 · 第 {page} / {Math.max(1, Math.ceil((total ?? 0) / PAGE_SIZE))} 页 · 每页 {PAGE_SIZE} 个</span><span className="flex-spacer"/><button className="btn btn-sm" disabled={selectionLocked || page <= 1} onClick={() => setPage(page - 1)}>上一页</button><button className="btn btn-sm" disabled={selectionLocked || page * PAGE_SIZE >= (total ?? 0)} onClick={() => setPage(page + 1)}>下一页</button></nav> : null}
    <div className="visually-hidden" aria-live="polite" aria-atomic="true">{selectionAnnouncement}</div>
    {canSelect && selected.size > 0 ? memberClaimMode
      ? <div className="batch-bar batch-bar-claim" role="region" aria-label="批量领取" aria-busy={selectionLocked}><b className="batch-count">已选 {selected.size} 个</b><div className="batch-actions"><button className="btn btn-primary btn-sm" disabled={selectionLocked} onClick={() => void applyBatchClaim()}>{busy ? "领取中…" : "领取所选"}</button><button className="btn btn-sm" disabled={selectionLocked} onClick={() => clearSelection()}>取消选择</button></div></div>
      : <div className="batch-bar selection-action-bar" role="region" aria-label="所选视频操作" aria-busy={selectionLocked}>
          <b className="batch-count">已选 {selected.size} 个</b>
          <div className="selection-action-group selection-action-reassign" aria-label={view === "unassigned" ? "分配操作" : "改派操作"}>
            <select className="select" value={batchAssignee} onChange={(e) => setBatchAssignee(e.target.value)} disabled={selectionLocked} aria-label={view === "unassigned" ? "批量分配负责人" : "批量改派负责人"}><option value="">未分配（清空）</option>{assignees.map((m) => <option key={m.membership_id} value={m.membership_id}>{m.username}</option>)}</select>
            <button className="btn btn-primary btn-sm" disabled={selectionLocked || reassignEligibleVideos.length === 0} onClick={() => void applyBatch()}>{busy ? "处理中…" : view === "unassigned" ? "应用分配" : view === "all" ? `应用改派（${reassignEligibleVideos.length}）` : "应用改派"}</button>
            {view === "all" && reassignEligibleVideos.length < selected.size ? <small>仅草稿或已退回视频可改派，将跳过 {selected.size - reassignEligibleVideos.length} 项</small> : null}
          </div>
          {canManage ? <div className="selection-action-group selection-action-delete" aria-label="删除操作">
            <button className="btn btn-danger btn-sm" disabled={selectionLocked || deleteEligibleVideos.length === 0} onClick={() => void handleBatchDelete()}>{batchDeleting ? "逐个删除中…" : `删除可删除项（${deleteEligibleVideos.length}）`}</button>
            {deleteEligibleVideos.length === 0 ? <small>仅人工草稿或已退回视频可删除；启发式结果请进入判断标记不可用</small> : deleteSkippedCount > 0 ? <small>将跳过 {deleteSkippedCount} 项（包括启发式结果）</small> : null}
          </div> : null}
          <div className="selection-action-group selection-action-cancel" aria-label="取消选择操作">
            <button className="btn btn-sm" disabled={selectionLocked} onClick={() => clearSelection()}>取消选择</button>
          </div>
        </div>
      : null}
    {batchDeleteOutcome ? <div ref={batchDeleteResultRef} className={`batch-delete-result${batchDeleteOutcome.failures.length ? " has-errors" : ""}`} role={batchDeleteOutcome.failures.length ? "alert" : "status"} tabIndex={-1}>
      <strong>删除处理完成</strong>
      <span>已删除 {batchDeleteOutcome.deleted} 个{batchDeleteOutcome.alreadyMissing ? `；${batchDeleteOutcome.alreadyMissing} 个已不存在并已移出列表` : ""}；跳过 {batchDeleteOutcome.skipped} 个；未删除 {batchDeleteOutcome.failures.length} 个。</span>
      {batchDeleteOutcome.failures.length ? <ul>{batchDeleteOutcome.failures.map((failure, index) => <li key={`${index}-${failure.filename}`}><b>{failure.filename}</b>：{failure.message}</li>)}</ul> : null}
    </div> : null}
    {listError ? <Card><EmptyState title="视频列表加载失败" hint="请点击刷新重试；当前没有展示旧视图的数据。"/></Card> : visibleVideos === null ? <Loading text="加载视频…" /> : displayed.length === 0 ? <Card><EmptyState title={view === "mine" ? "暂无我的任务" : view === "unassigned" ? "暂无待领取视频" : "没有匹配的视频"} hint={view === "mine" ? "可到「待领取」领取未分配视频；你仍可在「全部」进入其他视频。" : view === "unassigned" ? "当前没有未分配的草稿视频。" : "调整搜索或筛选条件。"}/></Card> : <>
      {selectable.length > 0 && (!memberClaimMode || marquee.interactionEnabled) ? <div className="selection-tools">{!memberClaimMode ? <label className="select-all"><input ref={selectAllRef} type="checkbox" checked={visibleSelectedCount === selectable.length} disabled={selectionLocked} onChange={toggleAll} aria-label={selectAllAriaLabel}/> <span>{selectAllLabel}</span></label> : null}{marquee.interactionEnabled ? <span className="selection-hint">拖动框选 · Shift 追加 · Ctrl/Cmd 切换</span> : null}</div> : null}
      <div ref={marquee.gridRef} className={`video-grid ${marquee.interactionEnabled ? "selection-enabled" : ""}`} tabIndex={marquee.interactionEnabled ? 0 : -1} aria-label={canSelect ? memberClaimMode ? "可批量领取的视频列表" : view === "unassigned" ? "可批量分配的视频列表" : view === "all" ? "可选择操作的视频列表" : "可批量改派的视频列表" : "视频列表"} {...marquee.gridPointerHandlers}>{displayed.map((v) => { const assignable = !selectionLocked && canSelect && (view === "all" ? true : view === "unassigned" ? v.workflow_status === "draft" : ["draft", "rejected"].includes(v.workflow_status)); const mine = v.assignee_membership_id === project?.membership_id; return <article key={v.id} data-video-id={v.id} data-video-selectable={assignable ? "true" : "false"} onClick={assignable ? (event) => selectCard(v.id, event) : undefined} className={`card video-card ${selected.has(v.id) ? "selected" : ""}`}>
        {canSelect ? <label className="card-select" title={assignable ? `${cardSelectionVerb}视频` : selectionLocked ? "操作进行中，暂不能更改选择" : "当前状态不可选择"}><input type="checkbox" checked={selected.has(v.id)} disabled={!assignable} onChange={() => toggleOne(v.id)} aria-label={`${cardSelectionVerb}：${v.filename}`}/></label> : null}
        <div className="thumb" aria-hidden="true">{canPlayVideo(v.playback_status) ? "▶" : v.playback_status === "pending" ? "⟳" : "▢"}</div><div className="name" data-selection-copy title={v.filename}>{v.filename}</div>
        <div className={`assignee-line ${v.assignee ? "" : "unassigned"}`} data-selection-copy><span className="assignee-avatar">{v.assignee?.username.slice(0, 1).toUpperCase() ?? "?"}</span><span>{v.assignee ? <><small>负责人</small><b title={v.assignee.username}>{v.assignee.username}{mine ? "（我）" : ""}</b></> : <><small>负责人</small><b>未分配</b></>}</span></div>
        <div className="meta" data-selection-copy><span>时长 <b>{formatDuration(v.duration)}</b></span><span>帧率 <b>{v.fps != null ? `${v.fps} fps` : "—"}</b></span><span>分辨率 <b>{v.width != null && v.height != null ? `${v.width} × ${v.height}` : "—"}</b></span><span>播放状态 <b>{playbackStatusLabel(v.playback_status)}</b></span></div>
        {!canPlayVideo(v.playback_status) ? <div className="transcode-note" role="note" data-selection-copy>{v.playback_status === "pending" ? "播放资源处理中，暂不可进入。" : v.playback_status === "failed" ? "播放资源处理失败，暂不可进入。" : "暂无可用播放资源。"}</div> : null}
        <div className="workflow-line" data-selection-copy><span className="badge badge-muted">{v.source === "heuristic" ? "启发式" : "人工"}</span><WorkflowBadge value={v.workflow_status} revision={v.annotation_revision}/></div>
        {v.submitted_at || v.approved_at ? <div className="workflow-times" data-selection-copy>{v.submitted_at ? <span>提交 <b>{formatDate(v.submitted_at)}</b></span> : null}{v.approved_at ? <span>通过 <b>{formatDate(v.approved_at)}</b></span> : null}</div> : null}
        {v.workflow_status === "approved" ? <div className="card-media-summary" data-selection-copy><MediaStatusSummary status={v.media_status}/></div> : null}
        <div className="foot" data-selection-copy><span>上传 {formatDate(v.created_at)}</span><StatusBadge value={v.playback_status}/></div>
        {view === "unassigned" ? <div className="actions card-actions"><button className="btn btn-sm btn-primary" disabled={selectionLocked || !membershipActive || v.assignee_membership_id != null || v.workflow_status !== "draft"} onClick={() => void perform(v.id, "claim")}>{actionId === v.id ? "领取中…" : "领取任务"}</button></div> : <div className={`actions card-actions${view === "all" ? " preview-card-actions" : ""}`} data-selection-interactive onPointerDown={(event) => event.stopPropagation()} onPointerUp={(event) => event.stopPropagation()} onClick={(event) => event.stopPropagation()}>
          {view === "mine" && mine && v.workflow_status === "draft" ? <button className="btn btn-sm btn-ghost" disabled={actionId !== null || busy} onClick={() => void perform(v.id, "release")}>释放</button> : null}
          {view === "all" ? <button className="btn btn-sm" disabled={!canPlayVideo(v.playback_status)} title={canPlayVideo(v.playback_status) ? `预览 ${v.filename}` : "视频暂无可用播放资源"} onClick={() => setPreviewVideo(v)}>▶ 预览视频</button> : null}
          <button className={view === "mine" ? "btn btn-sm btn-primary" : "btn btn-sm"} disabled={!canPlayVideo(v.playback_status)} onClick={() => navigate(`/projects/${pid}/annotate/${v.id}`)}>{v.source === "heuristic" ? "进入判断 →" : "进入标注 →"}</button>
          {view === "all" && !canPlayVideo(v.playback_status) ? <span className="preview-unavailable" role="note">{v.playback_status === "pending" ? "处理中" : v.playback_status === "failed" ? "处理失败" : "不可播放"}</span> : null}
        </div>}
      </article>; })}{marquee.rect ? <div className="marquee-rect" aria-hidden="true" style={marquee.rect}/> : null}</div></>}
    {/* 开发工具与普通分工流程分层，并默认折叠。 */}
    <details className="dev-panel" open={devOpen} onToggle={(event) => setDevOpen(event.currentTarget.open)}>
      <summary>开发用：Mock 元数据录入</summary>
      <form className="card create-form" onSubmit={handleCreate}>
        <div className="card-body">
          <div className="field">
            <label htmlFor="video-filename">文件名 filename *</label>
            <input id="video-filename" className="input" value={form.filename} placeholder="例如 experiment_01.mp4" onChange={(event) => updateField("filename", event.target.value)} />
          </div>
          <div className="field-row">
            <div className="field">
              <label htmlFor="video-duration">时长 duration（秒）</label>
              <input id="video-duration" className="input" type="number" min="0" step="0.01" value={form.duration} placeholder="如 120.5" onChange={(event) => updateField("duration", event.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="video-fps">帧率 fps</label>
              <input id="video-fps" className="input" type="number" min="0" step="0.01" value={form.fps} placeholder="如 30" onChange={(event) => updateField("fps", event.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="video-width">宽度 width</label>
              <input id="video-width" className="input" type="number" min="0" value={form.width} placeholder="如 1920" onChange={(event) => updateField("width", event.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="video-height">高度 height</label>
              <input id="video-height" className="input" type="number" min="0" value={form.height} placeholder="如 1080" onChange={(event) => updateField("height", event.target.value)} />
            </div>
          </div>
          <div className="field-row">
            <div className="field">
              <label htmlFor="video-status">状态 status（可选）</label>
              <input id="video-status" className="input" value={form.status} placeholder="默认 metadata；如 ready / needs_transcode / error" onChange={(event) => updateField("status", event.target.value)} />
            </div>
          </div>
          <div className="form-error">{formError ?? ""}</div>
          <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
            <button type="button" className="btn" onClick={() => setDevOpen(false)}>收起</button>
            <button type="submit" className="btn" disabled={creating}>{creating ? "创建中…" : "创建视频"}</button>
          </div>
        </div>
      </form>
    </details>
  </div>;
}
