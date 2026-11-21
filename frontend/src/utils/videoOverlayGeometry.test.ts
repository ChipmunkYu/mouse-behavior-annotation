import { describe, expect, it } from "vitest";
import { clientToSource, getVideoOverlayGeometry, sourceToOverlay } from "./videoOverlayGeometry";

const rect = (width: number, height: number, left = 0, top = 0) =>
  ({ width, height, left, top } as DOMRect);

describe("原图坐标与等比播放副本", () => {
  it.each([
    [1280, 720, 370, 270],
    [1280, 1024, 256, 384],
    [1000, 400, 350, 150],
  ])("5:4 副本适应 %sx%s 时保持点、框及点击往返", (width, height, x, y) => {
    const bounds = rect(width, height, 12, 34);
    const geo = getVideoOverlayGeometry(
      { clientWidth: width, clientHeight: height, getBoundingClientRect: () => bounds },
      { videoWidth: 900, videoHeight: 720, getBoundingClientRect: () => bounds },
      1280, 1024,
    )!;
    expect(sourceToOverlay({ x: 256, y: 384 }, geo)).toEqual({ x, y });
    const first = sourceToOverlay({ x: 128, y: 256 }, geo);
    const last = sourceToOverlay({ x: 384, y: 512 }, geo);
    expect((last.x - first.x) / (last.y - first.y)).toBeCloseTo(1);
    expect(clientToSource(x + bounds.left, y + bounds.top, bounds, geo)).toEqual({ x: 256, y: 384 });
    expect([geo.sourceW, geo.sourceH]).toEqual([1280, 1024]);
  });

  it("窄屏父容器最小高度不把画面或点击坐标下移", () => {
    const overlay = rect(254, 220, 10, 20);
    const video = rect(254, 203.2, 10, 20);
    const geo = getVideoOverlayGeometry(
      { clientWidth: 254, clientHeight: 220, getBoundingClientRect: () => overlay },
      { videoWidth: 900, videoHeight: 720, getBoundingClientRect: () => video },
      1280, 1024,
    )!;
    expect(geo.oy).toBeCloseTo(0);
    expect(sourceToOverlay({ x: 256, y: 384 }, geo).y).toBeCloseTo(76.2);
    expect(clientToSource(60.8, 96.2, overlay, geo).y).toBeCloseTo(384);
  });

  it("16:9 及视频相对叠加层的位置继续使用同一换算", () => {
    const overlay = rect(1000, 600, 20, 30);
    const video = rect(800, 450, 120, 80);
    const geo = getVideoOverlayGeometry(
      { clientWidth: 1000, clientHeight: 600, getBoundingClientRect: () => overlay },
      { videoWidth: 1280, videoHeight: 720, getBoundingClientRect: () => video },
      1920, 1080,
    )!;
    expect(sourceToOverlay({ x: 960, y: 540 }, geo)).toEqual({ x: 500, y: 275 });
    expect(clientToSource(520, 305, overlay, geo)).toEqual({ x: 960, y: 540 });
  });
});
