"""화면 속 외국어 글자를 영상 안에서 한국어로 바꾼다 (번인).

TS 구간 하나마다:
  1. 0.5초 간격 프레임을 뽑는다 (+ 480×270 흑백 비교용 프레임)
  2. 장면이 바뀌었거나, 글자 자리가 바뀌었거나, 2초가 지났을 때만 tools/burnkit analyze 로
     글자 줄·실제 글자 범위·대문자 높이·배경색·글자색을 읽는다
  3. 단색 띠 위 그래픽 글자만 골라 문단으로 묶고, 고유명사·숫자 문단은 원문 그대로 둔다
  4. 고정 덮개: 읽은 뒤 1초 동안 자리 픽셀이 그대로인 문단(전환 중이 아님)만 맥 내장 번역으로 옮겨 덮개로 만들고,
     그 덮개는 자리 픽셀이 바뀌기 전까지 다시 읽거나 번역하지 않고 같은 그림 그대로 계속 쓴다.
     (글자 인식이 프레임마다 조금씩 흔들려도 화면은 흔들리지 않는다. 자리 글자가 바뀌면 즉시 뗀다.)
     구간을 통째로 들고 있으니, 새 덮개는 같은 구간 안에서 자리 픽셀이 같았던 앞 프레임까지 거슬러 붙인다
     (읽기·확인에 걸린 시간만큼 영어로 보이지 않고, 글자가 다 나타난 순간부터 한국어).
  5. 덮개 PNG(원문 자리를 배경색으로 지우고 같은 자리·색·대문자 높이로 한국어)를 원래 타임스탬프 그대로 합성해
     하드웨어 인코더(h264_videotoolbox)로 다시 인코딩한다
원문을 지운 자리에는 반드시 번역문을 채운다 (번역하지 않는 문단은 지우지도 않는다).
화면 글자는 양이 많아(블룸버그 시간당 약 20만 자) 구글 번역 무료 한도로는 감당이 안 되므로,
기기 안에서 도는 macOS 내장 번역(burnkit translate, 무료·무제한)을 쓴다.
"""
from __future__ import annotations

import itertools
import json
import math
import re
import shutil
import subprocess
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BURNKIT = ROOT / "tools" / "burnkit"           # scripts/build-ocr.sh 로 빌드
STEP_S = 0.5                                    # 프레임 간격
GRAY = (480, 270)                               # 비교용 흑백 프레임 (1920×1080의 1/4)
SCENE_CHANGE = 12.0                             # 화면 전체 평균 밝기 차(0~255)가 이 이상이면 장면이 바뀐 것
CELL = 8                                        # 자리 비교 칸 (비교용 프레임 기준 8×8 = 원래 화면 32×32, 글자 한두 개)
CELL_CHANGE = 20.0                              # 어느 한 칸이라도 평균 밝기 차가 이 이상이면 그 자리 글자가 바뀐 것
REFRESH_S = 2.0                                 # 변화가 없어 보여도 이 간격마다 한 번은 다시 읽는다 (빈자리에 새 그래픽)
STABLE_S = 1.0                                  # 읽은 뒤 이만큼 그대로여야 덮는다 (나타나는 중·초 단위로 바뀌는 글자 거르기)
SOLID_MIN = 0.75                                # 2색(배경·글자색) 픽셀 비율 하한: 그래픽 글자만
MIN_CAP_PX = 15                                 # 대문자 높이가 이보다 작은 글자(로고·사진 설명)는 건드리지 않는다
MIN_DENS = 0.1                                  # 대문자 띠 안 글자 픽셀 비율 하한: 흐려지거나 나타나는 중인 글자는 기다린다
LOGO_CAP_PX = 40                                # 이보다 큰 짧은 글자는 로고·프로그램 이름으로 보고 그대로 둔다
LOGO_DENS = 0.25                                # 소문자·기호로 시작하는 짧은 이름이 이보다 가늘면 로고 (the circuit)
# 영상 속 글자(간판·현수막)는 덮지 않는다: 계속 움직이는 칸 위의 글자는 영상의 일부다.
# 그래픽이 한 번 바뀌는 것(페이지 넘김)은 금방 잊고, 여러 프레임 이어서 바뀌는 칸만 영상으로 본다.
MOTION_STEP = 4                                 # 비교용 프레임에서 4픽셀마다 한 점 = 원래 화면 16×16 칸
MOTION_DIFF = 20                                # 한 점 밝기 차가 이 이상이면 그 칸이 바뀐 것
MOTION_DECAY = 0.7                              # 프레임(0.5초)마다 활동량이 줄어드는 비율
MOTION_BUSY = 1.5                               # 활동량이 이 이상이면 움직이는 칸 (연달아 두 번쯤 바뀜)
MOTION_SHARE = 0.2                              # 글자 자리의 이 비율 이상이 움직이는 칸이면 영상 속 글자

