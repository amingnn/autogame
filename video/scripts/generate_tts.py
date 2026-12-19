"""为 AutoGame 架构解析视频按分镜节拍生成中文 Edge-TTS 配音与精准时间轴。"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import edge_tts

VIDEO_DIR = Path(__file__).resolve().parent.parent
STORYBOARD_PATH = VIDEO_DIR / "scripts" / "storyboard.json"
AUDIO_DIR = VIDEO_DIR / "public" / "audio"
TIMING_OUTPUT_PATH = VIDEO_DIR / "src" / "generated" / "timing.json"

_PUNCT_RE = re.compile(r"[\s，。！？、；：（）「」『』“”‘’—…·,.;:!?()\[\]\"'`/\\\-→]+")


def _normalize_for_match(text: str) -> str:
    return _PUNCT_RE.sub("", text).lower()


def _find_ffprobe() -> tuple[str | None, dict[str, str] | None]:
    """优先使用系统 ffprobe，其次复用 Remotion compositor 自带 ffprobe。"""

    system_ffprobe = shutil.which("ffprobe")
    if system_ffprobe:
        return system_ffprobe, None

    node_remotion = VIDEO_DIR / "node_modules" / "@remotion"
    if not node_remotion.is_dir():
        return None, None

    for comp_dir in sorted(node_remotion.glob("compositor-*")):
        candidate = comp_dir / ("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if candidate.is_file():
            env = os.environ.copy()
            comp_str = str(comp_dir.resolve())
            env["DYLD_LIBRARY_PATH"] = (
                f"{comp_str}:{env['DYLD_LIBRARY_PATH']}"
                if env.get("DYLD_LIBRARY_PATH")
                else comp_str
            )
            env["LD_LIBRARY_PATH"] = (
                f"{comp_str}:{env['LD_LIBRARY_PATH']}"
                if env.get("LD_LIBRARY_PATH")
                else comp_str
            )
            return str(candidate), env
    return None, None


def _probe_duration_seconds(audio_path: Path) -> float | None:
    ffprobe, env = _find_ffprobe()
    if not ffprobe:
        return None
    proc = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(audio_path),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if proc.returncode != 0:
        return None
    try:
        value = float(proc.stdout.strip())
        return value if value > 0 else None
    except ValueError:
        return None


def _build_proportional_cues(
    cues: list[str],
    audio_duration: float,
    fps: int,
    base_frame: int,
) -> list[dict[str, Any]]:
    if not cues:
        return []
    weights = [max(1, len(_normalize_for_match(t)) or len(t)) for t in cues]
    total_weight = sum(weights)
    cursor = 0.0
    result: list[dict[str, Any]] = []
    for index, text in enumerate(cues):
        ratio = weights[index] / total_weight
        seg = audio_duration * ratio
        start_sec = cursor
        end_sec = audio_duration if index == len(cues) - 1 else cursor + seg
        start_frame = base_frame + int(round(start_sec * fps))
        end_frame = max(start_frame + 1, base_frame + int(round(end_sec * fps)))
        result.append(
            {
                "text": text,
                "startFrame": start_frame,
                "endFrame": end_frame,
            }
        )
        cursor = end_sec
    return result


def _build_beat_cues(
    cues: list[str],
    boundaries: list[tuple[float, float, str]],
    audio_duration: float,
    fps: int,
    base_frame: int,
) -> list[dict[str, Any]]:
    """结合 Edge-TTS WordBoundary 时间戳精确对齐短字幕区间，缺失时自动回退按字数比例切分。"""

    if not cues:
        return []

    if len(cues) == 1:
        end_frame = max(base_frame + 1, base_frame + int(round(audio_duration * fps)))
        return [{"text": cues[0], "startFrame": base_frame, "endFrame": end_frame}]

    # 将所有边界词按字符展开为 (char_start_sec, char_end_sec) 序列
    char_times: list[tuple[float, float]] = []
    for start_sec, end_sec, text in boundaries:
        norm = _normalize_for_match(text)
        if not norm:
            continue
        span = max(0.0, end_sec - start_sec)
        step = span / len(norm)
        for i in range(len(norm)):
            char_times.append((start_sec + i * step, start_sec + (i + 1) * step))

    cue_lens = [len(_normalize_for_match(text)) for text in cues]
    total_cue_chars = sum(cue_lens)

    # 边界覆盖度不足时回退比例切分
    if not char_times or total_cue_chars == 0 or len(char_times) < max(4, total_cue_chars * 0.45):
        return _build_proportional_cues(cues, audio_duration, fps, base_frame)

    result: list[dict[str, Any]] = []
    consumed = 0
    total_times = len(char_times)
    prev_end_frame = base_frame

    for index, text in enumerate(cues):
        length = max(1, cue_lens[index])
        ratio_start = consumed / total_cue_chars
        ratio_end = (consumed + length) / total_cue_chars
        consumed += length

        start_idx = min(total_times - 1, max(0, int(round(ratio_start * total_times))))
        end_idx = min(total_times - 1, max(start_idx, int(round(ratio_end * total_times)) - 1))

        if index == 0:
            start_frame = base_frame
        else:
            start_frame = max(prev_end_frame, base_frame + int(round(char_times[start_idx][0] * fps)))

        if index == len(cues) - 1:
            end_frame = max(start_frame + 1, base_frame + int(round(audio_duration * fps)))
        else:
            end_frame = max(start_frame + 1, base_frame + int(round(char_times[end_idx][1] * fps)))

        result.append(
            {
                "text": text,
                "startFrame": start_frame,
                "endFrame": end_frame,
            }
        )
        prev_end_frame = end_frame

    return result


async def _synthesize_beat(
    *,
    scene_index: int,
    scene_id: str,
    beat_index: int,
    beat: dict[str, Any],
    voice: str,
    rate: str,
    fps: int,
    start_seconds: float,
) -> dict[str, Any]:
    beat_id = str(beat["id"])
    step = int(beat.get("step", beat_index))
    filename = f"scene-{scene_index:02d}-{scene_id}-{beat_index + 1:02d}.mp3"
    output_mp3 = AUDIO_DIR / filename

    communicator = edge_tts.Communicate(
        text=str(beat["narration"]),
        voice=voice,
        rate=rate,
        boundary="WordBoundary",
    )

    last_end_seconds = 0.0
    boundaries: list[tuple[float, float, str]] = []
    audio_chunks = bytearray()

    async for chunk in communicator.stream():
        chunk_type = chunk.get("type")
        if chunk_type == "audio":
            audio_chunks.extend(chunk["data"])
        elif chunk_type in ("WordBoundary", "SentenceBoundary"):
            offset = chunk.get("offset", 0)
            duration = chunk.get("duration", 0)
            start_sec = offset / 10_000_000.0
            end_sec = (offset + duration) / 10_000_000.0
            boundaries.append((start_sec, end_sec, str(chunk.get("text", ""))))
            if end_sec > last_end_seconds:
                last_end_seconds = end_sec

    if not audio_chunks:
        raise RuntimeError(f"TTS 未返回音频数据: {scene_id}/{beat_id}")

    output_mp3.write_bytes(bytes(audio_chunks))

    probed = _probe_duration_seconds(output_mp3)
    if probed is not None:
        audio_duration = probed
    elif last_end_seconds > 0:
        audio_duration = last_end_seconds + 0.25
    else:
        audio_duration = max(3.5, len(str(beat["narration"])) / 3.8)

    start_frame = int(round(start_seconds * fps))
    end_frame = max(start_frame + 1, int(round((start_seconds + audio_duration) * fps)))
    cues = _build_beat_cues(
        list(beat.get("cues", [])),
        boundaries,
        audio_duration,
        fps,
        start_frame,
    )

    return {
        "id": beat_id,
        "step": step,
        "audioFile": f"audio/{filename}",
        "audioDurationSeconds": round(audio_duration, 3),
        "startFrame": start_frame,
        "endFrame": end_frame,
        "cues": cues,
    }


async def generate_all(voice: str | None, rate: str | None) -> None:
    storyboard = json.loads(STORYBOARD_PATH.read_text(encoding="utf-8"))
    fps = int(storyboard.get("fps", 30))
    selected_voice = voice or str(storyboard.get("voice", "zh-CN-YunxiNeural"))
    selected_rate = rate or str(storyboard.get("rate", "-8%"))
    lead_in_seconds = float(storyboard.get("scene_lead_in_seconds", 0.35))
    beat_gap_seconds = float(storyboard.get("beat_gap_seconds", 0.55))
    tail_seconds = float(storyboard.get("scene_tail_seconds", 1.0))

    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    TIMING_OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)

    # 清理旧的音频文件，避免遗留旧场景 MP3
    for old_mp3 in AUDIO_DIR.glob("scene-*.mp3"):
        old_mp3.unlink(missing_ok=True)

    ffprobe_path, _ = _find_ffprobe()
    print(
        f"[TTS] 使用音色 {selected_voice}，语速 {selected_rate}，ffprobe: {ffprobe_path or '未检测到（使用边界时间戳兜底）'}"
    )

    scene_timings: list[dict[str, Any]] = []
    total_beats = 0

    for scene in storyboard["scenes"]:
        scene_index = int(scene["index"])
        scene_id = str(scene["id"])
        beats_config = list(scene.get("beats", []))
        print(f"[TTS] 场景 {scene_index:02d}/{len(storyboard['scenes']):02d}：{scene['title']}（{len(beats_config)} 拍）")

        cursor_seconds = lead_in_seconds
        beat_timings: list[dict[str, Any]] = []
        flattened_cues: list[dict[str, Any]] = []
        scene_audio_seconds = 0.0

        for beat_idx, beat in enumerate(beats_config):
            timing = await _synthesize_beat(
                scene_index=scene_index,
                scene_id=scene_id,
                beat_index=beat_idx,
                beat=beat,
                voice=selected_voice,
                rate=selected_rate,
                fps=fps,
                start_seconds=cursor_seconds,
            )
            beat_timings.append(timing)
            flattened_cues.extend(timing["cues"])
            scene_audio_seconds += timing["audioDurationSeconds"]
            total_beats += 1
            print(
                f"      · beat {beat_idx + 1} [{timing['id']}] -> {timing['audioDurationSeconds']:.2f}s "
                f"(frames {timing['startFrame']}–{timing['endFrame']})"
            )
            cursor_seconds += timing["audioDurationSeconds"]
            if beat_idx < len(beats_config) - 1:
                cursor_seconds += beat_gap_seconds
            else:
                cursor_seconds += tail_seconds

        duration_in_frames = int(math.ceil(cursor_seconds * fps))
        scene_timings.append(
            {
                "id": scene_id,
                "index": scene_index,
                "title": scene["title"],
                "subtitle": scene["subtitle"],
                "audioDurationSeconds": round(scene_audio_seconds, 3),
                "durationInFrames": duration_in_frames,
                "beats": beat_timings,
                "cues": flattened_cues,
            }
        )

    total_frames = sum(item["durationInFrames"] for item in scene_timings)
    payload = {
        "fps": fps,
        "width": 1920,
        "height": 1080,
        "hasAudio": True,
        "voice": selected_voice,
        "rate": selected_rate,
        "totalDurationInFrames": total_frames,
        "totalDurationSeconds": round(total_frames / fps, 2),
        "scenes": scene_timings,
    }
    TIMING_OUTPUT_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        f"[完成] 共生成 {len(scene_timings)} 幕 / {total_beats} 段配音，"
        f"总时长 {payload['totalDurationSeconds']:.2f}s ({total_frames} frames)。"
    )
    print(f"[完成] 时间轴已写入: {TIMING_OUTPUT_PATH}")


def main() -> None:
    parser = argparse.ArgumentParser(description="生成 AutoGame 架构视频分节拍中文 TTS 配音")
    parser.add_argument("--voice", default=None, help="Edge-TTS 语音名，默认 zh-CN-YunxiNeural")
    parser.add_argument("--rate", default=None, help="语速调整，默认 -8%%")
    args = parser.parse_args()
    asyncio.run(generate_all(args.voice, args.rate))


if __name__ == "__main__":
    main()
