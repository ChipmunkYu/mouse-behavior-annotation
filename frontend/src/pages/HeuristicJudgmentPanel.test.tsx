// @vitest-environment jsdom
import { act, createElement, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Category, CorrectedTrackSummary, Judgment, Project, Video } from "../api/types";
import { ApiError } from "../api/client";

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const mocks = vi.hoisted(() => ({ listVideos: vi.fn(), getCurrentDetectionImport: vi.fn(), getDetections: vi.fn(), getJudgment: vi.fn(), listCategories: vi.fn(), getCorrectedTracks: vi.fn(), getIdentityEditHistory: vi.fn(), putJudgment: vi.fn(), submitVideoForReview: vi.fn(), withdrawVideo: vi.fn(), checkIdentityEdit: vi.fn(), commitIdentityEdit: vi.fn(), revertIdentityEdit: vi.fn(), confirm: vi.fn(), overlay: vi.fn(), media: vi.fn(), getBehaviorReviewState: vi.fn(), putBehaviorDecision: vi.fn(), createVideoReview: vi.fn() }));
vi.mock("../api", () => mocks);
vi.mock("../media", () => ({ useMediaSource: (input: { videoId: number | null }) => { mocks.media(input); return { status: input.videoId == null ? "idle" : "ready", reload: vi.fn(), cancel: vi.fn() }; } }));
vi.mock("../components/ConfirmDialog", () => ({ useConfirm: () => [null, mocks.confirm] }));
vi.mock("../components/DetectionOverlay", () => ({ default: (props: unknown) => mocks.overlay(props) ?? null }));
import HeuristicJudgmentPanel, { initialJudgmentDraft, judgmentSelection, judgmentVersions } from "./HeuristicJudgmentPanel";

const unordered: Category = { id: 7, project_id: 1, group: "社交", name: "测试类别", sort_order: 1, is_active: true, participant_mode: "unordered", mouse_count_min: 1, mouse_count_max: 3, role_definitions: [] };
const roleBased: Category = { ...unordered, id: 8, name: "角色类别", participant_mode: "role_based", mouse_count_min: 2, role_definitions: [{ key: "role_project_actor", name: "发起鼠", min_count: 1, max_count: 1, role_sort_order: 0 }, { key: "role_project_target", name: "接受鼠", min_count: 1, max_count: 1, role_sort_order: 1 }] };
const video: Video = { id: 4, project_id: 1, filename: "clip.mp4", source: "heuristic", judgment_status: "pending", status: "ready", playback_status: "ready", created_at: "2026-11-09", annotation_revision: 1, detection_import_revision: 1, identity_revision: 0, workflow_status: "draft", submission_annotations: [], fps: 30 };
const project: Project = { id: 1, name: "测试项目", role: "member", membership_id: 1, can_review: true, created_at: "2026-11-09", status: "active", category_scheme_version: 1, category_scheme_locked_at: "2026-11-09" };
function pending(): Judgment { return { video_id: 4, source: "heuristic", workflow_status: "draft", judgment_status: "pending", annotation_revision: 1, detection_import_revision: 1, identity_revision: 0, input: { frame_count: 90, behavior: "测试类别", mouse_ids: [12, 31], participants: [{ actor_id: 12 }], frame_range: { start: 15, end: 74 }, time_range: { start: 0.5, end: 2.5 } }, selection: null, submission_id: null, decision_revision: 0 }; }
function reviewJudgment(): Judgment { return { ...pending(), workflow_status: "submitted", judgment_status: "usable", submission_id: 42, decision_revision: 3, selection: { start_frame: 15, end_frame: 74, annotation_id: 10, category_id: 7, mouse_ids: [12], participant_roles: {} } }; }
let root: Root;
let container: HTMLDivElement;

