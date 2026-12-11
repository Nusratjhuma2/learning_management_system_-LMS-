/* ===== COURSE DETAIL PAGE JS — Structured Modules, Protected Short Player, Dynamic Transcript & Progress ===== */
document.addEventListener('DOMContentLoaded', function () {
    'use strict';

    var config = window.COURSE_DETAIL_CONFIG || {};
    var csrfToken = config.csrfToken || '';
    var shortVideoLessons = config.shortVideoLessons || {};

    var playerWindow = document.getElementById('shortVideoWindow');
    var playerTitle = document.getElementById('shortVideoTitle');
    var playerModule = document.getElementById('shortVideoModule');
    var playerStage = document.getElementById('shortVideoStage');
    var playerFullLink = document.getElementById('shortVideoFullLink');
    var playerCompleteBtn = document.getElementById('shortVideoMarkCompleteBtn');
    var playerFloatBtn = document.getElementById('shortVideoFloatBtn');
    var playerCloseBtn = document.getElementById('shortVideoCloseBtn');
    var transcriptToggleBtn = document.getElementById('shortTranscriptToggleBtn');
    var transcriptPanel = document.getElementById('shortTranscriptPanel');
    var qualityBadge = document.getElementById('short-active-quality-badge');

    var activeSecurityController = null;
    var activePlayerController = null;
    var activeLessonId = null;

    function stopActiveMedia() {
        if (activeSecurityController && typeof activeSecurityController.destroy === 'function') {
            try { activeSecurityController.destroy(); } catch (e) {}
            activeSecurityController = null;
        }
        if (activePlayerController && typeof activePlayerController.destroy === 'function') {
            try { activePlayerController.destroy(); } catch (e) {}
            activePlayerController = null;
        }
        if (playerStage) {
            var existingVideo = playerStage.querySelector('video');
            if (existingVideo) {
                try { existingVideo.pause(); } catch (e) {}
            }
            playerStage.innerHTML = '';
        }
        document.querySelectorAll('.lecture-row.is-active-video').forEach(function (row) {
            row.classList.remove('is-active-video');
        });
    }

    function syncPlayerCompleteButton(isCompleted, markUrl, lessonId) {
        if (!playerCompleteBtn) return;
        if (!markUrl) {
            playerCompleteBtn.classList.add('d-none');
            return;
        }
        playerCompleteBtn.classList.remove('d-none');
        playerCompleteBtn.setAttribute('data-lesson-id', lessonId || '');
        playerCompleteBtn.setAttribute('data-mark-url', markUrl);
        if (isCompleted) {
            playerCompleteBtn.disabled = true;
            playerCompleteBtn.textContent = '✓ Completed';
            playerCompleteBtn.classList.remove('btn-dark');
            playerCompleteBtn.classList.add('btn-success');
        } else {
            playerCompleteBtn.disabled = false;
            playerCompleteBtn.textContent = 'Mark Complete ✓';
            playerCompleteBtn.classList.remove('btn-success');
            playerCompleteBtn.classList.add('btn-dark');
        }
    }

    function buildQualityOptionsHtml(qualities) {
        var html = '<option value="auto">Auto</option>';
        if (Array.isArray(qualities)) {
            qualities.forEach(function (q, idx) {
                var label = (q && q.label) ? q.label : (q && q.height ? (q.height + 'p') : String(q));
                html += '<option value="' + idx + '">' + label + '</option>';
            });
        }
        return html;
    }

    function openShortVideoWindow(triggerEl) {
        if (!playerWindow || !playerStage || !triggerEl) return;

        var videoKind = triggerEl.getAttribute('data-video-kind') || '';
        var videoSrc = triggerEl.getAttribute('data-video-src') || '';
        if (!videoSrc) return;

        var lessonId = triggerEl.getAttribute('data-lesson-id') || '';
        var title = triggerEl.getAttribute('data-lesson-title') || 'Course Lecture';
        var moduleTitle = triggerEl.getAttribute('data-module-title') || 'Curriculum';
        var detailUrl = triggerEl.getAttribute('data-detail-url') || '#';
        var markUrl = triggerEl.getAttribute('data-mark-url') || '';
        var heartbeatUrl = triggerEl.getAttribute('data-heartbeat-url') || '';
        var isCompleted = triggerEl.getAttribute('data-is-completed') === 'true';
        var lastPos = parseInt(triggerEl.getAttribute('data-last-position') || '0', 10) || 0;
        var lessonMeta = shortVideoLessons[String(lessonId)] || {};
        var cues = Array.isArray(lessonMeta.transcriptCues) ? lessonMeta.transcriptCues : [];
        var qualities = Array.isArray(lessonMeta.qualities) ? lessonMeta.qualities : [];

        stopActiveMedia();

        activeLessonId = lessonId;

        if (playerTitle) playerTitle.textContent = title;
        if (playerModule) playerModule.textContent = moduleTitle;
        if (playerFullLink) playerFullLink.setAttribute('href', detailUrl);
        syncPlayerCompleteButton(isCompleted, markUrl, lessonId);

        var row = triggerEl.closest('.lecture-row');
        if (row) row.classList.add('is-active-video');

        if (transcriptToggleBtn) {
            transcriptToggleBtn.classList.toggle('d-none', !cues.length);
            if (transcriptPanel) {
                if (cues.length && !playerWindow.classList.contains('is-floating')) {
                    transcriptPanel.classList.remove('d-none');
                    transcriptToggleBtn.classList.add('is-active');
                } else {
                    transcriptPanel.classList.add('d-none');
                    transcriptToggleBtn.classList.remove('is-active');
                }
            }
        }

        if (videoKind === 'embed') {
            var sep = videoSrc.indexOf('?') !== -1 ? '&' : '?';
            var embedSrc = videoSrc + sep + 'rel=0&modestbranding=1&enablejsapi=1&autoplay=1';

            var ratioWrap = document.createElement('div');
            ratioWrap.className = 'ratio ratio-16x9';

            var iframe = document.createElement('iframe');
            iframe.id = 'short-embed-player';
            iframe.src = embedSrc;
            iframe.setAttribute('data-base-embed-url', videoSrc);
            iframe.title = title;
            iframe.allow = 'accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share';
            iframe.referrerPolicy = 'strict-origin-when-cross-origin';
            iframe.allowFullscreen = true;
            iframe.className = 'border-0 w-100 h-100';

            ratioWrap.appendChild(iframe);
            playerStage.appendChild(ratioWrap);

            if (qualityBadge) qualityBadge.textContent = 'External Stream';
            if (window.LMSWebPlayer) {
                activePlayerController = window.LMSWebPlayer.init({
                    elements: {
                        shellId: 'shortVideoWindow',
                        videoId: 'short-video-player',
                        embedId: 'short-embed-player',
                        cueListId: 'short-transcript-cue-list',
                        cueCountId: 'short-transcript-cue-count',
                        searchInputId: 'short-transcript-search'
                    },
                    durationSeconds: lessonMeta.durationSeconds || 0,
                    transcriptDurationSeconds: lessonMeta.transcriptDurationSeconds || 0,
                    transcriptCues: cues,
                    enableKeyboardShortcuts: false
                });
            }
        } else {
            var qualityOptionsHtml = buildQualityOptionsHtml(qualities);
            playerStage.innerHTML =
                '<div id="short-player-container" class="short-player-container position-relative bg-black overflow-hidden select-none">' +
                    '<video id="short-video-player" class="w-100 d-block" playsinline preload="metadata" ' +
                           'controlsList="nodownload noplaybackrate noremoteplayback" disablePictureInPicture disableRemotePlayback></video>' +
                    '<div id="short-watermark" class="lms-watermark-overlay"></div>' +
                    '<div id="short-live-caption" class="lms-live-caption-bar d-none" aria-live="polite"></div>' +
                    '<div id="short-privacy-curtain" class="lms-privacy-curtain d-none">' +
                        '<h6 class="fw-bold mb-1">Protected Media Paused</h6>' +
                        '<p class="text-secondary small mb-2">Content hidden during screen capture or window switch.</p>' +
                        '<button type="button" id="short-btn-resume" class="btn btn-outline-light btn-sm px-3">Click to Resume &rarr;</button>' +
                    '</div>' +
                    '<div id="short-violation-overlay" class="lms-violation-overlay bg-danger text-white d-flex flex-column align-items-center justify-content-center text-center p-3 d-none">' +
                        '<h6 class="fw-bold mb-1">Security Policy Violation</h6>' +
                        '<p class="small mb-0">Tampering or capture detected. Stream locked.</p>' +
                    '</div>' +
                '</div>' +
                '<div class="lms-controls-dock px-2 py-2 text-white">' +
                    '<div id="short-seekbar-outer" class="lms-seekbar-outer position-relative w-100 mb-2" role="slider" aria-label="Video playback timeline" tabindex="0">' +
                        '<div id="short-seekbar-buffered" class="lms-seekbar-buffered"></div>' +
                        '<div id="short-seekbar-progress" class="lms-seekbar-progress"></div>' +
                        '<div id="short-cue-markers-layer" class="lms-cue-markers-layer"></div>' +
                    '</div>' +
                    '<div class="d-flex flex-wrap align-items-center justify-content-between gap-1">' +
                        '<div class="d-flex flex-wrap align-items-center gap-1">' +
                            '<button id="short-btn-play" type="button" class="btn btn-sm btn-light fw-semibold py-0 px-2">▶ Play</button>' +
                            '<button id="short-btn-rew" type="button" class="btn btn-sm btn-outline-light py-0 px-1">-10s</button>' +
                            '<button id="short-btn-fwd" type="button" class="btn btn-sm btn-outline-light py-0 px-1">+10s</button>' +
                            '<span id="short-time-display" class="small font-monospace text-light ms-1">00:00 / 00:00</span>' +
                            '<button id="short-btn-mute" type="button" class="btn btn-sm btn-outline-light py-0 px-1 ms-1">Mute</button>' +
                            '<input id="short-input-volume" type="range" min="0" max="1" step="0.05" value="1" class="form-range lms-volume-slider" aria-label="Volume">' +
                        '</div>' +
                        '<div class="d-flex flex-wrap align-items-center gap-1">' +
                            '<select id="short-select-quality" class="form-select form-select-sm w-auto bg-dark text-white border-secondary py-0" aria-label="Stream quality">' +
                                qualityOptionsHtml +
                            '</select>' +
                            '<select id="short-select-speed" class="form-select form-select-sm w-auto bg-dark text-white border-secondary py-0" aria-label="Playback speed">' +
                                '<option value="0.75">0.75x</option>' +
                                '<option value="1" selected>1x</option>' +
                                '<option value="1.25">1.25x</option>' +
                                '<option value="1.5">1.5x</option>' +
                                '<option value="2">2x</option>' +
                            '</select>' +
                            '<button id="short-btn-cc" type="button" class="btn btn-sm btn-outline-light py-0 px-1">CC</button>' +
                            '<button id="short-btn-fs" type="button" class="btn btn-sm btn-outline-light py-0 px-1">⛶</button>' +
                        '</div>' +
                    '</div>' +
                '</div>';

            var videoEl = document.getElementById('short-video-player');
            if (videoKind !== 'hls' && videoEl) {
                videoEl.src = videoSrc;
            }
            if (qualityBadge) {
                qualityBadge.textContent = videoKind === 'hls' ? 'Auto ABR' : 'Protected Stream';
            }

            if (window.LMSWebPlayer) {
                activePlayerController = window.LMSWebPlayer.init({
                    elements: {
                        shellId: 'shortVideoWindow',
                        videoId: 'short-video-player',
                        embedId: 'short-embed-player',
                        playBtnId: 'short-btn-play',
                        rewBtnId: 'short-btn-rew',
                        fwdBtnId: 'short-btn-fwd',
                        muteBtnId: 'short-btn-mute',
                        volumeSliderId: 'short-input-volume',
                        speedSelectId: 'short-select-speed',
                        qualitySelectId: 'short-select-quality',
                        ccBtnId: 'short-btn-cc',
                        fsBtnId: 'short-btn-fs',
                        seekWrapId: 'short-seekbar-outer',
                        bufferedId: 'short-seekbar-buffered',
                        progressId: 'short-seekbar-progress',
                        markersLayerId: 'short-cue-markers-layer',
                        timeDisplayId: 'short-time-display',
                        liveCaptionId: 'short-live-caption',
                        qualityStatusId: 'short-active-quality-badge',
                        cueListId: 'short-transcript-cue-list',
                        cueCountId: 'short-transcript-cue-count',
                        searchInputId: 'short-transcript-search'
                    },
                    durationSeconds: lessonMeta.durationSeconds || 0,
                    transcriptDurationSeconds: lessonMeta.transcriptDurationSeconds || 0,
                    transcriptCues: cues,
                    enableKeyboardShortcuts: true
                });
            }

            if (window.LMSVideoSecurity) {
                activeSecurityController = window.LMSVideoSecurity({
                    wrapperId: 'short-player-container',
                    videoId: 'short-video-player',
                    watermarkId: 'short-watermark',
                    curtainId: 'short-privacy-curtain',
                    violationOverlayId: 'short-violation-overlay',
                    hlsManifestUrl: videoKind === 'hls' ? videoSrc : '',
                    heartbeatUrl: heartbeatUrl,
                    securityLogUrl: config.securityLogUrl || '',
                    csrfToken: csrfToken,
                    lessonId: lessonId,
                    durationSeconds: lessonMeta.transcriptDurationSeconds || lessonMeta.durationSeconds || 0,
                    lastPositionSeconds: lastPos,
                    watermarkText: config.watermarkText || '',
                    onLevelsLoaded: function (levels, hlsInstance) {
                        if (activePlayerController && activePlayerController.attachHlsLevels) {
                            activePlayerController.attachHlsLevels(levels, hlsInstance);
                        }
                    },
                    onLevelSwitched: function (lvlIdx, lvlObj, isAuto) {
                        if (activePlayerController && activePlayerController.updateActiveQuality) {
                            activePlayerController.updateActiveQuality(lvlObj, isAuto);
                        }
                    },
                    onHeartbeatComplete: function (data) {
                        applyCompletionResponse(lessonId, data);
                    }
                });
            }

            if (videoEl) {
                videoEl.play().catch(function () {});
            }
        }

        playerWindow.classList.remove('d-none');
        if (!playerWindow.classList.contains('is-floating')) {
            playerWindow.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        }
    }

    function applyCompletionResponse(lessonId, data) {
        if (!lessonId) return;

        document.querySelectorAll('[data-play-lesson][data-lesson-id="' + lessonId + '"]').forEach(function (btn) {
            btn.setAttribute('data-is-completed', 'true');
        });
        document.querySelectorAll('.btn-mark-lesson-complete[data-lesson-id="' + lessonId + '"]').forEach(function (btn) {
            btn.disabled = true;
            btn.textContent = '✓ Completed';
            btn.classList.remove('btn-outline-dark');
            btn.classList.add('btn-success');
        });

        var statusBadge = document.getElementById('lesson-status-' + lessonId);
        if (statusBadge) {
            statusBadge.textContent = '✓ Completed';
            statusBadge.className = 'badge bg-success text-white';
        }

        if (activeLessonId && String(activeLessonId) === String(lessonId)) {
            syncPlayerCompleteButton(true, playerCompleteBtn ? playerCompleteBtn.getAttribute('data-mark-url') : '', lessonId);
        }

        if (data && typeof data.overall_progress_percent !== 'undefined') {
            var overallText = document.getElementById('overallCurriculumProgressText');
            var overallBar = document.getElementById('overallCurriculumProgressBar');
            if (overallText) {
                overallText.textContent = data.overall_progress_percent + '% (' + data.completed_items + '/' + data.total_items + ')';
            }
            if (overallBar) {
                overallBar.style.width = data.overall_progress_percent + '%';
            }
        }

        if (data && data.module_id) {
            var modCard = document.querySelector('.module-card[data-module-id="' + data.module_id + '"]');
            var modText = document.getElementById('module-progress-text-' + data.module_id);
            var modBar = document.getElementById('module-progress-bar-' + data.module_id);
            var modBadge = document.getElementById('module-status-badge-' + data.module_id);
            if (modText) {
                modText.textContent = data.module_completed_count + '/' + data.module_total_count + ' (' + data.module_progress_percent + '%)';
            }
            if (modBar) {
                modBar.style.width = data.module_progress_percent + '%';
            }
            if (data.module_completed) {
                if (modCard) modCard.classList.add('is-completed');
                if (modBadge) {
                    modBadge.textContent = '✓ Completed';
                    modBadge.className = 'badge bg-success text-white';
                }
            }
        }

        if (data && data.module_completed && data.unlocked_next_module) {
            var unlockAlert = document.getElementById('curriculumUnlockAlert');
            if (unlockAlert) {
                unlockAlert.textContent = '🎉 Module completed! "' + data.unlocked_next_module.title + '" is now unlocked.';
                unlockAlert.classList.remove('d-none');
            }
            setTimeout(function () {
                window.location.reload();
            }, 900);
        }
    }

    function markLessonCompleted(lessonId, markUrl, triggerBtn) {
        if (!markUrl) return;
        if (triggerBtn) triggerBtn.disabled = true;

        fetch(markUrl, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': csrfToken
            }
        })
        .then(function (res) {
            if (!res.ok) throw new Error('Unable to mark completed');
            return res.json();
        })
        .then(function (data) {
            if (data.status === 'ok') {
                applyCompletionResponse(lessonId, data);
            }
        })
        .catch(function () {
            if (triggerBtn) triggerBtn.disabled = false;
        });
    }

    document.addEventListener('click', function (e) {
        var playBtn = e.target.closest('[data-play-lesson]');
        if (playBtn) {
            e.preventDefault();
            openShortVideoWindow(playBtn);
            return;
        }

        var completeBtn = e.target.closest('.btn-mark-lesson-complete');
        if (completeBtn) {
            e.preventDefault();
            var lessonId = completeBtn.getAttribute('data-lesson-id');
            var markUrl = completeBtn.getAttribute('data-mark-url');
            markLessonCompleted(lessonId, markUrl, completeBtn);
        }
    });

    if (playerCompleteBtn) {
        playerCompleteBtn.addEventListener('click', function () {
            var lessonId = playerCompleteBtn.getAttribute('data-lesson-id');
            var markUrl = playerCompleteBtn.getAttribute('data-mark-url');
            markLessonCompleted(lessonId, markUrl, playerCompleteBtn);
        });
    }

    if (transcriptToggleBtn && transcriptPanel) {
        transcriptToggleBtn.addEventListener('click', function () {
            var hidden = transcriptPanel.classList.toggle('d-none');
            transcriptToggleBtn.classList.toggle('is-active', !hidden);
        });
    }

    if (playerFloatBtn && playerWindow) {
        playerFloatBtn.addEventListener('click', function () {
            var isFloating = playerWindow.classList.toggle('is-floating');
            playerFloatBtn.textContent = isFloating ? 'Dock Inline' : 'Mini Float';
            if (isFloating && transcriptPanel) {
                transcriptPanel.classList.add('d-none');
                if (transcriptToggleBtn) transcriptToggleBtn.classList.remove('is-active');
            }
        });
    }

    if (playerCloseBtn && playerWindow) {
        playerCloseBtn.addEventListener('click', function () {
            stopActiveMedia();
            playerWindow.classList.remove('is-floating');
            if (playerFloatBtn) playerFloatBtn.textContent = 'Mini Float';
            playerWindow.classList.add('d-none');
        });
    }
});
