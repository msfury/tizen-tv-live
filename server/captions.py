"""방송 자막(CC/WebVTT) 조각을 번역할 문장으로 다시 묶는다.

방송 자막은 세 가지 방식으로 온다.
  roll-up  (CBS, Bloomberg)  줄이 위로 밀리며 앞 줄이 반복된다      "TIME." → "TIME.\\n>> INNOVATIVE."
  paint-on (NHK WebVTT)      한 줄에 단어가 하나씩 늘어난다          "HIGHLIGHTED" → "HIGHLIGHTED THE"
  pop-on   (Scripps)         완성된 줄이 한 번에 바뀐다
모두 "직전 화면에 없던 글자만 새로 나온 것"으로 보면 같은 규칙으로 처리된다.

문장 경계: 문장부호(. ? !), 화자 전환(>>), 일정 시간 이상 끊김, 너무 긴 문장.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_TAGS = re.compile(r"<[^>]*>|\{\\[^}]*\}")
_SENTENCE_END = re.compile(r"""[.?!]["')\]]*$""")


@dataclass
class Sentence:
    start: float
    end: float
    text: str


def clean_lines(raw: str) -> list[str]:
    """자막 조각 → 화면 줄 목록 (태그·위치 지정·하드 공백 제거)."""
    text = _TAGS.sub("", raw).replace("\\h", " ")
    return [" ".join(line.split()) for line in text.splitlines() if line.strip()]


def sentence_case(text: str) -> str:
    """전부 대문자인 속기 자막을 일반 문장 대소문자로 (번역 품질용). 섞여 있으면 그대로."""
    letters = [c for c in text if c.isalpha()]
    if not letters or sum(c.isupper() for c in letters) / len(letters) < 0.8:
        return text
    out = re.sub(r"(^|[.?!]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), text.lower())
    return re.sub(r"\bi\b", "I", out)


@dataclass
class CaptionAssembler:
    gap_s: float = 2.5          # 이만큼 새 글자가 없으면 문장을 끊는다
    max_chars: int = 180
    max_s: float = 10.0         # 문장부호 없이 이어지는 말도 이 길이에서 끊는다 (화면 자막 길이 제한)
    _screen: list[str] = field(default_factory=list)
    _words: list[str] = field(default_factory=list)
    _start: float = 0.0
    _end: float = 0.0

    def feed(self, start: float, end: float, raw: str) -> list[Sentence]:
        """자막 조각 하나 (스트림 시각). 완성된 문장들을 돌려준다."""
        lines = clean_lines(raw)
        out: list[Sentence] = []
        if self._words and start - self._end > self.gap_s:
            out += self._flush()
        for line in lines:
            if line in self._screen:
                continue                                   # roll-up: 이미 나온 줄
            grown = next((p for p in self._screen if p and line.startswith(p)), None)
            new = line[len(grown):] if grown else line     # paint-on: 늘어난 부분만
            out += self._add(start, end, new)
        self._screen = lines
        self._end = max(self._end, end)
        return out

    def flush_if_idle(self, now: float) -> list[Sentence]:
        """스트림 시각 now까지 새 글자가 없으면 남은 문장을 내보낸다."""
        return self._flush() if self._words and now - self._end > self.gap_s else []

    def _add(self, start: float, end: float, text: str) -> list[Sentence]:
        out: list[Sentence] = []
        for part in re.split(r"(>>+)", text):
            if part.startswith(">>"):
                out += self._flush()                       # 화자 전환
                continue
            for word in part.split():
                if not self._words:
                    self._start = start
                self._words.append(word)
                self._end = max(self._end, end)
                if (_SENTENCE_END.search(word) or len(" ".join(self._words)) >= self.max_chars
                        or self._end - self._start >= self.max_s):
                    out += self._flush()
        return out

    def _flush(self) -> list[Sentence]:
        if not self._words:
            return []
        text = sentence_case(" ".join(self._words)).lstrip("- ")
        self._words = []
        return [Sentence(self._start, self._end, text)] if any(c.isalnum() for c in text) else []


def parse_srt(text: str) -> list[tuple[float, float, str]]:
    return _parse_cues(text, r"(\d+):(\d+):(\d+)[,.](\d+)")


def parse_vtt(text: str) -> list[tuple[float, float, str]]:
    return _parse_cues(text, r"(?:(\d+):)?(\d+):(\d+)\.(\d+)")


def _parse_cues(text: str, ts: str) -> list[tuple[float, float, str]]:
    def secs(m: re.Match) -> float:
        h, mi, s, ms = m.groups()
        return int(h or 0) * 3600 + int(mi) * 60 + int(s) + int(ms) / 1000

    cues = []
    for block in re.split(r"\n\s*\n", text.replace("\r", "")):
        m = re.search(rf"{ts}\s*-->\s*{ts}", block)
        if not m:
            continue
        a = re.match(ts, m.group(0))
        b = re.search(ts + r"$", m.group(0))
        body = block[block.index(m.group(0)) + len(m.group(0)):].strip("\n")
        cues.append((secs(a), secs(b), body))
    return cues
