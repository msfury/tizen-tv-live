/*
 * 채널 주소 해석(channels.js의 type별) → AVPlay 재생.
 * 오류·스트림 종료·버퍼링 정체는 모두 토큰 만료 가능성으로 보고,
 * 주소를 다시 받아 재시작한다 (백오프, 최대 MAX_RETRIES회).
 * 채널 키 짧게 = 이동, 길게 = 왼쪽 채널 목록.
 * 구형 웹 엔진 호환을 위해 ES5만 사용.
 */
(function () {
    'use strict';

    var MAX_RETRIES = 5;
    var RETRY_BASE_MS = 2000;
    var STALL_TIMEOUT_MS = 20000;
    var FETCH_TIMEOUT_MS = 10000;
    var RELAY_PING_MS = 2000;     // Mac이 이 안에 응답 없으면 꺼진 것으로 보고 직접 재생
    var RELAY_START_MS = 45000;   // Mac 중계 준비(공식 스트림 확인 + 구간 쌓기)
    var LONG_PRESS_MS = 600;     // 채널 키를 이만큼 누르고 있으면 목록
    var REPEAT_GAP_MS = 700;     // 이 간격 안의 같은 키 keydown은 자동 반복으로 본다
    var LIST_IDLE_MS = 8000;     // 목록에서 입력이 없으면 닫는다
    var KEY = { ENTER: 13, BACK: 10009, UP: 38, DOWN: 40 };

    var avplay = webapis.avplay;
    var osdEl = document.getElementById('osd');
    var osdTimer = null;

    // 마지막으로 본 채널: 다시 켜면 그 채널로 시작한다. 채널 순서가 바뀌어도 맞도록 이름으로 기억한다.
    var LAST_CHANNEL_KEY = 'lastChannel';
    function lastChannel() {
        var name = null;
        try { name = localStorage.getItem(LAST_CHANNEL_KEY); } catch (e) { /* 저장소를 못 쓰면 첫 채널 */ }
        for (var i = 0; i < CHANNELS.length; i++) {
            if (CHANNELS[i].name === name) { return i; }
        }
        return 0;
    }

    var state = {
        index: lastChannel(),   // CHANNELS 내 현재 채널
        retries: 0,
        session: 0,     // start()마다 증가. 이전 세션의 늦은 콜백을 무시하는 데 사용
        retryTimer: null,
        stallTimer: null,
        relayActive: false   // Mac 중계를 쓰는 중 (국내 채널로 넘어가면 Mac에 바로 정리를 알린다)
    };

    function osd(text, sticky) {
        osdEl.textContent = text;
        osdEl.className = 'osd visible';
        clearTimeout(osdTimer);
        if (!sticky) {
            osdTimer = setTimeout(function () { osdEl.className = 'osd'; }, 3000);
        }
    }

    // GET → cb(status, text). status 0 = 연결 안 됨/시간 초과
    function request(url, timeoutMs, cb) {
        var xhr = new XMLHttpRequest();
        xhr.open('GET', url);
        xhr.timeout = timeoutMs;
        xhr.onload = function () { cb(xhr.status, xhr.responseText); };
        xhr.onerror = xhr.ontimeout = function () { cb(0, ''); };
        xhr.send();
    }

    // parse(responseText)가 비어 있으면 실패로 본다.
    function fetchUrl(url, parse, cb) {
        request(url, FETCH_TIMEOUT_MS, function (status, text) {
            var stream = null;
            try { stream = parse(text); } catch (e) { /* stream stays null */ }
            return stream
                ? cb(null, { url: stream })
                : cb(new Error(status ? 'no stream (HTTP ' + status + ')' : 'api unreachable'));
        });
    }

    // channel.type → cb(err, {url, subs?, note?}). 토큰형은 호출할 때마다 새 URL을 받는다.
    var RESOLVERS = {
        kbs: function (ch, cb) {
            fetchUrl(KBS_LIVE_API + ch.arg, function (text) {
                return JSON.parse(text).channel_item
                    .filter(function (it) { return it.media_type === 'tv'; })[0].service_url;
            }, cb);
        },
        mbn: function (ch, cb) {
            fetchUrl(MBN_AUTH_API + encodeURIComponent(ch.arg), function (text) {
                return /^https:\/\//.test(text.trim()) && text.trim();
            }, cb);
        },
        url: function (ch, cb) { cb(null, { url: ch.arg }); },
        // 외국 채널: Mac 중계가 되면 중계 + 한국어 자막, 안 되면 공식 주소로 직접(자막 없음)
        relay: function (ch, cb) {
            function direct(why) {
                return ch.direct
                    ? cb(null, { url: ch.direct, note: '자막 없음 · ' + why })
                    : cb(new Error('Mac 중계 필요 · ' + why));
            }
            request(RELAY + '/api/status', RELAY_PING_MS, function (status) {
                if (status !== 200) { return direct('Mac 꺼짐'); }
                request(RELAY + '/api/start?ch=' + ch.arg, RELAY_START_MS, function (code, text) {
                    var res = {};
                    try { res = JSON.parse(text); } catch (e) { /* 빈 응답 */ }
                    if (code === 200 && res.playlist) {
                        state.relayActive = true;
                        return cb(null, { url: RELAY + res.playlist, subs: RELAY + res.subs });
                    }
                    direct(code === 503 ? 'Mac 쉬는 시간' : 'Mac 중계 실패');
                });
            });
        }
    };

    // Mac 중계를 더 쓰지 않으면 바로 알려서 ffmpeg 등을 내리게 한다 (안 알려도 90초 뒤 스스로 내린다)
    function releaseRelay() {
        if (!state.relayActive) { return; }
        state.relayActive = false;
        request(RELAY + '/api/stop', 1000, function () { /* 결과 무시 */ });
    }

    // ── 한국어 자막 (Mac 중계 SSE) ─────────────────────────────────────
    // 서버가 보내는 sync.t0(TV가 처음 받은 구간의 시작 시각) + AVPlay 재생 시각 = 스트림 시각

    var subEl = document.getElementById('subtitle');
    var subs = { source: null, t0: null, cues: [], timer: null };

    function stopSubs() {
        if (subs.source) { subs.source.close(); }
        clearInterval(subs.timer);
        subs = { source: null, t0: null, cues: [], timer: null };
        subEl.className = '';
    }

    function cueText(c) { return c.ko || c.src; }

    // 짧은 문장도 읽을 시간은 보장한다: 2.5초 + 글자 수 비례, 최대 8초
    function shownUntil(c) {
        return Math.max(c.end, c.start + Math.min(8, 2.5 + 0.06 * cueText(c).length));
    }

    // 방송 자막처럼 직전 문장과 현재 문장을 두 줄로 보여 준다 (다음 문장이 와도 바로 지우지 않음)
    function renderSubs() {
        var t = null;
        try { t = subs.t0 === null ? null : subs.t0 + avplay.getCurrentTime() / 1000; } catch (e) { /* 재생 전 */ }
        var lines = t === null ? [] : subs.cues
            .filter(function (c) { return c.start <= t && t < shownUntil(c); })
            .slice(-2).map(cueText);
        var text = lines.join('\n');
        if (subEl.textContent !== text) { subEl.textContent = text; }
        subEl.className = text ? 'visible' : '';
    }

    function startSubs(url) {
        stopSubs();
        var own = subs;
        own.source = new EventSource(url);
        own.source.onmessage = function (e) {
            var ev = JSON.parse(e.data);
            if (ev.type === 'sync') { own.t0 = ev.t0; }
            if (ev.type === 'cue') { own.cues = own.cues.concat([ev]).slice(-30); }
        };
        // Mac 서비스가 재시작되는 동안 404를 받으면 EventSource는 다시 붙지 않는다 → 직접 다시 연결
        own.source.onerror = function () {
            if (own.source.readyState === 2 && subs === own) {
                setTimeout(function () { if (subs === own) { startSubs(url); } }, 3000);
            }
        };
        own.timer = setInterval(renderSubs, 250);
    }

    function clearTimers() {
        clearTimeout(state.retryTimer);
        clearTimeout(state.stallTimer);
    }

    function stop() {
        clearTimers();
        stopSubs();
        try { avplay.stop(); } catch (e) { /* not playing */ }
        try { avplay.close(); } catch (e) { /* not opened */ }
    }

    function start() {
        var session = ++state.session;
        var channel = CHANNELS[state.index];
        try { localStorage.setItem(LAST_CHANNEL_KEY, channel.name); } catch (e) { /* 기억 못 해도 재생은 한다 */ }
        if (channel.type !== 'relay') { releaseRelay(); }
        var label = (state.index + 1) + '  ' + channel.name;
        var current = function () { return session === state.session; };

        // 이전 세션의 콜백이 새 세션을 건드리지 않도록 모든 콜백을 감싼다.
        function guard(fn) {
            return function () { if (current()) { fn.apply(null, arguments); } };
        }

        function fail(reason) {
            stop();
            if (state.retries >= MAX_RETRIES) {
                osd(label + ' 재생 실패 (' + reason + ') — 확인 키로 재시도', true);
                return;
            }
            state.retries++;
            osd(label + ' 재연결 중… (' + state.retries + '/' + MAX_RETRIES + ')', true);
            state.retryTimer = setTimeout(guard(start), RETRY_BASE_MS * state.retries);
        }

        stop();
        osd(label + ' 불러오는 중…', true);

        RESOLVERS[channel.type](channel, guard(function (err, stream) {
            if (err) { return fail(err.message); }
            var playingLabel = label + (stream.subs ? '  · 한국어 자막' : stream.note ? '  · ' + stream.note : '');
            try {
                avplay.open(stream.url);
                if (stream.subs) { startSubs(stream.subs); }
                avplay.setDisplayRect(0, 0, 1920, 1080);
                avplay.setListener({
                    onbufferingstart: guard(function () {
                        clearTimeout(state.stallTimer);
                        state.stallTimer = setTimeout(guard(function () { fail('buffering stalled'); }),
                            STALL_TIMEOUT_MS);
                    }),
                    onbufferingcomplete: guard(function () {
                        clearTimeout(state.stallTimer);
                        state.retries = 0;
                        osd(playingLabel);
                    }),
                    onstreamcompleted: guard(function () { fail('stream ended'); }),
                    onerror: guard(function (e) { fail(String(e)); })
                });
                avplay.prepareAsync(
                    guard(function () { avplay.play(); }),
                    guard(function (e) { fail('prepare: ' + (e && e.name)); })
                );
            } catch (e) {
                fail(e.name || String(e));
            }
        }));
    }

    function restart() {
        state.retries = 0;
        start();
    }

    function wrap(i) {
        return (i + CHANNELS.length) % CHANNELS.length;
    }

    function tune(delta) {
        state.index = wrap(state.index + delta);
        restart();
    }

    function exit() {
        stop();
        releaseRelay();
        tizen.application.getCurrentApplication().exit();
    }

    // ── 채널 목록 패널 (왼쪽) ──────────────────────────────────────────

    var panelEl = document.getElementById('channel-panel');
    var listEl = document.getElementById('channel-list');
    var list = { open: false, sel: 0, idleTimer: null };

    function buildList() {
        CHANNELS.forEach(function (ch, i) {
            var li = document.createElement('li');
            var no = document.createElement('span');
            no.className = 'no';
            no.textContent = i + 1;
            li.appendChild(no);
            li.appendChild(document.createTextNode(ch.name));
            listEl.appendChild(li);
        });
    }

    // 선택한 줄이 보이도록(가능하면 가운데) 목록을 넘긴다. 목록 높이는 CSS에서 고정.
    function scrollToSelected() {
        var row = listEl.children[0].offsetHeight;
        var visible = listEl.clientHeight;
        var target = list.sel * row - (visible - row) / 2;
        listEl.scrollTop = Math.max(0, Math.min(target, listEl.scrollHeight - visible));
    }

    function renderList() {
        Array.prototype.forEach.call(listEl.children, function (li, i) {
            li.className = (i === list.sel ? 'selected ' : '') + (i === state.index ? 'current' : '');
        });
        scrollToSelected();
        clearTimeout(list.idleTimer);
        list.idleTimer = setTimeout(closeList, LIST_IDLE_MS);
    }

    function openList() {
        list.open = true;
        list.sel = state.index;
        panelEl.className = 'open';
        renderList();
    }

    function closeList() {
        list.open = false;
        clearTimeout(list.idleTimer);
        panelEl.className = '';
    }

    function moveList(delta) {
        list.sel = wrap(list.sel + delta);
        renderList();
    }

    // 같은 채널을 고르면 재연결 (확인 키가 목록 열기로 바뀌어서 재연결은 여기서 한다)
    function chooseList() {
        state.index = list.sel;
        closeList();
        restart();
    }

    // ── 채널 키: 짧게 = 채널 이동, 길게 = 목록 ─────────────────────────
    // TV에 따라 keyup이나 자동 반복 keydown 중 하나가 오지 않을 수 있어
    // 둘 중 하나만 와도 판별되게 한다.

    var press = null;       // 누르고 있는 채널 키 {delta, repeats, long, last, timer}
    var keyupSeen = false;  // 이 TV가 채널 키 keyup을 주는지 (한 번 오면 true)

    function endPress() {
        if (press) { clearTimeout(press.timer); }
        press = null;
    }

    function resolvePress() {
        // 아직 누르고 있음 = 자동 반복이 왔거나, keyup을 주는 TV인데 아직 안 왔음
        if (press.repeats > 0 || keyupSeen) {
            press.long = true;
            openList();
        } else {
            var delta = press.delta;
            endPress();
            tune(delta);
        }
    }

    function channelKeyDown(delta) {
        var now = Date.now();
        if (press && now - press.last < REPEAT_GAP_MS) {   // 자동 반복
            press.last = now;
            press.repeats++;
            return;
        }
        endPress();
        if (list.open) {
            moveList(delta);
            return;
        }
        press = { delta: delta, repeats: 0, long: false, last: now,
                  timer: setTimeout(resolvePress, LONG_PRESS_MS) };
    }

    function channelKeyUp() {
        keyupSeen = true;
        if (!press) { return; }
        var shortPress = !press.long;
        var delta = press.delta;
        endPress();
        if (shortPress) { tune(delta); }
    }

    // 지원되는 키만 하나씩 등록하고 {이름: keyCode}를 돌려준다 (없는 키는 건너뜀).
    function registerKeys(names) {
        var supported = {};
        tizen.tvinputdevice.getSupportedKeys().forEach(function (k) { supported[k.name] = k.code; });
        var codes = {};
        names.forEach(function (name) {
            if (!(name in supported)) { return; }
            try {
                tizen.tvinputdevice.registerKey(name);
                codes[name] = supported[name];
            } catch (e) { /* 시스템이 가로채는 키 */ }
        });
        return codes;
    }

    // 실제 리모컨 키 이벤트 진단용 최근 기록. 시스템이 앱을 닫아도 남도록 localStorage에 둔다.
    var KEYLOG_KEY = 'keylog';
    var keylog = (function () {
        try { return JSON.parse(localStorage.getItem(KEYLOG_KEY)) || []; } catch (e) { return []; }
    }());
    keylog.push('launch@' + new Date().toISOString().slice(11, 19));
    window.__keylog = keylog;
    function logKey(e) {
        keylog.push(e.type + ':' + e.keyCode + '@' + new Date().toISOString().slice(11, 23));
        if (keylog.length > 80) { keylog.shift(); }
        try { localStorage.setItem(KEYLOG_KEY, JSON.stringify(keylog)); } catch (err) { /* 저장 실패는 무시 */ }
    }
    window.addEventListener('pagehide', function () { logKey({ type: 'pagehide', keyCode: 0 }); });
    document.addEventListener('visibilitychange', function () { logKey({ type: document.hidden ? 'hidden' : 'visible', keyCode: 0 }); });

    function bindKeys() {
        var codes = registerKeys(['ChannelUp', 'ChannelDown', 'ChannelList']);
        window.__registeredKeys = codes;

        var channelDelta = {};
        channelDelta[codes.ChannelUp] = 1;
        channelDelta[codes.ChannelDown] = -1;

        // 시청 중: 확인/채널목록 = 목록 열기, ▲▼ = 채널 이동, 뒤로 = 종료
        var watchKeys = {};
        watchKeys[KEY.ENTER] = openList;
        watchKeys[KEY.UP] = function () { tune(1); };
        watchKeys[KEY.DOWN] = function () { tune(-1); };
        watchKeys[KEY.BACK] = exit;

        // 목록: ▲▼ 이동, 확인 = 선택(같은 채널이면 재연결), 뒤로/채널목록 = 닫기
        var listKeys = {};
        listKeys[KEY.ENTER] = chooseList;
        listKeys[KEY.BACK] = closeList;
        listKeys[KEY.UP] = function () { moveList(-1); };
        listKeys[KEY.DOWN] = function () { moveList(1); };

        if (codes.ChannelList) {
            watchKeys[codes.ChannelList] = openList;
            listKeys[codes.ChannelList] = closeList;
        }

        document.addEventListener('keydown', function (e) {
            logKey(e);
            var delta = channelDelta[e.keyCode];
            var action = delta
                ? function () { channelKeyDown(delta); }
                : (list.open ? listKeys : watchKeys)[e.keyCode];
            if (action) {
                e.preventDefault();
                action();
            }
        });
        document.addEventListener('keyup', function (e) {
            logKey(e);
            if (channelDelta[e.keyCode]) {
                e.preventDefault();
                channelKeyUp();
            }
        });
    }

    document.addEventListener('visibilitychange', function () {
        if (document.hidden) {
            state.session++; // 진행 중인 fetch/재시도 무효화
            releaseRelay();
            endPress();
            closeList();
            stop();
        } else {
            restart();
        }
    });

    window.addEventListener('load', function () {
        buildList();
        bindKeys();
        start();
    });
}());
