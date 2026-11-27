/*
 * 실행 → KBS live API에서 토큰 붙은 m3u8 조회 → AVPlay 재생.
 * 오류·스트림 종료·버퍼링 정체는 모두 토큰 만료 가능성으로 보고,
 * API를 다시 불러 새 URL로 재시작한다 (백오프, 최대 MAX_RETRIES회).
 * 구형 웹 엔진 호환을 위해 ES5만 사용.
 */
(function () {
    'use strict';

    var MAX_RETRIES = 5;
    var RETRY_BASE_MS = 2000;
    var STALL_TIMEOUT_MS = 20000;
    var FETCH_TIMEOUT_MS = 10000;
    var KEY_ENTER = 13;
    var KEY_BACK = 10009;

    var avplay = webapis.avplay;
    var osdEl = document.getElementById('osd');
    var osdTimer = null;

    var state = {
        index: 0,       // CHANNELS 내 현재 채널
        retries: 0,
        session: 0,     // start()마다 증가. 이전 세션의 늦은 콜백을 무시하는 데 사용
        retryTimer: null,
        stallTimer: null
    };

    function osd(text, sticky) {
        osdEl.textContent = text;
        osdEl.className = 'osd visible';
        clearTimeout(osdTimer);
        if (!sticky) {
            osdTimer = setTimeout(function () { osdEl.className = 'osd'; }, 3000);
        }
    }

    function fetchStreamUrl(code, cb) {
        var xhr = new XMLHttpRequest();
        xhr.open('GET', KBS_LIVE_API + code);
        xhr.timeout = FETCH_TIMEOUT_MS;
        xhr.onload = function () {
            var item = null;
            try {
                item = JSON.parse(xhr.responseText).channel_item
                    .filter(function (it) { return it.media_type === 'tv'; })[0];
            } catch (e) { /* item stays null */ }
            return item && item.service_url
                ? cb(null, item.service_url)
                : cb(new Error('no tv stream (HTTP ' + xhr.status + ')'));
        };
        xhr.onerror = xhr.ontimeout = function () { cb(new Error('api unreachable')); };
        xhr.send();
    }

    function clearTimers() {
        clearTimeout(state.retryTimer);
        clearTimeout(state.stallTimer);
    }

    function stop() {
        clearTimers();
        try { avplay.stop(); } catch (e) { /* not playing */ }
        try { avplay.close(); } catch (e) { /* not opened */ }
    }

    function start() {
        var session = ++state.session;
        var channel = CHANNELS[state.index];
        var current = function () { return session === state.session; };

        // 이전 세션의 콜백이 새 세션을 건드리지 않도록 모든 콜백을 감싼다.
        function guard(fn) {
            return function () { if (current()) { fn.apply(null, arguments); } };
        }

        function fail(reason) {
            stop();
            if (state.retries >= MAX_RETRIES) {
                osd(channel.name + ' 재생 실패 (' + reason + ') — 확인 키로 재시도', true);
                return;
            }
            state.retries++;
            osd(channel.name + ' 재연결 중… (' + state.retries + '/' + MAX_RETRIES + ')', true);
            state.retryTimer = setTimeout(guard(start), RETRY_BASE_MS * state.retries);
        }

        stop();
        osd(channel.name + ' 불러오는 중…', true);

        fetchStreamUrl(channel.code, guard(function (err, url) {
            if (err) { return fail(err.message); }
            try {
                avplay.open(url);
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
                        osd(channel.name);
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

    function tune(delta) {
        state.index = (state.index + delta + CHANNELS.length) % CHANNELS.length;
        restart();
    }

    function exit() {
        stop();
        tizen.application.getCurrentApplication().exit();
    }

    function bindKeys() {
        var registrable = {
            ChannelUp: function () { tune(1); },
            ChannelDown: function () { tune(-1); }
        };
        var byCode = {};
        byCode[KEY_ENTER] = restart;
        byCode[KEY_BACK] = exit;

        tizen.tvinputdevice.registerKeyBatch(Object.keys(registrable));
        Object.keys(registrable).forEach(function (name) {
            byCode[tizen.tvinputdevice.getKey(name).code] = registrable[name];
        });

        document.addEventListener('keydown', function (e) {
            var action = byCode[e.keyCode];
            if (action) {
                e.preventDefault();
                action();
            }
        });
    }

    document.addEventListener('visibilitychange', function () {
        if (document.hidden) {
            state.session++; // 진행 중인 fetch/재시도 무효화
            stop();
        } else {
            restart();
        }
    });

    window.addEventListener('load', function () {
        bindKeys();
        start();
    });
}());
