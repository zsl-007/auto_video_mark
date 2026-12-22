"""保留人脸/人体动态片段，并按目标动态比例自适应保留上下文。"""
from __future__ import annotations

import csv
import logging
import subprocess
from pathlib import Path

import cv2

from app.core import config
from app.pipeline.blur.detectors import FaceDetectorHaar, FaceDetectorYOLO, PersonDetectorYOLO

logger = logging.getLogger(__name__)


def _merge_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    merged: list[list[float]] = []
    for start, end in sorted(intervals):
        if not merged or start > merged[-1][1]:
            merged.append([start, end])
        else:
            merged[-1][1] = max(merged[-1][1], end)
    return [(a, b) for a, b in merged]


def _merge_short_gaps(
    intervals: list[tuple[float, float]], max_gap: float
) -> list[tuple[float, float]]:
    """合并间隔不超过 max_gap 的检测区间；短间隔计入平滑后的动态有效时长。"""
    if max_gap < 0:
        raise ValueError("动态检测间隔合并阈值不能小于 0")
    merged: list[list[float]] = []
    for start, end in sorted(intervals):
        if not merged or start - merged[-1][1] > max_gap:
            merged.append([start, end])
        else:
            merged[-1][1] = max(merged[-1][1], end)
    return [(start, end) for start, end in merged]


def _expand_intervals(
    intervals: list[tuple[float, float]], duration: float, target_ratio: float
) -> list[tuple[float, float]]:
    dynamic_duration = sum(end - start for start, end in intervals)
    if dynamic_duration <= 0:
        return []
    # 留出 0.5% 的编码/探测误差余量，确保最终比例严格大于目标。
    max_total = min(duration, dynamic_duration / target_ratio * 0.995)
    if max_total <= dynamic_duration:
        return intervals

    def expanded(margin: float):
        return _merge_intervals([
            (max(0.0, start - margin), min(duration, end + margin))
            for start, end in intervals
        ])

    low, high = 0.0, duration
    for _ in range(40):
        mid = (low + high) / 2
        candidate = expanded(mid)
        total = sum(end - start for start, end in candidate)
        if total <= max_total:
            low = mid
        else:
            high = mid
    return expanded(low)


