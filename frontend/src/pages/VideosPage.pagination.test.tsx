// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { Link, MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  listVideoPage: vi.fn(), listProjects: vi.fn(), listAssignees: vi.fn(), getAssignmentStats: vi.fn(),
  getMediaStatus: vi.fn(), batchAssignVideos: vi.fn(), claimVideo: vi.fn(), claimVideos: vi.fn(),
  createVideo: vi.fn(), deleteVideo: vi.fn(), releaseVideo: vi.fn(), generateMedia: vi.fn(),
}));
const cancelGesture = vi.hoisted(() => vi.fn());
vi.mock("../api", () => api);
vi.mock("../upload/UploadManagerContext", () => ({ useProjectUploadVersion: () => 0 }));
vi.mock("../components/VideoUploadPanel", () => ({ default: () => null }));
vi.mock("../components/VideoPreviewDialog", () => ({ default: () => null }));
vi.mock("../components/ConfirmDialog", () => ({ useConfirm: () => [null, vi.fn().mockResolvedValue(true)] }));
vi.mock("../hooks/useVideoMarqueeSelection", () => ({ useVideoMarqueeSelection: () => ({
  gridRef: { current: null }, interactionEnabled: false, rect: null,
  cancelGesture, selectCard: vi.fn(), gridPointerHandlers: {},
}) }));
import VideosPage from "./VideosPage";

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let host: HTMLDivElement;
let root: Root;
function Probe() { return <><output data-testid="location">{useLocation().search}</output><Link data-testid="other-project" to="/projects/3/videos">项目3</Link></>; }
function page(view = "mine", number = 1) {
  return { total: 1124, page: number, page_size: 50,
    items: Array.from({ length: 50 }, (_, i) => ({ id: number * 100 + i, project_id: 2,
      filename: `${view}-page${number}-${i}.mp4`, source: "manual", status: "uploaded",
      workflow_status: view === "unassigned" ? "draft" : "approved", annotation_revision: 1,
      assignee_membership_id: view === "unassigned" ? null : 1, playback_status: "ready",
      created_at: "2026-12-01T00:00:00", media_status: { total: 1, ready: 1, failed: 0, pending: 0, processing: 0 },
    })) };
}
async function mount(url = "/projects/2/videos") {
  await act(async () => {
    root.render(<MemoryRouter initialEntries={[url]}><Probe/><Routes>
      <Route path="/projects/:projectId/videos" element={<VideosPage/>}/>
    </Routes></MemoryRouter>);
  });
}
async function click(label: string) {
  const button = [...host.querySelectorAll("button")].find((b) => b.textContent?.startsWith(label));
  expect(button, label).toBeTruthy();
  await act(async () => { button!.click(); });
}
beforeEach(() => {
  vi.clearAllMocks();
  api.listProjects.mockResolvedValue([{ id: 2, name: "project", role: "member", membership_id: 1 }]);
  api.listAssignees.mockResolvedValue([{ membership_id: 1, username: "member" }]);
  api.getAssignmentStats.mockResolvedValue({ total: 2000, unassigned: 876, claimable: 876 });
  api.listVideoPage.mockImplementation(async (_pid, params) => page(params.view, params.page));
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); });

