#!/usr/bin/env python3
"""TV Live 중계·자막 서비스 (집 LAN 전용).

외국 채널을 TV가 요청하면 그때만 켠다:
  ffmpeg  공식 HLS → (1) TV용 TS HLS로 그대로 복사(재인코딩 없음)  (2) 16kHz 모노 PCM
  whisper-server(로컬, 127.0.0.1)  PCM 묶음 → 원문 자막
  Google Cloud Translation        원문 → 한국어
  SSE(/api/subs)                  자막을 TV로 보낸다 (스트림 시각 포함)

주식 시스템 보호:
  - (선택, 기본 꺼짐) TVLIVE_WEEKDAY_BLOCK=1이면 평일 BLOCK_START~BLOCK_END에 시작을 거부하고 실행 중이면 멈춘다.
  - 메모리 여유(kern.memorystatus_level)가 낮으면 시작을 거부하고, 더 낮아지면 멈춘다.
  - 하위 프로세스는 nice 10 + taskpolicy로 돌린다 (ffmpeg background, Whisper utility).
  - TV 요청이 끊기면(IDLE_STOP_S) 전부 멈춘다.
  - LAN 주소에만 바인드하고, LAN 밖 클라이언트는 거부한다.

표준 라이브러리만 쓴다 (macOS 기본 python3 3.9).
"""
from __future__ import annotations

import array
import contextlib
import http.server
import io
import ipaddress
import json
import math
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from burnin import BURNKIT, BurnIn, copy_source  # noqa: E402
from captions import CaptionAssembler, parse_srt, parse_vtt  # noqa: E402
from translator import BudgetExceeded, default_translator  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "server" / "state"
MODELS = ROOT / "models"


def env(name: str, default):
    raw = os.environ.get("TVLIVE_" + name)
    return default if raw is None else type(default)(raw)


PORT = env("PORT", 8765)
WHISPER_PORT = env("WHISPER_PORT", 8766)
LAN = ipaddress.ip_network(env("LAN", "192.168.0.0/24"))
WEEKDAY_BLOCK = env("WEEKDAY_BLOCK", 0)       # 1 = 평일 BLOCK_START~BLOCK_END에 시작 거부·정지 (기본 꺼짐)
BLOCK_START = env("BLOCK_START", "07:55")
BLOCK_END = env("BLOCK_END", "17:15")
MEM_START_MIN = env("MEM_START_MIN", 30)      # 시작하려면 메모리 여유 % 이상
MEM_STOP_MIN = env("MEM_STOP_MIN", 18)        # 실행 중 이 아래로 떨어지면 멈춤
IDLE_STOP_S = env("IDLE_STOP_S", 90)          # TV 요청이 끊기면 채널 중계를 멈춤
WHISPER_IDLE_S = env("WHISPER_IDLE_S", 180)   # Whisper는 마지막 사용 뒤 이만큼 유지 (채널 전환 때 재로딩 방지)
# 방송 자막(CC/WebVTT) 사용: 기본 꺼짐. 생방송 속기 자막이 말보다 늦어 싱크가 밀리므로 음성인식만 쓴다.
USE_CAPTIONS = env("USE_CAPTIONS", 0)
CC_STALL_S = env("CC_STALL_S", 15)            # 방송 자막이 이만큼 끊기면 음성인식으로 전환
CC_STARTUP_S = env("CC_STARTUP_S", 40)        # 채널 시작 직후 첫 방송 자막을 기다리는 시간 (중계 준비가 20초 걸리기도 한다)
CC_LEAD_S = env("CC_LEAD_S", 1.5)             # 생방송 속기 자막은 말보다 늦다 → 이만큼 앞당겨 보여 줌
QOS = env("QOS", "background")                # ffmpeg/ffprobe: background | utility
# Whisper는 utility: background(-b)는 GPU까지 묶여 10초 음성에 97초 (utility 2.4초, 실측)
WHISPER_QOS = env("WHISPER_QOS", "utility")
WHISPER_THREADS = env("WHISPER_THREADS", 4)
ASR = env("ASR", 1)                           # 0 = 중계만 (Whisper/번역 안 함, 시험용)
# 화면 속 외국어 글자를 영상 안에서 한국어로 바꾸기 (server/burnin.py, tools/burnkit)
BURN = env("BURN", 1)
BURN_MAX_BACKLOG = 3                          # 번인이 이만큼 밀리면 원본 구간을 그대로 내보내 따라잡는다
HLS_TIME = 4
HOLD_SEGMENTS = 2         # 가장 최근 세그먼트는 TV에 늦게 공개 → 자막 만들 시간 확보
READY_SEGMENTS = 4        # 이만큼 쌓이면 TV에 재생 시작을 알린다 (TV는 처음 구간부터 → 약 16초 늦게 재생)
WINDOW_SEGMENTS = 6
FEED_LIVE_START = 3      # 변형 재생목록을 직접 따라갈 때 처음에는 끝에서 이만큼 앞 조각부터
FEED_GIVE_UP_S = 30      # 재생목록을 이만큼 못 받으면 입력을 닫는다
SAMPLE_RATE = 16000

