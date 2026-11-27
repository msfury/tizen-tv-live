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
IDLE_STOP_S = env("IDLE_STOP_S", 90)
QOS = env("QOS", "background")                # ffmpeg/ffprobe: background | utility
# Whisper는 utility: background(-b)는 GPU까지 묶여 10초 음성에 97초 (utility 2.4초, 실측)
WHISPER_QOS = env("WHISPER_QOS", "utility")
WHISPER_THREADS = env("WHISPER_THREADS", 4)
ASR = env("ASR", 1)                           # 0 = 중계만 (Whisper/번역 안 함, 시험용)
HLS_TIME = 4
HOLD_SEGMENTS = 2         # 가장 최근 세그먼트는 TV에 늦게 공개 → 자막 만들 시간 확보
WINDOW_SEGMENTS = 6
SAMPLE_RATE = 16000

CHANNELS = {
    "nhk-world":   {"name": "NHK WORLD-JAPAN",   "lang": "en",
                    "url": "https://masterpl.hls.nhkworld.jp/hls/w/live/master.m3u8"},
    "nhk-premium": {"name": "NHK WORLD PREMIUM", "lang": "ja",
                    "url": "https://masterpl.hls.nhkworld.jp/hls/wp/live/master.m3u8"},
    "cbs-news":    {"name": "CBS News 24/7",     "lang": "en",
                    "url": "https://news20e7hhcb.airspace-cdn.cbsivideo.com/index.m3u8"},
    "bloomberg":   {"name": "Bloomberg TV",      "lang": "en",
                    "url": "https://dai.google.com/linear/hls/event/k-VHR5unRdusBDqoXAuB0Q/master.m3u8"},
    "scripps":     {"name": "Scripps News",      "lang": "en",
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

    def ensure(self):
        with self.lock:
            if self.proc and self.proc.poll() is None:
                return
            self.proc = subprocess.Popen(low_priority([
                "whisper-server", "-m", str(MODELS / "ggml-large-v3-turbo-q5_0.bin"),
                "--host", "127.0.0.1", "--port", str(WHISPER_PORT), "-t", str(WHISPER_THREADS),
                "--vad", "-vm", str(MODELS / "ggml-silero-v5.1.2.bin"), "-nt", "-nf",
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

    def transcribe(self, pcm: bytes, lang: str) -> str:
        wav = io.BytesIO()
        with wave.open(wav, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes(pcm)
        boundary = uuid.uuid4().hex
        fields = {"language": lang, "response_format": "json", "temperature": "0"}
        body = b"".join(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
            for k, v in fields.items()
        ) + (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n'
             f"Content-Type: audio/wav\r\n\r\n").encode() + wav.getvalue() + f"\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request(f"http://127.0.0.1:{WHISPER_PORT}/inference", body,
                                     {"Content-Type": f"multipart/form-data; boundary={boundary}"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r).get("text", "")


# ── 채널 파이프라인 ──────────────────────────────────────────────────

def _probe_programs(url: str) -> list[list[dict]]:
    """ffprobe로 본 스트림 묶음(HLS 변형별). 묶음이 없으면 전체 스트림을 한 묶음으로."""
    out = subprocess.run(low_priority([
        "ffprobe", "-v", "error", "-of", "json", "-show_programs", "-show_streams",
        "-show_entries", "stream=index,codec_type,height:stream_tags=language", url,
    ]), capture_output=True, text=True, timeout=60)
    data = json.loads(out.stdout or "{}")
    return [p.get("streams", []) for p in data.get("programs", [])] or ([data["streams"]] if data.get("streams") else [])


def _best_streams(programs: list[list[dict]], lang: str) -> tuple[int, int] | None:
    """가장 높은 화질의 영상과, 같은 묶음에서 해당 언어(없으면 첫) 음성의 스트림 번호."""
    best = None
    for streams in programs:
        videos = [s for s in streams if s["codec_type"] == "video"]
        audios = [s for s in streams if s["codec_type"] == "audio"]
        if not videos or not audios:
            continue
        audio = next((a for a in audios if a.get("tags", {}).get("language", "").startswith(lang)), audios[0])
        cand = (videos[0].get("height") or 0, videos[0]["index"], audio["index"])
        best = max(best or cand, cand)
    return best and best[1:]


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


def probe_input(url: str, lang: str) -> tuple[str, int, int]:
    """(ffmpeg 입력 주소, 영상 스트림 번호, 음성 스트림 번호).
    음성이 함께 든 변형 재생목록을 먼저 쓴다 (master를 넘기면 ffmpeg가 안 쓰는 화질까지 받는다).
    NHK처럼 음성이 별도 재생목록이면 master로 묶음을 고른다."""
    variant = _pick_variant(url)
    for source in ([variant] if variant else []) + [url]:
        found = _best_streams(_probe_programs(source), lang)
        if found:
            return (source, *found)
    raise RuntimeError("no playable video/audio program")


class Pipeline:
    def __init__(self, ch_id: str, whisper: Whisper, translator):
        self.ch_id = ch_id
        self.ch = CHANNELS[ch_id]
        self.whisper = whisper
        self.translator = translator
        self.dir = STATE / "relay" / ch_id
        self.ffmpeg: subprocess.Popen | None = None
        self.running = False
        self.chunks: queue.Queue = queue.Queue()
        self.events: list[tuple[int, dict]] = []
        self.seq = 0
        self.cond = threading.Condition()
        self.sync_t0: float | None = None
        self.stats = {"chunks": 0, "dropped": 0, "asr_ms": [], "mt_ms": [], "lag_s": []}

    # 시작/정지
    def start(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        self.dir.mkdir(parents=True)
        source, v, a = probe_input(self.ch["url"], self.ch["lang"])
        log(f"{self.ch_id}: video #{v}, audio #{a}" + ("" if source == self.ch["url"] else " (variant playlist)"))
        self.ffmpeg = subprocess.Popen(low_priority([
            "ffmpeg", "-nostdin", "-loglevel", "warning", "-i", source,
            "-map", f"0:{v}", "-map", f"0:{a}", "-c", "copy",
            "-f", "hls", "-hls_time", str(HLS_TIME), "-hls_list_size", "0",
            "-hls_segment_filename", str(self.dir / "s%06d.ts"), str(self.dir / "full.m3u8"),
            "-map", f"0:{a}", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "pipe:1",
        ]), stdout=subprocess.PIPE, stderr=(self.dir / "ffmpeg.log").open("wb"))
        self.running = True
        for target in (self._read_audio, self._janitor) + ((self._asr_worker,) if ASR else ()):
            threading.Thread(target=target, daemon=True).start()

    def stop(self):
        self.running = False
        stop_process(self.ffmpeg)
        with self.cond:
            self.cond.notify_all()

    def alive(self) -> bool:
        return self.running and self.ffmpeg is not None and self.ffmpeg.poll() is None

    # HLS
    def segments(self) -> list[tuple[str, float, float]]:
        """(파일명, 길이, 스트림 시작 시각)"""
        try:
            text = (self.dir / "full.m3u8").read_text()
        except OSError:
            return []
        segs, t = [], 0.0
        for dur, name in re.findall(r"#EXTINF:([\d.]+),\s*\n(\S+)", text):
            segs.append((name, float(dur), t))
            t += float(dur)
        return segs

    def ready(self) -> bool:
        return len(self.segments()) >= HOLD_SEGMENTS + 3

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
            names = {n for n, _, _ in self.segments()[-(WINDOW_SEGMENTS + HOLD_SEGMENTS + 6):]}
            for f in self.dir.glob("s*.ts"):
                if f.name not in names:
                    f.unlink(missing_ok=True)
            time.sleep(10)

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
        while self.running:
            try:
                start, end, pcm, made = self.chunks.get(timeout=1)
            except queue.Empty:
                continue
            while self.chunks.qsize() > 2:          # 밀리면 오래된 것부터 버려서 실시간 유지
                self.chunks.get_nowait()
                self.stats["dropped"] += 1
            t0 = time.time()
            try:
                text = " ".join(self.whisper.transcribe(pcm, lang).split())
            except (OSError, ValueError) as e:
                log("whisper failed:", e)
                continue
            t1 = time.time()
            if not text or is_hallucination(text):
                continue
            try:
                ko = self.translator.translate([text], source=lang)[0]
            except BudgetExceeded:
                ko = ""
            except OSError as e:
                log("translate failed:", e)
                ko = ""
            t2 = time.time()
            self.stats["chunks"] += 1
            for key, val in (("asr_ms", (t1 - t0) * 1000), ("mt_ms", (t2 - t1) * 1000), ("lag_s", t2 - made)):
                self.stats[key] = (self.stats[key] + [round(val, 2)])[-200:]
            self._push({"type": "cue", "start": round(start, 2), "end": round(max(end, start + 2) + 1.5, 2),
                        "src": text, "ko": ko})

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
            self._stop_locked()
            if ASR:
                self.whisper.ensure()
            pipeline = Pipeline(ch_id, self.whisper, self.translator)
            pipeline.start()             # 시작이 끝난 뒤에 등록해야 감시 스레드가 '종료'로 오판하지 않는다
            self.active = pipeline
            return pipeline

    def get(self, ch_id: str) -> Pipeline | None:
        p = self.active
        return p if p and p.ch_id == ch_id else None

    def stop(self, reason: str):
        with self.lock:
            if self.active or self.whisper.proc:
                log("stop:", reason)
            self._stop_locked()

    def _stop_locked(self):
        if self.active:
            self.active.stop()
            self.active = None
        self.whisper.stop()

    def _guard(self):
        # 판단과 정지를 같은 잠금 안에서 한다. 밖에서 판단하면 채널 전환 중 멈춘 이전 파이프라인을
        # 보고 '종료'로 판단한 뒤, 잠금을 기다렸다가 새로 시작한 채널을 끄게 된다.
        while True:
            time.sleep(5)
            with self.lock:
                if not (self.active or self.whisper.proc):
                    continue
                reason = ("blocked hours" if blocked_now()
                          else "low memory" if memory_free_percent() < MEM_STOP_MIN
                          else "idle" if time.time() - self.last_seen > IDLE_STOP_S
                          else "ffmpeg exited" if self.active and not self.active.alive()
                          else None)
                if reason:
                    log("stop:", reason)
                    self._stop_locked()

    def status(self) -> dict:
        p = self.active
        return {"active": p.ch_id if p else None, "sync_t0": p.sync_t0 if p else None, "blocked": blocked_now(), "memory_free": memory_free_percent(),
                "translate": self.translator.usage(), "stats": p.stats if p else None}


# ── HTTP (LAN 전용) ──────────────────────────────────────────────────

MANAGER: Manager


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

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
            MANAGER.stop(f"start failed: {e}")
            return self._json(502, {"error": f"start failed: {e}"})
        deadline = time.time() + 40
        while not p.ready() and p.alive() and time.time() < deadline:
            time.sleep(0.5)
        if not p.ready():
            return self._json(504, {"error": "relay not ready"})
        self._json(200, {"playlist": f"/hls/{ch_id}/live.m3u8", "subs": f"/api/subs?ch={ch_id}"})

    def _hls(self, ch_id: str, name: str):
        p = MANAGER.get(ch_id)
        if not p:
            return self._json(404, {"error": "not running"})
        MANAGER.touch()
        if name == "live.m3u8":
            return self._send(200, p.playlist().encode(), "application/vnd.apple.mpegurl")
        if not re.fullmatch(r"s\d{6}\.ts", name) or not (p.dir / name).exists():
            return self._json(404, {"error": "no segment"})
        p.segment_requested(name)
        self._send(200, (p.dir / name).read_bytes(), "video/mp2t")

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
        MANAGER.stop("shutdown")


if __name__ == "__main__":
    main()
