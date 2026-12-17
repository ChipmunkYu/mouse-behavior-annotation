// @vitest-environment jsdom
import { act } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const api = vi.hoisted(() => ({ listProjects: vi.fn(), listAssignees: vi.fn(), listVideoPage: vi.fn(), getAssignmentStats: vi.fn(), claimVideos: vi.fn(), claimVideo: vi.fn(), batchAssignVideos: vi.fn(), createVideo: vi.fn(), deleteVideo: vi.fn(), releaseVideo: vi.fn() }));
vi.mock("../api", () => api);
vi.mock("../components/VideoUploadPanel", () => ({ default: () => null }));
vi.mock("../components/VideoPreviewDialog", () => ({ default: () => null }));
vi.mock("../components/MediaStatusPanel", () => ({ MediaStatusSummary: () => null }));
vi.mock("../upload/UploadManagerContext", () => ({ useProjectUploadVersion: () => 0 }));
vi.mock("../hooks/useVideoMarqueeSelection", () => ({ useVideoMarqueeSelection: () => ({ interactionEnabled: false, gridRef: { current: null }, gridPointerHandlers: {}, selectCard: vi.fn(), cancelGesture: vi.fn() }) }));
import VideosPage from "./VideosPage";

let root: Root;
let container: HTMLDivElement;
async function click(text: string) {
  const button = [...container.querySelectorAll("button")].find((item) => item.textContent === text);
  expect(button, text).toBeDefined();
  await act(async () => button!.click());
}
async function change(selector: string, value: string) {
  await act(async () => {
    const input = container.querySelector<HTMLInputElement | HTMLSelectElement>(selector)!;
    Object.getOwnPropertyDescriptor(input instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new Event(input instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
  });
  if (selector.includes("按文件名搜索")) await act(async () => { await new Promise((resolve) => setTimeout(resolve, 350)); });
}
function selectedIds() { return [...container.querySelectorAll<HTMLInputElement>('.card-select input:checked')].map((input) => Number(input.closest<HTMLElement>('[data-video-id]')!.dataset.videoId)); }

beforeEach(async () => {
  vi.resetAllMocks();
  api.listProjects.mockResolvedValue([{ id: 1, name: "演示", role: "member", membership_id: 1 }]);
  api.listAssignees.mockResolvedValue([{ membership_id: 1, username: "demo" }]);
  api.getAssignmentStats.mockResolvedValue({ total: 25, unassigned: 25, claimable: 25 });
  api.listVideoPage.mockImplementation(async (_pid, params) => {
    const items = Array.from({ length: 25 }, (_, i) => ({ id: i + 1, filename: `clip-${i < 3 ? 'match' : 'other'}-${i + 1}.mp4`, workflow_status: "draft", source: "heuristic", playback_status: "ready" })).filter((v) => !params.q || v.filename.includes(params.q));
    return { items, total: items.length, page: params.page, page_size: 50 };
  });
  api.claimVideos.mockResolvedValue({ claimed_count: 10 });
  container = document.createElement("div"); document.body.appendChild(container); root = createRoot(container);
  await act(async () => root.render(<MemoryRouter initialEntries={["/projects/1/videos"]}><Routes><Route path="/projects/:projectId/videos" element={<VideosPage/>}/></Routes></MemoryRouter>));
  await click("待领取25");
});
afterEach(async () => { await act(async () => root.unmount()); container.remove(); });

it("默认只选前10个，换档不改变选择，再点替换；仍可手动调整并经确认才领取", async () => {
  expect(container.querySelector('select[aria-label="每批选中数量"]')).toHaveProperty("value", "10");
  expect(container.querySelector('input[aria-label="全选当前搜索结果中的待领取视频"]')).toBeNull();
  await click("批量选中");
  expect(selectedIds()).toEqual(Array.from({ length: 10 }, (_, i) => i + 1));
  expect(api.claimVideos).not.toHaveBeenCalled();
  await change('[aria-label="每批选中数量"]', "20");
  expect(selectedIds()).toHaveLength(10);
  await click("批量选中"); await click("批量选中");
  expect(selectedIds()).toHaveLength(20);
  await change('[aria-label="每批选中数量"]', "5"); await click("批量选中");
  expect(selectedIds()).toEqual([1, 2, 3, 4, 5]);
  await act(async () => container.querySelector<HTMLInputElement>('.card-select input')!.click());
  expect(selectedIds()).toEqual([2, 3, 4, 5]);
  await click("领取所选");
  expect(container.querySelector('[role="dialog"]')?.textContent).toContain("领取所选 4 个视频");
  expect(api.claimVideos).not.toHaveBeenCalled();
  await click("取消 [Esc]");
  expect(api.claimVideos).not.toHaveBeenCalled();
  await click("领取所选"); await click("确认领取 [Enter]");
  expect(api.claimVideos).toHaveBeenCalledWith(1, { video_ids: [2, 3, 4, 5] });
});

it("只选搜索结果，不足一批全选剩余；来源筛选后的列表同样生效", async () => {
  await change('[aria-label="按文件名搜索"]', "match"); await click("批量选中");
  expect(selectedIds()).toEqual([1, 2, 3]);
  await change('[aria-label="按文件名搜索"]', "");
  api.listVideoPage.mockResolvedValue({ items: [{ id: 99, filename: "manual.mp4", source: "manual", workflow_status: "draft", playback_status: "ready" }], total: 1, page: 1, page_size: 50 });
  await change('[aria-label="数据来源"]', "manual"); await click("批量选中");
  expect(selectedIds()).toEqual([99]);
  expect(api.listVideoPage).toHaveBeenLastCalledWith(1, expect.objectContaining({ source: "manual", view: "unassigned" }), expect.any(AbortSignal));
});

it("管理员保留全选入口，我的任务不出现批量选中", async () => {
  await click("我的任务");
  expect(container.querySelector('[aria-label="每批选中数量"]')).toBeNull();
  api.listProjects.mockResolvedValue([{ id: 1, name: "演示", role: "admin", membership_id: 1 }]);
  await click("待领取25");
  await click("刷新");
  expect(container.querySelector('[aria-label="每批选中数量"]')).toBeNull();
  expect(container.querySelector('[aria-label="全选本页可分配草稿视频"]')).not.toBeNull();
});
