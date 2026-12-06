"""Submission-authoritative independent clip export contract."""
from __future__ import annotations

import json
import math
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .media import MediaCommandError

FILES = {"clip.mp4", "annotation.json", "tracks.json", "metadata.json"}
FORBIDDEN_KEYS = {
    "id", "annotation_id", "submission_id", "video_id", "revision", "review",
    "reviewer", "annotator", "user", "storage_key", "sha256", "server_path",
}
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                     *(f"LPT{i}" for i in range(1, 10))}


def safe_part(value: str, *, fallback: str = "untitled", limit: int = 80) -> str:
    """Create one portable path component (Unicode retained, controls/path syntax removed)."""
    value = unicodedata.normalize("NFKC", value or "")
    value = "".join("_" if ord(ch) < 32 or ch in '<>:"/\\|?*' else ch for ch in value)
    value = " ".join(value.split()).strip(" .")[:limit].rstrip(" .") or fallback
    if value.split(".", 1)[0].upper() in _WINDOWS_RESERVED:
        value = f"_{value}"
    return value


@dataclass(frozen=True)
class TracksSummary:
    """Bounded-memory facts validated while tracks.json is written."""
    frame_count: int
    valid_track_ids: frozenset[int]


def validate_track_frame(frame: dict, *, expected_frame: int, fps: float,
                         width: int, height: int) -> None:
    """Validate one tracks frame before it is serialized; never reload tracks.json."""
    if frame.get("frame") != expected_frame or not math.isclose(
            float(frame.get("time", -1)), expected_frame / fps, rel_tol=1e-9, abs_tol=1e-9):
        raise MediaCommandError("tracks frame/time sequence mismatch")
    detections = frame.get("detections")
    if not isinstance(detections, list):
        raise MediaCommandError("tracks detections must be an array")
    for detection in detections:
        if isinstance(detection.get("track_id"), bool) or not isinstance(detection.get("track_id"), int):
            raise MediaCommandError("tracks track_id must be an integer")
        box = detection.get("box")
        if (not isinstance(box, list) or len(box) != 4
                or not all(isinstance(value, (int, float)) and math.isfinite(value) for value in box)
                or not (0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height)):
            raise MediaCommandError("tracks box is outside clip pixels")
        for point in detection.get("keypoints", []):
            if (isinstance(point, list) and len(point) == 3 and point[:2] == [None, None]
                    and not isinstance(point[2], bool) and point[2] == 0):
                continue
            if (not isinstance(point, list) or len(point) != 3
                    or not all(isinstance(value, (int, float)) and math.isfinite(value) for value in point)
                    or not (0 <= point[0] <= width and 0 <= point[1] <= height and 0 <= point[2] <= 1)):
                raise MediaCommandError("tracks keypoint is invalid or outside clip pixels")
        confidence = detection.get("detection_confidence")
        if confidence is not None and (not isinstance(confidence, (int, float))
                                       or not math.isfinite(confidence)):
            raise MediaCommandError("tracks detection_confidence must be finite")
        if isinstance(detection.get("class_id"), bool) or not isinstance(detection.get("class_id"), int):
            raise MediaCommandError("tracks class_id must be an integer")
        _walk_forbidden(detection)


def transform_detection(raw, track_id: int, crop: tuple[int, int, int, int] | None,
                        width: int, height: int) -> dict | None:
    """Transform a detection to clip pixels.

    Boxes with no crop intersection are excluded; intersecting boxes are clamped. Keypoints are
    translated and clamped, and an out-of-frame keypoint receives confidence 0 (same list shape).
    """
    box = raw.box or {}
    if not all(k in box for k in ("x1", "y1", "x2", "y2")):
        return None
    ox, oy = (crop[0], crop[1]) if crop else (0, 0)
    x1, y1, x2, y2 = (float(box[k]) for k in ("x1", "y1", "x2", "y2"))
    x1, x2, y1, y2 = x1 - ox, x2 - ox, y1 - oy, y2 - oy
    if x2 <= 0 or y2 <= 0 or x1 >= width or y1 >= height:
        return None
    out_box = [max(0.0, x1), max(0.0, y1), min(float(width), x2), min(float(height), y2)]
    keypoints = []
    for point in raw.keypoints or []:
        if isinstance(point, dict):
            x, y, confidence = point.get("x_px"), point.get("y_px"), point.get("confidence")
        elif isinstance(point, list) and len(point) >= 3:
            x, y, confidence = point[:3]
        else:
            continue
        if x is None or y is None:
            keypoints.append([None, None, 0.0])
            continue
        x, y, confidence = float(x) - ox, float(y) - oy, float(confidence)
        outside = x < 0 or y < 0 or x > width or y > height
        keypoints.append([min(max(x, 0.0), float(width)), min(max(y, 0.0), float(height)),
                          0.0 if outside else confidence])
    return {"track_id": int(track_id), "box": out_box, "keypoints": keypoints,
            "detection_confidence": raw.detection_confidence,
            "class_id": raw.class_id}


