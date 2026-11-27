# tizen-tv-live

삼성 Tizen TV에서 KBS 1TV/2TV 실시간 방송을 재생하는 개인용 웹 앱(.wgt).
[yeppyshiba 블로그의 Tizen 3 KBS Live 글](https://blog.yeppyshiba.com/article/samsung-tizen3-kbs-live-bc250/)의 방식을 따른다.
루팅이나 중계 서버 없이 개발자 모드와 서명된 앱만 쓰고, 영상은 TV가 KBS CDN에서 직접 받는다.

> 개인 시청용이다. 앱 배포, 스토어 등록, 스트림 재전송은 하지 않는다 (KBS 이용약관).

## 대상 TV (2026-11-27 확인)

| 항목 | 값 |
|---|---|
| 모델 | KU55UT8070FXKR (Samsung 8 Series 55") |
| 플랫폼 | **Tizen 5.5** (`sdb capability`: platform_version 5.5, armv7, profile tv, can_launch tv-samsung) |
| IP | 192.168.0.29 (Wi-Fi) |
| 개발자 모드 | 켜짐, `developerIP` = 개발 Mac(192.168.0.49) |
| sdb 포트 | 26101 열림 |
| DRM | PlayReady/Widevine 없음 (KBS 스트림은 AES-128이라 문제없음) |

TV 정보는 `curl http://192.168.0.29:8001/api/v2/`로 다시 확인할 수 있다.

## 스트림 확인 결과 (2026-11-27)

- API: `GET https://cfpwwwapi.kbs.co.kr/api/v1/landing/live/channel_code/{11|12}`
  - `channel_item[]` 중 `media_type == "tv"` 항목의 `service_url`(1500Kbps HLS)을 쓴다.
  - 응답 헤더에 CORS `Access-Control-Allow-Origin: *`가 있다.
- m3u8: `https://1tv.gscdn.kbs.co.kr/1tv_3.m3u8?<토큰>`, `https://2tv.gscdn.kbs.co.kr/2tv_1.m3u8?<토큰>`
  - 토큰은 쿼리 문자열로 붙는다. 만료되므로 재생할 때마다 API를 다시 부른다.
  - `#EXT-X-KEY:METHOD=AES-128`. 키 URL은 헤더 없이 받아진다. AVPlay가 처리한다.
- 국내 IP에서만 확인했다 (해외에서는 막힐 수 있음).

## 구조

```
app/
  config.xml        tv-samsung 프로필, internet + tv.inputdevice 권한, 패키지 TvLive0001
  index.html        $WEBAPIS/webapis.js 로드, <object type="application/avplayer">
  js/channels.js    채널 목록 (KBS API channel_code)
  js/main.js        API 조회 → AVPlay 재생 → 오류 시 토큰 재발급 재시도
  css/style.css     1920×1080 화면, OSD
  icon.png          512×423 임시 아이콘
scripts/deploy.sh   빌드 → 서명 → 설치 → 실행
```

### 동작

- 실행하면 KBS 1TV를 자동 재생한다.
- 재생이 끊기면(AVPlay `onerror`, `onstreamcompleted`, 버퍼링 20초 정체, prepare 실패, API 실패) API를 다시 불러 **새 토큰 URL로 재시작**한다.
  - 2초×n 간격으로 최대 5회. 재생이 정상화되면 횟수를 초기화한다.
- 앱이 백그라운드로 가면 플레이어와 대기 중인 재시도를 정리하고, 돌아오면 다시 재생한다.
- 리모컨: **확인**은 재연결, **채널 ▲/▼**는 1TV/2TV 전환, **뒤로**는 종료.
- `start()`마다 세션 번호를 올려서, 이전 세션의 늦게 도착한 콜백(fetch, 타이머, AVPlay 이벤트)은 무시한다.
- 구형 엔진 호환을 위해 ES5만 쓴다.

## 진행 상황 (2026-11-27)

- [x] Tizen Studio 6.1 CLI를 `~/tizen-studio`에 설치
  - Apple Silicon에서는 **Rosetta 2 필요**: SDK의 JDK와 `sdb`가 x86_64 전용이다.
  - TV Extensions(WebAppDevelopment, Tools, Resources)와 Samsung Certificate Extension 설치
- [x] TV 연결: `sdb connect 192.168.0.29:26101`. Tizen 5.5, armv7
- [x] Samsung TV 인증서 프로필 `tv-live`
  - Author와 Distributor(Public, DUID 등록)
  - 인증서 원본은 `~/SamsungCertificate/tv-live`, 백업은 `~/Documents/tizen-cert-backup/` (700)
- [x] 배포: `TV_IP=192.168.0.29 PROFILE=tv-live ./scripts/deploy.sh`
- [x] TV에서 KBS 1TV 재생 확인
  - 웹 인스펙터에서 `avplay.getState()`가 `PLAYING`이고, 재생 시간이 실시간으로 늘어난다.
- [ ] 장시간 재생 시 토큰 만료가 실제로 어떤 이벤트로 나타나는지 확인
- [ ] TV 재부팅 후 동작, Wi-Fi 끊김 후 복구 확인

### 재생 확인 방법

TV의 dlog가 꺼져 있어서(`log_enable:disabled`) 디버그 실행과 웹 인스펙터로 본다.

```bash
sdb -s 192.168.0.29:26101 shell 0 debug TvLive0001.TvLive   # → port: NNNNN
sdb -s 192.168.0.29:26101 forward tcp:9333 tcp:NNNNN
curl http://127.0.0.1:9333/json                              # webSocketDebuggerUrl
```

그다음 Chrome에서 `devtoolsFrontendUrl`을 열거나 CDP로 `webapis.avplay.getState()`를 평가한다.

### 설치가 막힐 때

| 증상 | 대처 |
|---|---|
| `tizen install`이 원인 표시 없이 `Failed to install` | 패키지 파일 이름의 공백(`TV Live.wgt`) 때문. `deploy.sh`가 `TvLive.wgt`로 바꾼다 (이 TV에서 확인) |
| (블로그, Tizen 3) `sdb install`이 100% 전송 후 `closed` | `sdb push`로 올린 뒤 `sdb shell 0 vd_appinstall TvLive0001.TvLive <경로>` |
| (블로그) `install failed[118]` | 인증서 폴더의 `device-profile.xml`을 `/home/owner/share/tmp/sdk_tools/`에 push한 뒤 재시도 |
| (블로그) `execute`가 `closed` | `sdb shell 0 was_execute TvLive0001.TvLive` ([Samsung/Tizen.Issues#120](https://github.com/Samsung/Tizen.Issues/issues/120)) |

## MBC·SBS 조사 (2026-11-27): 추가하지 않음

원칙: 공식 사이트가 로그인 없이 무료로 주는 스트림만 쓴다. DRM, 로그인, 유료, 외부 플레이어 차단은 우회하지 않는다.

| 채널 | 공식 웹 플레이어 | 앱에서 직접 호출 | 판정 |
|---|---|---|---|
| KBS 1TV/2TV | 로그인 없이 재생 | API가 CORS `*`이고, 토큰 붙은 m3u8을 그대로 준다 | **사용** |
| MBC | `onair.imbc.com`에서 로그인 없이 재생된다. 다만 `ottlive_pre_sd/preview_sd.stream`(SD 미리보기 스트림)이고, 플레이어가 HMAC/RSA 서명 라이브러리를 로드한다 | `mediaapi.imbc.com/Player/OnAirURLUtil?type=m&t=<ms>`를 공식 페이지와 같은 파라미터로 불러도 `{"Msg":"Not Allow","MediaInfo":null}`. 요청 출처(Referer/Origin)로 외부 플레이어를 막는다 | **불가** (외부 플레이어 차단) |
| SBS | `sbs.co.kr/live/S01`이 비로그인 상태에서 "재생오류" | `apis.sbs.co.kr/play-api/1.0/onair/channel/S01` 응답의 720p 소스에 `required_login=Y`, `required_payment=Y`, `payment_text=유료`가 붙어 있다 | **불가** (로그인과 이용권 필요) |

MBC·SBS를 넣으려면 각 방송사의 공식 경로가 필요하다. 공식 TV 앱(삼성 앱스), 계정과 이용권, 또는 제휴 API다. 지상파 튜너(안테나)로 보는 것이 가장 간단하다.

## 참고

- [TV 기기 연결](https://developer.samsung.com/smarttv/develop/getting-started/using-sdk/tv-device.html)
- [AVPlay 사용법](https://developer.samsung.com/smarttv/develop/guides/multimedia/media-playback/using-avplay.html)
- [인증서 만들기](https://developer.samsung.com/smarttv/develop/getting-started/setting-up-sdk/creating-certificates.html)
