/*
 * 채널 목록. 공식 사이트가 로그인·유료·DRM·출처 차단 없이 내주는 스트림만 넣는다
 * (조사 근거는 README "채널 조사").
 *
 * type별 주소 해석 방법 (main.js의 RESOLVERS):
 *   kbs — KBS live API(channel_code)로 토큰 붙은 m3u8을 매번 새로 받는다.
 *   mbn — MBN 공식 인증 API가 서명 URL(24시간 유효)을 평문으로 돌려준다. 비로그인 SD(600k).
 *   url — 토큰 없는 고정 m3u8.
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
    { name: '아리랑 TV',    type: 'url', arg: 'https://amdlive-ch01-ctnd-com.akamaized.net/arirang_1ch/smil:arirang_1ch.smil/playlist.m3u8' }
];

var KBS_LIVE_API = 'https://cfpwwwapi.kbs.co.kr/api/v1/landing/live/channel_code/';
var MBN_AUTH_API = 'https://www.mbn.co.kr/player/mbnStreamAuth_new_live.mbn?vod_url=';
