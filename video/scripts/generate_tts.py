"""为 AutoGame 架构解析视频生成中文 Edge-TTS 配音与精准时间轴。"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import shutil
import subprocess
from pathlib import Path
from typing import Any

import edge_tts

VIDEO_DIR = Path(__file__).resolve().parent.parent
STORYBOARD_PATH = VIDEO_DIR / "scripts" / "storyboard.json"
AUDIO_DIR = VIDEO_DIR / "public" / "audio"
TIMING_OUTPUT_PATH = VIDEO_DIR / "src" / "generated" / "timing.json"


def _probe_duration_seconds(audio_path: Path) -> float | None:
    """优先使用 ffprobe 获取精确音频时长（秒）。"""

    ffprobe = shutil.which("ffprobe")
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
        check=False,
    )
    if proc.returncode != 0:
        return None
    try:
        value = float(proc.stdout.strip())
        return value if value > 0 else None
    except ValueError:
        return None


def _build_subtitle_cues(
    cues: list[str],
    audio_duration: float,
    fps: int,
) -> list[dict[str, Any]]:
    """按字数比例将字幕切分到音频有效区间内。"""

    if not cues:
        return []
    weights = [max(1, len(text)) for text in cues]
    total_weight = sum(weights)
    cursor = 0.0
    result: list[dict[str, Any]] = []
    for index, text in enumerate(cues):
        ratio = weights[index] / total_weight
        segment_duration = audio_duration * ratio
        start_sec = cursor
        end_sec = audio_duration if index == len(cues) - 1 else cursor + segment_duration
        result.append(
            {
                "text": text,
                "startFrame": int(round(start_sec * fps)),
                "endFrame": max(int(round(end_sec * fps)), int(round(start_sec * fps)) + 1),
            }
        )
        cursor = end_sec
    return result


async def _synthesize_scene(
    scene: dict[str, Any],
    *,
    voice: str,
    rate: str,
    fps: int,
    padding_seconds: float,
) -> dict[str, Any]:
    scene_id = str(scene["id"])
    index = int(scene["index"])
    filename = f"scene-{index:02d}-{scene_id}.mp3"
    output_mp3 = AUDIO_DIR / filename

    communicator = edge_tts.Communicate(
        text=str(scene["narration"]),
        voice=voice,
        rate=rate,
    )

    last_end_seconds = 0.0
    audio_chunks = bytearray()
    async for chunk in communicator.stream():
        chunk_type = chunk.get("type")
        if chunk_type == "audio":
            audio_chunks.extend(chunk["data"])
        elif chunk_type in ("WordBoundary", "SentenceBoundary"):
            offset = chunk.get("offset", 0)
            duration = chunk.get("duration", 0)
            end_sec = (offset + duration) / 10_000_000.0
            if end_sec > last_end_seconds:
                last_end_seconds = end_sec

    output_mp3.write_bytes(bytes(audio_chunks))

    probed = _probe_duration_seconds(output_mp3)
    if probed is not None:
        audio_duration = probed
    elif last_end_seconds > 0:
        audio_duration = last_end_seconds + 0.25
    else:
        audio_duration = max(4.0, len(str(scene["narration"])) / 4.4)

    total_seconds = audio_duration + padding_seconds
    duration_in_frames = int(math.ceil(total_seconds * fps))

    return {
        "id": scene_id,
        "index": index,
        "title": scene["title"],
        "subtitle": scene["subtitle"],
        "audioFile": f"audio/{filename}",
        "audioDurationSeconds": round(audio_duration, 3),
        "durationInFrames": duration_in_frames,
        "cues": _build_subtitle_cues(list(scene.get("cues", [])), audio_duration, fps),
    }


async def generate_all(voice: str | None, rate: str | None) -> None:
    storyboard = json.loads(STORYBOARD_PATH.read_text(encoding="utf-8"))
    fps = int(storyboard.get("fps", 30))
    selected_voice = voice or str(storyboard.get("voice", "zh-CN-YunxiNeural"))
    selected_rate = rate or str(storyboard.get("rate", "+4%"))
    padding_seconds = float(storyboard.get("scene_padding_seconds", 0.9))

    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    TIMING_OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)

    scene_timings: list[dict[str, Any]] = []
    for scene in storyboard["scenes"]:
        print(f"[TTS] 正在生成场景 {scene['index']:02d} ({scene['title']}) ...")
        timing = await _synthesize_scene(
            scene,
            voice=selected_voice,
            rate=selected_rate,
            fps=fps,
            padding_seconds=padding_seconds,
        )
        print(
            f"      -> {timing['audioFile']} ({timing['audioDurationSeconds']:.2f}s, {timing['durationInFrames']} frames)"
        )
        scene_timings.append(timing)

    total_frames = sum(item["durationInFrames"] for item in scene_timings)
    payload = {
        "fps": fps,
        "width": 1920,
        "height": 1080,
        "hasAudio": True,
        "voice": selected_voice,
        "totalDurationInFrames": total_frames,
        "totalDurationSeconds": round(total_frames / fps, 2),
        "scenes": scene_timings,
    }
    TIMING_OUTPUT_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        f"[完成] 共生成 {len(scene_timings)} 段配音，总时长 {payload['totalDurationSeconds']:.2f}s ({total_frames} frames)。"
    )
    print(f"[完成] 时间轴已写入: {TIMING_OUTPUT_PATH}")


def main() -> None:
    parser = argparse.ArgumentParser(description="生成 AutoGame 架构视频中文 TTS 配音")
    parser.add_argument("--voice", default=None, help="Edge-TTS 语音名，默认 zh-CN-YunxiNeural")
    parser.add_argument("--rate", default=None, help="语速调整，默认 +4%%")
    args = parser.parse_args()
    asyncio.run(generate_all(args.voice, args.rate))


if __name__ == "__main__":
    main()
