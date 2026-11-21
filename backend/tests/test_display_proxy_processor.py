import json
import shutil
import subprocess

import pytest

from app.display_proxy_processor import (DISPLAY_PROXY_PROFILE_VERSION, DisplayProxyError,
                                         DisplayProxyProcessor, UnsupportedDisplaySource,
                                         sanitize_error)


def _probe(*, width=1280, height=720, fps="30/1", codec="h264", pix="yuv420p",
           audio=False, frames="300", duration="10.0", sar="1:1", rotation=None,
           time_base="1/15360"):
    streams = [{"codec_type": "video", "codec_name": codec, "pix_fmt": pix,
                "width": width, "height": height, "avg_frame_rate": fps,
                "r_frame_rate": fps, "nb_read_frames": frames, "duration": duration,
                "sample_aspect_ratio": sar, "time_base": time_base}]
    if rotation is not None:
        streams[0]["side_data_list"] = [
            {"side_data_type": "Display Matrix", "rotation": rotation}
        ]
    if audio:
        streams.append({"codec_type": "audio", "codec_name": "aac"})
    return {"streams": streams, "format": {"format_name": "mov,mp4,m4a", "duration": duration}}


def test_candidate_command_snapshot_has_fixed_timing_and_no_r():
    processor = DisplayProxyProcessor(ffmpeg_path="ffmpeg-x")
    command = processor.transcode_command("IN", "OUT", "27010000/899917")
    assert command == ["ffmpeg-x", "-hide_banner", "-nostdin", "-y", "-i", "IN",
                       "-map", "0:v:0", "-map_metadata", "-1", "-an", "-vf",
                       "scale=1280:720:flags=lanczos,setsar=1,"
                       "settb=expr=899917/27010000,setpts=N",
                       "-c:v", "libx264", "-crf", "28", "-preset", "veryfast",
                       "-pix_fmt", "yuv420p", "-g", "30", "-keyint_min", "30",
                       "-sc_threshold", "0", "-vsync", "0", "-enc_time_base", "-1",
                       "-movflags", "+faststart",
                       "-f", "mp4", "OUT"]
    assert "-r" not in command
    assert "fps" not in command[command.index("-vf") + 1]
    assert DISPLAY_PROXY_PROFILE_VERSION == "candidate-720p-h264-crf28-g30-sar1-ordinal-cfr"


@pytest.mark.parametrize("rate", ["30", "30/1,setpts=PTS", "-30/1", "30/0"])
def test_candidate_command_rejects_non_positive_or_unsafe_rate(rate):
    with pytest.raises(DisplayProxyError, match="invalid frame rate"):
        DisplayProxyProcessor().transcode_command("IN", "OUT", rate)


def test_frame_timestamp_probe_requests_frame_sections(monkeypatch):
    processor = DisplayProxyProcessor(ffprobe_path="ffprobe-x")
    captured = []
    monkeypatch.setattr(
        processor,
        "_run",
        lambda command, *paths: (
            captured.append(command)
            or subprocess.CompletedProcess(command, 0, '{"frames": []}', "")
        ),
    )
    assert processor.probe_frame_timestamps("source.mp4") == ()
    assert "-show_frames" in captured[0]
    assert captured[0][captured[0].index("-show_entries") + 1].startswith("frame=")


def test_source_accepts_non_16_by_9_but_rejects_non_30fps_rates():
    assert DisplayProxyProcessor._metrics(_probe(width=640, height=480), output=False) == (30.0, 10.0, 300)
    document = _probe()
    document["streams"][0]["r_frame_rate"] = "24/1"
    with pytest.raises(UnsupportedDisplaySource, match="approximately 30fps"):
        DisplayProxyProcessor._metrics(document, output=False)


