// 외국 채널(relay) 분기 검증: Mac 꺼짐 → 직접 재생, 쉬는 시간 → 직접 재생, 켜짐 → 중계 + 자막.
// 네트워크·소리 없음. node tests/relay.test.js
const vm = require('vm'), fs = require('fs'), path = require('path');
const app = path.join(__dirname, '..', 'app');
let failed = 0;
const check = (name, ok, info) => { failed += ok ? 0 : 1; console.log((ok ? 'PASS ' : 'FAIL ') + name + '  [' + info + ']'); };
const wait = ms => new Promise(r => setTimeout(r, ms));

function boot(mac) {   // mac: 'off' | 'blocked' | 'on'
  const opened = [], sources = [], sent = [];
  function el() { return { className: '', textContent: '', style: {}, children: [], set innerHTML(v) { this.children = []; }, appendChild(c) { this.children.push(c); return c; } }; }
  const els = { osd: el(), subtitle: el(), 'channel-panel': el(), 'channel-list': el() };
  let listener, pos = 0;
  const avplay = { open: u => opened.push(u), setDisplayRect() {}, setListener(l) { listener = l; },
    prepareAsync: ok => setTimeout(ok, 5), play() { setTimeout(() => listener.onbufferingcomplete(), 5); },
    getCurrentTime: () => pos, stop() {}, close() {} };
  class XHR { open(m, u) { this.u = u; } send() { sent.push(this.u); setTimeout(() => {
    if (this.u.startsWith('http://192.168.0.49')) {
      if (mac === 'off') return this.ontimeout();
      if (this.u.includes('/api/status')) { this.status = 200; this.responseText = '{}'; }
      else if (mac === 'blocked') { this.status = 503; this.responseText = '{"error":"blocked"}'; }
      else { this.status = 200; this.responseText = '{"playlist":"/hls/nhk-world/live.m3u8","subs":"/api/subs?ch=nhk-world"}'; }
    } else { this.status = 200; this.responseText = JSON.stringify({ channel_item: [{ media_type: 'tv', service_url: 'https://kbs/x.m3u8' }] }); }
    this.onload(); }, 5); } }
  class ES { constructor(u) { this.u = u; sources.push(this); } close() { this.closed = true; } }
  const handlers = {}, win = {};
  const ctx = vm.createContext({ webapis: { avplay }, document: { hidden: false, getElementById: id => els[id], createElement: el,
      createTextNode: t => ({ t }), addEventListener: (t, f) => { handlers[t] = f; } },
    XMLHttpRequest: XHR, EventSource: ES, setTimeout, clearTimeout, setInterval, clearInterval, Date, console, JSON,
    localStorage: { getItem: () => null, setItem() {} },
    tizen: { tvinputdevice: { registerKey() {}, getSupportedKeys: () => [] },
             application: { getCurrentApplication: () => ({ exit() {} }) } },
    window: { addEventListener: (t, f) => { win[t] = f; } } });
  for (const f of ['js/channels.js', 'js/main.js']) vm.runInContext(fs.readFileSync(path.join(app, f), 'utf8'), ctx);
  win.load();
  const nhk = vm.runInContext("CHANNELS.map(function(c){return c.arg}).indexOf('nhk-world')", ctx);
  const premium = vm.runInContext("CHANNELS.map(function(c){return c.arg}).indexOf('nhk-premium')", ctx);
  const count = vm.runInContext('CHANNELS.length', ctx);
  const goto = i => {                                                                  // i번(0부터) 채널로 이동
    const cur = (parseInt(els.osd.textContent, 10) || 1) - 1;
    handlers.keydown({ keyCode: 13, preventDefault() {} });                            // 목록 열기
    for (let k = 0; k < (i - cur + count) % count; k++) handlers.keydown({ keyCode: 40, preventDefault() {} });
    handlers.keydown({ keyCode: 13, preventDefault() {} }); };                         // 선택
  return { opened, sources, sent, els, nhk, premium, goto, setPos: p => { pos = p; } };
}

(async () => {
  let t = boot('off'); await wait(50); t.goto(t.nhk); await wait(100);
  check('Mac 꺼짐 → NHK 공식 주소로 직접, 자막 없음', /nhkworld\.jp/.test(t.opened.slice(-1)[0]) && t.sources.length === 0 && /자막 없음 · Mac 꺼짐/.test(t.els.osd.textContent), t.els.osd.textContent);
  t = boot('off'); await wait(50); t.goto(t.premium); await wait(100);
  check('Mac 꺼짐 → PREMIUM은 직접 주소 없음 → 재연결 안내', /재연결 중/.test(t.els.osd.textContent) && !t.opened.some(u => /\/wp\//.test(u)), t.els.osd.textContent);
  t = boot('blocked'); await wait(50); t.goto(t.nhk); await wait(100);
  check('Mac 쉬는 시간(503) → 직접 재생', /nhkworld\.jp/.test(t.opened.slice(-1)[0]) && /Mac 쉬는 시간/.test(t.els.osd.textContent), t.els.osd.textContent);
  t = boot('on'); await wait(50); t.goto(t.nhk); await wait(100);
  check('Mac 켜짐 → 중계 주소 + 자막 연결', t.opened.slice(-1)[0] === 'http://192.168.0.49:8765/hls/nhk-world/live.m3u8' && t.sources.length === 1 && /한국어 자막/.test(t.els.osd.textContent), t.els.osd.textContent);
  const es = t.sources[0];
  es.onmessage({ data: JSON.stringify({ type: 'sync', t0: 100 }) });
  es.onmessage({ data: JSON.stringify({ type: 'cue', start: 104, end: 108, src: 'Good evening.', ko: '안녕하세요.' }) });
  t.setPos(3000); await wait(300);
  check('재생 3초(스트림 103초) → 자막 없음', t.els.subtitle.textContent === '', JSON.stringify(t.els.subtitle.textContent));
  t.setPos(5000); await wait(300);
  check('재생 5초(스트림 105초) → 한국어 자막 표시', t.els.subtitle.textContent === '안녕하세요.' && t.els.subtitle.className === 'visible', t.els.subtitle.textContent);
  es.onmessage({ data: JSON.stringify({ type: 'cue', start: 106, end: 107, src: 'Next.', ko: '다음.' }) });
  t.setPos(6500); await wait(300);
  check('다음 문장이 와도 직전 문장과 두 줄로 표시', t.els.subtitle.textContent === '안녕하세요.\n다음.', JSON.stringify(t.els.subtitle.textContent));
  t.setPos(20000); await wait(300);
  check('재생 20초(스트림 120초) → 자막 사라짐', t.els.subtitle.textContent === '', JSON.stringify(t.els.subtitle.textContent));
  t.goto(0); await wait(100);
  check('국내 채널로 바꾸면 자막 연결 닫힘', es.closed === true, String(es.closed));
  check('국내 채널로 바꾸면 Mac에 /api/stop 알림', t.sent.some(u => /\/api\/stop$/.test(u)), t.sent.filter(u => /192\.168/.test(u)).join(' '));
  process.exit(failed ? 1 : 0);
})();
