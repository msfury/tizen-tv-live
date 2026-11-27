"""자막 번역기.

Translator 인터페이스 뒤에 Google Cloud Translation(공식 API, Advanced v3)을 둔다.
- 모델: "llm"(Translation LLM, 기본: 방송 말투·관용구가 더 자연스러움) 또는 "nmt"(신경망 번역). 둘 다 무료 50만 자/월 이후 비슷한 단가
  (LLM은 입력·출력 글자를 각각 센다).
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
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from pathlib import Path
from typing import Protocol

TOKEN_SCOPE = "https://www.googleapis.com/auth/cloud-translation"
V3_URL = "https://translation.googleapis.com/v3/projects/{project}/locations/{location}:translateText"
V2_URL = "https://translation.googleapis.com/language/translate/v2"   # v3 IAM 권한이 없을 때 대체
MODELS = {   # 모델 → (위치, 모델 경로 끝)
    "nmt": ("global", "general/nmt"),
    "llm": ("us-central1", "general/translation-llm"),
}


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
        self.project = self._key["project_id"]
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
    def __init__(self, key_file: Path, usage_file: Path, model: str = "nmt", monthly_char_limit: int = 450_000,
                 cache_size: int = 2000):
        self._token = _ServiceAccountToken(key_file)
        self.model = model
        self.api = "v3"     # 서비스 계정에 v3 IAM 권한이 없으면 v2로 내려간다
        self._usage = _MonthlyUsage(usage_file)
        self._limit = monthly_char_limit
        self._cache: OrderedDict[tuple[str, str, str], str] = OrderedDict()
        self._cache_size = cache_size

    def usage(self) -> dict:
        return {"month_chars": self._usage.used(), "limit": self._limit, "api": self.api,
                "model": self.model if self.api == "v3" else "nmt"}

    def translate(self, lines: list[str], source: str, target: str = "ko") -> list[str]:
        lines = [" ".join(l.split()) for l in lines]                     # 공백 정리 (공백도 과금)
        todo = sorted({l for l in lines if l and (l, source, target) not in self._cache})
        if todo:
            chars = sum(len(l) for l in todo)
            if self._usage.used() + chars > self._limit:
                raise BudgetExceeded(f"monthly limit {self._limit} chars reached")
            out = self._request_v3(todo, source, target) if self.api == "v3" else None
            if out is None:
                out = self._request_v2(todo, source, target)
            self._usage.add(chars + (sum(len(t) for t in out) if self.api == "v3" and self.model == "llm" else 0))
            for src, dst in zip(todo, out):
                self._cache[(src, source, target)] = dst
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return [self._cache.get((l, source, target), "") if l else "" for l in lines]


    def _post(self, url: str, payload: dict) -> dict:
        req = urllib.request.Request(url, json.dumps(payload).encode(), {
            "Authorization": "Bearer " + self._token.get(),
            "Content-Type": "application/json; charset=utf-8",
        })
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)

    def _request_v3(self, todo: list[str], source: str, target: str) -> list[str] | None:
        location, model_path = MODELS[self.model]
        project = self._token.project
        try:
            res = self._post(V3_URL.format(project=project, location=location), {
                "contents": todo, "sourceLanguageCode": source, "targetLanguageCode": target,
                "mimeType": "text/plain", "model": f"projects/{project}/locations/{location}/models/{model_path}",
            })
        except urllib.error.HTTPError as e:
            if e.code != 403:
                raise
            self.api = "v2"   # IAM 역할(Cloud Translation API 사용자)이 생기면 서비스 재시작으로 v3 복귀
            print("translate: v3 permission denied, falling back to v2", flush=True)
            return None
        return [t["translatedText"] for t in res["translations"]]

    def _request_v2(self, todo: list[str], source: str, target: str) -> list[str]:
        res = self._post(V2_URL, {"q": todo, "source": source, "target": target, "format": "text"})
        return [t["translatedText"] for t in res["data"]["translations"]]


def default_translator(root: Path, model: str | None = None) -> GoogleTranslator:
    keys = sorted((root / "keys").glob("*.json"))
    if not keys:
        raise FileNotFoundError(f"service account JSON not found in {root / 'keys'}")
    return GoogleTranslator(keys[0], root / "server" / "state" / "translate-usage.json",
                            model=model or os.environ.get("TVLIVE_MT_MODEL", "llm"))


if __name__ == "__main__":  # 짧은 연결 확인: python3 server/translator.py
    import sys
    root = Path(__file__).resolve().parent.parent
    t = default_translator(root)
    print(t.translate(sys.argv[1:] or ["こんにちは。ニュースの時間です。"], source=os.environ.get("SRC", "ja")))
    print(t.usage())
