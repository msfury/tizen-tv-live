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

    // GET url → parse(responseText) 결과가 비어 있으면 실패로 본다.
    function fetchUrl(url, parse, cb) {
        var xhr = new XMLHttpRequest();
        xhr.open('GET', url);
        xhr.timeout = FETCH_TIMEOUT_MS;
        xhr.onload = function () {
            var stream = null;
            try { stream = parse(xhr.responseText); } catch (e) { /* stream stays null */ }
            return stream
                ? cb(null, stream)
                : cb(new Error('no stream (HTTP ' + xhr.status + ')'));
        };
        xhr.onerror = xhr.ontimeout = function () { cb(new Error('api unreachable')); };
        xhr.send();
    }

    // channel.type → (arg, cb(err, m3u8Url)). 토큰형은 호출할 때마다 새 URL을 받는다.
    var RESOLVERS = {
        kbs: function (code, cb) {
            fetchUrl(KBS_LIVE_API + code, function (text) {
                return JSON.parse(text).channel_item
                    .filter(function (it) { return it.media_type === 'tv'; })[0].service_url;
            }, cb);
        },
        mbn: function (url, cb) {
            fetchUrl(MBN_AUTH_API + encodeURIComponent(url), function (text) {
                return /^https:\/\//.test(text.trim()) && text.trim();
            }, cb);
        },
        url: function (url, cb) { cb(null, url); }
    };

    function resolveStream(channel, cb) {
        RESOLVERS[channel.type](channel.arg, cb);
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

        resolveStream(channel, guard(function (err, url) {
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
                        osd(label);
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
