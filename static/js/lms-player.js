/* ===== CUSTOM STRUCTURED LMS WEB PLAYER & DYNAMIC TRANSCRIPT SYNC ENGINE ===== */
(function () {
    'use strict';

    function formatClock(seconds) {
        var total = Math.max(Math.floor(seconds || 0), 0);
        var h = Math.floor(total / 3600);
        var m = Math.floor((total % 3600) / 60);
        var s = total % 60;
        var pad = function (n) { return n < 10 ? '0' + n : String(n); };
        return h > 0 ? (h + ':' + pad(m) + ':' + pad(s)) : (pad(m) + ':' + pad(s));
    }

    window.LMSWebPlayer = {
        init: function (config) {
            config = config || {};
            var ids = Object.assign({
                shellId: 'lms-player-shell',
                videoId: 'lms-video-player',
                embedId: 'lms-embed-player',
                playBtnId: 'btn-player-play',
                rewBtnId: 'btn-player-rew',
                fwdBtnId: 'btn-player-fwd',
                muteBtnId: 'btn-player-mute',
                volumeSliderId: 'input-player-volume',
                speedSelectId: 'select-player-speed',
                qualitySelectId: 'select-player-quality',
                ccBtnId: 'btn-player-cc',
                theaterBtnId: 'btn-player-theater',
                fsBtnId: 'btn-player-fullscreen',
                seekWrapId: 'lms-seekbar-outer',
                bufferedId: 'lms-seekbar-buffered',
                progressId: 'lms-seekbar-progress',
                markersLayerId: 'lms-cue-markers-layer',
                timeDisplayId: 'player-time-display',
                liveCaptionId: 'lms-live-caption',
                qualityStatusId: 'player-active-quality-badge',
                cueListId: 'transcript-cue-list',
                cueCountId: 'transcript-cue-count',
                spanBadgeId: 'transcript-span-badge',
                syncToggleId: 'chk-transcript-sync',
                searchInputId: 'input-transcript-search',
                fsTranscriptBtnId: 'btn-player-fs-transcript',
                fsTranscriptOverlayId: 'lms-fullscreen-transcript-overlay',
                fsTranscriptListId: 'lms-fullscreen-transcript-list',
                fsTranscriptCloseId: 'btn-close-fs-transcript',
                fsOpacityInputId: 'input-fs-transcript-opacity',
                fsOpacityLabelId: 'fs-transcript-opacity-label',
                dockOpacityInputId: 'input-overlay-opacity',
                dockOpacityLabelId: 'overlay-opacity-label'
            }, config.elements || {});

            var shell = document.getElementById(ids.shellId);
            var video = document.getElementById(ids.videoId);
            var embedFrame = document.getElementById(ids.embedId);

            var playBtn = document.getElementById(ids.playBtnId);
            var rewBtn = document.getElementById(ids.rewBtnId);
            var fwdBtn = document.getElementById(ids.fwdBtnId);
            var muteBtn = document.getElementById(ids.muteBtnId);
            var volumeSlider = document.getElementById(ids.volumeSliderId);
            var speedSelect = document.getElementById(ids.speedSelectId);
            var qualitySelect = document.getElementById(ids.qualitySelectId);
            var ccBtn = document.getElementById(ids.ccBtnId);
            var theaterBtn = document.getElementById(ids.theaterBtnId);
            var fsBtn = document.getElementById(ids.fsBtnId);

            var seekWrap = document.getElementById(ids.seekWrapId);
            var bufferedEl = document.getElementById(ids.bufferedId);
            var progressEl = document.getElementById(ids.progressId);
            var markersLayer = document.getElementById(ids.markersLayerId);
            var timeDisplay = document.getElementById(ids.timeDisplayId);
            var liveCaptionEl = document.getElementById(ids.liveCaptionId);
            var qualityStatusEl = document.getElementById(ids.qualityStatusId);

            var cueListEl = document.getElementById(ids.cueListId);
            var cueCountEl = document.getElementById(ids.cueCountId);
            var spanBadgeEl = document.getElementById(ids.spanBadgeId);
            var syncToggle = document.getElementById(ids.syncToggleId);
            var searchInput = document.getElementById(ids.searchInputId);
            var fsTranscriptBtn = document.getElementById(ids.fsTranscriptBtnId);
            var fsTranscriptOverlay = document.getElementById(ids.fsTranscriptOverlayId);
            var fsTranscriptListEl = document.getElementById(ids.fsTranscriptListId);
            var fsTranscriptCloseBtn = document.getElementById(ids.fsTranscriptCloseId);
            var fsOpacityInput = document.getElementById(ids.fsOpacityInputId);
            var fsOpacityLabel = document.getElementById(ids.fsOpacityLabelId);
            var dockOpacityInput = document.getElementById(ids.dockOpacityInputId);
            var dockOpacityLabel = document.getElementById(ids.dockOpacityLabelId);

            var cues = Array.isArray(config.transcriptCues) ? config.transcriptCues : [];
            var transcriptDuration = Number(config.transcriptDurationSeconds || 0);
            var hlsController = null;
            var ccEnabled = true;
            var activeCueId = null;
            var isScrubbing = false;
            var searchTerm = '';

            function isSyncEnabled() {
                if (!syncToggle) return transcriptDuration > 0;
                return syncToggle.checked && transcriptDuration > 0;
            }

            function getEffectiveDuration() {
                var rawDur = (video && video.duration && isFinite(video.duration))
                    ? video.duration
                    : Number(config.durationSeconds || 0);
                if (isSyncEnabled()) {
                    if (rawDur > 0) {
                        return Math.min(rawDur, transcriptDuration);
                    }
                    return transcriptDuration;
                }
                return rawDur || transcriptDuration || 0;
            }

            function renderSeekbarMarkers() {
                if (!markersLayer) return;
                markersLayer.innerHTML = '';
            }

            function getFilteredCues() {
                if (!searchTerm) return cues;
                var q = searchTerm.toLowerCase();
                return cues.filter(function (c) {
                    return (c.text || '').toLowerCase().indexOf(q) !== -1;
                });
            }

            function renderTranscriptList() {
                var visibleCues = getFilteredCues();
                if (cueCountEl) {
                    cueCountEl.textContent = cues.length + ' line' + (cues.length === 1 ? '' : 's');
                }
                if (spanBadgeEl) {
                    if (transcriptDuration > 0) {
                        spanBadgeEl.textContent = 'Transcript Span: 00:00 – ' + formatClock(transcriptDuration);
                        spanBadgeEl.classList.remove('d-none');
                    } else {
                        spanBadgeEl.classList.add('d-none');
                    }
                }
                if (!cueListEl) {
                    renderSeekbarMarkers();
                    return;
                }
                cueListEl.innerHTML = '';

                if (!visibleCues.length) {
                    var emptyP = document.createElement('div');
                    emptyP.className = 'p-3 text-center text-muted small';
                    emptyP.id = 'no-transcript-cues';
                    emptyP.textContent = cues.length
                        ? 'No transcript lines match your search.'
                        : 'No timed transcript lines generated yet.';
                    cueListEl.appendChild(emptyP);
                    renderSeekbarMarkers();
                    return;
                }

                visibleCues.forEach(function (cue) {
                    var row = document.createElement('button');
                    row.type = 'button';
                    row.className = 'transcript-cue-item w-100 text-start border-0 rounded-2 px-3 py-2 d-flex align-items-start';
                    row.setAttribute('data-cue-id', String(cue.id || cue.order));
                    row.setAttribute('data-start', String(cue.start));
                    row.setAttribute('data-end', String(cue.end));

                    var textWrap = document.createElement('span');
                    textWrap.className = 'flex-grow-1 small text-dark';
                    textWrap.textContent = cue.text;

                    row.appendChild(textWrap);
                    cueListEl.appendChild(row);
                });

                renderSeekbarMarkers();
                renderFullscreenTranscriptList();
                if (video) {
                    highlightCueAtTime(video.currentTime || 0);
                }
            }

            function renderFullscreenTranscriptList() {
                if (!fsTranscriptListEl) return;
                fsTranscriptListEl.innerHTML = '';
                if (!cues.length) {
                    var emptyFs = document.createElement('div');
                    emptyFs.className = 'p-3 text-center small text-white-50';
                    emptyFs.textContent = 'No timed transcript lines yet.';
                    fsTranscriptListEl.appendChild(emptyFs);
                    return;
                }
                cues.forEach(function (cue) {
                    var row = document.createElement('button');
                    row.type = 'button';
                    row.className = 'lms-fs-cue-item w-100 text-start border-0 rounded-2 px-2 py-1 d-flex align-items-start';
                    row.setAttribute('data-cue-id', String(cue.id || cue.order));
                    row.setAttribute('data-start', String(cue.start));
                    row.setAttribute('data-end', String(cue.end));

                    var txt = document.createElement('span');
                    txt.className = 'small';
                    txt.textContent = cue.text;

                    row.appendChild(txt);
                    fsTranscriptListEl.appendChild(row);
                });
            }

            function syncCueListHighlight(containerEl, selector, newId) {
                if (!containerEl) return;
                containerEl.querySelectorAll(selector).forEach(function (el) {
                    if (newId && el.getAttribute('data-cue-id') === newId) {
                        el.classList.add('is-active');
                        var containerTop = containerEl.scrollTop;
                        var containerBottom = containerTop + containerEl.clientHeight;
                        var elTop = el.offsetTop - containerEl.offsetTop;
                        var elBottom = elTop + el.offsetHeight;
                        if (elTop < containerTop || elBottom > containerBottom) {
                            containerEl.scrollTo({
                                top: Math.max(0, elTop - containerEl.clientHeight / 3),
                                behavior: 'smooth'
                            });
                        }
                    } else {
                        el.classList.remove('is-active');
                    }
                });
            }

            function highlightCueAtTime(currentSec) {
                var matched = null;
                for (var i = 0; i < cues.length; i++) {
                    var c = cues[i];
                    if (currentSec >= Number(c.start) && currentSec <= Number(c.end)) {
                        matched = c;
                        break;
                    }
                }

                var newId = matched ? String(matched.id || matched.order) : null;
                if (newId !== activeCueId) {
                    activeCueId = newId;
                    syncCueListHighlight(cueListEl, '.transcript-cue-item', newId);
                    syncCueListHighlight(fsTranscriptListEl, '.lms-fs-cue-item', newId);
                }

                if (liveCaptionEl) {
                    if (ccEnabled && matched && matched.text) {
                        liveCaptionEl.textContent = matched.text;
                        liveCaptionEl.classList.remove('d-none');
                    } else {
                        liveCaptionEl.classList.add('d-none');
                    }
                }
            }

            function seekAndPlay(startSeconds) {
                var target = Math.max(Number(startSeconds || 0), 0);

                if (video) {
                    var effDur = getEffectiveDuration();
                    if (effDur > 0 && isSyncEnabled() && target >= effDur) {
                        target = Math.max(0, effDur - 0.5);
                    }
                    video.currentTime = target;
                    video.play().catch(function () {});
                    highlightCueAtTime(target);
                    return;
                }

                if (embedFrame) {
                    var src = embedFrame.getAttribute('src') || '';
                    if (src.indexOf('youtube.com/embed') !== -1 && embedFrame.contentWindow) {
                        embedFrame.contentWindow.postMessage(JSON.stringify({
                            event: 'command',
                            func: 'seekTo',
                            args: [target, true]
                        }), '*');
                        embedFrame.contentWindow.postMessage(JSON.stringify({
                            event: 'command',
                            func: 'playVideo',
                            args: []
                        }), '*');
                        highlightCueAtTime(target);
                    } else {
                        var base = embedFrame.getAttribute('data-base-embed-url') || src.split('?')[0];
                        var sep = base.indexOf('?') !== -1 ? '&' : '?';
                        embedFrame.setAttribute('src', base + sep + 'start=' + Math.floor(target) + '&autoplay=1&rel=0&modestbranding=1');
                        highlightCueAtTime(target);
                    }
                }
            }

            function onCueListClick(e) {
                var item = e.target.closest('.transcript-cue-item, .lms-fs-cue-item');
                if (!item) return;
                var start = parseFloat(item.getAttribute('data-start') || '0');
                seekAndPlay(start);
            }

            function onCueListKeydown(e) {
                if (e.key === 'Enter' || e.key === ' ') {
                    var item = e.target.closest('.transcript-cue-item, .lms-fs-cue-item');
                    if (!item) return;
                    e.preventDefault();
                    var start = parseFloat(item.getAttribute('data-start') || '0');
                    seekAndPlay(start);
                }
            }

            if (cueListEl) {
                cueListEl.addEventListener('click', onCueListClick);
                cueListEl.addEventListener('keydown', onCueListKeydown);
            }

            if (fsTranscriptListEl) {
                fsTranscriptListEl.addEventListener('click', onCueListClick);
                fsTranscriptListEl.addEventListener('keydown', onCueListKeydown);
            }

            function setFullscreenTranscriptOpen(open) {
                if (!fsTranscriptOverlay) return;
                fsTranscriptOverlay.classList.toggle('is-open', open);
                if (fsTranscriptBtn) {
                    fsTranscriptBtn.classList.toggle('is-active', open);
                }
            }

            if (fsTranscriptBtn && fsTranscriptOverlay) {
                fsTranscriptBtn.addEventListener('click', function () {
                    var nextOpen = !fsTranscriptOverlay.classList.contains('is-open');
                    setFullscreenTranscriptOpen(nextOpen);
                    if (nextOpen && shell && !document.fullscreenElement && shell.requestFullscreen) {
                        shell.requestFullscreen().catch(function () {});
                    }
                });
            }

            if (fsTranscriptCloseBtn) {
                fsTranscriptCloseBtn.addEventListener('click', function () {
                    setFullscreenTranscriptOpen(false);
                });
            }

            // Manageable Transparency Strength (0% Full Transparent -> 100% Full Solid)
            var OVERLAY_OPACITY_KEY = 'lms_transcript_overlay_opacity';

            function applyOverlayOpacity(rawPercent) {
                var pct = Math.min(100, Math.max(0, Math.round(Number(rawPercent))));
                if (isNaN(pct)) pct = 55;
                var alpha = pct / 100;

                if (fsOpacityInput && String(fsOpacityInput.value) !== String(pct)) {
                    fsOpacityInput.value = String(pct);
                }
                if (dockOpacityInput && String(dockOpacityInput.value) !== String(pct)) {
                    dockOpacityInput.value = String(pct);
                }
                if (fsOpacityLabel) {
                    fsOpacityLabel.textContent = pct === 0 ? '0% Clear' : (pct === 100 ? '100% Solid' : pct + '%');
                }
                if (dockOpacityLabel) {
                    dockOpacityLabel.textContent = pct + '%';
                }

                if (fsTranscriptOverlay) {
                    var fsHeader = fsTranscriptOverlay.querySelector('.lms-fs-transcript-header');
                    if (pct === 0) {
                        fsTranscriptOverlay.classList.add('is-fully-transparent');
                        fsTranscriptOverlay.style.backgroundColor = 'rgba(15, 23, 42, 0)';
                        fsTranscriptOverlay.style.borderColor = 'transparent';
                        fsTranscriptOverlay.style.boxShadow = 'none';
                        fsTranscriptOverlay.style.backdropFilter = 'none';
                        fsTranscriptOverlay.style.webkitBackdropFilter = 'none';
                        if (fsHeader) {
                            fsHeader.style.backgroundColor = 'rgba(15, 23, 42, 0.25)';
                            fsHeader.style.borderBottomColor = 'rgba(255, 255, 255, 0.12)';
                        }
                    } else if (pct === 100) {
                        fsTranscriptOverlay.classList.remove('is-fully-transparent');
                        fsTranscriptOverlay.style.backgroundColor = 'rgba(15, 23, 42, 1)';
                        fsTranscriptOverlay.style.borderColor = 'rgba(255, 255, 255, 0.22)';
                        fsTranscriptOverlay.style.boxShadow = '0 12px 32px rgba(0, 0, 0, 0.45)';
                        fsTranscriptOverlay.style.backdropFilter = 'none';
                        fsTranscriptOverlay.style.webkitBackdropFilter = 'none';
                        if (fsHeader) {
                            fsHeader.style.backgroundColor = 'rgba(15, 23, 42, 1)';
                            fsHeader.style.borderBottomColor = 'rgba(255, 255, 255, 0.16)';
                        }
                    } else {
                        fsTranscriptOverlay.classList.remove('is-fully-transparent');
                        fsTranscriptOverlay.style.backgroundColor = 'rgba(15, 23, 42, ' + alpha.toFixed(2) + ')';
                        fsTranscriptOverlay.style.borderColor = 'rgba(255, 255, 255, ' + Math.min(0.24, alpha * 0.35).toFixed(2) + ')';
                        fsTranscriptOverlay.style.boxShadow = '0 12px 32px rgba(0, 0, 0, 0.35)';
                        fsTranscriptOverlay.style.backdropFilter = 'blur(8px)';
                        fsTranscriptOverlay.style.webkitBackdropFilter = 'blur(8px)';
                        if (fsHeader) {
                            fsHeader.style.backgroundColor = 'rgba(15, 23, 42, ' + Math.min(1, alpha + 0.1).toFixed(2) + ')';
                            fsHeader.style.borderBottomColor = 'rgba(255, 255, 255, 0.14)';
                        }
                    }
                    fsTranscriptOverlay.querySelectorAll('.lms-opacity-preset').forEach(function (btn) {
                        var presetVal = parseInt(btn.getAttribute('data-opacity-preset') || '-1', 10);
                        btn.classList.toggle('active', presetVal === pct);
                    });
                }

                if (liveCaptionEl) {
                    if (pct === 0) {
                        liveCaptionEl.classList.add('is-fully-transparent');
                        liveCaptionEl.style.backgroundColor = 'rgba(15, 23, 42, 0)';
                        liveCaptionEl.style.borderColor = 'transparent';
                        liveCaptionEl.style.backdropFilter = 'none';
                        liveCaptionEl.style.webkitBackdropFilter = 'none';
                    } else if (pct === 100) {
                        liveCaptionEl.classList.remove('is-fully-transparent');
                        liveCaptionEl.style.backgroundColor = 'rgba(15, 23, 42, 1)';
                        liveCaptionEl.style.borderColor = 'rgba(255, 255, 255, 0.22)';
                        liveCaptionEl.style.backdropFilter = 'none';
                        liveCaptionEl.style.webkitBackdropFilter = 'none';
                    } else {
                        liveCaptionEl.classList.remove('is-fully-transparent');
                        liveCaptionEl.style.backgroundColor = 'rgba(15, 23, 42, ' + Math.min(0.95, alpha + 0.15).toFixed(2) + ')';
                        liveCaptionEl.style.borderColor = 'rgba(255, 255, 255, 0.16)';
                        liveCaptionEl.style.backdropFilter = 'blur(4px)';
                        liveCaptionEl.style.webkitBackdropFilter = 'blur(4px)';
                    }
                }

                try {
                    window.localStorage.setItem(OVERLAY_OPACITY_KEY, String(pct));
                } catch (e) {}
            }

            if (fsOpacityInput) {
                fsOpacityInput.addEventListener('input', function () {
                    applyOverlayOpacity(this.value);
                });
            }
            if (dockOpacityInput) {
                dockOpacityInput.addEventListener('input', function () {
                    applyOverlayOpacity(this.value);
                });
            }
            if (fsTranscriptOverlay) {
                fsTranscriptOverlay.querySelectorAll('.lms-opacity-preset').forEach(function (btn) {
                    btn.addEventListener('click', function () {
                        applyOverlayOpacity(this.getAttribute('data-opacity-preset'));
                    });
                });
            }

            var savedOpacity = 55;
            try {
                var storedVal = window.localStorage.getItem(OVERLAY_OPACITY_KEY);
                if (storedVal !== null && storedVal !== '') {
                    savedOpacity = parseInt(storedVal, 10);
                }
            } catch (e) {}
            applyOverlayOpacity(savedOpacity);

            if (searchInput) {
                searchInput.addEventListener('input', function () {
                    searchTerm = (this.value || '').trim();
                    renderTranscriptList();
                });
            }

            if (syncToggle) {
                syncToggle.addEventListener('change', function () {
                    renderSeekbarMarkers();
                    if (video) updatePlayerTimeline();
                });
            }

            function updatePlayerTimeline() {
                if (!video) return;
                var effDur = getEffectiveDuration();
                var cur = video.currentTime || 0;

                if (isSyncEnabled() && transcriptDuration > 0 && cur >= transcriptDuration) {
                    video.pause();
                    video.currentTime = transcriptDuration;
                    cur = transcriptDuration;
                }

                if (progressEl && effDur > 0) {
                    progressEl.style.width = Math.min(100, (cur / effDur) * 100) + '%';
                }
                if (timeDisplay) {
                    timeDisplay.textContent = formatClock(cur) + ' / ' + formatClock(effDur);
                }
                highlightCueAtTime(cur);
            }

            function updatePlayButtonIcon() {
                if (!playBtn || !video) return;
                playBtn.textContent = video.paused ? '▶ Play' : '❚❚ Pause';
            }

            function togglePlayPause() {
                if (!video) return;
                if (video.paused) {
                    video.play().catch(function () {});
                } else {
                    video.pause();
                }
            }

            function seekByPointer(clientX) {
                if (!seekWrap || !video) return;
                var rect = seekWrap.getBoundingClientRect();
                if (!rect.width) return;
                var ratio = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
                var effDur = getEffectiveDuration();
                if (effDur > 0) {
                    video.currentTime = ratio * effDur;
                    updatePlayerTimeline();
                }
            }

            function onPlayerKeydown(e) {
                if (!video || !shell) return;
                var tag = (e.target && e.target.tagName) ? e.target.tagName.toUpperCase() : '';
                if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || e.target.isContentEditable) {
                    return;
                }
                // Only capture keyboard shortcuts when shell is visible and in DOM
                if (!document.body.contains(shell) || shell.classList.contains('d-none')) return;

                var k = (e.key || '').toLowerCase();
                if (k === ' ' || k === 'k') {
                    e.preventDefault();
                    togglePlayPause();
                } else if (e.key === 'ArrowLeft') {
                    e.preventDefault();
                    video.currentTime = Math.max(0, (video.currentTime || 0) - 5);
                } else if (e.key === 'ArrowRight') {
                    e.preventDefault();
                    var effDur = getEffectiveDuration();
                    var nxt = (video.currentTime || 0) + 5;
                    video.currentTime = effDur > 0 ? Math.min(effDur, nxt) : nxt;
                } else if (k === 'm') {
                    e.preventDefault();
                    if (muteBtn) muteBtn.click();
                } else if (k === 'f') {
                    e.preventDefault();
                    if (fsBtn) fsBtn.click();
                } else if (k === 'c') {
                    e.preventDefault();
                    if (ccBtn) ccBtn.click();
                }
            }

            if (video) {
                video.addEventListener('loadedmetadata', function () {
                    renderSeekbarMarkers();
                    updatePlayerTimeline();
                });
                video.addEventListener('timeupdate', updatePlayerTimeline);
                video.addEventListener('play', updatePlayButtonIcon);
                video.addEventListener('pause', updatePlayButtonIcon);
                video.addEventListener('progress', function () {
                    if (!bufferedEl || !video.buffered || video.buffered.length === 0) return;
                    var effDur = getEffectiveDuration();
                    if (effDur > 0) {
                        var bufEnd = video.buffered.end(video.buffered.length - 1);
                        bufferedEl.style.width = Math.min(100, (bufEnd / effDur) * 100) + '%';
                    }
                });
                video.addEventListener('click', togglePlayPause);

                if (playBtn) {
                    playBtn.addEventListener('click', togglePlayPause);
                }

                if (rewBtn) {
                    rewBtn.addEventListener('click', function () {
                        video.currentTime = Math.max(0, (video.currentTime || 0) - 10);
                    });
                }

                if (fwdBtn) {
                    fwdBtn.addEventListener('click', function () {
                        var effDur = getEffectiveDuration();
                        var next = (video.currentTime || 0) + 10;
                        video.currentTime = effDur > 0 ? Math.min(effDur, next) : next;
                    });
                }

                if (muteBtn) {
                    muteBtn.addEventListener('click', function () {
                        video.muted = !video.muted;
                        muteBtn.textContent = video.muted ? 'Unmute' : 'Mute';
                    });
                }

                if (volumeSlider) {
                    volumeSlider.addEventListener('input', function () {
                        video.volume = parseFloat(this.value);
                        video.muted = video.volume === 0;
                        if (muteBtn) muteBtn.textContent = video.muted ? 'Unmute' : 'Mute';
                    });
                }

                if (speedSelect) {
                    speedSelect.addEventListener('change', function () {
                        video.playbackRate = parseFloat(this.value) || 1;
                    });
                }

                if (seekWrap) {
                    seekWrap.addEventListener('mousedown', function (e) {
                        isScrubbing = true;
                        seekByPointer(e.clientX);
                    });
                    window.addEventListener('mousemove', function (e) {
                        if (isScrubbing) seekByPointer(e.clientX);
                    });
                    window.addEventListener('mouseup', function () {
                        isScrubbing = false;
                    });
                    seekWrap.addEventListener('click', function (e) {
                        seekByPointer(e.clientX);
                    });
                }

                if (ccBtn) {
                    ccBtn.classList.add('is-active');
                    ccBtn.addEventListener('click', function () {
                        ccEnabled = !ccEnabled;
                        ccBtn.classList.toggle('is-active', ccEnabled);
                        if (!ccEnabled && liveCaptionEl) {
                            liveCaptionEl.classList.add('d-none');
                        } else if (video) {
                            highlightCueAtTime(video.currentTime || 0);
                        }
                    });
                }

                if (theaterBtn && shell) {
                    theaterBtn.addEventListener('click', function () {
                        var active = shell.classList.toggle('is-theater');
                        theaterBtn.classList.toggle('is-active', active);
                    });
                }

                if (fsBtn && shell) {
                    fsBtn.addEventListener('click', function () {
                        if (document.fullscreenElement) {
                            document.exitFullscreen().catch(function () {});
                        } else if (shell.requestFullscreen) {
                            shell.requestFullscreen().catch(function () {});
                        }
                    });
                }

                if (qualitySelect) {
                    qualitySelect.addEventListener('change', function () {
                        var val = this.value;
                        var opt = this.options[this.selectedIndex];
                        var label = opt ? opt.textContent.trim() : 'Auto';
                        if (hlsController) {
                            if (val === 'auto' || val === '-1') {
                                hlsController.currentLevel = -1;
                                if (qualityStatusEl) qualityStatusEl.textContent = 'Auto ABR';
                            } else {
                                var levelIndex = parseInt(val, 10);
                                if (!isNaN(levelIndex)) {
                                    hlsController.currentLevel = levelIndex;
                                    if (qualityStatusEl) {
                                        qualityStatusEl.textContent = 'Quality: ' + label;
                                    }
                                }
                            }
                        } else if (qualityStatusEl) {
                            qualityStatusEl.textContent = (val === 'auto' || val === '-1')
                                ? 'Protected Stream'
                                : ('Quality: ' + label);
                        }
                    });
                }

                if (config.enableKeyboardShortcuts !== false) {
                    document.addEventListener('keydown', onPlayerKeydown);
                }
            }

            renderTranscriptList();
            if (video) {
                updatePlayButtonIcon();
                updatePlayerTimeline();
            }

            return {
                attachHlsLevels: function (levels, hlsInstance) {
                    hlsController = hlsInstance;
                    if (!qualitySelect || !levels || !levels.length) return;
                    qualitySelect.innerHTML = '';
                    var autoOpt = document.createElement('option');
                    autoOpt.value = 'auto';
                    autoOpt.textContent = 'Auto (ABR)';
                    qualitySelect.appendChild(autoOpt);

                    levels.forEach(function (lvl, idx) {
                        var opt = document.createElement('option');
                        opt.value = String(idx);
                        var label = (lvl.attrs && lvl.attrs.NAME) ? lvl.attrs.NAME : (lvl.height ? (lvl.height + 'p') : ('Tier ' + (idx + 1)));
                        opt.textContent = label;
                        qualitySelect.appendChild(opt);
                    });
                    if (qualityStatusEl) {
                        qualityStatusEl.textContent = 'Adaptive HLS (' + levels.map(function (l) {
                            return l.height ? (l.height + 'p') : 'Stream';
                        }).join(' / ') + ')';
                    }
                },
                updateActiveQuality: function (levelObj, isAuto) {
                    if (!qualityStatusEl || !levelObj) return;
                    var resLabel = levelObj.height ? (levelObj.height + 'p') : '';
                    if (resLabel) {
                        qualityStatusEl.textContent = isAuto ? ('Auto (' + resLabel + ')') : ('Quality: ' + resLabel);
                    }
                },
                setCues: function (newCues, newTranscriptDuration) {
                    cues = Array.isArray(newCues) ? newCues : [];
                    transcriptDuration = Number(newTranscriptDuration || 0);
                    activeCueId = null;
                    renderTranscriptList();
                    if (video) updatePlayerTimeline();
                },
                seekAndPlay: seekAndPlay,
                destroy: function () {
                    document.removeEventListener('keydown', onPlayerKeydown);
                    if (cueListEl) {
                        cueListEl.removeEventListener('click', onCueListClick);
                        cueListEl.removeEventListener('keydown', onCueListKeydown);
                    }
                    if (fsTranscriptListEl) {
                        fsTranscriptListEl.removeEventListener('click', onCueListClick);
                        fsTranscriptListEl.removeEventListener('keydown', onCueListKeydown);
                    }
                }
            };
        }
    };
})();