@pytest.mark.parametrize(("width", "height", "expected"), [
    (1920, 1080, (1280, 720)), (1280, 1024, (900, 720)),
    (640, 480, (960, 720)), (1000, 1000, (720, 720)),
    (720, 1280, (404, 720)), (1920, 800, (1280, 532)),
])
def test_proxy_dimensions_fit_even_pixel_grid(width, height, expected):
    document = _probe(width=width, height=height)
    DisplayProxyProcessor._metrics(document, output=False)
    assert DisplayProxyProcessor._proxy_dimensions(document) == expected
    out_width, out_height = expected
    assert out_width <= 1280 and out_height <= 720
    assert out_width % 2 == out_height % 2 == 0
    scale = min(1280 / width, 720 / height)
    assert abs(out_width - width * scale) < 2
    assert abs(out_height - height * scale) < 2


@pytest.mark.parametrize(("width", "height"), [(0, 720), (1280, -1)])
def test_source_rejects_invalid_dimensions(width, height):
    with pytest.raises(UnsupportedDisplaySource, match="positive dimensions"):
        DisplayProxyProcessor._metrics(_probe(width=width, height=height), output=False)


@pytest.mark.parametrize(("width", "height"), [(1, 1000000), (1000000, 1)])
def test_proxy_rejects_unrepresentable_pixel_grid(width, height):
    with pytest.raises(UnsupportedDisplaySource, match="pixel grid"):
        DisplayProxyProcessor._proxy_dimensions(_probe(width=width, height=height))


@pytest.mark.parametrize(("width", "height"), [(900, 720), (1280, 720), (898, 720)])
def test_render_binds_5_by_4_output_to_source_dimensions(monkeypatch, width, height):
    processor = DisplayProxyProcessor()
    documents = iter([_probe(width=1280, height=1024), _probe(width=width, height=height)])
    calls = []
    monkeypatch.setattr(processor, "probe", lambda _path: next(documents))
    monkeypatch.setattr(processor, "probe_frame_timestamps", lambda _path: _timestamps())
    monkeypatch.setattr(processor, "_run", lambda command, *paths: calls.append(command))
    monkeypatch.setattr(processor, "_validate_faststart", lambda _path: None)
    if (width, height) == (900, 720):
        processor.render(input_path="in.mp4", output_path="out.part")
    else:
        with pytest.raises(DisplayProxyError, match="profile"):
            processor.render(input_path="in.mp4", output_path="out.part")
    filters = calls[0][calls[0].index("-vf") + 1]
    assert filters.startswith("scale=900:720:flags=lanczos,setsar=1,")
    assert "pad" not in filters and "crop" not in filters


def test_source_metrics_accepts_realistic_30fps_vfr_rates():
    document = _probe(fps="27010000/899917", frames="5402", duration="179.9834")
    document["streams"][0]["r_frame_rate"] = "30/1"
    fps, duration, frames = DisplayProxyProcessor._metrics(document, output=False)
    assert fps == pytest.approx(30.013878)
    assert (duration, frames) == (179.9834, 5402)


def test_frame_count_duration_consistency_is_only_required_for_output():
    document = _probe(frames="300", duration="20.0")
    assert DisplayProxyProcessor._metrics(document, output=False) == (30.0, 20.0, 300)
    with pytest.raises(DisplayProxyError, match="inconsistent"):
        DisplayProxyProcessor._metrics(document, output=True)


@pytest.mark.parametrize("change", [{"sar": "4:3"}, {"rotation": 90}])
def test_source_rejects_non_square_sar_and_rotation(change):
    with pytest.raises(UnsupportedDisplaySource):
        DisplayProxyProcessor._metrics(_probe(**change), output=False)


@pytest.mark.parametrize("change", [
    {"codec": "hevc"}, {"pix": "yuv444p"}, {"width": 640}, {"audio": True},
    {"frames": "200"}, {"sar": "4:3"}, {"rotation": -90},
])
def test_output_probe_is_fail_closed(change):
    with pytest.raises(DisplayProxyError):
        DisplayProxyProcessor._metrics(_probe(**change), output=True)


def test_probe_bad_json_and_path_redaction(monkeypatch, tmp_path):
    source = tmp_path / "secret" / "input.mp4"
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "{", ""))
    with pytest.raises(DisplayProxyError, match="invalid JSON"):
        DisplayProxyProcessor().probe(source)
    assert str(tmp_path) not in sanitize_error(f"failed at {source}", source)


