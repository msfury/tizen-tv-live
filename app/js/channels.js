/*
 * 채널 목록. 공식 사이트가 로그인·유료·DRM·출처 차단 없이 내주는 스트림만 넣는다
 * (조사 근거는 README "채널 조사").
 *
 * type별 주소 해석 방법 (main.js의 RESOLVERS):
 *   kbs — KBS live API(channel_code)로 토큰 붙은 m3u8을 매번 새로 받는다.
 *   mbn — MBN 공식 인증 API가 서명 URL(24시간 유효)을 평문으로 돌려준다. 비로그인 SD(600k).
 *   url — 토큰 없는 고정 m3u8.
 *   relay — 외국 채널. Mac(server/tvlive.py)이 켜져 있으면 중계 + 한국어 자막,
 *           꺼져 있거나 쉬는 시간이면 direct(공식 주소)로 자막 없이. direct가 없으면 Mac 필요.
 */
var CHANNELS = [
    { name: 'KBS 1TV',    type: 'kbs', arg: '11' },
    { name: 'KBS 2TV',    type: 'kbs', arg: '12' },
    { name: 'KBS NEWS 24', type: 'kbs', arg: '81' },
    { name: 'KBS WORLD',  type: 'kbs', arg: '14' },
    { name: 'KBS LIFE',   type: 'kbs', arg: 'N93' },
    { name: 'KBS STORY',  type: 'kbs', arg: 'N94' },
    { name: 'KBS KIDS',   type: 'kbs', arg: 'N96' },
    { name: 'KBS 독도',    type: 'kbs', arg: 'cctv01' },
    { name: 'MBN',        type: 'mbn', arg: 'https://hls-live.mbn.co.kr/mbn-on-air/600k/playlist.m3u8' },
    { name: 'TV조선',      type: 'url', arg: 'https://onaircdn.tvchosun.com/origin1/_definst_/tvchosun_s3/playlist.m3u8' },
    { name: 'OBS',        type: 'url', arg: 'https://vod3.obs.co.kr:444/live/obsstream1/tv.stream/playlist.m3u8' },
    { name: 'KTV 국민방송', type: 'url', arg: 'https://hlive.ktv.go.kr/live/klive_h.stream/playlist.m3u8' },
    { name: '아리랑 TV',    type: 'url', arg: 'https://amdlive-ch01-ctnd-com.akamaized.net/arirang_1ch/smil:arirang_1ch.smil/playlist.m3u8' },
    { name: 'NHK WORLD-JAPAN', type: 'relay', arg: 'nhk-world',
      direct: 'https://masterpl.hls.nhkworld.jp/hls/w/live/master.m3u8' },
    { name: 'NHK WORLD PREMIUM', type: 'relay', arg: 'nhk-premium', direct: null },   // fMP4라 TV 직접 재생 불가
    { name: 'CBS News 24/7', type: 'relay', arg: 'cbs-news',
      direct: 'https://news20e7hhcb.airspace-cdn.cbsivideo.com/index.m3u8' },
    { name: 'Bloomberg TV', type: 'relay', arg: 'bloomberg',
      direct: 'https://dai.google.com/linear/hls/event/k-VHR5unRdusBDqoXAuB0Q/master.m3u8' },
    { name: 'Scripps News', type: 'relay', arg: 'scripps',
      direct: 'https://content.uplynk.com/channel/4bb4901b934c4e029fd4c1abfc766c37.m3u8' }
];

var KBS_LIVE_API = 'https://cfpwwwapi.kbs.co.kr/api/v1/landing/live/channel_code/';
var MBN_AUTH_API = 'https://www.mbn.co.kr/player/mbnStreamAuth_new_live.mbn?vod_url=';
var RELAY = 'http://192.168.0.49:8765';   // Mac 중계·자막 서비스 (server/tvlive.py)