CHANNELS = {
    "nhk-world":   {"name": "NHK WORLD-JAPAN",   "lang": "en", "captions": "vtt",
                    "url": "https://masterpl.hls.nhkworld.jp/hls/w/live/master.m3u8"},
    "nhk-premium": {"name": "NHK WORLD PREMIUM", "lang": "ja", "captions": None,
                    "url": "https://masterpl.hls.nhkworld.jp/hls/wp/live/master.m3u8"},
    "cbs-news":    {"name": "CBS News 24/7",     "lang": "en", "captions": "608",
                    "url": "https://news20e7hhcb.airspace-cdn.cbsivideo.com/index.m3u8"},
    "bloomberg":   {"name": "Bloomberg TV",      "lang": "en", "captions": "608",
                    "url": "https://dai.google.com/linear/hls/event/k-VHR5unRdusBDqoXAuB0Q/master.m3u8"},
    "scripps":     {"name": "Scripps News",      "lang": "en", "captions": "608",
                    "url": "https://content.uplynk.com/channel/4bb4901b934c4e029fd4c1abfc766c37.m3u8"},
}

# Whisper가 무음·음악·방송 시작에서 자주 지어내는 문장 (끝 문장부호는 무시하고 비교)
HALLUCINATIONS = re.compile(
    r"^(thank you( (so much|for watching))?|thanks for watching|please subscribe|you|bye|"
    r"ご視聴ありがとうございました|お疲れ様でした|\[.*\]|\(.*\)|♪+|…+|)$", re.I)


def is_hallucination(text: str) -> bool:
    return bool(HALLUCINATIONS.match(text.strip().rstrip(".!?。！？ ")))


def log(*args):
    print(time.strftime("%H:%M:%S"), *args, flush=True)


# ── 보호 장치 ────────────────────────────────────────────────────────

def blocked_now(now: time.struct_time | None = None) -> bool:
    now = now or time.localtime()
    hm = time.strftime("%H:%M", now)
    return bool(WEEKDAY_BLOCK) and now.tm_wday < 5 and BLOCK_START <= hm < BLOCK_END


def memory_free_percent() -> int:
    out = subprocess.run(["sysctl", "-n", "kern.memorystatus_level"], capture_output=True, text=True)
    return int(out.stdout.strip() or 0)


def start_refusal() -> str | None:
    if blocked_now():
        return f"blocked: weekdays {BLOCK_START}-{BLOCK_END}"
    if memory_free_percent() < MEM_START_MIN:
        return f"low memory (<{MEM_START_MIN}% free)"
    return None


def low_priority(cmd: list[str], qos: str = QOS) -> list[str]:
    policy = ["taskpolicy", "-b"] if qos == "background" else ["taskpolicy", "-c", "utility"]
    return policy + ["nice", "-n", "10"] + cmd


def stop_process(proc: subprocess.Popen | None):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()


# ── 음성인식 (whisper-server) ────────────────────────────────────────