def _timestamps(count=300, period=1 / 30):
    return tuple(index * period for index in range(count))


def _timestamps_with_interval(interval, count=300, period=1 / 30):
    """Keep the original span/summary FPS while varying only one interval."""
    other_interval = (period * (count - 1) - interval) / (count - 2)
    intervals = [interval, *([other_interval] * (count - 2))]
    values = [0.0]
    for value in intervals:
        values.append(values[-1] + value)
    return tuple(values)


def test_timestamp_validation_accepts_bounded_vfr_with_matching_summary_fps():
    values = list(_timestamps())
    values[100] = values[99] + 0.0294
    values[151] = values[150] + 0.048133
    DisplayProxyProcessor._validate_timestamps(tuple(values), (30.0, 10.0, 300),
                                               time_base=1 / 15360, output=False,
                                               nominal_fps=30.0)


@pytest.mark.parametrize("interval", [0.239734, 0.250])
def test_source_timestamp_validation_accepts_long_vfr_intervals(interval):
    DisplayProxyProcessor._validate_timestamps(
        _timestamps_with_interval(interval), (30.0, 10.0, 300),
        time_base=1 / 15360, output=False, nominal_fps=30.0,
    )


@pytest.mark.parametrize("interval", [0.0145, 0.02])
def test_source_timestamp_validation_accepts_short_vfr_intervals(interval):
    DisplayProxyProcessor._validate_timestamps(
        _timestamps_with_interval(interval), (30.0, 10.0, 300),
        time_base=1 / 15360, output=False, nominal_fps=30.0,
    )


@pytest.mark.parametrize("interval", [0.251, 0.013])
def test_source_timestamp_validation_accepts_interval_outside_vfr_bounds(interval):
    DisplayProxyProcessor._validate_timestamps(
        _timestamps_with_interval(interval), (30.0, 10.0, 300),
        time_base=1 / 15360, output=False, nominal_fps=30.0,
    )


@pytest.mark.parametrize("interval", [0.251, 0.013])
def test_output_timestamp_validation_rejects_interval_outside_vfr_bounds(interval):
    with pytest.raises(DisplayProxyError, match="VFR bounds"):
        DisplayProxyProcessor._validate_timestamps(
            _timestamps_with_interval(interval), (30.0, 10.0, 300),
            time_base=1 / 15360, output=True, nominal_fps=30.0,
        )


def test_output_timestamp_validation_rejects_timeline_duration_difference():
    with pytest.raises(DisplayProxyError, match="timestamps and duration"):
        DisplayProxyProcessor._validate_timestamps(
            _timestamps(), (30.0, 20.0, 300),
            time_base=1 / 15360, output=True,
        )


@pytest.mark.parametrize("interval", [0.0, -0.001])
def test_source_timestamp_validation_rejects_duplicate_or_backward_values(interval):
    with pytest.raises(UnsupportedDisplaySource, match="strictly monotonic"):
        DisplayProxyProcessor._validate_timestamps(
            _timestamps_with_interval(interval), (30.0, 10.0, 300),
            time_base=1 / 15360, output=False, nominal_fps=30.0,
        )


def test_timestamp_validation_accepts_normal_30fps():
    DisplayProxyProcessor._validate_timestamps(_timestamps(), (30.0, 10.0, 300),
                                               time_base=1 / 15360, output=False)


def test_output_timestamp_validation_rejects_non_monotonic_values():
    values = list(_timestamps())
    values[100] = values[99]
    with pytest.raises(DisplayProxyError, match="strictly monotonic"):
        DisplayProxyProcessor._validate_timestamps(tuple(values), (30.0, 10.0, 300),
                                                   time_base=1 / 15360, output=True)


def test_output_ordinal_cfr_normalizes_origin_and_rejects_65us_plus_66ms():
    shifted = tuple(value + 2.5 for value in _timestamps())
    DisplayProxyProcessor._validate_ordinal_timestamps(
        shifted, frame_count=300, source_avg_fps=30.0, output_time_base=1 / 15360
    )
    drifted = list(shifted)
    drifted[200] += 0.066
    with pytest.raises(DisplayProxyError, match="ordinal CFR"):
        DisplayProxyProcessor._validate_ordinal_timestamps(
            tuple(drifted), frame_count=300, source_avg_fps=30.0,
            output_time_base=1 / 15360,
        )


