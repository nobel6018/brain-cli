#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.*"
# dependencies = ["qwen-tts>=0.1", "soundfile"]
# ///
"""brain 그래프의 안내 음성을 녹음한다. brain.py visualize 가 부른다.

모델은 Qwen3-TTS 1.7B Base(오픈 가중치, 한국어 포함)이고, voice/ref.wav 를 기준 목소리로 삼아 모든 대사를 같은 목소리로 읽는다.
기준 목소리는 같은 계열의 VoiceDesign 모델에 설명(REF_PROMPT)만 주고 새로 만든 것이라 실제 사람의 목소리가 아니다.
(그 목소리로 이 모델이 REF_TEXT 를 다시 읽은 녹음이 voice/ref.wav 다)
처음 한 번 모델 약 4.5GB를 받는다. Apple 실리콘(MPS)이나 CUDA에서 실시간보다 빠르고, CPU만 있으면 몇 배 느리다.

표준 입력으로 {"out", "items": [{"key", "text"}], "progress"?} 를 받아 out/<key>.mp3 를 쓴다(ffmpeg 가 없으면 .wav).
진행 상황은 표준 오류에 "녹음 N/M" 줄로 내고, progress 경로가 있으면 그 파일에 {"title", "done", "total", "started"} JSON도 쓴다.
"""
import json
import re
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
from qwen_tts import Qwen3TTSModel

HERE = Path(__file__).resolve().parent
MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
REF_AUDIO = HERE / "voice" / "ref.wav"
REF_TEXT = ("좋은 아침입니다. 이번 주에는 기록이 꾸준히 늘었습니다. "
            "다만 오래된 문서 하나는 이 주 넘게 그대로인데, 다른 노트 열두 개가 이 문서에 기대고 있습니다. 먼저 보실 만합니다.")
REF_PROMPT = ("A calm, refined male voice in his late thirties, with a smooth baritone and natural Korean intonation. "
              "He speaks at a steady, measured pace with clear pronunciation, clean pauses, and a polite, composed demeanor, "
              "suitable for a sophisticated AI assistant. Native Korean speaker.")
BATCH = 6  # 한 번에 읽힐 문장 수. 늘리면 빨라지다 메모리가 모자라면 느려진다
# 긴 글을 한 번에 읽히면 뒤로 갈수록 목소리가 기준에서 멀어진다. 문장마다 따로 읽혀 이어 붙이고, 고르기 온도를 낮춰 흔들림을 줄인다
GAP_S = 0.32  # 문장 사이 쉼
SAMPLING = {"temperature": 0.7, "subtalker_temperature": 0.7}


def sentences(text: str) -> list[str]:
    parts = [p.strip() for p in re.split(r"(?<=[.?!])\s+", text) if p.strip()]
    return parts or [text]


def device() -> str:
    if torch.backends.mps.is_available():
        return "mps"
    return "cuda:0" if torch.cuda.is_available() else "cpu"


def main() -> int:
    req = json.load(sys.stdin)
    out = Path(req["out"])
    out.mkdir(parents=True, exist_ok=True)
    items, prog = req["items"], req.get("progress")
    started = int(time.time() * 1000)

    def report(done: int, note: str = "") -> None:
        print(f"녹음 {done}/{len(items)} {note}".rstrip(), file=sys.stderr, flush=True)
        if prog:
            Path(prog).parent.mkdir(parents=True, exist_ok=True)
            Path(f"{prog}.tmp").write_text(json.dumps({"title": "brain 안내 음성 녹음", "done": done, "total": len(items), "unit": "개",
                                                       "note": note, "started": started, "finished": done >= len(items)}, ensure_ascii=False))
            os.replace(f"{prog}.tmp", prog)

    report(0, "모델 불러오는 중")
    dev = device()
    model = Qwen3TTSModel.from_pretrained(MODEL, device_map=dev, dtype=torch.bfloat16 if dev != "cpu" else torch.float32)
    voice = model.create_voice_clone_prompt(ref_audio=str(REF_AUDIO), ref_text=REF_TEXT)
    ffmpeg = shutil.which("ffmpeg")
    trim = "silenceremove=start_periods=1:start_threshold=-50dB"
    done = 0
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(0, len(items), BATCH):
            chunk = items[i:i + BATCH]
            parts = [(k, t) for k, it in enumerate(chunk) for t in sentences(it["text"])]
            audio: list[list[np.ndarray]] = [[] for _ in chunk]
            sr = 24000
            for j in range(0, len(parts), BATCH):
                sub = parts[j:j + BATCH]
                wavs, sr = model.generate_voice_clone(text=[t for _, t in sub], language=["Korean"] * len(sub), voice_clone_prompt=voice, **SAMPLING)
                for (k, _), w in zip(sub, wavs):
                    audio[k].append(np.trim_zeros(np.asarray(w, dtype=np.float32), "fb"))
            gap = np.zeros(int(GAP_S * sr), dtype=np.float32)
            for it, segs in zip(chunk, audio):
                raw = Path(tmp) / "a.wav"
                sf.write(str(raw), np.concatenate([x for s in segs for x in (s, gap)][:-1]), sr)
                if ffmpeg:
                    # 말소리라 모노 24kHz 32kbps면 충분하다. 앞뒤 무음은 잘라 이어 붙일 때 틈이 일정하게 한다
                    subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(raw), "-af", f"{trim},areverse,{trim},areverse",
                                    "-ac", "1", "-ar", "24000", "-b:a", "32k", str(out / (it["key"] + ".mp3"))], check=True)
                else:
                    shutil.copy(raw, out / (it["key"] + ".wav"))
                done += 1
            report(done)
    print(json.dumps({"written": done}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
