# tizen-tv-live

삼성 Tizen TV에서 **공식 사이트가 무료로 공개하는 실시간 방송**을 재생하는 개인용 웹 앱(.wgt).
[yeppyshiba 블로그의 Tizen 3 KBS Live 글](https://blog.yeppyshiba.com/article/samsung-tizen3-kbs-live-bc250/) 방식을 따른다.
루팅 없이 개발자 모드와 서명된 앱만 쓴다.
- 국내 11개 채널: TV가 방송사 CDN에서 직접 받는다.
- 외국 5개 채널: Mac이 켜져 있으면 Mac 중계와 한국어 자막, 꺼져 있으면 공식 주소로 직접 재생한다.

> 개인 시청용이다. 앱 배포, 스토어 등록, 스트림 재전송은 하지 않는다. Mac 중계는 집 LAN 안에서만 동작한다.

## 현황 (2026-11-27)

| 항목 | 상태 |
|---|---|
| 국내 11개 채널 | ✅ TV에서 전 채널 `PLAYING` 확인 (TV조선·아리랑 TV는 요청으로 제외) |
| 외국 5개 채널, Mac 꺼짐 (직접 재생) | ✅ NHK WORLD·CBS·Bloomberg·Scripps `PLAYING`. NHK PREMIUM은 Mac 필요 |
| 외국 채널, Mac 중계 (자막 없이) | ✅ 5개 채널 중계 시작 확인 (최고 화질). TV에서는 NHK WORLD 중계 `PLAYING` 확인 |
| 리모컨 (확인 = 목록, ▲▼·CH = 이동) | ✅ 실제 리모컨으로 확인 |
| Google 번역 (공식 API, 서비스 계정) | ✅ ja/en → ko 호출 확인 |
| **한국어 자막** | ✅ NHK WORLD 3분 실측: 자막 21개 모두 해당 장면보다 먼저 도착, 놓친 자막 0개. stock-alarm 영향 없음 (아래 "실측") |
| 상시 실행 (Mac이 켜져 있으면 자막) | ✅ LaunchAgent `dev.msfury.tvlive-relay` (로그인 시 시작, 죽으면 재시작) |
| 미국 채널 자막 | ✅ CBS를 TV에서 실측: 60초에 29개, 모두 장면보다 먼저 도착 (최소 9.9초) |
| 채널 목록 스크롤 | ✅ 16개 채널, 선택 줄이 항상 보임 |

## 대상 TV

| 항목 | 값 |
|---|---|
| 모델 | KU55UT8070FXKR (Samsung 8 Series 55", 2020) |
| 플랫폼 | **Tizen 5.5**, armv7, profile tv |
| IP | 192.168.0.29 (Wi-Fi), sdb 포트 26101 |
| 개발자 모드 | 켜짐, Host PC = 개발 Mac 192.168.0.49 |
| DUID | `sdb shell 0 getduid`로 확인 (인증서에 등록) |
| DRM | PlayReady/Widevine 없음 |

## 빌드·배포·테스트

준비물:
- Tizen Studio 6.1 CLI (`~/tizen-studio`)
  - Samsung TV Extensions (WebAppDevelopment, Tools, Resources)
  - Samsung Certificate Extension
- Apple Silicon에서는 **Rosetta 2 필요** (SDK의 JDK와 `sdb`가 x86_64 전용)

```bash
TV_IP=192.168.0.29 PROFILE=tv-live ./scripts/deploy.sh   # 빌드 → 서명 → 설치 → 실행
node tests/keys.test.js && node tests/keys.test.js nokeyup   # 리모컨 키 처리 (TV 불필요)
node tests/relay.test.js                                     # 외국 채널 분기와 자막 표시 (TV 불필요)
```

**인증서 (Samsung → TV, 프로필 `tv-live`):**
- Author 인증서와 Distributor 인증서(Public, 위 DUID 등록)
- 원본은 `~/SamsungCertificate/tv-live/`, 백업은 `~/Documents/tizen-cert-backup/tv-live/` (권한 700/600)
- 암호는 `~/tizen-studio-data/profile/profiles.xml`에 저장돼 있어서, 서명할 때 묻지 않는다.
- 인증서는 git에 넣지 않는다.

**재생 확인:** TV의 dlog가 꺼져 있어서 웹 인스펙터로 본다.

```bash
sdb -s 192.168.0.29:26101 shell 0 debug TvLive0001.TvLive    # → port: NNNNN
sdb -s 192.168.0.29:26101 forward tcp:9333 tcp:NNNNN
curl http://127.0.0.1:9333/json                               # webSocketDebuggerUrl
```

CDP로 `webapis.avplay.getState()`나 `localStorage.getItem('keylog')`(최근 키 이벤트 80개)를 본다. 끝나면 `forward --remove`를 한다.

**설치가 막힐 때:**

| 증상 | 대처 |
|---|---|
| `tizen install`이 원인 표시 없이 실패 | 패키지 이름의 공백 때문 (`TV Live.wgt`). `deploy.sh`가 `TvLive.wgt`로 바꾼다 |
| (블로그, Tizen 3) `sdb install`이 `closed` | `sdb push` 후 `sdb shell 0 vd_appinstall TvLive0001.TvLive <경로>` |
| (블로그) `install failed[118]` | `device-profile.xml`을 `/home/owner/share/tmp/sdk_tools/`에 push |
| (블로그) `execute`가 `closed` | `sdb shell 0 was_execute TvLive0001.TvLive` |

## 구조

```
app/
  config.xml          tv-samsung, internet + tv.inputdevice 권한, 패키지 TvLive0001
  index.html          AVPlay object, OSD, 자막, 왼쪽 채널 목록
  js/channels.js      채널 목록 {name, type: kbs|mbn|url|relay, arg, direct?}, RELAY 주소
  js/main.js          주소 해석 → AVPlay 재생 → 실패 시 재시도, 리모컨, 채널 목록, 자막(SSE)
  css/style.css
scripts/deploy.sh     빌드 → 서명 → 설치 → 실행
server/
  translator.py       Google Cloud Translation (서비스 계정, 묶음 요청, 캐시, 월 글자 수 한도)
  tvlive.py           외국 채널 중계 + Whisper 자막 + SSE (LAN 전용, 메모리·우선순위 보호)
tests/                keys.test.js, relay.test.js (Node, 네트워크·소리 없음)
keys/  models/  server/state/      ← git 제외 (자격 증명, 모델, 런타임 상태)
```

## 앱 동작

**재생:**
- 실행하면 1번 KBS 1TV를 재생한다.
- 오류, 스트림 종료, 버퍼링 20초 정체, 준비 실패, 주소 해석 실패가 나면 2초×n 간격으로 최대 5회 다시 시도한다.
- 토큰형 채널(KBS, MBN)은 시도할 때마다 새 토큰을 받는다.

**외국 채널(`relay`):**
1. Mac(`/api/status`)이 2초 안에 응답하면 Mac 중계(`/api/start`)로 재생하고, 한국어 자막(SSE)을 연결한다. 화면에 "· 한국어 자막"이 표시된다.
2. Mac이 응답하지 않으면 공식 주소로 직접 재생한다. "· 자막 없음 · Mac 꺼짐"이 표시된다.
3. Mac이 메모리 부족이나 (켜 둔 경우) 평일 차단 시간이라 503을 주면, 역시 직접 재생한다. "· 자막 없음 · Mac 쉬는 시간"이 표시된다.
4. 직접 주소가 없는 NHK PREMIUM은 Mac 없이는 재생되지 않고 재시도 안내만 나온다.

**리모컨 (2020년형 삼성 리모컨으로 확인):**

| 상황 | 키 | 동작 |
|---|---|---|
| 시청 중 | 확인 / 채널목록 키 | 왼쪽 채널 목록 열기 |
| 시청 중 | ▲ ▼ / CH▲ CH▼ (짧게) | 채널 이동 (순환) |
| 시청 중 | 뒤로 | 앱 종료 |
| 목록 | ▲ ▼ / CH▲ CH▼ | 선택 이동 |
| 목록 | 확인 | 선택한 채널 재생 (같은 채널이면 재연결) |
| 목록 | 뒤로 / 채널목록 키 / 8초 무입력 | 닫기 |

- **CH 버튼을 안으로 누르기**와 **길게 누르기**는 시스템이 가로채 삼성 TV Plus 편성표를 연다. 앱에는 키가 오지 않는다(키 기록으로 확인). 그래서 목록은 확인 키로 연다.
- 방향키를 누르고 있으면 약 110ms마다 반복 keydown이 오고, 마지막에 keyup이 온다.

## 채널 (앱 순서)

**기준:**
- 공식 사이트가 로그인, 유료, DRM, Referer/Origin 차단 없이 내주는 스트림만 쓴다.
- 토큰이나 서명은 공식 API가 Referer 없이 CORS로 내줄 때만 쓴다.
- 페이지 HTML에서 서명을 긁어내지 않는다. 지역 제한은 우회하지 않는다.

| # | 채널 | 출처 | 비고 |
|---|---|---|---|
| 1·2 | KBS 1TV / 2TV | KBS live API `11`/`12` | 토큰형 AES-128 HLS |
| 3 | KBS NEWS 24 | KBS API `81` | HD |
| 4 | KBS WORLD | KBS API `14` | SD |
| 5·6·7 | KBS LIFE / STORY / KIDS | KBS API `N93`/`N94`/`N96` | 공식 온에어 목록에 있음, SD |
| 8 | KBS 독도 | KBS API `cctv01` | 480p |
| 9 | MBN | 공식 인증 API `mbnStreamAuth_new_live.mbn` | 로그인 없이 SD 서명 URL(24시간 유효). 고화질은 로그인 필요 |
| 10 | OBS | `vod3.obs.co.kr:444` | 540p |
| 11 | KTV 국민방송 | `hlive.ktv.go.kr` | 1080p |
| 12 | NHK WORLD-JAPAN | `livepl.nhkworld.jp/hlslive_web.json` → `masterpl…/hls/w/live/master.m3u8` | 영어, CC 포함, 720p(최고). TV 직접 재생 가능 |
| 13 | NHK WORLD PREMIUM | `livepl-premium.nhkworld.jp/hlslive_premium_web.json` | 일본어 + 영어 부음성, 720p. fMP4라 **TV 직접 재생 불가 → Mac 필요**. 저작권 때문에 대체 화면이 나가는 시간이 있음 |
| 14 | CBS News 24/7 | 공식 페이지 `og:video` (`airspace-cdn.cbsivideo.com`) | 1080p, CC |
| 15 | Bloomberg TV | 공식 플레이어의 Google DAI 이벤트 | 1080p, CC, 광고 삽입 |
| 16 | Scripps News | 공식 Uplynk 채널 | 720p (광고 구간 1080p), AES-128, CC |

**제외 / 미확인:**

| 채널 | 사유 |
|---|---|
| KBS Drama / Joy | 공식 웹 온에어 목록에 없음 (열면 1TV로 돌아감) |
| 국회방송 | 무료 공개지만 fMP4라 Tizen 5.5에서 재생 실패 |
| EBS 1/2, 채널A | 서명이나 토큰이 페이지 HTML에만 있음 |
| JTBC | `Origin: file://` 요청을 403으로 막음 |
| YTN | Referer 없이 요청하면 빈 응답 |
| MBC | Referer 없이 요청하면 `Not Allow` |
| SBS | 로그인과 유료 이용권 필요 |
| KNN, TBC (지역 민방) | 로그인 필요 |
| TBS | 공식 TV 상시 생방송 페이지가 없음 |
| NHK+ / TVer / ABEMA | 일본 국내 전용 (ABEMA는 접속 국가를 `KR`로 판별) |
| NBC News NOW | DASH + Widevine DRM |
| TV조선, 아리랑 TV | 사용자 요청으로 목록에서 제외 (공식 무료 스트림 자체는 사용 가능했음) |
| Fox Weather | △ 594p, CC 없음. 에셋 ID가 매주 바뀌어 주기적으로 다시 받아야 해서 보류 |
| ABC News Live, NASA+, C-SPAN, LiveNOW, Newsmax, 그 밖의 지역 MBC·민방 | 미확인 (자동재생이 시작되지 않아 스트림을 관찰하지 못함, 또는 상시 온에어 페이지를 찾지 못함) |
| 연합뉴스TV, Weathernews | YouTube로 볼 수 있음 (공식 라이브가 YouTube 임베드). 앱에는 넣지 않음 |

## Mac 중계·자막 서비스 (`server/tvlive.py`)

**자막 원본은 음성인식(Whisper)만 쓴다.**
- 방송 자막(NHK WebVTT, 미국 채널 CEA-608 CC)을 번역하는 방식도 구현해 시험했다(`server/captions.py`).
- 하지만 생방송 속기 자막은 말보다 몇 초 늦어서 싱크가 밀렸다(사용자 확인). 그래서 기본은 끔이다(`TVLIVE_USE_CAPTIONS=1`로 켤 수 있다).
- Whisper는 문장별 시각을 주므로 자막을 문장 단위로 낸다. 음성 묶음 경계에서 잘린 문장은 다음 묶음과 이어 붙인 뒤 번역한다.
- 번역은 여러 문장을 한 번의 요청으로 보낸다.
- TV에는 직전 문장과 현재 문장이 두 줄로 나오고, 문장마다 최소 표시 시간(2.5초 + 글자 수 비례, 최대 8초)을 둔다.

**실행 수명:**
- 서비스 본체(HTTP, 메모리 약 23MB)는 launchd로 항상 떠 있다.
- TV가 외국 채널을 고를 때만 ffmpeg와 Whisper를 띄운다.
- 국내 채널로 바꾸면 TV가 `/api/stop`을 보내 ffmpeg를 바로 끈다. 알림이 없어도 90초 무요청이면 끈다.
- Whisper(메모리 약 0.8GB)는 마지막 사용 3분 뒤 내린다(외국 채널끼리 바꿀 때 재로딩 약 15초를 피하려고). 내리는 것은 Whisper뿐이고 중계는 그대로 둔다(예전에는 중계까지 꺼서, 소리가 끊긴 채널이 3분 뒤 TV에서 멈추고 20초 뒤 다시 붙곤 했다).

```
공식 HLS ─조각마다 트랙 고르기─ffmpeg(-c copy, 최고 화질)─┬─ TS HLS (최근 2개 구간 늦게 공개) ──→ TV AVPlay
                                                      └─ 16kHz PCM → 무음 단위 묶음 → whisper-server(로컬)
                                                                     → Google 번역(ko) → SSE /api/subs → TV 자막
```

- **켜는 시점:** TV가 외국 채널을 요청할 때만 켜고, 요청이 90초 없으면 ffmpeg와 Whisper를 모두 내린다. 한 번에 한 채널만 다룬다.
- **화질:** 재인코딩 없이 복사하므로 항상 최고 화질을 쓴다. 음성이 함께 든 변형 재생목록을 우선 쓰고, NHK처럼 음성이 따로 오면 master에서 고른다. Uplynk master는 ffmpeg가 읽지 못해 직접 분석한다.
- **광고 구간:** 변형 재생목록은 중계가 직접 따라가며 조각마다 영상·음성 트랙을 골라(`-c copy`) ffmpeg에 한 줄기로 넣는다. 블룸버그(Google DAI)는 광고 조각의 트랙 식별자·순서가 방송과 다르다(방송: 영상 0x100·음성 0x110, 광고: 음성 0x101이 먼저). ffmpeg가 HLS를 직접 읽으면 시작할 때 고른 트랙에 묶여 첫 광고 뒤로 소리를 잃었다(실측: 광고 60초 전후로 확인). 트랙은 종류 안 순번(`v:0`, `a:0`)으로 기억한다.
- **싱크:** TV 재생 시각 0초 = TV가 처음 받아 간 구간의 시작점(실측). 그래서 `스트림 시각 = t0(SSE sync) + getCurrentTime()/1000`이다.
- **주식 시스템(stock-alarm) 보호:**
  - 메모리 여유(`kern.memorystatus_level`)가 30% 미만이면 시작하지 않고, 18% 미만이 되면 멈춘다.
  - 우선순위는 nice 10에 더해 ffmpeg은 `taskpolicy -b`(background), Whisper는 `taskpolicy -c utility`로 돌린다.
    - Whisper를 background로 돌리면 GPU까지 묶여서 10초 음성에 97초가 걸린다(utility 2.4초, nice만 1.4초, 실측).
  - 192.168.0.49에만 바인드하고, 192.168.0.0/24 밖은 거부한다. Whisper는 127.0.0.1에만 연다.
  - 평일 시간대 차단은 **선택, 기본 꺼짐.** `TVLIVE_WEEKDAY_BLOCK=1`로 켜면 `TVLIVE_BLOCK_START/END`(기본 07:55~17:15) 동안 시작을 거부하고, 실행 중이면 멈춘다.
- **Whisper 환각 필터:** "Thank you." 같은 무음 구간의 지어낸 문장은 끝 문장부호를 무시하고 걸러낸다.
- **모델:** `models/ggml-large-v3-turbo-q5_0.bin` (574MB)와 `models/ggml-silero-v5.1.2.bin` (0.9MB). 공식 HF 저장소에서 받았고 SHA-256을 확인했다.

```bash
python3 server/tvlive.py                     # 기본 (자막 켜짐, 평일 차단 꺼짐)
TVLIVE_ASR=0 python3 server/tvlive.py        # 중계만 (시험용, Whisper 안 씀)
curl http://192.168.0.49:8765/api/status     # 상태, 번역 사용량, 지연 통계
```

### 실측 (2026-11-27 14:29, NHK WORLD, TV에서 3분)

| 항목 | 값 |
|---|---|
| 자막 | 21개 생성, 21개 모두 해당 장면이 TV에 나오기 **전**에 도착 (중앙값 17.5초 앞섬, 최소 12.4초 앞섬). 놓친 자막 0개, 버린 묶음 0개 |
| 처리 시간 (묶음 끝 → 자막 준비) | 중앙값 1.3초, 최대 2.4초. Whisper 0.97초 + 번역 0.31초 |
| 말 시작 → 자막 준비 | 약 3~10초 (묶음 길이 2~8초 + 처리). TV가 실시간보다 약 20초 늦게 재생하므로 화면에서는 말과 같이 나온다 |
| Whisper | CPU 평소 거의 0%, 인식할 때 순간 최대 310%. 메모리 785MB |
| ffmpeg | CPU 0~8%, 메모리 57MB |
| Mac 메모리 여유 | 67% → 최저 48% |
| stock-alarm | health UP 44/44회, 응답 중앙값 9.5ms → 11ms (최대 15ms), Java CPU 영향 없음 |
| 번역 사용량 | 3분에 약 990자 → 영어 방송 시간당 약 2만 자 (무료 50만 자 = 월 약 25시간) |
| 중계 준비 시간 | NHK WORLD 13.6초, PREMIUM 31초, CBS 15초, Bloomberg 25초, Scripps 22초 |

번역 예: "Japan's Noto Peninsula was struck by a magnitude 7.6 earthquake." → "일본 노토 반도가 규모 7.6의 지진으로 피해를 입었습니다."

**남은 일:**
1. **보류:** 일본어 음성(NHK PREMIUM) 자막. 확인할 때마다 저작권 대체 화면(음성 없음)이 나가고 있어서, 본방송이 나올 때 다시 확인한다.
2. ~~상시 실행~~ → 완료: `scripts/relay-agent.sh install|uninstall|restart|status`, 로그 `~/Library/Logs/tvlive-relay.log`.
3. (선택) TV가 실시간보다 약 20초 늦게 재생된다. 자막이 12초 이상 앞서 도착하므로, 중계 준비 기준을 줄여 채널 전환을 빠르게 할 여지가 있다.

## 화면 속 글자 번역 (번인, 적용됨)

외국 채널은 Mac이 영상 자체를 다시 만들어 보낸다: 화면의 그래픽 글자(하단 띠, 기사 목록, 정보 패널)를 지우고 같은 자리에 한국어를 그려 넣는다. 원래 방송처럼 보이도록 하는 것이 목표다. 코드: `server/burnin.py`, `tools/burnkit.swift` (빌드 `scripts/build-ocr.sh`, 바이너리는 저장소에 넣지 않는다).

- **읽기 (`burnkit analyze`):** macOS Vision 정확 모드. 줄마다 배경색·글자색, 2색 정도(단색 띠 위 그래픽 글자인지), 실제 글자 픽셀 범위(인식 상자 밖으로 삐져나온 획까지, 테두리 앞에서 멈춤), 대문자 높이 띠, 글자 밀도(굵기)를 잰다. 한 줄로 읽혔어도 단어 사이가 줄 높이보다 넓으면 나눈다.
- **고르기:** 단색 띠 위의 또렷하고 다 나타난 글자만. 로고·프로그램 이름(아주 큰 짧은 글자, 또는 소문자·기호로 시작하는 가는 서체의 짧은 이름: the circuit, & David Rubenstein show)은 그대로 둔다. 영상 속 글자(간판 등)도 그대로 둔다: 프레임마다 화면을 16픽셀 칸으로 나눠 여러 프레임 이어서 바뀌는 칸을 영상으로 보고, 글자 자리의 20% 이상이 그런 칸이면 덮지 않는다(그래픽 페이지가 한 번 넘어가는 것은 금방 잊는다). 글머리표(▶ •)는 픽셀로 끝을 찾아 남기고 그 뒤 글자만 지운다. 숫자·시세, 시각("Next In 0:26" 같은 계속 바뀌는 글자), 짧은 이름표·인명·회사명(NIKKEI, KOSPI, Joy Tang, … Ltd)은 원문 그대로 둔다. 원문을 지운 자리에는 반드시 번역문을 채운다.
- **번역:** macOS 내장 번역(`burnkit translate`, 기기 안에서 무료·무제한). 화면 글자는 양이 많아(블룸버그 정보 화면은 30초마다 기사가 바뀌어 시간당 약 20만 자) 구글 번역 무료 한도(월 50만 자)로는 감당이 안 된다. 처음에 구글로 시간당 한도를 걸었더니, 한도가 20~25분 만에 바닥나 그 뒤 새 글자는 영어로 남았다. 언어팩은 **시스템 설정 → 일반 → 언어 및 지역 → 번역 언어**에서 영어·일본어·한국어를 내려받는다. 없으면 화면 글자는 덮지 않는다(음성 자막은 계속 구글).
- **고정 덮개:** 읽은 뒤 1초 동안 자리 픽셀이 그대로인 문단만 번역해 덮개로 만든다. 그 덮개는 자리 픽셀이 바뀌기 전까지 다시 읽거나 번역하지 않고 같은 그림을 그대로 쓴다(글자 인식이 프레임마다 흔들려도 화면은 흔들리지 않는다). 자리 픽셀 비교는 줄마다 지우는 영역을 작은 칸 단위로 봐서, 숫자 하나만 바뀌어도 바로 떼고 새로 읽는다(문단 전체 사각형으로 보면 옆의 카운트다운이 섞여 덮개가 영영 붙지 않는다).
- **거슬러 붙이기:** 4초 구간을 통째로 들고 처리하므로, 새 덮개는 같은 구간 안에서 자리 픽셀이 같았던 앞 프레임까지 거슬러 붙인다. 읽기(2초 간격)와 1초 확인에 걸린 시간만큼 영어가 보이지 않는다. 블룸버그 원본 80초 실측: 글자가 다 나타난 뒤 한국어가 보이기까지 평균 1.8초 → 0.3초(19개 중 15개는 바로).
- **그리기 (`burnkit overlay`):** 지울 범위를 배경색으로 칠하고, 한국어를 원문 대문자 높이·글자색·굵기에 맞춰 줄 자리 너비 비율대로 나눠 그린다(넘치면 옆으로 좁힘 → 그래도 넘치면 줄임).
- **합성:** 덮개 PNG를 원래 타임스탬프 그대로 겹쳐 `h264_videotoolbox`로 다시 인코딩한다. 4초 구간당 준비 약 2~3초 + 인코딩 약 1.6초(겹쳐서 실행)라 실시간을 따라간다. 밀리면 원본 구간을 그대로 내보내 따라잡는다.
- **알려진 한계:** 새 그래픽이 구간 끝 무렵에 나타나면 다음 구간에서 확인되므로 그 사이(최대 약 2초) 원문이 보인다. 움직이던 영상 위에 뜨는 하단 띠는 1~2초 더 늦다. 흐르는 시세, 작은 글씨(직함 줄)는 그대로 둔다. 카메라가 오래 멈춰 있던 장면의 간판은 덮였다가 카메라가 움직일 때 원문으로 돌아갈 수 있다.

처음 실현성 시험 결과 (2026-11-27):

| 채널 | 프레임당 OCR (1080p, 정확 모드) | 줄/프레임 | 60초 새 글자 → 시간당 상한 |
|---|---|---|---|
| CBS | 0.50초 | 3 | 1,016자 → 약 6만 자 |
| Bloomberg | 0.96초 | 79 | 11,192자 → **약 67만 자** (무료 한도 초과) |
| NHK WORLD | 0.48초 | 5 | 313자 → 약 1.9만 자 |
| Scripps | 0.47초 | 2 | 227자 → 약 1.4만 자 |

- **부하:** 프레임당 CPU 약 0.64초, 메모리 최대 약 160MB. 2초에 1장이면 CPU 코어 하나의 약 30%이고, 글자가 바뀔 때만 인식하면 더 적다.
- **결과:**
  - NHK 하단 자막 띠(이름, 소속, 제목)는 단색 배경이라 거의 원래 방송처럼 바뀐다.
  - Bloomberg 정보 화면은 읽히지만 강조색이 사라지고 세로 글자가 어색해진다.
  - CBS 매장 간판 같은 장면 속 글자는 줄 단위 번역("BLACK FRIDAY SALE" → "검은색/금요일/판매")과 로고 오인식("OCBS")으로 오히려 나빠진다.
- 처음에는 TV가 영상 위에 `div`로 덮는 방식을 시험했으나, 위치·속도·모양이 원래 화면과 맞지 않아 Mac에서 영상 자체에 그려 넣는 방식(번인)으로 바꿨다.

## Google Cloud Translation

번역은 **공식 API**만 쓴다. 비공식 무료 엔드포인트는 쓰지 않는다.
- 기본은 **Advanced v3 + Translation LLM**이다. `TVLIVE_MT_MODEL=nmt`로 바꿀 수 있다. LLM은 입력·출력 글자를 각각 과금하고, 월 한도도 둘을 합쳐 센다.
- 같은 문장 비교(2026-11-27): LLM이 방송 말투·관용구에 더 낫다.
  - "one big butterball" → NMT "완전 뚱보" / LLM "거대한 '버터볼(…칠면조)'"
  - "Let's bring in Mark Cudmore." → NMT "불러오죠" / LLM "연결해 보겠습니다"
  - 속도는 요청당 0.2~0.4초 더 느리다. 자막이 12초 이상 앞서 도착하므로 영향은 없다.
- 서비스 계정에 v3 IAM 권한이 없으면 403이 나는데, 이때 **자동으로 Basic v2로 내려간다.** `/api/status`의 `translate.api`에 실제 쓰는 API가 나온다.

**가격** (공식 페이지에서 확인): 매달 50만 자 무료(월 $10 크레딧), 그 이상은 100만 자당 $20. 공백과 빈 요청도 과금된다.
- 실측: 영어 방송(NHK WORLD)은 시간당 약 2만 자라 월 약 25시간까지 무료다. 일본어는 아직 실측하지 않았다 (예상 시간당 약 2만 자).
- 서비스는 월 45만 자에서 번역을 멈춘다. 사용량은 `server/state/translate-usage.json`에 기록된다.

**설정:**
1. 프로젝트를 만들고 결제 계정을 연결한다.
2. **Cloud Translation API**를 사용 설정한다. (Cloud Trace API와 헷갈리지 말 것.)
3. 서비스 계정에 **Cloud Translation API 사용자**(`roles/cloudtranslate.user`) 역할을 주고 JSON 키를 받는다.
   - v3에 필요하다(`cloudtranslate.generalModels.predict`). v2는 이 역할 없이도 동작해서, 처음에는 v2로 썼다.
   - 콘솔: IAM 및 관리자 → IAM → 액세스 권한 부여 → 주 구성원 `<서비스 계정>@<프로젝트>.iam.gserviceaccount.com` → 역할 "Cloud Translation API 사용자" → 저장.
   - 역할을 준 뒤 `scripts/relay-agent.sh restart`를 하면 v3로 올라간다.
4. 키 파일을 **`keys/*.json`**에 둔다. `keys/`는 git 제외이고 권한은 700/600이다.
5. (권장) 번역 API 할당량에서 하루 글자 수 한도를 건다.

확인: `python3 server/translator.py "テスト"` → 한국어 결과와 이번 달 사용량이 나온다.

## 알려진 한계

- **한국어 자막:** 영어(NHK WORLD, CBS)는 TV에서 실측했다. 일본어(NHK PREMIUM)는 측정 시점에 저작권 대체 화면(음성 없음)이라 아직 못 쟀다.
- **토큰 만료 재연결은 실측하지 않았다:** 장시간 시청 중 KBS/MBN 토큰이 만료될 때 어떤 이벤트가 오는지 아직 모른다. 재시도 로직은 있다.
- **TV 재부팅, Wi-Fi 끊김 후 복구는 확인하지 않았다.**
- **fMP4 채널:** 국회방송과 NHK PREMIUM은 TV가 직접 재생하지 못한다. NHK PREMIUM은 Mac 중계(TS 변환)로만 볼 수 있다.
- **CH 버튼:** 안으로 누르거나 길게 누르면 시스템이 가로챈다.
- **외국 채널 자막은 Mac이 켜져 있을 때만** 나온다(서비스는 로그인 시 자동 시작). Mac이 꺼져 있으면 자막 없이 직접 재생한다.
- **서비스를 재시작하면** 그 순간 보던 외국 채널의 첫 음성 묶음 하나가 빠질 수 있다.
- **Mac 주소가 바뀌면** `app/js/channels.js`의 `RELAY`를 고치고 다시 배포해야 한다.

## 참고

- [TV 기기 연결](https://developer.samsung.com/smarttv/develop/getting-started/using-sdk/tv-device.html)
- [AVPlay](https://developer.samsung.com/smarttv/develop/guides/multimedia/media-playback/using-avplay.html)
- [인증서 만들기](https://developer.samsung.com/smarttv/develop/getting-started/setting-up-sdk/creating-certificates.html)
- [Cloud Translation 가격](https://cloud.google.com/translate/pricing)