def preserve_dynamic_video(
    input_path: Path,
    output_path: Path,
    target_ratio: float,
    gap_merge_threshold: float = 0.2,
    control_callback=None,
) -> dict:
    """逐帧检测人脸/人体；任一检测命中即计为动态有效帧。"""
    target_ratio = float(target_ratio)
    if not 0.0 < target_ratio < 1.0:
        raise ValueError("保留动态比必须大于 0 且小于 1")

    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        raise RuntimeError(f"无法打开视频：{input_path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    duration = total_frames / fps if total_frames > 0 else 0.0

    device = "cpu"
    try:
        from app.pipeline.blur.utils import choose_device
        device = choose_device(config.ANONYMIZE_DEVICE)
    except Exception:
        pass

    face_detector = (
        FaceDetectorYOLO(
            str(config.MODELS_DIR / "yolov8n-face.pt"),
            device=device,
            conf=0.35,
            imgsz=960,
        )
        if config.FACE_DETECTOR == "yolo"
        else FaceDetectorHaar()
    )
    person_detector = PersonDetectorYOLO(
        str(config.MODELS_DIR / "yolov8n.pt"),
        device=device,
        conf=float(getattr(config, "PERSON_DETECTOR_CONF", 0.35)),
        imgsz=960,
    )

    intervals: list[tuple[float, float]] = []
    active_start = None
    frame_index = 0
    try:
        while True:
            if control_callback:
                control_callback()
            ok, frame = cap.read()
            if not ok:
                break
            faces = face_detector(frame)
            people = person_detector(frame)
            detected = bool(faces or people)
            if detected and active_start is None:
                active_start = frame_index / fps
            elif not detected and active_start is not None:
                intervals.append((active_start, frame_index / fps))
                active_start = None
            frame_index += 1
    finally:
        cap.release()

    if active_start is not None:
        intervals.append((active_start, frame_index / fps))
    duration = frame_index / fps if frame_index else duration
    detected_intervals = _merge_intervals(intervals)
    smoothed_intervals = _merge_short_gaps(detected_intervals, float(gap_merge_threshold))
    dynamic_duration = sum(end - start for start, end in smoothed_intervals)

    if not detected_intervals:
        logger.warning(
            "[动态保留] 未检测到人脸或人体，保留原视频：%s；原始时长 %.2f 秒，动态区间 0 个",
            input_path.name, duration,
        )
        return {
            "input_duration": duration,
            "dynamic_duration": 0.0,
            "context_duration": 0.0,
            "output_duration": duration,
            "interval_count": 0,
            "ratio": 0.0,
            "met": False,
        }

    selected = _expand_intervals(smoothed_intervals, duration, target_ratio)
    selected_duration = sum(end - start for start, end in selected)
    context_duration = max(0.0, selected_duration - dynamic_duration)

    # 输出逐段时间轴，便于区分真实检测命中区间与为达到目标比例而扩展保留的区间。
    timeline_path = output_path.with_name(f"{output_path.stem}_dynamic_timeline.csv")
    timeline_path.parent.mkdir(parents=True, exist_ok=True)
    with timeline_path.open("w", newline="", encoding="utf-8-sig") as timeline_file:
        writer = csv.writer(timeline_file)
        writer.writerow(["type", "index", "start_sec", "end_sec", "duration_sec", "gap_before_sec"])
        previous_end = 0.0
        for index, (start, end) in enumerate(detected_intervals, 1):
            writer.writerow(["detected", index, f"{start:.3f}", f"{end:.3f}", f"{end-start:.3f}", f"{max(0.0, start-previous_end):.3f}"])
            previous_end = end
        previous_end = 0.0
        for index, (start, end) in enumerate(smoothed_intervals, 1):
            writer.writerow(["smoothed", index, f"{start:.3f}", f"{end:.3f}", f"{end-start:.3f}", f"{max(0.0, start-previous_end):.3f}"])
            previous_end = end
        previous_end = 0.0
        for index, (start, end) in enumerate(selected, 1):
            writer.writerow(["selected", index, f"{start:.3f}", f"{end:.3f}", f"{end-start:.3f}", f"{max(0.0, start-previous_end):.3f}"])
            previous_end = end
    logger.info("[动态保留] 时间轴明细已写入：%s", timeline_path)

    logger.info(
        "[动态保留] 检测完成：%s；原始时长 %.2f 秒，原始检测区间 %d 个，短间隔合并后 %d 个（阈值 %.3f 秒），动态有效时长 %.2f 秒，计划保留上下文 %.2f 秒，目标动态比 %.2f%%",
        input_path.name, duration, len(detected_intervals), len(smoothed_intervals),
        float(gap_merge_threshold), dynamic_duration, context_duration, target_ratio * 100,
    )
    # 若动态本身不足目标，selected 会退化为全部动态片段，记录未达标但不丢弃动态。
    met = dynamic_duration / selected_duration > target_ratio

    filters = []
    labels = []
    for index, (start, end) in enumerate(selected):
        filters.append(
            f"[0:v]trim=start={start:.6f}:end={end:.6f},setpts=PTS-STARTPTS[v{index}]"
        )
        labels.append(f"[v{index}]")
    filters.append("".join(labels) + f"concat=n={len(labels)}:v=1:a=0[outv]")

    # 音频按相同时间区间裁剪后拼接；无音频时自动只输出视频。
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
         "stream=index", "-of", "csv=p=0", str(input_path)],
        capture_output=True, text=True,
    )
    has_audio = bool(probe.stdout.strip())
    if has_audio:
        audio_labels = []
        for index, (start, end) in enumerate(selected):
            filters.insert(index, f"[0:a]atrim=start={start:.6f}:end={end:.6f},asetpts=PTS-STARTPTS[a{index}]")
            audio_labels.append(f"[a{index}]")
        filters.append("".join(audio_labels) + f"concat=n={len(audio_labels)}:v=0:a=1[outa]")

    cmd = ["ffmpeg", "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
           "-i", str(input_path), "-filter_complex", ";".join(filters),
           "-map", "[outv]"]
    if has_audio:
        cmd += ["-map", "[outa]", "-c:a", "aac"]
    else:
        cmd += ["-an"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-movflags", "+faststart", str(output_path)]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0 or not output_path.exists() or output_path.stat().st_size == 0:
        raise RuntimeError(f"动态片段裁剪失败：{result.stderr[-2000:]}")

    out_probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(output_path)],
        capture_output=True, text=True, check=True,
    )
    output_duration = float(out_probe.stdout.strip())
    actual_ratio = dynamic_duration / output_duration if output_duration else 0.0
    actual_context_duration = max(0.0, output_duration - dynamic_duration)
    logger.info(
        "[动态保留] 裁剪完成：%s；动态有效时长 %.2f 秒，实际保留上下文 %.2f 秒，最终输出 %.2f 秒，实际动态比 %.2f%%，目标 %.2f%%",
        input_path.name, dynamic_duration, actual_context_duration,
        output_duration, actual_ratio * 100, target_ratio * 100,
    )
    return {
        "input_duration": duration,
        "dynamic_duration": dynamic_duration,
        "context_duration": actual_context_duration,
        "output_duration": output_duration,
        "interval_count": len(smoothed_intervals),
        "detected_interval_count": len(detected_intervals),
        "smoothed_interval_count": len(smoothed_intervals),
        "ratio": actual_ratio,
        "met": actual_ratio > target_ratio,
    }