# 화면 글자 중 번역하지 않고 그대로 둘 것: 숫자·시세, 대문자 이름표(NIKKEI, KOSPI, DOW FUT), 인명·회사명·직함
_FUNCTION_WORDS = {"a", "an", "the", "to", "of", "in", "on", "for", "and", "or", "is", "are", "was", "were", "be",
                   "with", "by", "as", "at", "from", "after", "over", "into", "its", "not", "will", "says", "say",
                   "this", "that", "how", "why", "what", "who", "new", "more", "than", "amid", "could", "would"}
_NAME_MARKS = {"bin", "al", "h.e", "dr", "mr", "ms", "mrs", "sir", "jr", "inc", "ltd", "corp", "plc", "llc", "ag",
               "mgmt"}                                  # 인명 표지·회사 접미어
_BULLET = re.compile(r"^(?:[•▶►▸·\-–]\s*|[^\w\s'\"‘“]\s+)")   # 글머리표 (▶를 "("로 읽기도 한다)
_SENTENCE_END = re.compile(r"""[.?!]['")]*$""")


def keep_original(text: str) -> bool:
    """고유명사·이름표·숫자처럼 번역하면 오히려 어색한 화면 글자인가."""
    t = text.strip()
    letters = sum(c.isalpha() for c in t)
    if letters < 2 or (len(t) - letters) / len(t) > 0.4:
        return True                                   # 숫자·가격·기호 위주 (50735.00 1.01%)
    if re.search(r"\d:\d\d", t):
        return True                                   # 시각·남은 시간 (Next In 0:26): 계속 바뀌는 글자는 덮어 두면 멈춰 보인다
    if re.search(r"[぀-ヿ一-鿿]", t):
        return False                                  # 일본어 문장은 번역
    words = re.findall(r"[A-Za-z][A-Za-z'’&.-]*", t)
    lower = {w.lower().rstrip(".,") for w in words}
    if len(words) <= 1 or lower & _NAME_MARKS:
        return True                                   # 한 단어 이름표 (Bloomberg, KOSPI), 긴 인명·회사명
    if any(w.lower() in _FUNCTION_WORDS for w in words[1:]) or not all(w[0].isupper() for w in words):
        return False                                  # 문장·제목 (맨 앞 The는 이름에도 붙는다: THE BRIEF)
    # 기능어 없이 모두 대문자로 시작: 짧으면 이름표·인명·직함 (DOW FUT, Marie Diron, Most Active),
    # 길면 제목체 헤드라인 (INVESTORS WATCH TECH RALLY MOMENTUM, Top Africa Fund Manager Buys Grit's Embassy)
    return len(words) <= (3 if t.upper() == t else 4)


def eligible(line: dict) -> bool:
    """덮어쓸 만한 줄인가: 또렷이 읽혔고, 단색 띠 위 그래픽 글자이며, 다 나타난 충분히 큰 글자."""
    cap = _cap(line)
    return (line["conf"] >= 0.5 and line["solid"] >= SOLID_MIN and cap >= MIN_CAP_PX
            and cap >= 0.45 * line["h"] and line["dens"] >= MIN_DENS)


