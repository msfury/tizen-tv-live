# tizen-tv-live

삼성 Tizen TV에서 공식 사이트가 무료로 공개하는 국내 실시간 방송 13개 채널(KBS 1TV/2TV 등)을 재생하는 개인용 웹 앱(.wgt).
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
  js/channels.js    채널 목록 {name, type: kbs|mbn|url, arg}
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
- 리모컨 (2020년형 삼성 리모컨으로 확인):
  - 시청 중: **확인**은 왼쪽 채널 목록, **▲▼ 방향키**와 **CH ▲/▼**는 채널 이동, **뒤로**는 종료.
  - 목록: **▲▼**로 이동, **확인**으로 선택(같은 채널이면 재연결), **뒤로**는 닫기, 8초 동안 입력이 없으면 닫힘.
  - **채널 목록 키(ChannelList)**가 등록되면 그 키로도 목록을 열고 닫는다.
  - CH 버튼을 **안으로 누르는 것**은 시스템이 가로채서 TV Plus 편성표를 연다. 앱에 키가 오지 않으므로 막을 수 없다.
  - CH를 600ms 이상 누르면 목록을 연다. `keyup`과 자동 반복 중 하나만 와도 판별한다. 실제 리모컨으로는 아직 확인하지 않았다.
  - 진단용으로 최근 키 이벤트 80개를 localStorage `keylog`에 남긴다. 웹 인스펙터에서 읽을 수 있다.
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

## 채널 조사 (2026-11-27)

**기준:** 공식 사이트가 로그인, 유료, DRM, Referer/Origin 차단 없이 내주는 스트림만 쓴다. 서명이나 토큰은 공식 API가 Referer 없이 CORS로 내줄 때만 쓴다(KBS·MBN 방식). 페이지 HTML에서 서명을 긁어내는 방식은 쓰지 않는다.

**확인 방법:** Referer와 쿠키 없이 요청하고 `Origin: file://`를 붙여 CORS를 본다. 앱에 넣은 채널은 TV에서 AVPlay가 `PLAYING`이고 재생 시간이 늘어나는 것까지 확인했다.

| 채널 | 출처 | 앱 | 사유 |
|---|---|---|---|
| KBS 1TV / 2TV | KBS live API `11`/`12` | **추가** | 토큰 붙은 m3u8 (AES-128 HLS), 실행마다 재발급 |
| KBS NEWS 24 | KBS API `81` | **추가** | 위와 같음 (HD) |
| KBS WORLD | KBS API `14` | **추가** | 위와 같음 (SD) |
| KBS LIFE / STORY / KIDS | KBS API `N93`/`N94`/`N96` | **추가** | 공식 온에어 목록에 있음. SD |
| KBS 독도 | KBS API `cctv01` | **추가** | 480p |
| KBS Drama / Joy | KBS API `N91`/`N92` | 제외 | API는 주소를 주지만 공식 웹 온에어 목록에 없고, 해당 주소로 열면 1TV로 돌아간다. 공식 무료 제공이 아님 |
| MBN | `mbnStreamAuth_new_live.mbn` | **추가** | 공식 인증 API가 로그인 없이 SD(600k, 480p) 서명 URL을 준다 (24시간 유효, CORS `*`). 고화질은 로그인 필요 |
| TV조선 | `onaircdn.tvchosun.com` | **추가** | 토큰 없는 720p, CORS `*` |
| OBS | `vod3.obs.co.kr:444` | **추가** | 토큰 없는 540p, CORS `*` |
| KTV 국민방송 | `hlive.ktv.go.kr` | **추가** | 토큰 없는 1080p, CORS `*` |
| 아리랑 TV | Akamai `arirang_1ch` (공식 Kollus 플레이어 설정에 있는 주소) | **추가** | 토큰 없음, 360p~1080p, CORS `*` |
| 국회방송 | `m.webcast.go.kr/live/natv_*p` | 제외 | 스트림은 공개돼 있지만 fMP4 HLS(`EXT-X-MAP`, `.m4s`)라 이 TV(Tizen 5.5)의 AVPlay와 HTML5 video 모두 재생 실패 |
| EBS 1/2 | `liveotu.ebs.co.kr` | 제외 | CloudFront 서명이 페이지 HTML에만 있다. 서명 없이 요청하면 403 (HTML 스크래핑 필요) |
| 채널A | `channelaid3.ichannela.com` | 제외 | 토큰이 페이지 HTML에만 있다 (HTML 스크래핑 필요) |
| JTBC | `api.jtbc.co.kr/v1/onair` | 제외 | `Origin: file://`로 요청하면 403 (출처 차단). 서명 URL |
| YTN | `ytn.co.kr/_comm/vod_frame_n2_hls.php` | 제외 | Referer 없이 요청하면 빈 응답 (외부 플레이어 차단) |
| MBC | `mediaapi.imbc.com` | 제외 | Referer 없이 요청하면 `Not Allow`. 서명 플레이어, 미리보기 SD |
| SBS | `apis.sbs.co.kr/play-api` | 제외 | `required_login=Y`, `required_payment=Y` (유료) |
| KNN (부산경남) | `knn.co.kr/onair` | 제외 | 로그인 후 시청 |
| TBC (대구) | `tbc.co.kr/onair` | 제외 | 로그인 페이지로 리디렉트 |
| TBS | `tbs.seoul.kr` | 제외 | 공식 사이트에 TV 상시 생방송 페이지가 없음 |
| 그 밖의 지역 MBC·민방 (G1, TJB 등) | - | 미확인 | 상시 온에어 페이지를 찾지 못함 |

**YouTube로 볼 수 있음** (AVPlay에 넣지 않음. YouTube API/약관 문제):
- 연합뉴스TV: 공식 `/live` 페이지가 YouTube 임베드다.
- YTN, 각 방송사 뉴스 채널 등: 공식 YouTube 채널에서 상시 또는 수시로 라이브를 한다 (개별 미확인).

## 참고

- [TV 기기 연결](https://developer.samsung.com/smarttv/develop/getting-started/using-sdk/tv-device.html)
- [AVPlay 사용법](https://developer.samsung.com/smarttv/develop/guides/multimedia/media-playback/using-avplay.html)
- [인증서 만들기](https://developer.samsung.com/smarttv/develop/getting-started/setting-up-sdk/creating-certificates.html)