async function render(review = false, onChanged = vi.fn().mockResolvedValue(undefined), pid = 1) {
  const router = createMemoryRouter([
    { path: "/", element: <HeuristicJudgmentPanel projectId={pid} video={video} project={project} review={review} onChanged={onChanged} /> },
    { path: "/projects/:projectId/annotate/:videoId", element: <div>下一个判断页</div> },
  ]);
  await act(async () => root.render(<RouterProvider router={router} />));
  return router;
}
async function click(text: string) {
  const button = [...container.querySelectorAll("button")].find((item) => item.textContent === text);
  expect(button, `button ${text}`).toBeDefined();
  await act(async () => button!.click());
}
async function selectCategory(id: number) {
  await act(async () => { const select = container.querySelector("select")!; select.value = String(id); select.dispatchEvent(new Event("change", { bubbles: true })); });
}
async function checkTrack(id: number, group = 0) {
  const slots = container.querySelectorAll<HTMLButtonElement>(".judgment-fields .role-slot");
  if (slots.length) await act(async () => slots[group].click());
  const button = [...container.querySelectorAll<HTMLButtonElement>(".judgment-fields .mouse-id-item")].find((item) => new RegExp(`(?:Track|track ID) ${id}$`).test(item.querySelector("b")!.textContent!))!;
  await act(async () => button.click());
}
async function feedback(value: string) {
  await act(async () => {
    const input = container.querySelector('textarea')!;
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

beforeEach(() => {
  vi.resetAllMocks();
  // jsdom AbortSignal is not accepted by Node's Request; these routes have no loaders to abort.
  const NativeRequest = globalThis.Request;
  vi.stubGlobal('Request', class extends NativeRequest {
    constructor(input: RequestInfo | URL, init?: RequestInit) { super(input, { ...init, signal: undefined }); }
  });
  container = document.createElement("div"); document.body.appendChild(container); root = createRoot(container);
  mocks.getJudgment.mockResolvedValue(pending());
  mocks.listVideos.mockResolvedValue([]);
  mocks.listCategories.mockResolvedValue([unordered, roleBased]);
  mocks.getCorrectedTracks.mockResolvedValue({ items: [{ display_track_id: 12 }, { display_track_id: 31 }], pages: 1 });
  mocks.getIdentityEditHistory.mockResolvedValue([]);
  mocks.confirm.mockResolvedValue(true);
  mocks.getBehaviorReviewState.mockResolvedValue({ submission_id: 42, submission_status: "submitted", decision_revision: 3, annotations: [{ id: 10 }] });
  mocks.putBehaviorDecision.mockResolvedValue({ submission_id: 42, submission_status: "submitted", decision_revision: 4 });
  mocks.createVideoReview.mockImplementation(async (_pid, _vid, input) => { mocks.getJudgment.mockResolvedValue({ ...reviewJudgment(), workflow_status: input.result, decision_revision: 4 }); });
  mocks.submitVideoForReview.mockImplementation(async () => {
    const results = mocks.putJudgment.mock.results;
    const value = await results[results.length - 1]?.value;
    mocks.getJudgment.mockResolvedValue({ ...value, workflow_status: "submitted", submission_id: 42 });
  });
  mocks.putJudgment.mockImplementation(async (_pid, _vid, input) => ({ ...pending(), judgment_status: input.judgment_status, workflow_status: input.judgment_status === "unusable" ? "unusable" : "draft", annotation_revision: 2, selection: input.judgment_status === "unusable" ? null : { annotation_id: 10, start_frame: input.start_frame ?? 15, end_frame: input.end_frame ?? 74, category_id: input.category_id, mouse_ids: input.mouse_ids ?? [12, 31], participant_roles: input.participant_roles } }));
});
afterEach(async () => { await act(async () => root.unmount()); container.remove(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe('初始建议安全预填', () => {
  const tracks = [12, 31].map((display_track_id) => ({ display_track_id, detection_count: 10 } as CorrectedTrackSummary));
  const contact: Category = { ...roleBased, id: 913, name: 'Snout-head_contact', role_definitions: [
    { key: 'arbitrary-target-uuid', name: 'Head_contacted', min_count: 1, max_count: 1, role_sort_order: 0 },
    { key: 'arbitrary-actor-uuid', name: 'Snout_contacting', min_count: 1, max_count: 1, role_sort_order: 1 },
  ] };
  const draft = (input: Partial<Judgment['input']> = {}, categories = [contact], value: Partial<Judgment> = {}) => initialJudgmentDraft({ ...pending(), input: { ...pending().input, behavior: 'Snout-head contact', canonical_behavior: 'nose_head_contact', participants: [], ...input }, ...value }, categories, tracks);

  it.each([
    ['locomotion', 'Moving'], ['stationary', 'Static'], ['理毛', 'Grooming'], ['climb_wall', 'Rearing'],
    ['接近', 'Approach'], ['一起', 'Together'], ['chase', 'Chasing'], ['attack_review', 'Attack'],
    ['nose_head_contact', 'Snout-head_contact'], ['nose_tail', 'Snout-rear_contact'], ['huddle', 'Huddling'],
    ['社会聚集', 'Social clustering'], ['dispersal_review', 'Dispersal'], ['群体同步运动', 'Group locomotion'], ['孤立行为', 'Isolation'],
  ])('显式语义别名 %s → %s，使用实时任意类别ID', (behavior, name) => {
    expect(draft({ behavior, canonical_behavior: null }, [{ ...unordered, id: 705, name }])).toEqual({ categoryId: 705, mouseIds: [12, 31], roles: {} });
  });

  it('selection优先；非首次draft+pending不消费input', () => {
    const selection = { annotation_id: 1, start_frame: 15, end_frame: 74, category_id: 999, mouse_ids: [31], participant_roles: { saved_key: [31] } };
    expect(draft({}, [contact], { selection })).toEqual({ categoryId: 999, mouseIds: [31], roles: { saved_key: [31] } });
    for (const value of [{ workflow_status: 'rejected' }, { workflow_status: 'submitted' }, { judgment_status: 'usable' as const }]) expect(draft({}, [contact], value)).toEqual({ categoryId: null, mouseIds: [], roles: {} });
  });

  it('未知别名、冲突标签、多重匹配与禁用类别均不猜配', () => {
    for (const input of [{ behavior: 'unknown' }, { canonical_behavior: 'chase' }]) expect(draft(input).categoryId).toBeNull();
    expect(draft({}, [contact, { ...contact, id: 777, name: '鼻头接触' }]).categoryId).toBeNull();
    expect(draft({}, [{ ...contact, is_active: false }]).categoryId).toBeNull();
    expect(draft({ behavior: null, canonical_behavior: 'nose_head_contact' }).categoryId).toBe(913);
  });

  it.each([
    ['Approach', 'approach', 'Approaching', 'Approached'], ['Chasing', 'chase', 'Chasing', 'Chased'],
    ['Attack', 'attack', 'Attacker', 'Attacked'], ['Snout-head_contact', 'nose_head', 'Snout_contacting', 'Head_contacted'],
    ['Snout-rear_contact', 'nose_tail_contact', 'Snout_contacting', 'Rear_contacted'],
  ])('%s按实际角色name映射key，角色数组顺序无关', (name, canonical_behavior, actorName, targetName) => {
    const category = { ...contact, name, role_definitions: contact.role_definitions.map((role, index) => ({ ...role, name: index ? actorName : targetName })) };
    const expected = { 'arbitrary-actor-uuid': [31], 'arbitrary-target-uuid': [12] };
    expect(draft({ behavior: name, canonical_behavior, actor_id: 31, target_id: 12 }, [category]).roles).toEqual(expected);
    expect(draft({ behavior: name, canonical_behavior, participants: [{ role_name: targetName, track_ids: [12] }, { role_name: actorName, track_ids: [31] }] }, [category]).roles).toEqual(expected);
  });

  it('项目key与角色名一致可赋值；字段冲突、重复占用、超容量均清空角色而保留合法参与鼠', () => {
    expect(draft({ participants: [{ role_key: 'arbitrary-actor-uuid', role_name: 'Snout_contacting', track_ids: [31] }] }).roles).toEqual({ 'arbitrary-actor-uuid': [31] });
    for (const input of [
      { participants: [{ role_key: 'arbitrary-actor-uuid', role_name: 'Head_contacted', track_ids: [31] }] },
      { actor_id: 12, participants: [{ role_name: 'Snout_contacting', track_ids: [31] }] },
      { actor_id: 12, target_id: 12 },
      { participants: [{ role_name: 'Snout_contacting', track_ids: [12, 31] }] },
      { participants: [{ role_key: 'unknown', role_name: 'Snout_contacting', track_ids: [31] }] },
    ]) expect(draft(input)).toEqual({ categoryId: 913, mouseIds: [12, 31], roles: {} });
  });

  it('缺角色、未知参与者结构和-1不推断角色；merge后的旧ID不复用', () => {
    expect(draft({ actor_id: -1, target_id: -1, participants: [null, 12, 'actor', [], { actor_id: 12 }, { role_name: 'unknown', track_ids: [31] }, { role_key: false, track_ids: '12' }] })).toEqual({ categoryId: 913, mouseIds: [12, 31], roles: {} });
    expect(draft({ mouse_ids: [], actor_id: 31, target_id: 404, participants: [{ role_name: 'Head_contacted', track_ids: [12, -1, '31', true, 404] }] })).toEqual({ categoryId: 913, mouseIds: [12, 31], roles: { 'arbitrary-actor-uuid': [31], 'arbitrary-target-uuid': [12] } });
    const value: Judgment = { ...pending(), input: { ...pending().input, behavior: 'nose_head_contact', actor_id: 12, target_id: 31 } };
    expect(initialJudgmentDraft(value, [contact], tracks.filter((track) => track.display_track_id !== 12))).toEqual({ categoryId: 913, mouseIds: [31], roles: { 'arbitrary-target-uuid': [31] } });
    expect(draft({ actor_id: 31, target_id: 12 }, [{ ...contact, role_definitions: contact.role_definitions.map((role) => ({ ...role, name: '未知角色' })) }]).roles).toEqual({});
  });
});

describe("下一个待判断", () => {
  const candidate = (id: number, patch: Partial<Video> = {}): Video => ({ ...video, id, ...patch });
  const nextButton = () => [...container.querySelectorAll<HTMLButtonElement>('button')].find((button) => button.textContent === '下一个待判断')!;
  const expectNoWrites = () => {
    expect(mocks.putJudgment).not.toHaveBeenCalled();
    expect(mocks.submitVideoForReview).not.toHaveBeenCalled();
    expect(mocks.withdrawVideo).not.toHaveBeenCalled();
    expect(mocks.confirm).not.toHaveBeenCalled();
  };

  it.each([
    ['draft', 'pending'], ['draft', 'usable'], ['rejected', 'usable'],
  ] as const)('每次新鲜读取mine heuristic，按接口顺序选择后续%s+%s而不按ID/日期重排', async (workflow_status, judgment_status) => {
    mocks.getJudgment.mockResolvedValue(reviewJudgment());
    mocks.listVideos.mockResolvedValue([candidate(900), video, candidate(77, { workflow_status, judgment_status, created_at: '2020-01-01' }), candidate(5, { created_at: '2030-01-01' })]);
    const router = await render();
    expect(mocks.listVideos).not.toHaveBeenCalled();
    expect(nextButton().closest('.judgment-actions')?.textContent).toContain('撤回提交进入复核');
    await click('下一个待判断');
    expect(mocks.listVideos).toHaveBeenCalledExactlyOnceWith(1, { view: 'mine', source: 'heuristic' });
    expect(router.state.location.pathname).toBe('/projects/1/annotate/77');
    expectNoWrites();
  });

  it('末尾回绕，排除自身、非启发式、终态以及非法判断状态组合', async () => {
    mocks.listVideos.mockResolvedValue([
      candidate(10, { workflow_status: 'submitted', judgment_status: 'usable' }),
      candidate(11, { workflow_status: 'approved', judgment_status: 'usable' }),
      candidate(12, { workflow_status: 'unusable', judgment_status: 'unusable' }),
      candidate(13, { source: 'manual' }),
      candidate(14, { judgment_status: 'unusable' }),
      candidate(15, { workflow_status: 'rejected', judgment_status: 'pending' }),
      candidate(16, { judgment_status: null }),
      candidate(17, { workflow_status: 'archived' }),
      candidate(20, { workflow_status: 'rejected', judgment_status: 'usable' }), video,
    ]);
    const router = await render();
    await click('下一个待判断');
    expect(router.state.location.pathname).toBe('/projects/1/annotate/20');
    expectNoWrites();
  });

  it('当前项不在最新列表时从列表开头找', async () => {
    mocks.listVideos.mockResolvedValue([candidate(23), candidate(22)]);
    const router = await render();
    await click('下一个待判断');
    expect(router.state.location.pathname).toBe('/projects/1/annotate/23');
  });

  it.each([{ videos: [] }, { videos: [video, candidate(9, { workflow_status: 'submitted', judgment_status: 'usable' })] }])('无其他候选不跳页，提示后再次点击会重新查询', async ({ videos }) => {
    mocks.listVideos.mockResolvedValueOnce(videos).mockResolvedValueOnce([video, candidate(8)]);
    const router = await render();
    await click('下一个待判断');
    expect(router.state.location.pathname).toBe('/');
    expect(container.querySelector('[role="status"].ok-box')?.textContent).toBe('已领取的任务中没有其他待判断片段');
    expect(nextButton().disabled).toBe(false);
    await click('下一个待判断');
    expect(mocks.listVideos).toHaveBeenCalledTimes(2);
    expect(router.state.location.pathname).toBe('/projects/1/annotate/8');
    expectNoWrites();
  });

  it('请求失败保留页面和草稿，可重试；loading禁用且双击不重入', async () => {
    let reject!: (error: Error) => void;
    mocks.listVideos.mockImplementationOnce(() => new Promise<Video[]>((_resolve, fail) => { reject = fail; })).mockResolvedValueOnce([candidate(8)]);
    const router = await render();
    await selectCategory(7);
    const button = nextButton();
    await act(async () => { button.click(); button.click(); });
    expect(button.disabled).toBe(true);
    expect(button.getAttribute('aria-busy')).toBe('true');
    expect(button.textContent).toBe('查找中…');
    expect(mocks.listVideos).toHaveBeenCalledOnce();
    await act(async () => reject(new Error('网络中断')));
    expect(router.state.location.pathname).toBe('/');
    expect(container.querySelector('[role="alert"]')?.textContent).toContain('获取下一个待判断片段失败，请重试；网络中断');
    expect(container.querySelector('select')?.value).toBe('7');
    expect(button.disabled).toBe(false);
    expect(button.getAttribute('aria-busy')).toBe('false');
    await click('下一个待判断');
    expect(router.state.blockers.values().next().value?.state).toBe('blocked');
    expect(mocks.listVideos).toHaveBeenCalledTimes(2);
    expectNoWrites();
  });

  it.each(['draft', 'rejected'])('%s脏状态沿用blocker：继续编辑取消跳转，重试后放弃并离开', async (workflow_status) => {
    mocks.getJudgment.mockResolvedValue({ ...reviewJudgment(), workflow_status, submission_id: null });
    mocks.listVideos.mockResolvedValue([video, candidate(8)]);
    const router = await render();
    await selectCategory(8);
    await click('下一个待判断');
    expect(router.state.location.pathname).toBe('/');
    expect(router.state.blockers.values().next().value?.state).toBe('blocked');
    expect(nextButton().disabled).toBe(true);
    expect(container.textContent).toContain('判断尚未保存。');
    await click('继续编辑');
    expect(router.state.location.pathname).toBe('/');
    expect(container.querySelector('select')?.value).toBe('8');
    expect(nextButton().disabled).toBe(false);
    await click('下一个待判断');
    await click('放弃并离开');
    expect(router.state.location.pathname).toBe('/projects/1/annotate/8');
    expect(mocks.listVideos).toHaveBeenCalledTimes(2);
    expectNoWrites();
  });

  it('保存busy时禁用，不发列表请求', async () => {
    let resolve!: (value: Judgment) => void;
    mocks.putJudgment.mockImplementationOnce(() => new Promise<Judgment>((done) => { resolve = done; }));
    await render(); await selectCategory(7); await checkTrack(12);
    await click('保存修改');
    expect(nextButton().disabled).toBe(true);
    await click('下一个待判断');
    expect(mocks.listVideos).not.toHaveBeenCalled();
    await act(async () => resolve({ ...pending(), judgment_status: 'usable' }));
    expect(nextButton().disabled).toBe(false);
  });

  it('身份预览期间禁用；取消预览后恢复', async () => {
    mocks.checkIdentityEdit.mockResolvedValue({ operation: 'merge', retained_display_track_id: 12 });
    await render(); await click('Track 修正');
    await act(async () => container.querySelectorAll<HTMLButtonElement>('.identity-track').forEach((button) => button.click()));
    await click('Merge 所选');
    expect(nextButton().disabled).toBe(true);
    await click('下一个待判断');
    await click('取消预览'); await click('行为信息');
    expect(nextButton().disabled).toBe(false);
    expect(mocks.listVideos).not.toHaveBeenCalled();
  });

  it('复核页不显示', async () => {
    mocks.getJudgment.mockResolvedValue(reviewJudgment());
    await render(true);
    expect(nextButton()).toBeUndefined();
    expect(mocks.listVideos).not.toHaveBeenCalled();
  });
});

describe("启发式判断面板", () => {
  it.each([false, true])("沿用人工页默认框命中、空白播放与画布外播放/时间轴（复核=%s）", async (review) => {
    const { default: DetectionOverlay } = await vi.importActual<typeof import("../components/DetectionOverlay")>("../components/DetectionOverlay");
    mocks.overlay.mockImplementation((props) => createElement(DetectionOverlay, props));
    mocks.listCategories.mockResolvedValue([{ ...unordered, name: "Huddling" }]);
    mocks.getJudgment.mockResolvedValue(review ? reviewJudgment() : { ...pending(), input: { ...pending().input, behavior: "huddle" } });
    mocks.getCurrentDetectionImport.mockResolvedValue({ id: 1, revision: 1, status: "active", fps: 30, width: 100, height: 100 });
    mocks.getDetections.mockResolvedValue({ detections: [0, 15].map((frame_index) => ({ detection_id: frame_index, frame_index, display_track_id: 12, box_xyxy_px: [10, 10, 30, 30] })), total: 2 });
    vi.stubGlobal("requestAnimationFrame", vi.fn(() => 1));
    vi.stubGlobal("cancelAnimationFrame", vi.fn());
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(100);
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(100);
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
    let paused = true;
    vi.spyOn(HTMLMediaElement.prototype, "paused", "get").mockImplementation(() => paused);
    const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(function (this: HTMLMediaElement) { paused = false; this.dispatchEvent(new Event("play")); return Promise.resolve(); });
    const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(function (this: HTMLMediaElement) { paused = true; this.dispatchEvent(new Event("pause")); });
    await render(review);
    const element = container.querySelector("video")!;
    const canvas = container.querySelector("canvas")!;
    Object.defineProperty(element, "duration", { configurable: true, value: 5 });
    await act(async () => element.dispatchEvent(new Event("durationchange")));
    const progress = container.querySelector<HTMLElement>('[aria-label="时间轴"]')!;
    vi.spyOn(progress, "getBoundingClientRect").mockReturnValue({ left: 0, width: 100 } as DOMRect);
    const seek = async (time: number) => {
      await act(async () => progress.dispatchEvent(new MouseEvent("click", { bubbles: true, clientX: time / 5 * 100 })));
      expect(element.currentTime).toBe(time);
      await act(async () => element.dispatchEvent(new Event("timeupdate")));
    };
    expect(canvas.classList.contains("interactive")).toBe(true); // 与人工页相同，默认点击检测框选鼠。
    expect(container.textContent).not.toContain("画面选鼠");
    expect(element.controls).toBe(false);
    expect(container.querySelector('input[type="range"]')).toBeNull();
    expect(progress.closest(".video-wrap")).toBeNull();
    const controls = container.querySelector(".judgment-frame-controls")!;
    expect(controls.closest(".video-wrap")).toBeNull();
    expect([...controls.querySelectorAll("button")].map((button) => button.textContent)).toEqual(["▶ 播放 [Space]", "⟨ 退一帧 [←]", "进一帧 [→] ⟩"]);
    await act(async () => canvas.dispatchEvent(new MouseEvent("click", { bubbles: true, clientX: 80, clientY: 80 })));
    expect(play).toHaveBeenCalledOnce();
    await click("⏸ 暂停 [Space]");
    expect(pause).toHaveBeenCalled();
    await seek(0.5);
    const selectedBefore = container.querySelectorAll(".mouse-id-item.selected").length;
    await act(async () => canvas.dispatchEvent(new MouseEvent("click", { bubbles: true, clientX: 20, clientY: 20 })));
    expect(container.querySelectorAll(".mouse-id-item.selected").length).not.toBe(selectedBefore);
    expect(play).toHaveBeenCalledOnce(); // 命中鼠框不播放；空白才转发给视频。
    await click("▶ 播放 [Space]");
    expect(play).toHaveBeenCalledTimes(2);
    await seek(1);
    expect(paused).toBe(false);
    await click("进一帧 [→] ⟩");
    expect(element.currentTime).toBeCloseTo(1 + 1 / 30);
    await click("⟨ 退一帧 [←]");
    expect(element.currentTime).toBeCloseTo(1);
    expect(paused).toBe(false); // 人工页逐帧不强制暂停。
    await act(async () => element.dispatchEvent(new Event("timeupdate")));
    expect(controls.querySelector(".mono")?.textContent).toContain("帧 30");
    await act(async () => window.dispatchEvent(new KeyboardEvent("keydown", { code: "Space", bubbles: true })));
    expect(paused).toBe(true);
    await act(async () => window.dispatchEvent(new KeyboardEvent("keydown", { code: "ArrowRight", shiftKey: true, bubbles: true })));
    expect(element.currentTime).toBeCloseTo(1 + 10 / 30);
    await act(async () => container.querySelector("select")!.dispatchEvent(new KeyboardEvent("keydown", { code: "Space", bubbles: true })));
    expect(paused).toBe(true);
    await click("放弃未保存修改");
    await click("Track 修正");
    await seek(0.5);
    await act(async () => canvas.dispatchEvent(new MouseEvent("click", { bubbles: true, clientX: 20, clientY: 20 })));
    expect(container.querySelector(".identity-track.selected")?.textContent).toContain("12");
    await click("行为信息");
    expect(canvas.classList.contains("interactive")).toBe(true);
    expect(mocks.putJudgment).not.toHaveBeenCalled();
  });

  it.each([false, true])("常驻摘要即时反映草稿、角色和空值，切换模式仍显示（复核=%s）", async (review) => {
    await render(review);
    const summary = container.querySelector('[aria-label="当前行为摘要"]')!;
    expect(summary.closest('.judgment-side-header')).not.toBeNull();
    expect(summary.closest('[role="tabpanel"]')).toBeNull();
    expect(summary.textContent).toBe('行为类别：未选择参与对象：未选择');
    expect(summary.textContent).not.toContain('Track 12'); // 未知别名不会猜配。
    await selectCategory(7); await checkTrack(12); await checkTrack(31);
    expect(summary.textContent).toBe('行为类别：测试类别参与对象：Track 12、Track 31');
    await checkTrack(12);
    expect(summary.textContent).toBe('行为类别：测试类别参与对象：Track 31');
    await click('Track 修正');
    expect(container.querySelector('[aria-label="当前行为摘要"]')).toBe(summary);
    expect(summary.textContent).toContain('Track 31');
    await click('行为信息'); await selectCategory(8);
    expect(summary.textContent).toBe('行为类别：角色类别发起鼠：未选择接受鼠：未选择');
    await checkTrack(31, 0); await checkTrack(12, 1);
    expect([...summary.querySelectorAll('.participant-summary-item')].map((item) => item.textContent)).toEqual(['发起鼠：Track 31', '接受鼠：Track 12']);
    await click('Track 修正');
    expect(summary.textContent).toBe('行为类别：角色类别发起鼠：Track 31接受鼠：Track 12');
    expect(mocks.putJudgment).not.toHaveBeenCalled();
  });

  it("默认右栏行为信息，模式互斥渲染且保留草稿；视频与处置按钮始终在左主区", async () => {
    await render();
    const side = container.querySelector('.annotate-side')!;
    const main = container.querySelector('.annotate-main')!;
    const videoElement = main.querySelector('video');
    expect(side.querySelector('[role="tablist"]')?.getAttribute('aria-label')).toBe('判断工作模式');
    expect(side.querySelector('[role="tab"][aria-selected="true"]')?.textContent).toBe('行为信息');
    expect(side.querySelectorAll('[role="tabpanel"]')).toHaveLength(1);
    expect(side.querySelector('.judgment-fields')).not.toBeNull();
    expect(container.querySelector('.identity-panel')).toBeNull();
    expect(main.querySelector('select')).toBeNull();
    await selectCategory(7); await checkTrack(12);
    await click('Track 修正');
    expect(side.querySelector('[role="tab"][aria-selected="true"]')?.textContent).toBe('Track 修正');
    expect(side.querySelectorAll('[role="tabpanel"]')).toHaveLength(1);
    expect(side.querySelector('.identity-panel')).not.toBeNull();
    expect(container.querySelector('.judgment-fields')).toBeNull();
    expect(main.querySelector('video')).toBe(videoElement);
    expect([...main.querySelectorAll('.judgment-player-controls button')].map((button) => button.textContent)).toEqual(['▶ 播放 [Space]', '⟨ 退一帧 [←]', '进一帧 [→] ⟩', '通过', '不可用']);
    expect(side.textContent).not.toContain('不可用');
    await click('行为信息');
    expect(container.querySelector('select')?.value).toBe('7');
    expect(container.querySelectorAll('.mouse-id-item.selected')).toHaveLength(1);
    expect(container.querySelector('.identity-panel')).toBeNull();
    const behaviorTab = side.querySelector<HTMLButtonElement>('[role="tab"][aria-selected="true"]')!;
    await act(async () => behaviorTab.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true })));
    expect(side.querySelector('[role="tab"][aria-selected="true"]')?.textContent).toBe('Track 修正');
    expect(document.activeElement?.textContent).toBe('Track 修正');
    expect(mocks.putJudgment).not.toHaveBeenCalled();
  });

  it("未知别名即使同名也不猜配；无旧快捷键和通用标注操作", async () => {
    await render();
    expect(container.querySelector("select")?.value).toBe("");
    expect(container.textContent).toContain("测试类别");
    expect(container.textContent).toContain("15–74");
    await act(async () => { window.dispatchEvent(new KeyboardEvent("keydown", { code: "Digit1", key: "1" })); window.dispatchEvent(new KeyboardEvent("keydown", { code: "Delete", key: "Delete" })); });
    expect(container.querySelector("select")?.value).toBe("");
    expect(mocks.putJudgment).not.toHaveBeenCalled();
    expect(container.querySelector('input[type="number"]')).toBeNull();
    expect(container.textContent).not.toContain("新增行为");
    await selectCategory(8);
    expect(container.querySelector('.role-track-chip')).toBeNull();
    expect(container.textContent).not.toContain("原始建议");
    expect(container.querySelector("pre")).toBeNull();
    const overlay = mocks.overlay.mock.calls[mocks.overlay.mock.calls.length - 1][0];
    expect(overlay.video).toBe(container.querySelector("video"));
    expect(overlay.showOnlySelected).toBe(false);
    expect(overlay.selectedIds).toEqual([]);
    expect(mocks.media.mock.calls.some(([input]) => input.videoId === 4)).toBe(true);
    await checkTrack(31, 0); await checkTrack(12, 1);
    const pass = [...container.querySelectorAll("button")].find((button) => button.textContent === "通过")!;
    expect(pass.closest('.judgment-player-controls')).not.toBeNull();
    expect(pass.closest('.judgment-player-controls')?.textContent).toContain("退一帧");
    expect(pass.closest('.judgment-player-controls')?.textContent).toContain("进一帧");
    await click("通过");
    expect(mocks.putJudgment.mock.calls[0][2]).toEqual({ judgment_status: "usable", category_id: 8, participant_roles: { role_project_actor: [31], role_project_target: [12] }, ...judgmentVersions(pending()) });
    expect(mocks.putJudgment.mock.calls[0][2]).not.toHaveProperty("mouse_ids");
    expect(mocks.submitVideoForReview.mock.calls[0][2]).toMatchObject({ expected_annotation_revision: 2 });
    expect(container.textContent).toContain("已提交复核，尚未最终通过");
    expect([...container.querySelectorAll('button')].some((button) => button.textContent === '通过')).toBe(false);
  });

  it("首次已知类别预填参与鼠而不写接口；人工修改经异步刷新及模式切换仍保留", async () => {
    mocks.listCategories.mockResolvedValue([{ ...unordered, name: "Together" }]);
    mocks.getJudgment.mockResolvedValue({ ...pending(), input: { ...pending().input, behavior: "一起" } });
    function Refreshable() {
      const [refreshKey, setRefreshKey] = useState(0);
      return <><button onClick={() => setRefreshKey((key) => key + 1)}>刷新上下文</button><HeuristicJudgmentPanel projectId={1} video={video} project={project} refreshKey={String(refreshKey)} /></>;
    }
    await act(async () => root.render(<RouterProvider router={createMemoryRouter([{ path: "/", element: <Refreshable /> }])} />));
    expect(container.querySelector("select")?.value).toBe("7");
    expect(container.querySelectorAll('.mouse-id-item.selected')).toHaveLength(2);
    expect(container.textContent).not.toContain('有未保存的修改');
    expect(mocks.putJudgment).not.toHaveBeenCalled();
    expect(mocks.submitVideoForReview).not.toHaveBeenCalled();
    await checkTrack(12);
    let resolve!: (value: Judgment) => void;
    mocks.getJudgment.mockImplementationOnce(() => new Promise<Judgment>((done) => { resolve = done; }));
    await click('刷新上下文');
    await act(async () => resolve({ ...pending(), selection: { start_frame: 15, end_frame: 74, annotation_id: 10, category_id: 7, mouse_ids: [12], participant_roles: {} } }));
    expect(container.querySelectorAll('.mouse-id-item.selected')).toHaveLength(1);
    expect(container.querySelector('[aria-label="当前行为摘要"]')?.textContent).toContain('Track 31');
    expect(container.querySelector('[aria-label="当前行为摘要"]')?.textContent).not.toContain('Track 12');
    await click('Track 修正'); await click('行为信息');
    expect(container.querySelector('[aria-label="当前行为摘要"]')?.textContent).toContain('Track 31');
    expect(container.textContent).toContain('有未保存的修改');
    expect(mocks.putJudgment).not.toHaveBeenCalled();
    expect(mocks.submitVideoForReview).not.toHaveBeenCalled();
  });

  it("首次有向角色缺失保留待分配，不猜方向；人工分配遇409仍保留项目角色key", async () => {
    mocks.listCategories.mockResolvedValue([{ ...roleBased, name: "Snout-head_contact", role_definitions: roleBased.role_definitions.map((role, index) => ({ ...role, name: index ? "Head_contacted" : "Snout_contacting" })) }]);
    const value = { ...pending(), input: { ...pending().input, behavior: "Snout-head_contact", canonical_behavior: "nose_head_contact", participants: [], actor_id: -1, target_id: -1 } };
    mocks.getJudgment.mockResolvedValue(value);
    mocks.putJudgment.mockRejectedValueOnce(new ApiError(409, "版本冲突"));
    await render();
    expect(container.querySelector('select')?.value).toBe('8');
    expect(container.querySelector('[aria-label="当前行为摘要"]')?.textContent).toContain('待分配：Track 12、Track 31');
    expect(container.querySelector('.role-slot-chips .role-track-chip')).toBeNull();
    expect([...container.querySelectorAll<HTMLButtonElement>('button')].find((button) => button.textContent === '通过')?.disabled).toBe(true);
    expect(mocks.putJudgment).not.toHaveBeenCalled();
    await checkTrack(31, 0); await checkTrack(12, 1);
    await click('通过');
    expect(mocks.putJudgment).toHaveBeenCalledOnce();
    expect(mocks.putJudgment.mock.calls[0][2].participant_roles).toEqual({ role_project_actor: [31], role_project_target: [12] });
    expect(container.querySelector('[aria-label="当前行为摘要"]')?.textContent).toContain('Snout_contacting：Track 31Head_contacted：Track 12');
    expect(mocks.submitVideoForReview).not.toHaveBeenCalled();
  });

  it("现有selection覆盖已知input，首次已知方向仅预填不保存", async () => {
    const category = { ...roleBased, name: 'Approach', role_definitions: roleBased.role_definitions.map((role, index) => ({ ...role, name: index ? 'Approached' : 'Approaching' })) };
    const value: Judgment = { ...pending(), input: { ...pending().input, behavior: 'approach', actor_id: 31, target_id: 12 } };
    mocks.listCategories.mockResolvedValue([unordered, category]);
    mocks.getJudgment.mockResolvedValue({ ...value, selection: { start_frame: 15, end_frame: 74, annotation_id: 10, category_id: 7, mouse_ids: [12], participant_roles: {} } });
    await render();
    expect(container.querySelector('select')?.value).toBe('7');
    expect(container.querySelector('[aria-label="当前行为摘要"]')?.textContent).toBe('行为类别：测试类别参与对象：Track 12');
    await act(async () => root.unmount()); root = createRoot(container);
    mocks.getJudgment.mockResolvedValue(value);
    await render();
    expect(container.querySelector('[aria-label="当前行为摘要"]')?.textContent).toBe('行为类别：ApproachApproaching：Track 31Approached：Track 12');
    expect(mocks.putJudgment).not.toHaveBeenCalled();
    expect(mocks.submitVideoForReview).not.toHaveBeenCalled();
  });

  it("首次预填后的merge刷新不重新消费input或复用旧ID", async () => {
    mocks.listCategories.mockResolvedValue([{ ...unordered, name: 'Together' }]);
    mocks.getJudgment.mockResolvedValue({ ...pending(), input: { ...pending().input, behavior: 'Together' } });
    mocks.checkIdentityEdit.mockResolvedValue({ operation: 'merge', retained_display_track_id: 31 });
    mocks.commitIdentityEdit.mockImplementation(async () => { mocks.getCorrectedTracks.mockResolvedValue({ items: [{ display_track_id: 31 }], pages: 1 }); });
    await render();
    expect(container.querySelector('select')?.value).toBe('7');
    await click('Track 修正');
    await act(async () => { container.querySelectorAll<HTMLButtonElement>('.identity-track').forEach((button) => button.click()); });
    await click('Merge 所选'); await click('确认执行');
    await click('行为信息');
    expect(container.querySelector('select')?.value).toBe('');
    expect(container.querySelector('[aria-label="当前行为摘要"]')?.textContent).not.toContain('Track 12');
    expect(mocks.putJudgment).not.toHaveBeenCalled();
    expect(mocks.submitVideoForReview).not.toHaveBeenCalled();
  });

  it("首次判断可直接不可用，保留证据、无删除、无复核提交且不可恢复", async () => {
    await render();
    await click("不可用");
    expect(mocks.putJudgment.mock.calls[0][2]).toEqual({ judgment_status: "unusable", ...judgmentVersions(pending()) });
    expect(container.textContent).toContain("只读，不可重新打开或恢复");
    expect(container.textContent).not.toContain("提交复核");
    expect(container.querySelector("select")?.disabled).toBe(false); // fieldset 负责原生禁用
    expect(container.querySelector("select")?.closest("fieldset")?.disabled).toBe(true);
    expect(container.textContent).not.toContain("原始建议");
    expect(mocks.submitVideoForReview).not.toHaveBeenCalled();
  });

  it("复核同面板直接改角色，用当前快照 CAS 保存并触发父页刷新（允许自审）", async () => {
    const submitted: Judgment = { ...pending(), workflow_status: "submitted", judgment_status: "usable", submission_id: 42, decision_revision: 3, selection: { start_frame: 15, end_frame: 74, annotation_id: 10, category_id: 7, mouse_ids: [12], participant_roles: {} } };
    mocks.getJudgment.mockResolvedValue(submitted);
    mocks.putJudgment.mockResolvedValue({ ...submitted, submission_id: 43, decision_revision: 0, annotation_revision: 2 });
    const refreshed = vi.fn().mockResolvedValue(undefined);
    await render(true, refreshed);
    await selectCategory(8); await checkTrack(31, 0); await checkTrack(12, 1);
    await click('Track 修正');
    expect(container.querySelector('.annotate-side .identity-panel')).not.toBeNull();
    expect(container.querySelector('.judgment-fields')).toBeNull();
    expect([...container.querySelectorAll('.annotate-main button')].some((button) => button.textContent === '保存修改并刷新快照')).toBe(false);
    await click('行为信息');
    expect([...container.querySelectorAll('.annotate-side button')].some((button) => button.textContent === '保存修改并刷新快照')).toBe(true);
    expect(container.querySelector('.identity-panel')).toBeNull();
    await click("保存修改并刷新快照");
    expect(mocks.putJudgment.mock.calls[0][2]).toMatchObject({ expected_submission_id: 42, expected_decision_revision: 3, expected_annotation_revision: 1 });
    expect(refreshed).toHaveBeenCalledOnce();
    expect(container.textContent).toContain("已生成新快照，请重新裁决");
    expect(container.textContent).not.toContain("重新打开审核");
    expect([...container.querySelectorAll('.judgment-disposition-actions button')].map((button) => button.textContent)).toEqual(['通过', '不可用', '退回']);
    expect(container.querySelector('.annotate-side .judgment-disposition-actions')).toBeNull();
  });

  it("split 歧义先预览，显式确认后才提交，包含判断 CAS 和确认后的参与关系", async () => {
    const usable = { ...pending(), judgment_status: "usable" as const, selection: { start_frame: 15, end_frame: 74, annotation_id: 10, category_id: 7, mouse_ids: [12], participant_roles: {} } };
    mocks.getJudgment.mockResolvedValue(usable);
    mocks.checkIdentityEdit.mockResolvedValue({ operation: "split", new_display_track_id: 32, participant_confirmation_required: true, proposed_selection: null });
    await render();
    await click("Track 修正");
    await act(async () => container.querySelector<HTMLButtonElement>(".identity-track")!.click());
    await click("从当前帧 Split");
    expect(mocks.checkIdentityEdit.mock.calls[0][2]).toEqual({ operation: "split", track_ids: [12], frame: 15, ...judgmentVersions(usable) });
    expect(mocks.commitIdentityEdit).not.toHaveBeenCalled();
    expect([...container.querySelectorAll("button")].find((button) => button.textContent === "确认执行")?.disabled).toBe(true);
    const explicit = [...container.querySelectorAll("label")].find((label) => label.textContent?.includes("我已核对并确认"))!.querySelector("input")!;
    await act(async () => explicit.click());
    await click("确认执行");
    expect(mocks.commitIdentityEdit.mock.calls[0][2]).toMatchObject({ expected_annotation_revision: 1, confirmed_selection: judgmentSelection(unordered, [12], {}) });
  });

  it("已完成复核完全只读，不提供修改、ID执行或重新打开", async () => {
    mocks.getJudgment.mockResolvedValue({ ...pending(), workflow_status: "approved", judgment_status: "usable", submission_id: 43, selection: { start_frame: 15, end_frame: 74, annotation_id: 10, category_id: 7, mouse_ids: [12], participant_roles: {} } });
    await render(true);
    expect(container.querySelector("select")?.closest("fieldset")?.disabled).toBe(true);
    expect(container.textContent).toContain("只读，不可重新打开或恢复");
    expect(container.textContent).not.toContain("保存修改并刷新快照");
    expect(container.textContent).not.toContain("预览 Merge");
    expect(container.textContent).not.toContain("重新打开审核");
    expect([...container.querySelectorAll<HTMLButtonElement>('.judgment-disposition-actions button')].every((button) => button.disabled)).toBe(true);
  });

  it("保存冲突刷新CAS而保留选择，不自动重试或提交", async () => {
    const usable: Judgment = { ...pending(), judgment_status: "usable", annotation_revision: 5, selection: { start_frame: 15, end_frame: 74, annotation_id: 10, category_id: 7, mouse_ids: [12], participant_roles: {} } };
    mocks.getJudgment.mockResolvedValue(usable);
    mocks.putJudgment.mockRejectedValueOnce(new ApiError(409, "版本冲突"));
    await render();
    await checkTrack(31);
    await click("通过");
    expect(mocks.putJudgment).toHaveBeenCalledOnce();
    expect(container.textContent).toContain("未自动重试");
    expect(container.querySelectorAll('.mouse-id-item.selected')).toHaveLength(2);
    expect(mocks.submitVideoForReview).not.toHaveBeenCalled();
  });

  it("提交失败保留已保存选择，用保存返回的CAS提交，双击不重入", async () => {
    let resolve!: (value: Judgment) => void;
    mocks.putJudgment.mockImplementation(() => new Promise<Judgment>((done) => { resolve = done; }));
    mocks.submitVideoForReview.mockRejectedValue(new ApiError(500, "提交失败"));
    await render(); await selectCategory(7); await checkTrack(12);
    const button = [...container.querySelectorAll('button')].find((item) => item.textContent === '通过')!;
    await act(async () => { button.click(); button.click(); });
    expect(mocks.putJudgment).toHaveBeenCalledOnce();
    expect(button.disabled).toBe(true);
    const saved: Judgment = { ...pending(), judgment_status: "usable", annotation_revision: 9, selection: { start_frame: 15, end_frame: 74, annotation_id: 10, category_id: 7, mouse_ids: [12], participant_roles: {} } };
    await act(async () => resolve(saved));
    expect(mocks.submitVideoForReview).toHaveBeenCalledWith(1, 4, judgmentVersions(saved));
    expect(container.querySelectorAll('.mouse-id-item.selected')).toHaveLength(1);
    expect(container.textContent).toContain("提交失败");
    expect(button.disabled).toBe(false);
  });

  it("复用人工角色槽位的锁定、容量、移位确认和类别重选，不开放抑制", async () => {
    await render(); await selectCategory(8);
    expect(container.querySelectorAll<HTMLButtonElement>('.role-slot')[1].disabled).toBe(true);
    await checkTrack(12, 0); await checkTrack(31, 0);
    expect(container.textContent).toContain("已达到最多");
    await checkTrack(12, 1);
    expect(mocks.confirm).toHaveBeenCalledWith(expect.objectContaining({ confirmLabel: "移至当前角色" }));
    expect(container.querySelector('.role-track-chip')?.textContent).toContain("接受鼠");
    await selectCategory(7);
    expect(container.querySelector('.role-track-chip')).toBeNull();
    expect(container.querySelectorAll('.mouse-id-item.selected')).toHaveLength(0);
    expect(container.textContent).not.toContain("忽略整个 track");
    expect(container.textContent).not.toContain("Ctrl+Z");
  });

  it("merge冲突阻止确认与执行；无冲突也先预览再执行", async () => {
    mocks.checkIdentityEdit.mockResolvedValueOnce({ operation: "merge", conflict_frames: [2] }).mockResolvedValueOnce({ operation: "merge", retained_display_track_id: 12 });
    await render();
    await click("Track 修正");
    await act(async () => { container.querySelectorAll<HTMLButtonElement>('.identity-track').forEach((button) => button.click()); });
    await click("Merge 所选");
    expect(container.textContent).toContain("Merge 冲突");
    expect([...container.querySelectorAll("button")].some((button) => button.textContent === "确认执行")).toBe(false);
    expect(mocks.commitIdentityEdit).not.toHaveBeenCalled();
    await click("Merge 所选");
    expect(mocks.commitIdentityEdit).not.toHaveBeenCalled();
    await click("确认执行");
    expect(mocks.commitIdentityEdit).toHaveBeenCalledWith(1, 4, { operation: "merge", track_ids: [12, 31], ...judgmentVersions(pending()) });
  });

  it("复核唯一主区三按钮：通过先单条裁决再以返回CAS最终发布，不调用判断提交", async () => {
    mocks.getJudgment.mockResolvedValue(reviewJudgment());
    await render(true);
    const actions = container.querySelector('.annotate-main .player-controls [aria-label="启发式复核决策"]')!;
    expect([...actions.querySelectorAll('button')].map((button) => button.textContent)).toEqual(['通过', '不可用', '退回']);
    expect(container.querySelector('.annotate-side textarea')).toBeNull();
    expect(container.querySelector('.annotate-main textarea')).not.toBeNull();
    await click('通过');
    expect(mocks.confirm).toHaveBeenCalledWith(expect.objectContaining({ title: '确认最终通过？' }));
    expect(mocks.putBehaviorDecision).toHaveBeenCalledWith(1, 4, 42, 10, { status: 'approved', feedback: null, expected_decision_revision: 3 });
    expect(mocks.createVideoReview).toHaveBeenCalledWith(1, 4, { result: 'approved', comment: null, expected_submission_id: 42, expected_decision_revision: 4 });
    expect(mocks.putJudgment).not.toHaveBeenCalled();
    expect(mocks.submitVideoForReview).not.toHaveBeenCalled();
    expect(container.textContent).toContain('复核已最终通过');
  });

  it("退回空原因阻断，有原因才裁决并发布rejected", async () => {
    mocks.getJudgment.mockResolvedValue(reviewJudgment());
    await render(true);
    const buttons = [...container.querySelectorAll<HTMLButtonElement>('.judgment-disposition-actions button')];
    expect(buttons[1].disabled).toBe(false);
    expect(buttons[2].disabled).toBe(true);
    await click('退回');
    expect(mocks.putBehaviorDecision).not.toHaveBeenCalled();
    await feedback('   ');
    expect(buttons[2].disabled).toBe(true);
    await feedback('  参与鼠需要核对  ');
    await click('退回');
    expect(mocks.putBehaviorDecision).toHaveBeenCalledWith(1, 4, 42, 10, { status: 'rejected', feedback: '参与鼠需要核对', expected_decision_revision: 3 });
    expect(mocks.createVideoReview).toHaveBeenCalledWith(1, 4, { result: 'rejected', comment: '参与鼠需要核对', expected_submission_id: 42, expected_decision_revision: 4 });
    expect(mocks.withdrawVideo).not.toHaveBeenCalled();
    expect(mocks.putJudgment).not.toHaveBeenCalled();
  });

  it("复核不可用直接调用现有review API，带当前CAS且不撤回、不伪造单条退回", async () => {
    mocks.getJudgment.mockResolvedValue(reviewJudgment());
    await render(true); await click('不可用');
    expect(mocks.confirm).toHaveBeenCalledWith(expect.objectContaining({ confirmLabel: '标记不可用', danger: true }));
    expect(mocks.createVideoReview).toHaveBeenCalledWith(1, 4, { result: 'unusable', comment: null, expected_submission_id: 42, expected_decision_revision: 3 });
    expect(mocks.putBehaviorDecision).not.toHaveBeenCalled();
    expect(mocks.withdrawVideo).not.toHaveBeenCalled();
    expect(mocks.putJudgment).not.toHaveBeenCalled();
    expect(container.textContent).toContain('已标记不可用，不进入导出');
    expect([...container.querySelectorAll<HTMLButtonElement>('.judgment-disposition-actions button')].every((button) => button.disabled)).toBe(true);
  });

  it("复核快照变更只刷新不裁决；发布失败不假报最终成功且保留意见", async () => {
    mocks.getJudgment.mockResolvedValue(reviewJudgment());
    mocks.getBehaviorReviewState.mockResolvedValueOnce({ submission_id: 43, submission_status: 'submitted', decision_revision: 0, annotations: [{ id: 11 }] });
    await render(true); await feedback('原因'); await click('退回');
    expect(mocks.putBehaviorDecision).not.toHaveBeenCalled();
    expect(mocks.createVideoReview).not.toHaveBeenCalled();
    expect(container.querySelector('textarea')?.value).toBe('原因');
    await click('放弃未保存修改');
    mocks.createVideoReview.mockRejectedValueOnce(new ApiError(500, '发布失败'));
    await click('退回');
    expect(container.textContent).toContain('最终结果尚未确认');
    expect(container.textContent).not.toContain('已退回判断');
    expect(container.querySelector('textarea')?.value).toBe('原因');
  });

  it("复核确认期间防重入，确认取消不发裁决和发布请求", async () => {
    mocks.getJudgment.mockResolvedValue(reviewJudgment());
    let resolve!: (value: boolean) => void;
    mocks.confirm.mockImplementationOnce(() => new Promise<boolean>((done) => { resolve = done; }));
    await render(true);
    const button = [...container.querySelectorAll<HTMLButtonElement>('.judgment-disposition-actions button')][0];
    await act(async () => { button.click(); button.click(); });
    expect(mocks.confirm).toHaveBeenCalledOnce();
    expect(button.disabled).toBe(true);
    expect(mocks.getBehaviorReviewState).not.toHaveBeenCalled();
    await act(async () => resolve(false));
    expect(mocks.putBehaviorDecision).not.toHaveBeenCalled();
    expect(mocks.createVideoReview).not.toHaveBeenCalled();
    expect(button.disabled).toBe(false);
  });
});

it.each([false, true])("Project 2 调整攻击范围并确认短区间 review=%s", async review => {
  const state = pending();
  state.input.frame_count = 90;
  state.selection = { annotation_id: 10, category_id: 7, mouse_ids: [12], participant_roles: {}, start_frame: 10, end_frame: 70 };
  if (review) Object.assign(state, { workflow_status: "submitted", submission_id: 42 });
  mocks.getJudgment.mockResolvedValue(state);
  mocks.listCategories.mockResolvedValue([{ ...unordered, name: "攻击" }]);
  await render(review, undefined, 2);
  const [start, end] = container.querySelectorAll<HTMLInputElement>('input[type="number"]');
  expect(start.value).toBe("10");
  const player = container.querySelector("video")!;
  player.currentTime = 3;
  await act(async () => { window.dispatchEvent(new KeyboardEvent("keydown", { code: "KeyD" })); });
  expect(end.value).toBe("89");
  await act(async () => { window.dispatchEvent(new KeyboardEvent("keydown", { code: "ArrowLeft" })); });
  await click("设置开始 [S]");
  expect(start.value).toBe("88");
  async function change(input: HTMLInputElement, value: string) {
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
  }
  const save = review ? "保存修改并刷新快照" : "保存修改";
  await change(start, "0");
  await change(end, "90");
  await click(save);
  expect(mocks.putJudgment).not.toHaveBeenCalled();
  await change(end, "13");
  mocks.confirm.mockResolvedValueOnce(false);
  await click(save);
  expect(mocks.confirm).toHaveBeenCalledWith(expect.objectContaining({ title: "攻击区间不足 0.5 秒" }));
  expect(mocks.putJudgment).not.toHaveBeenCalled();
  await change(end, "14");
  await click(save);
  expect(mocks.confirm).toHaveBeenCalledTimes(1);
  expect(mocks.putJudgment).toHaveBeenCalledWith(2, 4, expect.objectContaining({ start_frame: 0, end_frame: 14 }));
});