describe("有界视频库", () => {
  it("只渲染本页且卡片不发媒体请求，翻页不重拉基础资料", async () => {
    await mount();
    expect(host.querySelectorAll(".video-card")).toHaveLength(50);
    expect(host.textContent).toContain("共 1124 个");
    expect(host.textContent).toContain("视频片段：就绪 1/1");
    expect(api.listVideoPage).toHaveBeenCalledTimes(1);
    expect(api.getMediaStatus).not.toHaveBeenCalled();
    await click("下一页");
    expect(api.listVideoPage.mock.calls[api.listVideoPage.mock.calls.length - 1][1].page).toBe(2);
    expect(host.textContent).toContain("mine-page2-0.mp4");
    expect(api.listProjects).toHaveBeenCalledTimes(1);
    expect(api.listAssignees).toHaveBeenCalledTimes(1);
    expect(api.getAssignmentStats).toHaveBeenCalledTimes(1);
  });
  it("URL初始化待领取，批量20项仅作用本页，翻页清空", async () => {
    await mount("/projects/2/videos?view=unassigned&page=2");
    expect(api.listVideoPage.mock.calls[0][1]).toMatchObject({ view: "unassigned", page: 2 });
    const select = host.querySelector('[aria-label="每批选中数量"]') as HTMLSelectElement;
    expect([...select.options].map((o) => o.value)).toEqual(["5", "10", "20"]);
    await act(async () => { select.value = "20"; select.dispatchEvent(new Event("change", { bubbles: true })); });
    await click("批量选中");
    expect(host.querySelectorAll(".card-select input:checked")).toHaveLength(20);
    await click("下一页");
    expect(host.querySelectorAll(".card-select input:checked")).toHaveLength(0);
    expect(cancelGesture).toHaveBeenCalledTimes(2);
    expect(host.querySelector('[data-testid="location"]')!.textContent).toContain("page=3");
  });
  it("切Tab隐藏旧卡片，失败不把我的任务改成领取按钮", async () => {
    await mount();
    let reject!: (error: Error) => void;
    api.listVideoPage.mockImplementationOnce(() => new Promise((_resolve, fail) => { reject = fail; }));
    await click("待领取");
    expect(host.querySelectorAll(".video-card")).toHaveLength(0);
    await act(async () => { reject(new Error("HTTP 500")); });
    expect(host.textContent).toContain("视频列表加载失败");
    expect(host.textContent).not.toContain("mine-page1");
    expect(host.textContent).not.toContain("暂无待领取视频");
    expect(host.querySelectorAll(".card-actions button")).toHaveLength(0);
  });
  it("取消旧请求并忽略它后来返回的数据", async () => {
    let resolve!: (value: ReturnType<typeof page>) => void;
    api.listVideoPage.mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
    await mount();
    const signal = api.listVideoPage.mock.calls[0][2] as AbortSignal;
    await click("待领取");
    expect(signal.aborted).toBe(true);
    expect(host.textContent).toContain("unassigned-page1-0.mp4");
    await act(async () => { resolve(page("mine")); });
    expect(host.textContent).not.toContain("mine-page1-0.mp4");
    expect(host.textContent).toContain("unassigned-page1-0.mp4");
  });
  it("领取完成时刷新当前视图，而非操作开始时的旧视图", async () => {
    await mount("/projects/2/videos?view=unassigned");
    let complete!: () => void;
    api.claimVideo.mockImplementationOnce(() => new Promise<void>((done) => { complete = done; }));
    await click("领取任务");
    await click("我的任务");
    await act(async () => { complete(); });
    const calls = api.listVideoPage.mock.calls;
    expect(calls[calls.length - 1][1].view).toBe("mine");
    expect(host.textContent).toContain("mine-page1-0.mp4");
    expect(host.textContent).not.toContain("unassigned-page1-0.mp4");
  });
  it("旧项目操作完成后不把统计覆盖到新项目", async () => {
    api.listProjects.mockResolvedValue([{ id: 2, name: "project2", role: "member", membership_id: 1 },
      { id: 3, name: "project3", role: "member", membership_id: 1 }]);
    api.getAssignmentStats.mockImplementation(async (pid) => ({ total: pid === 2 ? 2222 : 3333, unassigned: 876, claimable: 876 }));
    await mount("/projects/2/videos?view=unassigned");
    let complete!: () => void;
    api.claimVideo.mockImplementationOnce(() => new Promise<void>((done) => { complete = done; }));
    await click("领取任务");
    await act(async () => { (host.querySelector('[data-testid="other-project"]') as HTMLAnchorElement).click(); });
    expect(host.querySelector(".assignment-summary")!.textContent).toContain("3333");
    await act(async () => { complete(); });
    expect(host.querySelector(".assignment-summary")!.textContent).toContain("3333");
    expect(host.querySelector(".assignment-summary")!.textContent).not.toContain("2222");
  });
});