def _walk_forbidden(value) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if key.lower() in FORBIDDEN_KEYS:
                raise MediaCommandError(f"forbidden export field: {key}")
            _walk_forbidden(child)
    elif isinstance(value, list):
        for child in value:
            _walk_forbidden(child)


def validate_clip_directory(directory: Path, probe: dict, summary: TracksSummary) -> None:
    if {path.name for path in directory.iterdir()} != FILES or not all(path.is_file() for path in directory.iterdir()):
        raise MediaCommandError("clip directory must contain exactly four files")
    annotation = json.loads((directory / "annotation.json").read_text(encoding="utf-8"))
    metadata = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
    _walk_forbidden([annotation, metadata])
    clip = metadata.get("clip", {})
    count = clip.get("frame_count")
    if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
        raise MediaCommandError("metadata clip frame_count must be a positive integer")
    canonical_fps = clip.get("fps")
    probe_fps = probe.get("fps")
    probe_duration = probe.get("duration")
    if (isinstance(canonical_fps, bool) or not isinstance(canonical_fps, (int, float))
            or not math.isfinite(canonical_fps) or canonical_fps <= 0):
        raise MediaCommandError("metadata clip fps must be finite and positive")
    if (isinstance(probe_fps, bool) or not isinstance(probe_fps, (int, float))
            or not math.isfinite(probe_fps) or probe_fps <= 0):
        raise MediaCommandError("ffprobe fps must be finite and positive")
    if (isinstance(probe_duration, bool) or not isinstance(probe_duration, (int, float))
            or not math.isfinite(probe_duration) or probe_duration <= 0):
        raise MediaCommandError("ffprobe duration must be finite and positive")
    for key in ("frame_count", "width", "height"):
        if key not in probe or clip.get(key) != probe.get(key):
            raise MediaCommandError(f"ffprobe {key} mismatch")
    tolerance = 1 / canonical_fps + 1e-6
    if count * abs(1 / probe_fps - 1 / canonical_fps) > tolerance:
        raise MediaCommandError("ffprobe fps mismatch")
    if abs(probe_duration - count / canonical_fps) > tolerance:
        raise MediaCommandError("ffprobe duration mismatch")
    fps, width, height = canonical_fps, clip["width"], clip["height"]
    frame_range = annotation.get("frame_range", {})
    if (summary.frame_count != count or not isinstance(frame_range, dict)
            or not (0 <= frame_range.get("start", -1) <= frame_range.get("end", -1) < count)):
        raise MediaCommandError("frame count/range mismatch")
    expected_time = {"start": frame_range["start"] / fps, "end": (frame_range["end"] + 1) / fps}
    time_range = annotation.get("time_range", {})
    if (not isinstance(time_range, dict) or any(not math.isclose(float(time_range.get(key, -1)), value,
            rel_tol=1e-9, abs_tol=1e-9) for key, value in expected_time.items())):
        raise MediaCommandError("annotation time/frame range mismatch")
    if not set(annotation.get("mouse_ids", [])).issubset(summary.valid_track_ids):
        raise MediaCommandError("annotation mouse_ids are not snapshot track IDs")
    mouse_ids = annotation.get("mouse_ids")
    participants = annotation.get("participants")
    if (not isinstance(mouse_ids, list) or any(isinstance(item, bool) or not isinstance(item, int)
                                              or item < 0 for item in mouse_ids)
            or mouse_ids != sorted(set(mouse_ids))):
        raise MediaCommandError("annotation mouse_ids must be sorted unique track IDs")
    if not isinstance(participants, list):
        raise MediaCommandError("annotation participants must be an array")
    role_keys: set[str] = set()
    assigned: set[int] = set()
    for participant in participants:
        if not isinstance(participant, dict) or set(participant) != {"role_key", "role_name", "track_ids"}:
            raise MediaCommandError("participant must contain role_key, role_name and track_ids")
        key, name, track_ids = (participant[field] for field in ("role_key", "role_name", "track_ids"))
        if (not isinstance(key, str) or not key or key != key.strip() or key in role_keys
                or not isinstance(name, str) or not name.strip() or name != name.strip()):
            raise MediaCommandError("participant role key/name is invalid or duplicated")
        if (not isinstance(track_ids, list)
                or any(isinstance(item, bool) or not isinstance(item, int) or item < 0 for item in track_ids)
                or track_ids != sorted(set(track_ids))):
            raise MediaCommandError("participant track_ids must be sorted unique track IDs")
        if assigned.intersection(track_ids):
            raise MediaCommandError("participant track_ids must be mutually exclusive")
        role_keys.add(key); assigned.update(track_ids)
    # An empty participants array is the explicit unordered representation.
    if participants and assigned != set(mouse_ids):
        raise MediaCommandError("participant track union must equal mouse_ids")