def looks_like_logo(text: str, cap: float, dens: float) -> bool:
    """로고·프로그램 이름: 아주 큰 짧은 글자, 또는 소문자·기호로 시작하는 가는 서체의 짧은 이름
    (the circuit, & David Rubenstein show). 고유명사라 번역하지 않는다."""
    t = text.strip()
    if len(re.findall(r"[A-Za-z]+", t)) > 5:
        return False
    return cap >= LOGO_CAP_PX or (not (t[:1].isupper() or t[:1].isdigit()) and dens < LOGO_DENS)


def _dist(a, b) -> float:
    return sum(abs(x - y) for x, y in zip(a, b))


def _cap(line: dict) -> int:
    return line["cap"][1] - line["cap"][0]


def group_paragraphs(lines: list[dict], everything: list[dict]) -> list[dict]:
    """같은 들여쓰기·글자색이고 기준선 간격이 한 줄 정도이며 문장이 이어지면 한 문단.
    문단마다 줄 자리(slots: 대문자 띠 위치·크기, 지울 범위 fill)와 전체 자리(rect)를 붙인다.
    everything: 화면의 모든 글자 줄 (지울 범위가 다른 문단·남겨 둘 글자를 침범하지 않게)."""
    groups: list[list[dict]] = []
    for ln in sorted(lines, key=lambda l: (l["cap"][1], l["ink"][0])):
        for g in groups:
            last = g[-1]
            unit = min(_cap(ln), _cap(last))
            step = ln["cap"][1] - last["cap"][1]
            aligned = abs(ln["ink"][0] - last["ink"][0]) <= unit or abs(ln["ink"][0] - g[0]["ink"][0]) <= 1.5 * unit
            continues = not _SENTENCE_END.search(last["text"].strip()) or ln["text"][:1].islower()
            if (aligned and 0.9 * unit <= step <= 2.0 * unit and _dist(ln["fg"], last["fg"]) <= 0.35 and continues
                    and not _BULLET.match(ln["text"])):
                g.append(ln)
                break
        else:
            groups.append([ln])
    blocks = []
    for items in groups:
        mine = {id(i) for i in items}
        others = [o for o in everything if id(o) not in mine]
        cap = sorted(map(_cap, items))[len(items) // 2]
        slots = []
        for i in items:
            x0 = cut = i["ink"][0]
            if _BULLET.match(i["text"]) and i["lead"]:  # 글머리표는 남기고, 글머리표와 첫 글자 사이부터 지운다
                cut, x0 = sum(i["lead"]) / 2, i["lead"][1]
            slots.append({"x": x0, "y": i["cap"][0], "w": i["ink"][2] - x0, "h": _cap(i), "bg": i["bg"],
                          "fill": fill_rect(i, cut, others)})
        fills = [s["fill"] for s in slots]
        text = " ".join(_BULLET.sub("", " ".join(i["text"] for i in items)).split())
        dens = sorted(i["dens"] for i in items)[len(items) // 2]
        blocks.append({"text": text, "fg": items[0]["fg"], "dens": dens,
                       # 줄마다 이름표면 합쳐도 그대로 (직함 + 회사명), 로고도 그대로
                       "keep": all(keep_original(i["text"]) for i in items) or looks_like_logo(text, cap, dens),
                       "slots": slots, "areas": [(f[0], f[1], f[0] + f[2], f[1] + f[3]) for f in fills],
                       "rect": (min(f[0] for f in fills), min(f[1] for f in fills),
                                max(f[0] + f[2] for f in fills), max(f[1] + f[3] for f in fills))})
    return blocks


def fill_rect(line: dict, x0: float, others: list[dict]) -> list[float]:
    """지울 영역 [x, y, w, h] = 실제 글자 범위 + 여백. 다른 문단·남겨 둘 글자 앞에서 자른다."""
    _, y0, x1, y1 = line["ink"]
    top, base = line["cap"]
    mv, mh = max(2.0, (base - top) * 0.1), max(3.0, (base - top) * 0.3)   # 좌우는 넉넉히: 획 끝 번진 픽셀까지
    left, up, right, down = x0 - mh, y0 - mv, x1 + mh, y1 + mv
    for o in others:
        ox0, oy0, ox1, oy1 = o["ink"]
        if ox0 < right and ox1 > left:                 # 위아래 이웃
            if o["cap"][1] <= top:
                up = max(up, oy1)
            elif o["cap"][0] >= base:
                down = min(down, oy0)
        elif oy0 < down and oy1 > up:                  # 같은 높이 옆 글자
            if ox1 <= x0:
                left = max(left, ox1)
            elif ox0 >= x1:
                right = min(right, ox0)
    return [left, up, right - left, down - up]


def _crop(gray: bytes, rect) -> list[bytes]:
    """1920×1080 좌표 사각형 (x0, y0, x1, y1) 자리의 비교용 흑백 픽셀 (행 목록)."""
    gw, gh = GRAY
    k = gw / 1920
    x0, y0 = max(0, int(rect[0] * k)), max(0, int(rect[1] * k))
    x1, y1 = min(gw, max(x0 + 1, math.ceil(rect[2] * k))), min(gh, max(y0 + 1, math.ceil(rect[3] * k)))
    return [gray[y * gw + x0:y * gw + x1] for y in range(y0, y1)]


def _diff(a: bytes, b: bytes) -> float:
    return sum(abs(x - y) for x, y in zip(a, b)) / max(1, len(a))


def _changed_cells(a: list[bytes], b: list[bytes]) -> bool:
    """두 자리 픽셀에서 어느 한 칸이라도 바뀌었나 (자리 전체 평균이 아니라 칸별: 숫자 하나 바뀐 것도 잡는다)."""
    rows = [[abs(x - y) for x, y in zip(ra, rb)] for ra, rb in zip(a, b)]
    for y in range(0, len(rows), CELL):
        band = rows[y:y + CELL]
        for x in range(0, len(band[0]), CELL):
            cell = [v for r in band for v in r[x:x + CELL]]
            if sum(cell) >= CELL_CHANGE * len(cell):
                return True
    return False


def copy_source(src: Path, out: Path) -> None:
    """번인을 못 하면 원본 그대로 내보낸다 (원본도 이미 지워졌으면 내보낼 것이 없다: 호출 쪽이 건너뛴다)."""
    try:
        shutil.copyfile(src, out)
    except OSError:
        pass


def _snap(gray: bytes, areas) -> list[list[bytes]]:
    return [_crop(gray, r) for r in areas]


def _moved(gray: bytes, o: dict) -> bool:
    """문단 자리(줄마다 지우는 영역)의 픽셀이 읽을 때와 달라졌나. 문단 전체 사각형으로 보면
    줄 옆의 다른 그래픽(카운트다운 등)이 섞여 들어가므로 줄 영역마다 본다."""
    return any(_changed_cells(_crop(gray, r), ref) for r, ref in zip(o["areas"], o["ref"]))


def _overlap(a, b) -> float:
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def _area(r) -> float:
    return (r[2] - r[0]) * (r[3] - r[1])


class LocalTranslator:
    """macOS 내장 번역 (기기 안, 무료·무제한). 원문 언어마다 burnkit translate 를 띄워 두고 한 줄씩 묻는다.
    언어팩이 없으면 번역하지 않는다 (덮지 않고 원래 화면을 둔다)."""

    def __init__(self, wrap, log):
        self.wrap, self.log = wrap, log
        self.procs: dict[str, subprocess.Popen] = {}
        self.missing: set[str] = set()
        self.cache: OrderedDict[tuple[str, str], str] = OrderedDict()

    def translate(self, lines: list[str], source: str) -> list[str]:
        todo = sorted({l for l in lines if l and (l, source) not in self.cache})
        if todo and source not in self.missing:
            p = self._proc(source)
            p.stdin.write(json.dumps(todo, ensure_ascii=False) + "\n")
            p.stdin.flush()
            reply = p.stdout.readline()
            if not reply:                               # 언어팩 없음 등으로 종료
                self.missing.add(source)
                self.log(f"화면 글자 번역 불가 ({source}→ko): {p.stderr.read().strip()}")
            for src, dst in zip(todo, json.loads(reply or "[]")):
                self.cache[(src, source)] = dst
            while len(self.cache) > 2000:
                self.cache.popitem(last=False)
        return [self.cache.get((l, source), "") for l in lines]

    def _proc(self, source: str) -> subprocess.Popen:
        p = self.procs.get(source)
        if p is None or p.poll() is not None:
            p = self.procs[source] = subprocess.Popen(self.wrap([str(BURNKIT), "translate", source]), text=True,
                                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                      stderr=subprocess.PIPE)
        return p

    def close(self) -> None:
        for p in self.procs.values():
            p.kill()


class BurnIn:
    """채널 하나의 구간들을 차례로 번인한다. 프레임 간 상태(고정 덮개·후보·직전 읽기)를 이어 간다."""

    def __init__(self, work: Path, lang: str, wrap, log=print):
        self.work = work
        self.lang = lang
        self.langs = "ja-JP,en-US" if lang == "ja" else "en-US"
        self.wrap = wrap                                # 하위 프로세스 우선순위 (taskpolicy + nice)
        self.translator = LocalTranslator(wrap, log)
        self.last_gray: bytes | None = None             # 마지막으로 글자를 읽은 프레임
        self.watch: list[tuple] = []                    # 그때 읽은 번역할 문단의 줄 영역 (자리 변화 감시용)
        self.since_read = REFRESH_S                     # 마지막으로 글자를 읽은 뒤 지난 시간 (초)
        self.patches: list[dict] = []                   # 고정 덮개: {id, rect, ref(자리 픽셀), spec(그릴 문단)}
        self.candidates: list[dict] = []                # 읽었지만 아직 덮지 않은 문단 (STABLE_S 동안 그대로면 덮개로)
        self.ids = itertools.count()
        self.drawn: dict[tuple[int, ...], Path] = {}    # 덮개 구성 → 그린 그림 (직전 구간 것까지만)
        self.prev_small: bytes | None = None            # 직전 프레임 (움직임 칸 비교용)
        self.activity = [0.0] * ((GRAY[0] // MOTION_STEP) * -(-GRAY[1] // MOTION_STEP))   # 칸마다 최근 움직임
        self.n = 0
        self.last_png: Path | None = None               # 마지막 프레임 그림 (다음 구간에서도 다시 쓸 수 있게 남긴다)
        self.pool = ThreadPoolExecutor(max_workers=3)       # 프레임 글자 읽기
        self.encoder = ThreadPoolExecutor(max_workers=1)    # 합성·인코딩 (구간 순서 유지, 다음 구간 준비와 겹침)

    def submit(self, src: Path, out: Path, done) -> None:
        """src 구간을 준비(이 스레드, 순서대로)하고 인코딩은 뒤에서 한다. 끝나면 done(stats).
        실패하면 원본을 그대로 복사한다."""
        t0 = time.time()
        try:
            job = self._prepare(src)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError) as e:
            copy_source(src, out)
            done({"error": f"prepare: {e}"[:200], "ms": round((time.time() - t0) * 1000)})
            return

        def encode():
            t1 = time.time()
            try:
                self._encode(src, out, job)
                job["encode_ms"] = round((time.time() - t1) * 1000)
            except (OSError, subprocess.SubprocessError, ValueError, KeyError) as e:
                copy_source(src, out)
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
        gw, gh = GRAY
        t0 = time.time()
        grays = self._run(["ffmpeg", "-nostdin", "-loglevel", "error", "-hwaccel", "videotoolbox", "-i", str(src),
                           "-filter_complex", f"[0:v]fps={1 / STEP_S},split=2[f][g];[g]scale={gw}:{gh},format=gray[s]",
                           "-map", "[f]", "-q:v", "2", str(frames_dir / "f_%03d.jpg"),
                           "-map", "[s]", "-f", "rawvideo", "pipe:1"]).stdout
        frames = sorted(frames_dir.glob("f_*.jpg"))
        size = gw * gh
        grays = [grays[i * size:(i + 1) * size] for i in range(len(frames))]
        t1 = time.time()

        # 글자를 다시 읽을 프레임만 고른다 (마지막으로 읽은 프레임과 비교: 서서히 바뀌는 것도 잡힌다)
        todo, ref = [], self.last_gray
        regions = self.watch + [r for p in self.patches for r in p["areas"]]
        for i, g in enumerate(grays):
            self.since_read += STEP_S
            if ref is None or self.since_read >= REFRESH_S or self._changed(g, ref, regions):
                todo.append(i)
                ref, self.since_read = g, 0.0
        analyzed = dict(zip(todo, self.pool.map(self._analyze, [frames[i] for i in todo])))
        self.last_gray = ref
        t2 = time.time()

        shown = []                                      # 프레임마다 붙일 덮개
        for i, g in enumerate(grays):
            fresh = self._track(g, analyzed.get(i), lambda i=i: self._analyze(frames[i]))
            shown.append(list(self.patches))
            for p in fresh:                             # 자리 픽셀이 같았던 앞 프레임까지 거슬러 붙인다
                for j in range(i - 1, -1, -1):
                    if _moved(grays[j], p):
                        break
                    shown[j] = [q for q in shown[j] if not _overlap(q["rect"], p["rect"])] + [p]
        self.drawn = {k: v for k, v in self.drawn.items() if v == self.last_png}
        concat = [line for ps in shown for line in (f"file '{self._draw(ps)}'", f"duration {STEP_S}")]
        boxes = max(map(len, shown), default=0)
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
    def _changed(g: bytes, ref: bytes, regions: list) -> bool:
        if _diff(g[::7], ref[::7]) >= SCENE_CHANGE:
            return True
        return any(_changed_cells(_crop(g, r), _crop(ref, r)) for r in regions)

    def _analyze(self, frame: Path) -> list[dict]:
        return json.loads(self._run([str(BURNKIT), "analyze", str(frame), self.langs], text=True).stdout)

    def _track(self, gray: bytes, items: list[dict] | None, read) -> list[dict]:
        """고정 덮개 갱신 (프레임마다). 이번에 새로 붙은 덮개를 돌려준다.
        - 자리 픽셀이 바뀐 덮개는 바로 뗀다
        - STABLE_S 동안 그대로인 후보는 번역해 덮개로 만든다 (나타나는 중·초 단위로 바뀌는 글자는 덮지 않는다)
        - 글자를 읽은 프레임이면 아직 덮개·후보가 없는 문단을 새 후보로 둔다.
          덮개·후보가 바뀌어 떨어졌는데 이번 프레임을 읽지 않았으면 지금 읽는다 (새 글자를 바로 잡도록).
        - 계속 움직이는 칸 위의 문단(영상 속 간판 등)은 후보로 두지 않는다."""
        self._update_motion(gray)
        kept = [p for p in self.patches if not _moved(gray, p)]
        steady = [c for c in self.candidates if not _moved(gray, c)]
        lost = len(kept) < len(self.patches) or len(steady) < len(self.candidates)
        self.patches = kept
        for c in steady:
            c["age"] += STEP_S
        self.candidates = [c for c in steady if c["age"] < STABLE_S]
        fresh = self._adopt([c for c in steady if c["age"] >= STABLE_S])
        if items is None and lost:
            items = read()
        if items is None:
            return fresh
        blocks = [b for b in group_paragraphs([l for l in items if eligible(l)], items)
                  if not (b["keep"] or keep_original(b["text"]) or self._on_video(b["areas"]))]
        self.watch = [r for b in blocks for r in b["areas"]]
        for b in blocks:
            if any(_overlap(b["rect"], c["rect"]) > 0 for c in self.candidates):
                continue                                # 이미 지켜보는 중
            hits = [p for p in self.patches if _overlap(b["rect"], p["rect"]) > 0]
            if sum(_overlap(b["rect"], p["rect"]) for p in hits) >= 0.8 * _area(b["rect"]):
                continue                                # 이미 덮여 있다 (인식 글자가 조금 달라도 같은 자리·같은 픽셀)
            # 덮개보다 넓게 잡힌 문단(놓쳤던 줄까지 읽힘)은 덮개를 넓혀 바꾼다: 좁아지는 쪽으로는 바꾸지 않는다
            self.candidates.append(b | {"ref": _snap(gray, b["areas"]), "age": 0.0, "replaces": {p["id"] for p in hits}})
        return fresh

    def _update_motion(self, gray: bytes) -> None:
        gw, gh = GRAY
        small = b"".join(gray[y * gw:(y + 1) * gw:MOTION_STEP] for y in range(0, gh, MOTION_STEP))
        if self.prev_small is not None:
            self.activity = [a * MOTION_DECAY + (abs(p - q) >= MOTION_DIFF)
                             for a, p, q in zip(self.activity, small, self.prev_small)]
        self.prev_small = small

    def _on_video(self, areas) -> bool:
        """문단 자리(1920×1080 좌표 영역들)의 칸 중 MOTION_SHARE 이상이 계속 움직이는가."""
        cols, rows = GRAY[0] // MOTION_STEP, -(-GRAY[1] // MOTION_STEP)
        k = GRAY[0] / 1920 / MOTION_STEP
        cells = {min(rows - 1, max(0, r)) * cols + min(cols - 1, max(0, c))
                 for x0, y0, x1, y1 in areas
                 for r in range(int(y0 * k), int(y1 * k) + 1) for c in range(int(x0 * k), int(x1 * k) + 1)}
        return sum(self.activity[i] >= MOTION_BUSY for i in cells) >= MOTION_SHARE * len(cells)

    def _adopt(self, ready: list[dict]) -> list[dict]:
        """후보 문단을 번역해 고정 덮개로 만든다 (넓어진 문단이면 겹치던 덮개를 대신한다). 새 덮개 목록."""
        kos = self.translator.translate([c["text"] for c in ready], source=self.lang) if ready else []
        fresh = [{"id": next(self.ids), "rect": c["rect"], "areas": c["areas"], "ref": c["ref"],
                  "spec": {"slots": c["slots"], "fg": c["fg"], "dens": c["dens"], "ko": ko}}
                 for c, ko in zip(ready, kos) if ko and ko != c["text"]]
        gone = {i for c, ko in zip(ready, kos) if ko and ko != c["text"] for i in c["replaces"]}
        self.patches = [p for p in self.patches if p["id"] not in gone] + fresh
        return fresh

    def _draw(self, patches: list[dict]) -> Path:
        """덮개들을 한 장으로. 같은 구성은 이미 그린 그림을 그대로 쓴다."""
        key = tuple(sorted(p["id"] for p in patches))
        if key not in self.drawn:
            self.n += 1
            js, png = self.work / f"ov_{self.n % 64:02d}.json", self.work / f"ov_{self.n % 64:02d}.png"
            js.write_text(json.dumps([p["spec"] for p in patches], ensure_ascii=False))
            self._run([str(BURNKIT), "overlay", str(js), str(png)])
            self.drawn[key] = png
        self.last_png = self.drawn[key]
        return self.last_png

    def close(self) -> None:
        self.pool.shutdown(wait=False)
        self.encoder.shutdown(wait=False)
        self.translator.close()
