export interface VideoOverlayGeometry {
  cssW: number;
  cssH: number;
  sourceW: number;
  sourceH: number;
  scale: number;
  ox: number;
  oy: number;
}

export interface VideoOverlayPoint {
  x: number;
  y: number;
}

export function getVideoOverlayGeometry(
  element: Pick<HTMLElement, "clientWidth" | "clientHeight" | "getBoundingClientRect"> | null,
  video: Pick<HTMLVideoElement, "videoWidth" | "videoHeight" | "getBoundingClientRect"> | null,
  sourceWidth?: number | null,
  sourceHeight?: number | null,
): VideoOverlayGeometry | null {
  if (!element || !video) return null;
  const cssW = element.clientWidth;
  const cssH = element.clientHeight;
  const sourceW = sourceWidth || video.videoWidth;
  const sourceH = sourceHeight || video.videoHeight;
  if (!cssW || !cssH || !sourceW || !sourceH) return null;
  const overlayRect = element.getBoundingClientRect();
  const videoRect = video.getBoundingClientRect();
  // A min-height on the wrapper can make the overlay taller than the video.
  // Reuse the same contain transform, but anchor it to the actual video box.
  const hasVideoRect = videoRect.width > 0 && videoRect.height > 0;
  const width = hasVideoRect ? videoRect.width : cssW;
  const height = hasVideoRect ? videoRect.height : cssH;
  const scale = Math.min(width / sourceW, height / sourceH);
  const ox = (hasVideoRect ? videoRect.left - overlayRect.left : 0) + (width - sourceW * scale) / 2;
  const oy = (hasVideoRect ? videoRect.top - overlayRect.top : 0) + (height - sourceH * scale) / 2;
  return { cssW, cssH, sourceW, sourceH, scale, ox, oy };
}

export function sourceToOverlay(point: VideoOverlayPoint, geometry: VideoOverlayGeometry): VideoOverlayPoint {
  return { x: geometry.ox + point.x * geometry.scale, y: geometry.oy + point.y * geometry.scale };
}

export function clientToSource(
  clientX: number,
  clientY: number,
  rect: Pick<DOMRect, "left" | "top">,
  geometry: VideoOverlayGeometry,
): VideoOverlayPoint {
  return {
    x: Math.min(geometry.sourceW, Math.max(0, (clientX - rect.left - geometry.ox) / geometry.scale)),
    y: Math.min(geometry.sourceH, Math.max(0, (clientY - rect.top - geometry.oy) / geometry.scale)),
  };
}