class Whisper:
    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.lock = threading.Lock()
        self.last_used = 0.0

    def ensure(self):
        with self.lock:
            self.last_used = time.time()   # 로딩 중에 감시 스레드가 '오래 안 씀'으로 판단해 끄지 않게
            if self.proc and self.proc.poll() is None:
                return
            self.proc = subprocess.Popen(low_priority([
                "whisper-server", "-m", str(MODELS / "ggml-large-v3-turbo-q5_0.bin"),
                "--host", "127.0.0.1", "--port", str(WHISPER_PORT), "-t", str(WHISPER_THREADS),
                "--vad", "-vm", str(MODELS / "ggml-silero-v5.1.2.bin"), "-nf",
            ], WHISPER_QOS), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(60):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{WHISPER_PORT}/", timeout=1)
                    log("whisper-server ready")
                    return
                except OSError:
                    time.sleep(0.5)
            raise RuntimeError("whisper-server did not start")

    def stop(self):
        with self.lock:
            stop_process(self.proc)
            self.proc = None

    def transcribe(self, pcm: bytes, lang: str) -> list[tuple[float, float, str]]:
        """음성 묶음 → [(시작, 끝, 문장)] (묶음 시작 = 0초). 문장마다 시각이 있어 자막을 문장 단위로 낸다."""
        self.ensure()
        self.last_used = time.time()
        wav = io.BytesIO()
        with wave.open(wav, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes(pcm)
        boundary = uuid.uuid4().hex
        fields = {"language": lang, "response_format": "verbose_json", "temperature": "0"}
        body = b"".join(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
            for k, v in fields.items()
        ) + (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n'
             f"Content-Type: audio/wav\r\n\r\n").encode() + wav.getvalue() + f"\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request(f"http://127.0.0.1:{WHISPER_PORT}/inference", body,
                                     {"Content-Type": f"multipart/form-data; boundary={boundary}"})
        with urllib.request.urlopen(req, timeout=60) as r:
            result = json.load(r)
        return split_sentences(result.get("segments") or [], len(pcm) / 2 / SAMPLE_RATE, result.get("text", ""))


def join_across_chunks(pending: list[tuple[float, float, str]], sentences: list[tuple[float, float, str]],
                       max_wait_s: float = 6.0, gap_s: float = 1.5) -> tuple[list, list]:
    """묶음 경계에서 잘린 문장을 다음 묶음의 첫 문장과 이어 붙인다 ("...the entire" + "network.").
    끝난 문장들과, 다음 묶음을 기다릴 미완성 문장(있으면 하나)을 돌려준다.
    미완성 문장이 max_wait_s보다 오래됐거나 다음 말과 gap_s 넘게 떨어지면 그대로 낸다."""
    items = list(sentences)
    ready: list[tuple[float, float, str]] = []
    if pending:
        p = pending[0]
        if items and items[0][0] - p[1] <= gap_s:
            items[0] = (p[0], items[0][1], p[2] + " " + items[0][2])
        else:
            ready.append(p)
    if items and not re.search(r"[.?!。？！][\"')\]]*$", items[-1][2]) and items[-1][1] - items[-1][0] < max_wait_s:
        return ready + items[:-1], [items[-1]]
    return ready + items, []


def split_sentences(segments: list[dict], duration: float, text: str) -> list[tuple[float, float, str]]:
    """Whisper 구간/단어 시각으로 문장을 나눈다. 단어 시각이 없으면 구간, 그것도 없으면 묶음 전체."""
    out: list[tuple[float, float, str]] = []
    for seg in segments:
        words = [w for w in seg.get("words") or [] if "start" in w and w.get("word", "").strip()]
        if not words:
            if "start" in seg and seg.get("text", "").strip():
                out.append((seg["start"], seg["end"], " ".join(seg["text"].split())))
            continue
        current: list[dict] = []
        for w in words:
            current.append(w)
            if re.search(r"[.?!。？！]$", w["word"].strip()):
                out.append((current[0]["start"], current[-1]["end"], " ".join("".join(x["word"] for x in current).split())))
                current = []
        if current:
            out.append((current[0]["start"], current[-1]["end"], " ".join("".join(x["word"] for x in current).split())))
    if not out and text.strip():
        out.append((0.0, duration, " ".join(text.split())))
    return out


# ── 채널 파이프라인 ──────────────────────────────────────────────────

def _probe_programs(url: str) -> list[list[dict]]:
    """ffprobe로 본 스트림 묶음(HLS 변형별). 묶음이 없으면 전체 스트림을 한 묶음으로."""
    out = subprocess.run(low_priority([
        "ffprobe", "-v", "error", "-of", "json", "-show_programs", "-show_streams",
        "-show_entries", "stream=index,codec_type,height:stream_tags=language", url,
    ]), capture_output=True, text=True, timeout=60)
    data = json.loads(out.stdout or "{}")
    return [p.get("streams", []) for p in data.get("programs", [])] or ([data["streams"]] if data.get("streams") else [])


def _best_streams(programs: list[list[dict]], lang: str) -> tuple[str, str, str | None] | None:
    """가장 높은 화질의 영상, 같은 묶음에서 해당 언어(없으면 첫) 음성, 자막(WebVTT) 스트림.
    번호는 ffmpeg의 종류 안 순번("v:0", "a:1")으로 돌려준다 — 블룸버그처럼 서명 주소를 새로 받을 때마다
    영상·음성 번호 순서가 뒤바뀌어도, 기억해 둔 지정이 그대로 맞는다."""
    rank, count = {}, {}
    for i, kind in sorted({s["index"]: s["codec_type"] for p in programs for s in p}.items()):
        rank[i] = f"{kind[0]}:{count.setdefault(kind, 0)}"
        count[kind] += 1
    best = None
    for streams in programs:
        kinds = {k: [s for s in streams if s["codec_type"] == k] for k in ("video", "audio", "subtitle")}
        if not kinds["video"] or not kinds["audio"]:
            continue
        audio = next((a for a in kinds["audio"] if a.get("tags", {}).get("language", "").startswith(lang)),
                     kinds["audio"][0])
        sub = kinds["subtitle"][0]["index"] if kinds["subtitle"] else -1
        cand = (kinds["video"][0].get("height") or 0, kinds["video"][0]["index"], audio["index"], sub)
        best = max(best or cand, cand)
    return best and (rank[best[1]], rank[best[2]], rank.get(best[3]))


def _pick_variant(url: str) -> str | None:
    """master에서 가장 높은 화질 변형의 주소 (재인코딩 없이 복사하므로 화질은 Mac 부담과 무관)."""
    with urllib.request.urlopen(url, timeout=15) as r:
        text = r.read().decode("utf-8", "replace")
    variants = []
    for attrs, uri in re.findall(r"#EXT-X-STREAM-INF:([^\n]*)\n(?:#[^\n]*\n)*([^#\s][^\n]*)", text):
        height = int((re.search(r"RESOLUTION=\d+x(\d+)", attrs) or [0, 0])[1])
        bandwidth = int((re.search(r"BANDWIDTH=(\d+)", attrs) or [0, 0])[1])
        variants.append((height, bandwidth, urllib.parse.urljoin(url, uri.strip())))
    return max(variants)[2] if variants else None


_PROBED: dict[str, tuple[bool, str, str, str | None]] = {}   # ch_id → (변형 재생목록?, 영상, 음성, 자막)


def probe_input(ch_id: str, url: str, lang: str) -> tuple[str, str, str, str | None]:
    """(ffmpeg 입력 주소, 영상, 음성, 자막 스트림 번호).
    음성이 함께 든 변형 재생목록을 먼저 쓴다 (master를 넘기면 ffmpeg가 안 쓰는 화질까지 받는다).
    NHK처럼 음성이 별도 재생목록이면 master로 묶음을 고른다.
    스트림 번호는 채널별로 기억해 다음부터 ffprobe를 건너뛴다 (변형 주소는 서명 때문에 매번 새로 받는다)."""
    if ch_id in _PROBED:
        use_variant, *found = _PROBED[ch_id]
        source = _pick_variant(url) if use_variant else url
        if source:
            return (source, *found)
    variant = _pick_variant(url)
    for source in ([variant] if variant else []) + [url]:
        found = _best_streams(_probe_programs(source), lang)
        if found:
            _PROBED[ch_id] = (source is variant, *found)
            return (source, *found)
    raise RuntimeError("no playable video/audio program")


def forget_probe(ch_id: str):
    _PROBED.pop(ch_id, None)


def pick_tracks(url: str, v: str, a: str) -> bytes:
    """HLS 조각 하나를 받아 고른 영상·음성만 원래 타임스탬프 그대로 다시 묶은 TS. 못 받으면 빈 바이트 (건너뜀).
    음성이 없는 조각(광고 대기 화면 등)은 영상만."""
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            data = r.read()
        return subprocess.run(low_priority([
            "ffmpeg", "-nostdin", "-loglevel", "error", "-f", "mpegts", "-i", "pipe:0",
            "-map", f"0:{v}", "-map", f"0:{a}?", "-c", "copy", "-copyts", "-muxdelay", "0", "-muxpreload", "0",
            "-f", "mpegts", "pipe:1"]), input=data, capture_output=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return b""


class Pipeline:
    def __init__(self, ch_id: str, whisper: Whisper, translator):
        self.ch_id = ch_id
        self.ch = CHANNELS[ch_id]
        self.whisper = whisper
        self.translator = translator
        self.dir = STATE / "relay" / ch_id            # TV에 내보내는 구간 (번인 결과)
        self.src_dir = self.dir / "src"               # 공식 스트림에서 받은 원본 구간
        self.burn = bool(BURN) and BURNKIT.exists()
        self.burned: list[tuple[str, float, float]] = []
        self.burn_ended = 0                         # 번인이 끝난 원본 수 (번인·원본 복사·원본 없어 건너뜀)
        self.ffmpeg: subprocess.Popen | None = None
        self.running = False
        self.chunks: queue.Queue = queue.Queue()
        self.events: list[tuple[int, dict]] = []
        self.seq = 0
        self.cond = threading.Condition()
        self.sync_t0: float | None = None
        self.started = 0.0
        self.last_caption = 0.0       # 방송 자막 글자를 마지막으로 받은 시각 (벽시계)
        self.stats = {"chunks": 0, "dropped": 0, "cc_cues": 0, "asr_cues": 0, "skipped_asr": 0,
                      "asr_ms": [], "mt_ms": [], "lag_s": [], "burn_copied": 0}

    # 시작/정지
    def start(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        self.src_dir.mkdir(parents=True)
        source, v, a, sub = probe_input(self.ch_id, self.ch["url"], self.ch["lang"])
        wanted = self.ch["captions"] if USE_CAPTIONS else None
        self.captions = wanted if (wanted != "vtt" or sub is not None) else None
        log(f"{self.ch_id}: video {v}, audio {a}, captions={self.captions}"
            + ("" if source == self.ch["url"] else " (variant playlist)"))
        vtt_out = (["-map", f"0:{sub}", "-flush_packets", "1", "-f", "webvtt", str(self.dir / "subs.vtt")]
                   if self.captions == "vtt" else [])
        # 변형 재생목록은 조각마다 트랙을 골라 흘려 넣는다 (_feed). master(NHK: 음성이 별도 재생목록)는 ffmpeg가 직접 읽는다.
        feed = source != self.ch["url"]
        iv, ia = ("v:0", "a:0") if feed else (v, a)       # ffmpeg 입력에서의 트랙
        self.ffmpeg = subprocess.Popen(low_priority([
            "ffmpeg", "-nostdin", "-loglevel", "warning", *(["-f", "mpegts", "-i", "pipe:0"] if feed else ["-i", source]),
            "-map", f"0:{iv}", "-map", f"0:{ia}", "-c", "copy",
            "-f", "hls", "-hls_time", str(HLS_TIME), "-hls_list_size", "0", "-hls_flags", "temp_file",
            "-hls_segment_filename", str(self.src_dir / "s%06d.ts"), str(self.src_dir / "full.m3u8"),
            "-map", f"0:{ia}", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "pipe:1",
        ] + vtt_out), stdin=subprocess.PIPE if feed else None, stdout=subprocess.PIPE,
            stderr=(self.dir / "ffmpeg.log").open("wb"))
        self.running = True
        self.started = time.time()
        workers = [self._read_audio, self._janitor] + ([self._burn_worker] if self.burn else [])
        if feed:
            workers.append(lambda: self._feed(source, v, a))
        if ASR:
            workers += [self._asr_worker] + ([self._caption_worker] if self.captions else [])
        for target in workers:
            threading.Thread(target=target, daemon=True).start()

    def _feed(self, url: str, v: str, a: str):
        """변형 재생목록을 직접 따라가며 조각마다 고른 영상·음성만 다시 묶어(-c copy) ffmpeg에 한 줄기로 넣는다.
        구글 광고 삽입(블룸버그)은 광고 경계마다 트랙 식별자·순서가 바뀐다. ffmpeg가 HLS를 직접 읽으면
        시작할 때 고른 트랙에 묶여 광고 뒤로 소리를 잃는다. 조각은 저마다 트랙 정보를 담고 있으니 조각마다 고른다.
        재생목록을 FEED_GIVE_UP_S 동안 못 받으면 입력을 닫는다 (ffmpeg가 끝나고 감시 스레드가 정리한다)."""
        sink, next_seq, ok_at = self.ffmpeg.stdin, None, time.time()
        try:
            while self.running and time.time() - ok_at < FEED_GIVE_UP_S:
                try:
                    with urllib.request.urlopen(url, timeout=10) as r:
                        text = r.read().decode("utf-8", "replace")
                except OSError:
                    time.sleep(1)
                    continue
                ok_at = time.time()
                first = int((re.search(r"#EXT-X-MEDIA-SEQUENCE:(\d+)", text) or [0, 0])[1])
                uris = re.findall(r"^[^#\s]\S*", text, re.M)
                if next_seq is None:                    # 처음에는 끝에서 FEED_LIVE_START 조각 앞부터 (ffmpeg와 같다)
                    next_seq = first + max(0, len(uris) - FEED_LIVE_START)
                for seq, uri in enumerate(uris, first):
                    if seq >= next_seq and self.running:
                        next_seq = seq + 1
                        sink.write(pick_tracks(urllib.parse.urljoin(url, uri), v, a))
                        sink.flush()
                time.sleep(1)
        except (OSError, ValueError):                   # ffmpeg가 먼저 끝났다 (입력 끊김)
            pass
        finally:
            with contextlib.suppress(OSError, ValueError):
                sink.close()

    def using_captions(self) -> bool:
        """방송 자막이 흐르는 중인가. 시작 직후에는 첫 자막을 CC_STARTUP_S까지 기다린다."""
        if not self.captions:
            return False
        if not self.last_caption:
            return time.time() - self.started < CC_STARTUP_S
        return time.time() - self.last_caption < CC_STALL_S

    def stop(self):
        self.running = False
        stop_process(self.ffmpeg)
        with self.cond:
            self.cond.notify_all()

    def alive(self) -> bool:
        return self.running and self.ffmpeg is not None and self.ffmpeg.poll() is None

    # HLS
    def segments(self) -> list[tuple[str, float, float]]:
        """TV에 내보낼 구간 (파일명, 길이, 스트림 시작 시각). 번인 중이면 번인이 끝난 구간까지."""
        return list(self.burned) if self.burn else self.src_segments()

    def segment_path(self, name: str) -> Path:
        return (self.dir if self.burn else self.src_dir) / name

    def src_segments(self) -> list[tuple[str, float, float]]:
        """공식 스트림에서 받아 완성된 원본 구간 (파일명, 길이, 스트림 시작 시각)."""
        try:
            text = (self.src_dir / "full.m3u8").read_text()
        except OSError:
            return []
        segs, t = [], 0.0
        for dur, name in re.findall(r"#EXTINF:([\d.]+),\s*\n(\S+)", text):
            segs.append((name, float(dur), t))
            t += float(dur)
        return segs

    def ready(self) -> bool:
        return len(self.segments()) >= READY_SEGMENTS

    def playlist(self) -> str:
        segs = self.segments()[:-HOLD_SEGMENTS or None][-WINDOW_SEGMENTS:]
        first = int(segs[0][0][1:7]) if segs else 0
        lines = ["#EXTM3U", "#EXT-X-VERSION:3",
                 f"#EXT-X-TARGETDURATION:{math.ceil(max([d for _, d, _ in segs] or [HLS_TIME]))}",
                 f"#EXT-X-MEDIA-SEQUENCE:{first}"]
        for name, dur, _ in segs:
            lines += [f"#EXTINF:{dur:.3f},", name]
        return "\n".join(lines) + "\n"

    def segment_requested(self, name: str):
        """TV가 처음 받아 간 세그먼트의 스트림 시각 = TV 재생 시작점 (자막 싱크 기준)."""
        if self.sync_t0 is not None:
            return
        start = next((t for n, _, t in self.segments() if n == name), None)
        if start is not None:
            self.sync_t0 = start
            self._push({"type": "sync", "t0": round(start, 3)})

    def reset_sync(self):
        """TV가 같은 채널을 다시 시작했다: 이전 재생의 싱크 기준은 버린다."""
        with self.cond:
            self.sync_t0 = None
            self.events = [(s, e) for s, e in self.events if e["type"] != "sync"]

    def _janitor(self):
        while self.running:
            srcs = [n for n, _, _ in self.src_segments()]
            # 목록이 비어 보이면(읽는 순간 다시 쓰는 중 등) 아무것도 지우지 않는다. 번인 전인 원본도 남긴다.
            keep = set(srcs[-(WINDOW_SEGMENTS + HOLD_SEGMENTS + BURN_MAX_BACKLOG + 6):]
                       + (srcs[self.burn_ended:] if self.burn else []))
            for f in (list(self.dir.glob("s*.ts")) + list(self.src_dir.glob("s*.ts"))) if srcs else []:
                if f.name not in keep:
                    f.unlink(missing_ok=True)
            time.sleep(10)

    # 화면 속 외국어 → 한국어 (구간 단위 번인, 순서대로)
    def _burn_worker(self):
        """원본 구간을 순서대로 번인 준비하고(이 스레드), 인코딩은 BurnIn이 뒤에서 순서대로 한다."""
        (self.dir / "burn").mkdir(exist_ok=True)
        burner = BurnIn(self.dir / "burn", self.ch["lang"], lambda cmd: low_priority(cmd, WHISPER_QOS), log)
        done = 0

        def finished(seg, result):
            self.burn_ended += 1
            if (self.dir / seg[0]).exists():               # 원본까지 없어 내보낼 것이 없으면 건너뛴다
                self.burned.append(seg)
            for key in ("ms", "extract_ms", "ocr_ms", "overlay_ms", "encode_ms", "boxes"):
                if key in result:
                    self._record(f"burn_{key}", result[key])
            if "error" in result:
                log("burn failed:", result["error"])

        while self.running:
            srcs = self.src_segments()
            if done >= len(srcs):
                time.sleep(0.3)
                continue
            seg = srcs[done]
            done += 1
            src, out = self.src_dir / seg[0], self.dir / seg[0]
            if not src.exists():
                log("burn skipped (no source):", seg[0])
                self.burn_ended += 1
                continue
            if len(srcs) - self.burn_ended > BURN_MAX_BACKLOG + 1:     # 밀렸다: 원본 그대로 내보내 따라잡는다
                burner.encoder.submit(lambda src=src, out=out, seg=seg: (copy_source(src, out),
                                                                         finished(seg, {"copied": 1})))
                self.stats["burn_copied"] += 1
            else:
                try:
                    burner.submit(src, out, lambda r, seg=seg: finished(seg, r))
                except Exception as e:  # noqa: BLE001 (한 구간이 실패해도 번인 전체가 멈추면 안 된다)
                    log("burn error:", seg[0], e)
        burner.close()

    # 음성 → 묶음 (에너지 기반, 무음에서 자름)
    def _read_audio(self):
        frame_bytes = int(SAMPLE_RATE * 0.03) * 2
        min_s, max_s, gap_frames = 2.0, 8.0, 10
        buf, voiced, silence, avg, pos = bytearray(), 0, 0, 0.0, 0
        chunk_start = 0
        while self.running:
            data = self.ffmpeg.stdout.read(frame_bytes)
            if len(data) < frame_bytes:
                break
            if not ASR:
                continue
            samples = array.array("h", data)
            rms = math.sqrt(sum(s * s for s in samples) / len(samples))
            avg = rms if avg == 0 else 0.99 * avg + 0.01 * rms
            quiet = rms < max(150.0, 0.4 * avg)
            silence = silence + 1 if quiet else 0
            voiced += 0 if quiet else 1
            buf += data
            pos += len(samples)
            frames = len(buf) // frame_bytes
            length = frames * 0.03
            if (length >= min_s and silence >= gap_frames) or length >= max_s:
                if voiced / frames > 0.2:
                    self.chunks.put((chunk_start / SAMPLE_RATE, pos / SAMPLE_RATE, bytes(buf), time.time()))
                buf, voiced, silence, chunk_start = bytearray(), 0, 0, pos
        self.running = False

    def _asr_worker(self):
        lang = self.ch["lang"]
        pending: list[tuple[float, float, str]] = []   # 묶음 끝에서 아직 안 끝난 문장 (다음 묶음과 이어 붙임)
        while self.running:
            try:
                start, end, pcm, made = self.chunks.get(timeout=1)
            except queue.Empty:
                continue
            while self.chunks.qsize() > 2:          # 밀리면 오래된 것부터 버려서 실시간 유지
                self.chunks.get_nowait()
                self.stats["dropped"] += 1
            if self.using_captions():
                self.stats["skipped_asr"] += 1
                continue
            t0 = time.time()
            try:
                sentences = self.whisper.transcribe(pcm, lang)
            except (OSError, ValueError, RuntimeError) as e:
                log("whisper failed:", e)
                continue
            self._record("asr_ms", (time.time() - t0) * 1000)
            sentences = [(start + a, start + b, t) for a, b, t in sentences if t and not is_hallucination(t)]
            if self.using_captions():
                pending = []
                continue
            ready, pending = join_across_chunks(pending, sentences)
            if ready:
                self.stats["chunks"] += 1
                self._emit(ready, made, "asr")

    # 방송 자막 → 문장 → 번역
    def _caption_worker(self):
        asm = CaptionAssembler()
        done_segments: set[str] = set()
        vtt_count = 0
        while self.running:
            segs = self.src_segments()
            if self.captions == "608":
                fragments = []
                for i, (name, _, seg_start) in enumerate(segs):
                    if name in done_segments:
                        continue
                    done_segments.add(name)
                    prev = segs[i - 1] if i else None
                    fragments += [(seg_start + a, seg_start + b, t) for a, b, t in self._extract_608(name, prev)]
            else:
                try:
                    cues = parse_vtt((self.dir / "subs.vtt").read_text(errors="replace"))
                except OSError:
                    cues = []
                fragments, vtt_count = cues[vtt_count:], len(cues)
            sentences = []
            for a, b, text in fragments:
                self.last_caption = time.time()
                sentences += asm.feed(a, b, text)
            ingest_end = segs[-1][2] + segs[-1][1] if segs else 0.0
            sentences += asm.flush_if_idle(ingest_end)
            if sentences:
                self._emit([(max(0.0, x.start - CC_LEAD_S), x.end, x.text) for x in sentences], time.time(), "cc")
            time.sleep(1)

    def _extract_608(self, name: str, prev: tuple[str, float, float] | None) -> list[tuple[float, float, str]]:
        """TS 구간 하나의 영상 속 CEA-608 자막 (구간 시작 = 0초).
        구간마다 해독을 새로 시작하면 경계에서 글자가 잘리므로("eople"), 직전 구간을 앞에 이어 붙여
        해독하고 현재 구간에 해당하는 자막만 쓴다 (TS는 바이트로 이어 붙일 수 있다)."""
        work = self.dir / "cc.ts"
        try:
            with open(work, "wb") as out:
                if prev and (self.src_dir / prev[0]).exists():
                    out.write((self.src_dir / prev[0]).read_bytes())
                out.write((self.src_dir / name).read_bytes())
            res = subprocess.run(low_priority([
                "ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", f"movie={work}[out0+subcc]",
                "-map", "0:1", "-f", "srt", "pipe:1"], WHISPER_QOS), capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            return []
        offset = prev[1] if prev and (self.src_dir / prev[0]).exists() else 0.0
        # 앞 구간에서 시작해 이 구간까지 이어지는 줄도 포함한다 (중복은 CaptionAssembler가 거른다)
        return [(max(a, offset) - offset, b - offset, t) for a, b, t in parse_srt(res.stdout) if b > offset + 0.05]

    def _record(self, key: str, value: float):
        self.stats[key] = (self.stats.get(key, []) + [round(value, 2)])[-200:]

    def _emit(self, sentences: list[tuple[float, float, str]], made: float, source: str):
        """문장들을 한 번의 요청으로 번역해 자막으로 보낸다 (스트림 시각)."""
        t0 = time.time()
        try:
            kos = self.translator.translate([t for _, _, t in sentences], source=self.ch["lang"])
        except BudgetExceeded:
            kos = [""] * len(sentences)
        except OSError as e:
            log("translate failed:", e)
            kos = [""] * len(sentences)
        self._record("mt_ms", (time.time() - t0) * 1000)
        self._record("lag_s", time.time() - made)
        for (start, end, text), ko in zip(sentences, kos):
            self.stats[source + "_cues"] += 1
            self._push({"type": "cue", "start": round(start, 2), "end": round(max(end, start + 1.5) + 0.8, 2),
                        "src": text, "ko": ko, "from": source})

    # SSE: 이벤트마다 순번을 붙여 최근 50개만 보관한다 (오래된 것을 지워도 순번은 이어진다)
    def _push(self, event: dict):
        with self.cond:
            self.seq += 1
            self.events = (self.events + [(self.seq, event)])[-50:]
            self.cond.notify_all()

    def events_after(self, last_seq: int, timeout: float) -> tuple[int, list[dict]]:
        with self.cond:
            if self.seq <= last_seq and self.running:
                self.cond.wait(timeout)
            return self.seq, [e for s, e in self.events if s > last_seq]


# ── 관리자: 한 번에 한 채널, 보호 장치 감시 ───────────────────────────

class Manager:
    def __init__(self):
        self.whisper = Whisper()
        self.translator = default_translator(ROOT)
        self.active: Pipeline | None = None
        self.last_seen = 0.0
        self.lock = threading.Lock()
        threading.Thread(target=self._guard, daemon=True).start()

    def touch(self):
        self.last_seen = time.time()

    def start(self, ch_id: str) -> Pipeline:
        with self.lock:
            refusal = start_refusal()
            if refusal:
                raise PermissionError(refusal)
            self.touch()
            if self.active and self.active.ch_id == ch_id and self.active.alive():
                self.active.reset_sync()
                return self.active
            self._stop_pipeline()
            pipeline = Pipeline(ch_id, self.whisper, self.translator)
            pipeline.start()             # 시작이 끝난 뒤에 등록해야 감시 스레드가 '종료'로 오판하지 않는다
            self.active = pipeline
            return pipeline

    def get(self, ch_id: str) -> Pipeline | None:
        p = self.active
        return p if p and p.ch_id == ch_id else None

    def stop(self, reason: str, whisper_too: bool = False):
        with self.lock:
            self._stop_locked(reason, whisper_too)

    def _stop_pipeline(self):
        if self.active:
            self.active.stop()
            self.active = None

    def _stop_locked(self, reason: str, whisper_too: bool):
        if self.active or (whisper_too and self.whisper.proc):
            log("stop:", reason)
        self._stop_pipeline()
        if whisper_too:
            self.whisper.stop()

    def _guard(self):
        # 판단과 정지를 같은 잠금 안에서 한다. 밖에서 판단하면 채널 전환 중 멈춘 이전 파이프라인을
        # 보고 '종료'로 판단한 뒤, 잠금을 기다렸다가 새로 시작한 채널을 끄게 된다.
        while True:
            time.sleep(5)
            with self.lock:
                if not (self.active or self.whisper.proc):
                    continue
                if blocked_now():
                    self._stop_locked("blocked hours", whisper_too=True)
                elif memory_free_percent() < MEM_STOP_MIN:
                    self._stop_locked("low memory", whisper_too=True)
                elif self.active and time.time() - self.last_seen > IDLE_STOP_S:
                    self._stop_locked("idle", whisper_too=False)
                elif self.active and not self.active.alive():
                    forget_probe(self.active.ch_id)
                    self._stop_locked("ffmpeg exited", whisper_too=False)
                # 음성 인식기만 내린다 (다시 필요하면 저절로 뜬다). 중계까지 끄면 방송 자막 채널이나
                # 소리가 잠시 끊긴 채널이 TV에서 멈춘다.
                if (self.whisper.proc and not self.whisper.lock.locked()
                        and time.time() - self.whisper.last_used > WHISPER_IDLE_S):
                    log("stop: whisper idle")
                    self.whisper.stop()

    def status(self) -> dict:
        p = self.active
        return {"active": p.ch_id if p else None, "sync_t0": p.sync_t0 if p else None,
                "source": (("captions" if p.using_captions() else "speech") if p else None),
                "whisper_loaded": bool(self.whisper.proc and self.whisper.proc.poll() is None),
                "blocked": blocked_now(), "memory_free": memory_free_percent(),
                "translate": self.translator.usage(), "stats": p.stats if p else None}


# ── HTTP (LAN 전용) ──────────────────────────────────────────────────

MANAGER: Manager


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def handle(self):
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass             # TV가 채널을 바꾸며 연결을 끊은 것

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-cache")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def do_GET(self):
        if ipaddress.ip_address(self.client_address[0]) not in LAN:
            return self._json(403, {"error": "LAN only"})
        url = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        parts = url.path.strip("/").split("/")
        try:
            if url.path == "/api/channels":
                return self._json(200, {k: {"name": v["name"], "lang": v["lang"]} for k, v in CHANNELS.items()})
            if url.path == "/api/status":
                return self._json(200, MANAGER.status())
            if url.path == "/api/start":
                return self._start(q.get("ch", ""))
            if url.path == "/api/stop":
                MANAGER.stop("tv left foreign channel")
                return self._json(200, {"stopped": True})
            if url.path == "/api/subs":
                return self._subs(q.get("ch", ""))
            if len(parts) == 3 and parts[0] == "hls":
                return self._hls(parts[1], parts[2])
            self._json(404, {"error": "not found"})
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _start(self, ch_id: str):
        if ch_id not in CHANNELS:
            return self._json(404, {"error": "unknown channel"})
        try:
            p = MANAGER.start(ch_id)
        except PermissionError as e:
            return self._json(503, {"error": str(e)})
        except Exception as e:  # noqa: BLE001 (ffprobe/whisper 시작 실패 등은 TV에 그대로 알린다)
            forget_probe(ch_id)
            MANAGER.stop(f"start failed: {e}")
            return self._json(502, {"error": f"start failed: {e}"})
        deadline = time.time() + 40
        while not p.ready() and p.alive() and time.time() < deadline:
            time.sleep(0.5)
        if not p.ready():
            forget_probe(ch_id)
            return self._json(504, {"error": "relay not ready"})
        self._json(200, {"playlist": f"/hls/{ch_id}/live.m3u8", "subs": f"/api/subs?ch={ch_id}"})

    def _hls(self, ch_id: str, name: str):
        p = MANAGER.get(ch_id)
        if not p:
            return self._json(404, {"error": "not running"})
        MANAGER.touch()
        if name == "live.m3u8":
            return self._send(200, p.playlist().encode(), "application/vnd.apple.mpegurl")
        if not re.fullmatch(r"s\d{6}\.ts", name) or not p.segment_path(name).exists():
            return self._json(404, {"error": "no segment"})
        p.segment_requested(name)
        self._send(200, p.segment_path(name).read_bytes(), "video/mp2t")

    def _subs(self, ch_id: str):
        p = MANAGER.get(ch_id)
        if not p:
            return self._json(404, {"error": "not running"})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        index = 0
        while p.running and MANAGER.active is p:
            MANAGER.touch()
            index, events = p.events_after(index, 15)
            payload = "".join(f"data: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events) or ": ping\n\n"
            self.wfile.write(payload.encode())
            self.wfile.flush()


def lan_ip() -> str:
    out = subprocess.run(["ipconfig", "getifaddr", "en0"], capture_output=True, text=True).stdout.strip()
    if not out or ipaddress.ip_address(out) not in LAN:
        raise SystemExit(f"LAN address not found on en0 (got {out!r})")
    return out


def _exit_on_signal(*_):
    raise SystemExit(0)


def main():
    global MANAGER
    MANAGER = Manager()
    host = lan_ip()
    server = http.server.ThreadingHTTPServer((host, PORT), Handler)
    server.daemon_threads = True
    # SIGTERM(launchd 정지 등)에도 finally가 돌아 ffmpeg/whisper가 남지 않게 한다
    signal.signal(signal.SIGTERM, _exit_on_signal)
    block = f"weekdays {BLOCK_START}-{BLOCK_END}" if WEEKDAY_BLOCK else "off"
    log(f"tv-live relay on http://{host}:{PORT}  block={block}, qos={QOS}/whisper={WHISPER_QOS}, asr={ASR}")
    try:
        server.serve_forever()
    finally:
        MANAGER.stop("shutdown", whisper_too=True)


if __name__ == "__main__":
    main()
