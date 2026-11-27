const vm = require('vm'), fs = require('fs'), path = require('path');
// 리모컨 키 처리(짧게/길게 누름, 목록, 대체 키)를 TV 없이 검증한다. 네트워크·소리 없음.
//   node tests/keys.test.js            keyup을 주는 TV
//   node tests/keys.test.js nokeyup    keyup 없이 자동 반복만 오는 TV
const app = path.join(__dirname, '..', 'app'), withKeyup = process.argv[2] !== 'nokeyup';
let failed = 0;
const log = [];
function el() { return { className: '', textContent: '', style: {}, children: [], set innerHTML(v) { this.children = []; }, appendChild(c) { this.children.push(c); return c; } }; }
const els = { osd: el(), subtitle: el(), 'channel-panel': el(), 'channel-list': el() };
const handlers = {}, win = {};
const doc = { hidden: false, getElementById: id => els[id], createElement: () => el(), createTextNode: t => ({ t }),
  addEventListener: (t, f) => { handlers[t] = f; } };
let listener;
const avplay = { open: u => log.push('open ' + u.split('/')[2]), setDisplayRect() {}, setListener(l) { listener = l; },
  prepareAsync: ok => setTimeout(ok, 5), play() { setTimeout(() => listener.onbufferingcomplete(), 5); }, stop() {}, close() {} };
class XHR { open(m, u) { this.u = u; } send() { setTimeout(() => { this.status = 200;
  this.responseText = this.u.includes('kbs') ? JSON.stringify({ channel_item: [{ media_type: 'tv', service_url: 'https://kbs.example/' + this.u.split('/').pop() + '.m3u8?t' }] }) : 'https://mbn.example/x.m3u8?sig';
  this.onload(); }, 5); } }
const store = {};                                                     // 앱을 다시 켜도 남는 저장소
const boot = () => { const ctx = vm.createContext({ webapis: { avplay }, document: doc, XMLHttpRequest: XHR, setTimeout, clearTimeout, setInterval, clearInterval, Date, console,
  localStorage: { getItem: k => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); } },
  tizen: { tvinputdevice: { registerKey() {}, getSupportedKeys: () => [{ name: 'ChannelUp', code: 427 }, { name: 'ChannelDown', code: 428 }, { name: 'ChannelList', code: 10073 }] },
           application: { getCurrentApplication: () => ({ exit: () => log.push('EXIT') }) } },
  window: { addEventListener: (t, f) => { win[t] = f; } } });
  for (const f of ['js/channels.js', 'js/main.js']) vm.runInContext(fs.readFileSync(path.join(app, f), 'utf8'), ctx);
  win.load(); };
boot();
const wait = ms => new Promise(r => setTimeout(r, ms));
const ev = code => ({ keyCode: code, preventDefault() {} });
const down = c => handlers.keydown(ev(c)), up = c => withKeyup && handlers.keyup(ev(c));
const osd = () => els.osd.textContent.replace(/ .*/, '');            // 채널 번호
const panel = () => els['channel-panel'].className === 'open' ? 'OPEN' : 'closed';
const sel = () => els['channel-list'].children.findIndex(li => /selected/.test(li.className)) + 1;
async function hold(c, ms) { down(c); for (let t = 500; t < ms; t += 100) { await wait(t === 500 ? 500 : 100); down(c); } await wait(50); up(c); }
const check = (name, ok, info) => { failed += ok ? 0 : 1; console.log((ok ? 'PASS ' : 'FAIL ') + name + '  [' + info + ']'); };
(async () => {
  await wait(100);
  check('시작 채널 1', osd() === '1', osd());
  down(427); await wait(80); up(427); await wait(withKeyup ? 100 : 700);
  check('짧게 CH▲ → 2번', osd() === '2' && panel() === 'closed', osd() + ' ' + panel());
  await hold(427, 1200); await wait(50);
  check('길게 CH▲ → 목록 열림, 채널 그대로', panel() === 'OPEN' && osd() === '2' && sel() === 2, panel() + ' osd=' + osd() + ' sel=' + sel());
  down(40); down(40); check('▼▼ → 선택 4', sel() === 4, sel());
  await wait(800); down(428); up(428); check('목록 중 CH▼ → 선택 3', sel() === 3, sel());
  down(13); await wait(100);
  check('확인 → 3번 재생, 목록 닫힘', osd() === '3' && panel() === 'closed', osd() + ' ' + panel());
  await hold(428, 1200); await wait(50); down(38); down(10009);
  check('뒤로 → 목록만 닫힘(종료 아님), 채널 유지', panel() === 'closed' && osd() === '3' && !log.includes('EXIT'), panel() + ' ' + osd());
  await hold(427, 1200); await wait(8300);
  check('8초 무입력 → 목록 자동 닫힘', panel() === 'closed', panel());
  down(13); await wait(50); check('시청 중 확인 → 목록 열림', panel() === 'OPEN' && sel() === 3, panel() + ' sel=' + sel());
  down(13); await wait(100); check('목록에서 같은 채널 확인 → 재연결, 닫힘', panel() === 'closed' && osd() === '3', panel() + ' ' + osd());
  down(38); await wait(100); check('시청 중 ▲ → 4번', osd() === '4', osd());
  down(40); await wait(100); check('시청 중 ▼ → 3번', osd() === '3', osd());
  down(10073); await wait(50); check('채널목록 키 → 열림', panel() === 'OPEN', panel());
  down(10073); await wait(50); check('채널목록 키 다시 → 닫힘', panel() === 'closed', panel());
  boot(); await wait(100); check('다시 켜면 마지막 채널(3번)로 시작', osd() === '3', osd());
  down(10009); check('목록 닫힌 상태 뒤로 → 앱 종료', log.includes('EXIT'), log.slice(-1));
  process.exit(failed ? 1 : 0);
})();