def test_output_ordinal_cfr_rejects_half_frame_cadence_quantization():
    half_frame_cadence = tuple(index / 60 for index in range(300))
    with pytest.raises(DisplayProxyError, match="ordinal CFR"):
        DisplayProxyProcessor._validate_ordinal_timestamps(
            half_frame_cadence, frame_count=300, source_avg_fps=30.0,
            output_time_base=1 / 60,
        )


def test_render_probes_transcodes_then_fully_decodes(monkeypatch):
    calls = []
    documents = iter([_probe(), _probe()])
    processor = DisplayProxyProcessor()
    monkeypatch.setattr(processor, "probe", lambda _path: next(documents))
    monkeypatch.setattr(processor, "probe_frame_timestamps", lambda _path: _timestamps())
    monkeypatch.setattr(processor, "_run", lambda command, *paths: calls.append(command))
    monkeypatch.setattr(processor, "_validate_faststart", lambda path: calls.append(["faststart", path]))
    processor.render(input_path="in.mp4", output_path="out.part")
    assert calls[0] == processor.transcode_command("in.mp4", "out.part", "30/1")
    assert calls[1] == ["faststart", "out.part"]
    assert calls[2][-4:] == ["0:v:0", "-f", "null", "-"]


def test_render_accepts_source_timestamp_timeline_inconsistency(monkeypatch):
    processor = DisplayProxyProcessor()
    documents = iter([_probe(duration="20.0"), _probe()])
    timestamps = iter([_timestamps(), _timestamps()])
    calls = []
    monkeypatch.setattr(processor, "probe", lambda _path: next(documents))
    monkeypatch.setattr(processor, "probe_frame_timestamps", lambda _path: next(timestamps))
    monkeypatch.setattr(processor, "_run", lambda command, *paths: calls.append(command))
    monkeypatch.setattr(processor, "_validate_faststart", lambda _path: None)
    processor.render(input_path="in.mp4", output_path="out.part")
    assert calls[0] == processor.transcode_command("in.mp4", "out.part", "30/1")


def test_render_rejects_non_monotonic_source_before_transcode(monkeypatch):
    values = list(_timestamps())
    values[100] = values[99]
    processor = DisplayProxyProcessor()
    calls = []
    monkeypatch.setattr(processor, "probe", lambda _path: _probe())
    monkeypatch.setattr(processor, "probe_frame_timestamps", lambda _path: tuple(values))
    monkeypatch.setattr(processor, "_run", lambda command, *paths: calls.append(command))
    with pytest.raises(UnsupportedDisplaySource, match="strictly monotonic"):
        processor.render(input_path="in.mp4", output_path="out.part")
    assert calls == []


def test_render_transcodes_source_with_out_of_bounds_interval_and_timeline_gap(monkeypatch):
    processor = DisplayProxyProcessor()
    source = _probe(duration="20.0")
    documents = iter([source, _probe()])
    timestamps = iter([_timestamps_with_interval(0.251), _timestamps()])
    calls = []
    monkeypatch.setattr(processor, "probe", lambda _path: next(documents))
    monkeypatch.setattr(processor, "probe_frame_timestamps", lambda _path: next(timestamps))
    monkeypatch.setattr(processor, "_run", lambda command, *paths: calls.append(command))
    monkeypatch.setattr(processor, "_validate_faststart", lambda _path: calls.append(["faststart", _path]))
    processor.render(input_path="in.mp4", output_path="out.part")
    assert calls[0] == processor.transcode_command("in.mp4", "out.part", "30/1")
    assert calls[1] == ["faststart", "out.part"]
    assert calls[2][-4:] == ["0:v:0", "-f", "null", "-"]


