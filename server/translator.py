"""자막 번역기.

Translator 인터페이스 뒤에 Google Cloud Translation(공식 API, Basic v2 / NMT)을 둔다.
- 서비스 계정 JSON(keys/)으로 OAuth 액세스 토큰을 받는다. JWT 서명은 macOS 기본 openssl을 쓴다.
- 여러 줄을 한 요청으로 묶고, 같은 문장은 캐시해서 다시 보내지 않는다 (과금은 보낸 글자 수 기준).
- 이번 달 보낸 글자 수를 기록하고, 월 한도를 넘으면 번역을 멈춘다 (무료 50만 자 안에서 쓰기 위한 안전장치).
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from collections import OrderedDict
from pathlib import Path
from typing import Protocol

TOKEN_SCOPE = "https://www.googleapis.com/auth/cloud-translation"
TRANSLATE_URL = "https://translation.googleapis.com/language/translate/v2"


class Translator(Protocol):
    def translate(self, lines: list[str], source: str, target: str = "ko") -> list[str]: ...


class BudgetExceeded(RuntimeError):
    pass


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _rs256_sign(message: bytes, private_key_pem: str) -> bytes:
    # 키는 잠깐 600 권한 임시 파일로만 쓰고 바로 지운다.
    fd, key_path = tempfile.mkstemp(prefix="sa-", suffix=".pem")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(private_key_pem)
        return subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", key_path],
            input=message, capture_output=True, check=True,
        ).stdout
    finally:
        os.unlink(key_path)


class _ServiceAccountToken:
    def __init__(self, key_file: Path):
        self._key = json.loads(key_file.read_text())
        self._token = ""
        self._expires = 0.0
        self._lock = threading.Lock()

    def get(self) -> str:
        with self._lock:
            if time.time() < self._expires - 60:
                return self._token
            now = int(time.time())
            header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
            claims = _b64url(json.dumps({
                "iss": self._key["client_email"], "scope": TOKEN_SCOPE,
                "aud": self._key["token_uri"], "iat": now, "exp": now + 3600,
            }).encode())
            unsigned = f"{header}.{claims}".encode()
            jwt = unsigned.decode() + "." + _b64url(_rs256_sign(unsigned, self._key["private_key"]))
            body = urllib.parse.urlencode({
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": jwt,
            }).encode()
            with urllib.request.urlopen(self._key["token_uri"], body, timeout=15) as r:
                resp = json.load(r)
            self._token = resp["access_token"]
            self._expires = now + resp.get("expires_in", 3600)
            return self._token


class _MonthlyUsage:
    """이번 달 Google에 보낸 글자 수 (월이 바뀌면 0부터)."""

    def __init__(self, path: Path):
        self._path = path
        self._lock = threading.Lock()

    def _load(self) -> dict:
        month = time.strftime("%Y-%m")
        try:
            data = json.loads(self._path.read_text())
        except (OSError, ValueError):
            data = {}
        return data if data.get("month") == month else {"month": month, "chars": 0}

    def used(self) -> int:
        with self._lock:
            return self._load()["chars"]

    def add(self, chars: int) -> int:
        with self._lock:
            data = self._load()
            data["chars"] += chars
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps(data))
            return data["chars"]


class GoogleTranslator:
    def __init__(self, key_file: Path, usage_file: Path, monthly_char_limit: int = 450_000,
                 cache_size: int = 2000):
        self._token = _ServiceAccountToken(key_file)
        self._usage = _MonthlyUsage(usage_file)
        self._limit = monthly_char_limit
        self._cache: OrderedDict[tuple[str, str, str], str] = OrderedDict()
        self._cache_size = cache_size

    def usage(self) -> dict:
        return {"month_chars": self._usage.used(), "limit": self._limit}

    def translate(self, lines: list[str], source: str, target: str = "ko") -> list[str]:
        lines = [" ".join(l.split()) for l in lines]                     # 공백 정리 (공백도 과금)
        todo = sorted({l for l in lines if l and (l, source, target) not in self._cache})
        if todo:
            chars = sum(len(l) for l in todo)
            if self._usage.used() + chars > self._limit:
                raise BudgetExceeded(f"monthly limit {self._limit} chars reached")
            body = json.dumps({"q": todo, "source": source, "target": target, "format": "text"}).encode()
            req = urllib.request.Request(TRANSLATE_URL, body, {
                "Authorization": "Bearer " + self._token.get(),
                "Content-Type": "application/json; charset=utf-8",
            })
            with urllib.request.urlopen(req, timeout=15) as r:
                out = [t["translatedText"] for t in json.load(r)["data"]["translations"]]
            self._usage.add(chars)
            for src, dst in zip(todo, out):
                self._cache[(src, source, target)] = dst
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return [self._cache.get((l, source, target), "") if l else "" for l in lines]


def default_translator(root: Path) -> GoogleTranslator:
    keys = sorted((root / "keys").glob("*.json"))
    if not keys:
        raise FileNotFoundError(f"service account JSON not found in {root / 'keys'}")
    return GoogleTranslator(keys[0], root / "server" / "state" / "translate-usage.json")


if __name__ == "__main__":  # 짧은 연결 확인: python3 server/translator.py
    import sys
    root = Path(__file__).resolve().parent.parent
    t = default_translator(root)
    print(t.translate(sys.argv[1:] or ["こんにちは。ニュースの時間です。"], source=os.environ.get("SRC", "ja")))
    print(t.usage())
