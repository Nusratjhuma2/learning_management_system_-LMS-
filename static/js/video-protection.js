/**
 * Enterprise Video Anti-Download, Anti-Screen-Share & Anti-Screenshot Engine
 * - Enforces custom controls only (blocks native download menu & PiP)
 * - Blocks browser screen capture (getDisplayMedia / captureStream)
 * - Dynamic moving forensic watermark with MutationObserver tamper lockdown
 * - Privacy Curtain on tab switch, window blur, PrintScreen, and DevTools hotkeys
 * - Optimized HLS.js adaptive streaming + watch-time heartbeat synchronization
 */

(function () {
    'use strict';

    window.LMSVideoSecurity = function (options) {
        const config = Object.assign({
            wrapperId: 'lms-player-container',
            videoId: 'lms-video-player',
            watermarkId: 'lms-watermark',
            curtainId: 'lms-privacy-curtain',
            violationOverlayId: 'lms-violation-overlay',
            completionBadgeId: 'lesson-completion-indicator',
            hlsManifestUrl: '',
            heartbeatUrl: '',
            securityLogUrl: '',
            csrfToken: '',
            lessonId: null,
            minWatchPercent: 85,
            durationSeconds: 0,
            lastPositionSeconds: 0,
            watermarkText: '',
            onLevelsLoaded: null,
            onLevelSwitched: null,
            onHeartbeatComplete: null
        }, options);

        const wrapper = document.getElementById(config.wrapperId);
        const video = document.getElementById(config.videoId);
        const watermark = document.getElementById(config.watermarkId);
        const curtain = document.getElementById(config.curtainId);
        const violationOverlay = document.getElementById(config.violationOverlayId);

        if (!wrapper || !video) return null;

        let lastHeartbeatTime = Date.now();
        let isTampered = false;
        let hlsInstance = null;
        let watermarkTimer = null;
        let heartbeatTimer = null;
        let observer = null;
        let lastBlurAt = 0;

        // Enforce anti-download & anti-PiP properties on the video element
        function enforceVideoAttributes() {
            if (video.controls) {
                video.controls = false;
                video.removeAttribute('controls');
            }
            video.setAttribute('controlsList', 'nodownload noplaybackrate noremoteplayback');
            video.setAttribute('disablePictureInPicture', '');
            video.setAttribute('disableRemotePlayback', '');
            video.disablePictureInPicture = true;
            video.disableRemotePlayback = true;
            video.draggable = false;
            if (typeof video.requestPictureInPicture === 'function') {
                video.requestPictureInPicture = function () {
                    return Promise.reject(new Error('Picture-in-Picture is disabled by security policy.'));
                };
            }
            if (typeof video.captureStream === 'function') {
                video.captureStream = function () {
                    showPrivacyCurtain('captureStream_blocked');
                    logViolation('SCREEN_CAPTURE_ATTEMPT', { method: 'captureStream' });
                    throw new Error('Video stream capture is disabled by security policy.');
                };
            }
            if (typeof video.mozCaptureStream === 'function') {
                video.mozCaptureStream = video.captureStream;
            }
        }
        enforceVideoAttributes();

        if (config.watermarkText && watermark) {
            watermark.textContent = config.watermarkText;
        }

        function preventDefaultHandler(e) {
            e.preventDefault();
            return false;
        }

        // 1. Prevent Right Click, Drag, Copy, and Selection inside Player
        wrapper.addEventListener('contextmenu', preventDefaultHandler);
        wrapper.addEventListener('dragstart', preventDefaultHandler);
        wrapper.addEventListener('selectstart', preventDefaultHandler);
        wrapper.addEventListener('copy', preventDefaultHandler);

        // 2. Dynamic Floating Watermark: Reposition every 6s randomly
        function randomizeWatermark() {
            if (isTampered || !watermark) return;
            const top = Math.floor(Math.random() * 62) + 12;
            const left = Math.floor(Math.random() * 56) + 12;
            const opacity = (Math.random() * 0.3 + 0.42).toFixed(2);

            watermark.style.top = top + '%';
            watermark.style.left = left + '%';
            watermark.style.opacity = opacity;
        }

        if (watermark) {
            randomizeWatermark();
            watermarkTimer = setInterval(randomizeWatermark, 6000);
        }

        // 3. Log Security Violations to Server
        function logViolation(eventType, details) {
            if (!config.securityLogUrl) return;
            try {
                fetch(config.securityLogUrl, {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRFToken': config.csrfToken
                    },
                    body: JSON.stringify({
                        event_type: eventType,
                        details: Object.assign({ lesson_id: config.lessonId }, details || {})
                    })
                }).catch(function () {});
            } catch (err) {}
        }

        // 4. Trigger Tamper Lockdown State
        function triggerLockdown(reason) {
            if (isTampered) return;
            isTampered = true;
            try {
                video.pause();
                if (hlsInstance) {
                    hlsInstance.destroy();
                    hlsInstance = null;
                }
            } catch (e) {}

            if (violationOverlay) {
                violationOverlay.classList.remove('d-none');
            }
            logViolation('WATERMARK_TAMPER', { reason: reason });
        }

        // 5. MutationObserver: Enforce Watermark, Curtain & Anti-Download Integrity
        if (window.MutationObserver) {
            observer = new MutationObserver(function (mutations) {
                mutations.forEach(function (mutation) {
                    if (mutation.type === 'childList' && watermark) {
                        mutation.removedNodes.forEach(function (node) {
                            if (node === watermark || (node.contains && node.contains(watermark))) {
                                triggerLockdown('watermark_removed_from_dom');
                            }
                        });
                    } else if (mutation.type === 'attributes') {
                        if (mutation.target === video && mutation.attributeName === 'controls') {
                            enforceVideoAttributes();
                            triggerLockdown('native_controls_re_enabled');
                            return;
                        }
                        if (watermark && (mutation.target === watermark || mutation.target === wrapper)) {
                            const style = window.getComputedStyle(watermark);
                            if (
                                style.display === 'none' ||
                                style.visibility === 'hidden' ||
                                parseFloat(style.opacity) < 0.1 ||
                                watermark.offsetWidth === 0 ||
                                watermark.offsetHeight === 0
                            ) {
                                triggerLockdown('watermark_style_tampered');
                            }
                        }
                    }
                });
            });

            observer.observe(wrapper, {
                childList: true,
                subtree: true,
                attributes: true,
                attributeFilter: ['style', 'class', 'hidden', 'controls']
            });
        }

        // 6. Privacy Curtain Management
        function showPrivacyCurtain(reason) {
            if (isTampered || !curtain) return;
            curtain.classList.remove('d-none');
            curtain.style.display = 'flex';
            try { video.pause(); } catch (e) {}
            if (reason && reason !== 'window_blur' && reason !== 'document_hidden') {
                logViolation('SCREEN_CAPTURE_ATTEMPT', { trigger: reason });
            }
        }

        function hidePrivacyCurtain() {
            if (isTampered || !curtain) return;
            curtain.classList.add('d-none');
            curtain.style.display = '';
        }

        window.LMSResumePlayback = function () {
            hidePrivacyCurtain();
            try { video.play().catch(function () {}); } catch (e) {}
        };

        function onCurtainClick() {
            window.LMSResumePlayback();
        }
        if (curtain) {
            curtain.style.cursor = 'pointer';
            curtain.addEventListener('click', onCurtainClick);
        }

        function onVisibilityChange() {
            if (document.hidden) {
                showPrivacyCurtain('document_hidden');
            }
        }
        function onWindowBlur() {
            if (!video.paused && !video.ended) {
                lastBlurAt = Date.now();
                showPrivacyCurtain('window_blur');
            }
        }
        function onWindowFocus() {
            // Only auto-clear brief focus blips if not explicitly triggered by capture key
            if (lastBlurAt && Date.now() - lastBlurAt < 400) {
                hidePrivacyCurtain();
            }
            lastBlurAt = 0;
        }

        document.addEventListener('visibilitychange', onVisibilityChange);
        window.addEventListener('blur', onWindowBlur);
        window.addEventListener('focus', onWindowFocus);

        // Block browser display capture / screen-sharing APIs
        if (navigator.mediaDevices && navigator.mediaDevices.getDisplayMedia && !navigator.mediaDevices._lmsProtected) {
            navigator.mediaDevices._lmsProtected = true;
            navigator.mediaDevices.getDisplayMedia = function () {
                showPrivacyCurtain('getDisplayMedia_called');
                logViolation('SCREEN_CAPTURE_ATTEMPT', { method: 'getDisplayMedia' });
                return Promise.reject(new Error('Screen sharing and screen capture are disabled on protected course videos.'));
            };
        }

        // 7. Keyboard Interception (PrintScreen, Save, Print, DevTools, OS Capture Hotkeys)
        function onKeyDown(e) {
            const key = e.key || '';
            const upper = key.toUpperCase();
            const isCtrlOrMeta = e.ctrlKey || e.metaKey;
            const isCtrlShift = e.ctrlKey && e.shiftKey;
            const isMetaShift = e.metaKey && e.shiftKey;

            if (key === 'PrintScreen') {
                e.preventDefault();
                showPrivacyCurtain('PrintScreen_pressed');
                if (navigator.clipboard && navigator.clipboard.writeText) {
                    navigator.clipboard.writeText('').catch(function () {});
                }
                return false;
            }

            if (isCtrlOrMeta && (upper === 'S' || upper === 'P' || upper === 'U')) {
                e.preventDefault();
                showPrivacyCurtain('save_or_print_hotkey_' + upper);
                return false;
            }

            if (
                key === 'F12' ||
                (isCtrlShift && (upper === 'I' || upper === 'J' || upper === 'C' || upper === 'S')) ||
                (isMetaShift && (upper === 'S' || key === '3' || key === '4' || key === '5'))
            ) {
                e.preventDefault();
                showPrivacyCurtain('capture_or_devtools_hotkey_' + upper);
                logViolation(upper === 'S' ? 'SCREEN_CAPTURE_ATTEMPT' : 'DEVTOOLS_OPENED', { key: key });
                return false;
            }
        }
        window.addEventListener('keydown', onKeyDown, true);

        function seekToSavedPosition() {
            if (config.lastPositionSeconds && config.lastPositionSeconds > 0) {
                try {
                    if (!video.duration || config.lastPositionSeconds < video.duration - 1) {
                        video.currentTime = config.lastPositionSeconds;
                    }
                } catch (e) {}
            }
        }

        // 8. Optimized HLS.js Initialization + Direct Stream Resume
        if (config.hlsManifestUrl) {
            if (window.Hls && window.Hls.isSupported()) {
                hlsInstance = new window.Hls({
                    debug: false,
                    enableWorker: true,
                    lowLatencyMode: false,
                    capLevelToPlayerSize: true,
                    startLevel: -1,
                    maxBufferLength: 30,
                    maxMaxBufferLength: 60,
                    backBufferLength: 30
                });
                hlsInstance.loadSource(config.hlsManifestUrl);
                hlsInstance.attachMedia(video);
                hlsInstance.on(window.Hls.Events.MANIFEST_PARSED, function () {
                    seekToSavedPosition();
                    if (typeof config.onLevelsLoaded === 'function') {
                        config.onLevelsLoaded(hlsInstance.levels || [], hlsInstance);
                    }
                });
                hlsInstance.on(window.Hls.Events.LEVEL_SWITCHED, function (event, data) {
                    if (typeof config.onLevelSwitched === 'function' && hlsInstance && hlsInstance.levels) {
                        const lvl = hlsInstance.levels[data.level];
                        config.onLevelSwitched(data.level, lvl || null, hlsInstance.autoLevelEnabled);
                    }
                });
                hlsInstance.on(window.Hls.Events.ERROR, function (event, data) {
                    if (data.fatal) {
                        switch (data.type) {
                            case window.Hls.ErrorTypes.NETWORK_ERROR:
                                hlsInstance.startLoad();
                                break;
                            case window.Hls.ErrorTypes.MEDIA_ERROR:
                                hlsInstance.recoverMediaError();
                                break;
                            default:
                                hlsInstance.destroy();
                                break;
                        }
                    }
                });
            } else if (video.canPlayType('application/vnd.apple.mpegurl')) {
                video.src = config.hlsManifestUrl;
                video.addEventListener('loadedmetadata', seekToSavedPosition, { once: true });
            }
        } else {
            if (video.readyState >= 1) {
                seekToSavedPosition();
            } else {
                video.addEventListener('loadedmetadata', seekToSavedPosition, { once: true });
            }
        }

        // 9. Playback Watch Time & Position Heartbeat (Every 10s of active playback)
        function sendHeartbeat() {
            if (video.paused || video.ended || isTampered) return;

            const now = Date.now();
            const elapsedWallTime = (now - lastHeartbeatTime) / 1000.0;
            lastHeartbeatTime = now;

            const currentPos = video.currentTime || 0;
            const delta = Math.min(elapsedWallTime, 12.0);

            if (!config.heartbeatUrl) return;

            fetch(config.heartbeatUrl, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': config.csrfToken
                },
                body: JSON.stringify({
                    current_position: currentPos,
                    delta_watched: delta
                })
            })
            .then(function (r) { return r.json(); })
            .then(function (res) {
                if (res && res.is_completed) {
                    const badge = document.getElementById(config.completionBadgeId);
                    if (badge) {
                        badge.classList.remove('d-none');
                        badge.innerText = 'Completed ✓';
                    }
                    if (typeof config.onHeartbeatComplete === 'function') {
                        config.onHeartbeatComplete(res);
                    }
                }
            })
            .catch(function () {});
        }

        function onVideoPlay() {
            hidePrivacyCurtain();
            lastHeartbeatTime = Date.now();
        }
        video.addEventListener('play', onVideoPlay);

        if (config.heartbeatUrl) {
            heartbeatTimer = setInterval(sendHeartbeat, 10000);
        }

        return {
            getHlsInstance: function () {
                return hlsInstance;
            },
            destroy: function () {
                if (watermarkTimer) clearInterval(watermarkTimer);
                if (heartbeatTimer) clearInterval(heartbeatTimer);
                if (observer) observer.disconnect();
                document.removeEventListener('visibilitychange', onVisibilityChange);
                window.removeEventListener('blur', onWindowBlur);
                window.removeEventListener('focus', onWindowFocus);
                window.removeEventListener('keydown', onKeyDown, true);
                wrapper.removeEventListener('contextmenu', preventDefaultHandler);
                wrapper.removeEventListener('dragstart', preventDefaultHandler);
                wrapper.removeEventListener('selectstart', preventDefaultHandler);
                wrapper.removeEventListener('copy', preventDefaultHandler);
                video.removeEventListener('play', onVideoPlay);
                if (curtain) curtain.removeEventListener('click', onCurtainClick);
                if (hlsInstance) {
                    try { hlsInstance.destroy(); } catch (e) {}
                    hlsInstance = null;
                }
            }
        };
    };
})();