@pytest.mark.parametrize(("output", "message"), [
    (_probe(frames="299"), "frame count"),
    (_probe(fps="30020/1000"), "FPS"),
    (_probe(duration="10.04"), "duration"),
])
def test_render_rejects_output_timing_drift(monkeypatch, output, message):
    processor = DisplayProxyProcessor()
    documents = iter([_probe(), output])
    monkeypatch.setattr(processor, "probe", lambda _path: next(documents))
    monkeypatch.setattr(processor, "probe_frame_timestamps", lambda _path: _timestamps())
    monkeypatch.setattr(processor, "_run", lambda *args, **kwargs: None)
    monkeypatch.setattr(processor, "_validate_faststart", lambda _path: None)
    with pytest.raises(DisplayProxyError, match=message):
        processor.render(input_path="in.mp4", output_path="out.part")


def test_render_maps_bounded_vfr_input_to_ordinal_cfr_without_changing_frame_count(monkeypatch):
    rate = "30000/1001"
    source = _probe(fps=rate, frames="300", duration="10.01")
    source["streams"][0]["r_frame_rate"] = "30/1"
    output = _probe(fps=rate, frames="300", duration="10.01")
    output["streams"][0]["r_frame_rate"] = "30/1"
    source_timestamps = list(_timestamps(count=300, period=1001 / 30000))
    source_timestamps[100] = source_timestamps[99] + 0.025
    output_timestamps = tuple(index * 1001 / 30000 for index in range(300))
    timestamps = iter([tuple(source_timestamps), output_timestamps])
    calls = []
    processor = DisplayProxyProcessor()
    documents = iter([source, output])
    monkeypatch.setattr(processor, "probe", lambda _path: next(documents))
    monkeypatch.setattr(processor, "probe_frame_timestamps", lambda _path: next(timestamps))
    monkeypatch.setattr(processor, "_run", lambda command, *paths: calls.append(command))
    monkeypatch.setattr(processor, "_validate_faststart", lambda _path: None)

    processor.render(input_path="in.mp4", output_path="out.part")

    assert "settb=expr=1001/30000,setpts=N" in calls[0][calls[0].index("-vf") + 1]
    assert len(source_timestamps) == len(output_timestamps) == 300


def _atom(kind: bytes, payload: bytes = b"") -> bytes:
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


def test_faststart_accepts_moov_before_mdat(tmp_path):
    path = tmp_path / "fast.mp4"
    path.write_bytes(_atom(b"ftyp") + _atom(b"moov") + _atom(b"mdat", b"data"))
    DisplayProxyProcessor._validate_faststart(path)


def test_faststart_rejects_moov_after_mdat(tmp_path):
    path = tmp_path / "slow.mp4"
    path.write_bytes(_atom(b"ftyp") + _atom(b"mdat", b"data") + _atom(b"moov"))
    with pytest.raises(DisplayProxyError, match="faststart"):
        DisplayProxyProcessor._validate_faststart(path)


def test_faststart_rejects_truncated_atom(tmp_path):
    path = tmp_path / "truncated.mp4"
    path.write_bytes(_atom(b"moov") + (20).to_bytes(4, "big") + b"mdat" + b"short")
    with pytest.raises(DisplayProxyError, match="truncated"):
        DisplayProxyProcessor._validate_faststart(path)


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
                    reason="local ffmpeg/ffprobe unavailable")
@pytest.mark.parametrize(("size", "dimensions"), [
    ("320x180", (1280, 720)), ("1280x1024", (900, 720)),
    ("640x480", (960, 720)), ("720x1280", (404, 720)),
])
def test_real_ffmpeg_candidate_round_trip(tmp_path, size, dimensions):
    source, output = tmp_path / "source.mp4", tmp_path / "proxy.part"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", f"testsrc=size={size}:rate=30:duration=1",
                    "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source)],
                   shell=False, check=True)
    DisplayProxyProcessor(timeout_seconds=60).render(input_path=str(source),
                                                      output_path=str(output))
    assert output.is_file() and output.stat().st_size > 0
    video = DisplayProxyProcessor()._video_stream(DisplayProxyProcessor().probe(output))
    assert (video["width"], video["height"]) == dimensions
    assert int(video["nb_read_frames"]) == 30
