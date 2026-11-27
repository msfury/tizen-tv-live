"""화면 속 외국어 글자를 영상 안에서 한국어로 바꾼다 (번인).

TS 구간 하나마다:
  1. 0.5초 간격 프레임을 뽑는다 (+ 64×36 흑백 썸네일)
  2. 장면이 바뀌었거나, 직전 글자 자리가 바뀌었거나, 2초가 지났을 때만 tools/burnkit analyze 로
     글자 줄·위치·배경색·글자색을 읽는다 (앵커 영상처럼 글자 없는 곳의 움직임은 무시, 나머지는 직전 결과 재사용)
  3. 단색 띠 위 그래픽 글자만 골라 문단으로 묶고, 고유명사·숫자 문단은 원문 그대로 둔다
  4. 앞 프레임에도 있던 문단만 번역해 덮는다 (그래픽이 들어오고 나가는 전환 중에는 원래 화면을 둔다)
  5. 덮개 PNG(원문 자리를 배경색으로 지우고 같은 자리·색·높이로 한국어)를 원래 타임스탬프 그대로 합성해
     하드웨어 인코더(h264_videotoolbox)로 다시 인코딩한다
원문을 지운 자리에는 반드시 번역문을 채운다 (번역하지 않는 문단은 지우지도 않는다).
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BURNKIT = ROOT / "tools" / "burnkit"           # scripts/build-ocr.sh 로 빌드
STEP_S = 0.5                                    # 프레임 간격
THUMB = (64, 36)
SCENE_CHANGE = 12.0                             # 썸네일 전체 평균 밝기 차(0~255)가 이 이상이면 장면이 바뀐 것
REGION_CHANGE = 8.0                             # 직전에 글자가 있던 자리의 평균 밝기 차가 이 이상이면 글자가 바뀐 것
REFRESH_S = 2.0                                 # 변화가 없어 보여도 이 간격마다 한 번은 다시 읽는다 (빈자리에 새 그래픽)
SOLID_MIN = 0.75                                # 2색(배경·글자색) 픽셀 비율 하한: 그래픽 글자만
MIN_LINE_PX = 14

# 화면 글자 중 번역하지 않고 그대로 둘 것: 숫자·시세, 대문자 이름표(NIKKEI, KOSPI, DOW FUT), 인명·회사명·직함
_FUNCTION_WORDS = {"a", "an", "the", "to", "of", "in", "on", "for", "and", "or", "is", "are", "was", "were", "be",
                   "with", "by", "as", "at", "from", "after", "over", "into", "its", "not", "will", "says", "say",
                   "this", "that", "how", "why", "what", "who", "new", "more", "than", "amid", "could", "would"}
_BULLET = re.compile(r"^[•▶►▸·\-–]\s*")
_SENTENCE_END = re.compile(r"""[.?!]['")]*$""")


def keep_original(text: str) -> bool:
    """고유명사·이름표·숫자처럼 번역하면 오히려 어색한 화면 글자인가."""
    t = text.strip()
    letters = sum(c.isalpha() for c in t)
    if letters < 2 or (len(t) - letters) / len(t) > 0.4:
        return True                                   # 숫자·가격·기호 위주 (50735.00 1.01%)
    if re.search(r"[぀-ヿ一-鿿]", t):
        return False                                  # 일본어 문장은 번역
    words = re.findall(r"[A-Za-z][A-Za-z'’&.-]*", t)
    if len(words) <= 1:
        return True                                   # 한 단어 이름표 (Bloomberg, KOSPI)
    if t.upper() == t and len(words) <= 3:
        return True                                   # 대문자 이름표 (DOW FUT, NIKKEI 225)
    if all(w[0].isupper() for w in words) and not any(w.lower() in _FUNCTION_WORDS for w in words):
        return True                                   # 인명·회사명·직함 (Marie Diron, Brooks Macdonald Asset Mgmt Ltd)
    return False


def _dist(a, b) -> float:
    return sum(abs(x - y) for x, y in zip(a, b))


def group_paragraphs(lines: list[dict]) -> list[dict]:
    """같은 들여쓰기·글자색이고 기준선(줄 아랫선) 간격이 한 줄 정도이며 문장이 이어지면 한 문단."""
    blocks: list[dict] = []
    for ln in sorted(lines, key=lambda l: (l["y"] + l["h"], l["x"])):
        for b in blocks:
            last = b["items"][-1]
            step = (ln["y"] + ln["h"]) - (last["y"] + last["h"])
            unit = min(ln["h"], last["h"])
            aligned = abs(ln["x"] - last["x"]) <= 0.8 * unit or abs(ln["x"] - b["items"][0]["x"]) <= 1.2 * unit
            continues = not _SENTENCE_END.search(last["text"].strip()) or ln["text"][:1].islower()
            if (aligned and 0.6 * unit <= step <= 1.6 * unit and _dist(ln["fg"], last["fg"]) <= 0.35 and continues
                    and not _BULLET.match(ln["text"])):
                b["items"].append(ln)
                break
        else:
            blocks.append({"items": [ln]})
    for b in blocks:
        items = b["items"]
        mh = min(i["h"] for i in items)              # 악센트 등으로 커진 상자 대신 문단에서 가장 작은 줄 높이
        slots = []
        for i in items:
            x, w = i["x"], i["w"]
            if _BULLET.match(i["text"]):               # 글머리표는 남기고 그 뒤부터 덮는다
                x, w = x + 0.9 * mh, w - 0.9 * mh
            slots.append({"x": x, "y": i["y"] + i["h"] - mh, "w": w, "h": mh, "bg": i["bg"]})
        b["text"] = " ".join(_BULLET.sub("", " ".join(i["text"] for i in items)).split())
        b["fg"] = items[0]["fg"]
        b["slots"] = slots
    return blocks


def fill_rect(slot: dict, items: list[dict]) -> list[float]:
    """지울 영역 = 줄 자리 + 여백. 위아래 다른 글자 줄과 겹치면 그 앞에서 자른다 (이웃 줄을 지우지 않게)."""
    padv, padh = slot["h"] * 0.12, slot["h"] * 0.25
    top, bottom = slot["y"] - padv, slot["y"] + slot["h"] + padv
    for o in items:
        if not (o["x"] < slot["x"] + slot["w"] and o["x"] + o["w"] > slot["x"]):
            continue
        if o["y"] + o["h"] <= slot["y"] + 2:
            top = max(top, o["y"] + o["h"] + 1)
        elif o["y"] >= slot["y"] + slot["h"] - 2:
            bottom = min(bottom, o["y"] - 1)
    return [slot["x"] - padh, top, slot["w"] + 2 * padh, bottom - top]


class BurnIn:
    """채널 하나의 구간들을 차례로 번인한다. 프레임 간 상태(직전 썸네일·문단)를 이어 간다."""

    def __init__(self, work: Path, translator, lang: str, wrap, chars_per_hour: int):
        self.work = work
        self.translator = translator
        self.lang = lang
        self.langs = "ja-JP,en-US" if lang == "ja" else "en-US"
        self.wrap = wrap                                # 하위 프로세스 우선순위 (taskpolicy + nice)
        self.chars_per_hour = chars_per_hour
        self.hour_start, self.hour_chars = time.time(), 0
        self.translated: set[str] = set()
        self.last_thumb: bytes | None = None
        self.last_items: list[dict] = []
        self.since_read = REFRESH_S                    # 마지막으로 글자를 읽은 뒤 지난 시간 (초)
        self.prev_seen: set[str] = set()
        self.prev_key: str | None = None
        self.prev_overlay: Path | None = None
        self.n = 0
        self.pool = ThreadPoolExecutor(max_workers=3)       # 프레임 글자 읽기
        self.encoder = ThreadPoolExecutor(max_workers=1)    # 합성·인코딩 (구간 순서 유지, 다음 구간 준비와 겹침)

    def submit(self, src: Path, out: Path, done) -> None:
        """src 구간을 준비(이 스레드, 순서대로)하고 인코딩은 뒤에서 한다. 끝나면 done(stats).
        실패하면 원본을 그대로 복사한다."""
        t0 = time.time()
        try:
            job = self._prepare(src)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError) as e:
            shutil.copyfile(src, out)
            done({"error": f"prepare: {e}"[:200], "ms": round((time.time() - t0) * 1000)})
            return

        def encode():
            t1 = time.time()
            try:
                self._encode(src, out, job)
                job["encode_ms"] = round((time.time() - t1) * 1000)
            except (OSError, subprocess.SubprocessError, ValueError, KeyError) as e:
                shutil.copyfile(src, out)
                job["error"] = f"encode: {e}"[:200]
            job["ms"] = round((time.time() - t0) * 1000)
            done(job)

        self.encoder.submit(encode)

    def _run(self, cmd: list[str], **kw) -> subprocess.CompletedProcess:
        return subprocess.run(self.wrap(cmd), capture_output=True, check=True, timeout=60, **kw)

    def _prepare(self, src: Path) -> dict:
        frames_dir = self.work / "frames"
        shutil.rmtree(frames_dir, ignore_errors=True)
        frames_dir.mkdir(parents=True)
        tw, th = THUMB
        t0 = time.time()
        thumbs = self._run(["ffmpeg", "-nostdin", "-loglevel", "error", "-hwaccel", "videotoolbox", "-i", str(src),
                            "-filter_complex", f"[0:v]fps={1 / STEP_S},split=2[f][t];[t]scale={tw}:{th},format=gray[g]",
                            "-map", "[f]", "-q:v", "2", str(frames_dir / "f_%03d.jpg"),
                            "-map", "[g]", "-f", "rawvideo", "pipe:1"]).stdout
        frames = sorted(frames_dir.glob("f_*.jpg"))
        size = tw * th
        thumbs = [thumbs[i * size:(i + 1) * size] for i in range(len(frames))]
        t1 = time.time()

        # 글자를 다시 읽을 프레임만 고른다 (읽을 때의 글자 자리 기준으로 다음 프레임 변화를 본다)
        todo, last, regions = [], self.last_thumb, self._regions(self.last_items)
        for i, t in enumerate(thumbs):
            self.since_read += STEP_S
            if last is None or self.since_read >= REFRESH_S or self._changed(t, last, regions):
                todo.append(i)
                last, self.since_read = t, 0.0
        analyzed = dict(zip(todo, self.pool.map(self._analyze, [frames[i] for i in todo])))
        self.last_thumb = last
        t2 = time.time()

        concat, boxes = [], 0
        for i in range(len(frames)):
            if i in analyzed:
                self.last_items = analyzed[i]
            overlay, nboxes = self._overlay_for(self.last_items)
            boxes = max(boxes, nboxes)
            concat += [f"file '{overlay}'", f"duration {STEP_S}"]
        listing = self.work / f"{src.stem}.txt"
        listing.write_text("ffconcat version 1.0\n" + "\n".join(concat) + "\n")
        t3 = time.time()
        return {"listing": listing, "frames": len(frames), "analyzed": len(todo), "boxes": boxes,
                "extract_ms": round((t1 - t0) * 1000), "ocr_ms": round((t2 - t1) * 1000),
                "overlay_ms": round((t3 - t2) * 1000)}

    def _encode(self, src: Path, out: Path, job: dict) -> None:
        """덮개를 원래 타임스탬프 그대로 합성하고 하드웨어로 다시 인코딩한다."""
        probe = self._run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                           "stream=start_time,height", "-of", "json", str(src)], text=True).stdout
        video = json.loads(probe)["streams"][0]
        start, height = float(video["start_time"]), int(video["height"])
        tmp = self.work / "encoding.ts"                 # 구간 이름(s*.ts)과 겹치지 않게: 정리 작업이 지우지 않도록
        self._run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-copyts", "-hwaccel", "videotoolbox",
                   "-i", str(src), "-f", "concat", "-safe", "0", "-i", str(job["listing"]),
                   "-filter_complex", f"[1:v]setpts=PTS+{start}/TB,format=rgba,scale=-1:{height}[o];"
                                      f"[0:v][o]overlay=0:0:eof_action=repeat",
                   "-c:v", "h264_videotoolbox", "-a53cc", "0", "-b:v", "7M" if height >= 1000 else "3500k",
                   "-c:a", "copy", "-muxdelay", "0", "-muxpreload", "0", "-f", "mpegts", str(tmp)])
        tmp.replace(out)
        job["listing"].unlink(missing_ok=True)
        job.pop("listing")

    @staticmethod
    def _regions(lines: list[dict]) -> list[tuple[int, int, int, int]]:
        """글자 줄 자리를 썸네일 좌표로 (1920×1080 → 64×36)."""
        tw, th = THUMB
        return [(int(l["x"] * tw / 1920), int(l["y"] * th / 1080),
                 max(int(l["x"] * tw / 1920) + 1, int((l["x"] + l["w"]) * tw / 1920)),
                 max(int(l["y"] * th / 1080) + 1, int((l["y"] + l["h"]) * th / 1080))) for l in lines]

    @staticmethod
    def _changed(t: bytes, last: bytes, regions: list[tuple[int, int, int, int]]) -> bool:
        tw = THUMB[0]
        if sum(abs(a - b) for a, b in zip(t, last)) / len(t) >= SCENE_CHANGE:
            return True
        for x0, y0, x1, y1 in regions:
            idx = [y * tw + x for y in range(y0, y1) for x in range(x0, x1)]
            if sum(abs(t[i] - last[i]) for i in idx) / len(idx) >= REGION_CHANGE:
                return True
        return False

    def _analyze(self, frame: Path) -> list[dict]:
        items = json.loads(self._run([str(BURNKIT), "analyze", str(frame), self.langs], text=True).stdout)
        return [l for l in items if l["conf"] >= 0.5 and l["solid"] >= SOLID_MIN and l["h"] >= MIN_LINE_PX]

    def _overlay_for(self, lines: list[dict]) -> tuple[Path, int]:
        """줄들 → 문단 → (앞 프레임에도 있던 것만) 번역 → 덮개 PNG. 같은 화면이면 직전 덮개를 재사용."""
        blocks = [b for b in group_paragraphs(lines) if not keep_original(b["text"])]
        seen = {b["text"] for b in blocks}
        blocks = [b for b in blocks if b["text"] in self.prev_seen]
        self.prev_seen = seen
        key = "|".join(b["text"] for b in blocks)
        if key == self.prev_key and self.prev_overlay:
            return self.prev_overlay, len(blocks)
        blocks = self._within_budget(blocks)
        kos = self.translator.translate([b["text"] for b in blocks], source=self.lang) if blocks else []
        spec = [{"slots": [s | {"fill": fill_rect(s, lines)} for s in b["slots"]], "fg": b["fg"], "ko": ko}
                for b, ko in zip(blocks, kos) if ko and ko != b["text"]]
        self.n += 1
        js, png = self.work / f"ov_{self.n % 64:02d}.json", self.work / f"ov_{self.n % 64:02d}.png"
        js.write_text(json.dumps(spec, ensure_ascii=False))
        self._run([str(BURNKIT), "overlay", str(js), str(png)])
        self.prev_key, self.prev_overlay = key, png
        return png, len(spec)

    def _within_budget(self, blocks: list[dict]) -> list[dict]:
        """화면 글자 번역 글자 수 한도: 넘으면 이미 번역한 문단만 덮는다 (캐시라 추가 비용 없음)."""
        if time.time() - self.hour_start > 3600:
            self.hour_start, self.hour_chars = time.time(), 0
        fresh = sum(len(b["text"]) for b in blocks if b["text"] not in self.translated)
        if self.hour_chars + fresh > self.chars_per_hour:
            return [b for b in blocks if b["text"] in self.translated]
        self.hour_chars += fresh
        self.translated.update(b["text"] for b in blocks)
        return blocks
