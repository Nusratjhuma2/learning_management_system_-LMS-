/* ===== LESSON DETAIL PAGE JS — Custom Player, Transcript Sync, Notes & Lecture Q&A ===== */
/* Expects window.LESSON_DETAIL_CONFIG injected by templates/lessons/lesson_detail.html */
document.addEventListener('DOMContentLoaded', function () {
    'use strict';

    var config = window.LESSON_DETAIL_CONFIG || {};
    var video = document.getElementById('lms-video-player');

    if (video) {
        video.addEventListener('contextmenu', function (e) {
            e.preventDefault();
            return false;
        });
    }

    var resumeBtn = document.getElementById('btn-resume-playback');
    if (resumeBtn) {
        resumeBtn.addEventListener('click', function () {
            if (window.LMSResumePlayback) {
                window.LMSResumePlayback();
            }
        });
    }

    // Initialize Structured Web Player & Transcript Sync Engine
    var playerController = null;
    if (window.LMSWebPlayer) {
        playerController = window.LMSWebPlayer.init({
            durationSeconds: config.durationSeconds || 0,
            transcriptDurationSeconds: config.transcriptDurationSeconds || 0,
            transcriptCues: config.transcriptCues || []
        });
    }

    // Initialize Protected LMS Video Security + Adaptive HLS
    if (video && window.LMSVideoSecurity) {
        window.LMSVideoSecurity({
            wrapperId: 'lms-player-container',
            videoId: 'lms-video-player',
            watermarkId: 'lms-watermark',
            curtainId: 'lms-privacy-curtain',
            violationOverlayId: 'lms-violation-overlay',
            hlsManifestUrl: config.hlsManifestUrl || '',
            heartbeatUrl: config.heartbeatUrl || '',
            securityLogUrl: config.securityLogUrl || '',
            csrfToken: config.csrfToken || '',
            lessonId: config.lessonId,
            minWatchPercent: config.minWatchPercent || 85,
            durationSeconds: config.transcriptDurationSeconds || config.durationSeconds || 0,
            lastPositionSeconds: config.lastPositionSeconds || 0,
            onLevelsLoaded: function (levels, hlsInstance) {
                if (playerController) {
                    playerController.attachHlsLevels(levels, hlsInstance);
                }
            },
            onLevelSwitched: function (levelIdx, levelObj, isAuto) {
                if (playerController && playerController.updateActiveQuality) {
                    playerController.updateActiveQuality(levelObj, isAuto);
                }
            }
        });
    }

    // Instructor / Admin Transcript Upload, Popup Modal, Generator & Dual Notifications
    var genTranscriptBtn = document.getElementById('btn-generate-transcript');
    var genOutlineBtn = document.getElementById('btn-generate-outline-transcript');
    var uploadTranscriptBtn = document.getElementById('btn-upload-transcript');
    var transcriptFileInput = document.getElementById('transcript-file-input');
    var transcriptInput = document.getElementById('transcript-source-input');
    var targetLengthInput = document.getElementById('transcript-target-length');
    var transcriptFeedback = document.getElementById('transcript-gen-feedback');
    var syncToggle = document.getElementById('chk-transcript-sync');

    var statusAlertsWrap = document.getElementById('transcript-status-alerts');
    var uploadDoneAlert = document.getElementById('transcript-upload-alert');
    var syncDoneAlert = document.getElementById('transcript-sync-alert');
    var toastContainer = document.getElementById('transcript-toast-container');

    var inlineProgressWrap = document.getElementById('inline-transcript-progress-wrap');
    var inlineProgressBar = document.getElementById('inline-transcript-progress-bar');

    var modalEl = document.getElementById('uploadTranscriptModal');
    var modalFileInput = document.getElementById('modal-transcript-file-input');
    var modalTextInput = document.getElementById('modal-transcript-text-input');
    var modalTargetLengthInput = document.getElementById('modal-transcript-target-length');
    var modalUploadBtn = document.getElementById('btn-modal-upload-transcript');
    var modalProgressWrap = document.getElementById('modal-transcript-progress-wrap');
    var modalProgressBar = document.getElementById('modal-transcript-progress-bar');
    var modalFeedback = document.getElementById('modal-transcript-feedback');

    function showTranscriptToast(title, bodyText, variant) {
        if (!toastContainer) return;
        var toastEl = document.createElement('div');
        var headerBg = variant === 'success' ? 'bg-success text-white' : (variant === 'danger' ? 'bg-danger text-white' : 'bg-dark text-white');
        toastEl.className = 'toast border-0 shadow-lg mb-2';
        toastEl.setAttribute('role', 'alert');
        toastEl.setAttribute('aria-live', 'assertive');
        toastEl.setAttribute('aria-atomic', 'true');

        var header = document.createElement('div');
        header.className = 'toast-header ' + headerBg;
        var strong = document.createElement('strong');
        strong.className = 'me-auto small';
        strong.textContent = title;
        var closeBtn = document.createElement('button');
        closeBtn.type = 'button';
        closeBtn.className = 'btn-close btn-close-white';
        closeBtn.setAttribute('data-bs-dismiss', 'toast');
        closeBtn.setAttribute('aria-label', 'Close');
        header.appendChild(strong);
        header.appendChild(closeBtn);

        var body = document.createElement('div');
        body.className = 'toast-body bg-white text-dark small';
        body.textContent = bodyText;

        toastEl.appendChild(header);
        toastEl.appendChild(body);
        toastContainer.appendChild(toastEl);

        if (window.bootstrap && window.bootstrap.Toast) {
            var bsToast = new window.bootstrap.Toast(toastEl, { delay: 6000 });
            toastEl.addEventListener('hidden.bs.toast', function () {
                toastEl.remove();
            });
            bsToast.show();
        } else {
            toastEl.classList.add('show');
            setTimeout(function () {
                toastEl.remove();
            }, 6000);
        }
    }

    function setInlineAlert(el, msg) {
        if (!el) return;
        if (statusAlertsWrap) statusAlertsWrap.classList.remove('d-none');
        el.textContent = msg;
        el.classList.remove('d-none');
    }

    function updateProgressBar(wrap, bar, percent) {
        if (!wrap || !bar) return;
        wrap.classList.remove('d-none');
        var pct = Math.min(100, Math.max(0, Math.round(percent)));
        bar.style.width = pct + '%';
        bar.setAttribute('aria-valuenow', String(pct));
        bar.textContent = pct + '%';
    }

    function notifyUploadDone(fileName) {
        var msg = fileName
            ? ('Upload Done! "' + fileName + '" uploaded successfully.')
            : 'Upload Done! Transcript submitted successfully.';
        setInlineAlert(uploadDoneAlert, '✓ ' + msg);
        showTranscriptToast('Upload Done', msg, 'info');
    }

    function notifySynchronizedDone(cueCount, durationSec) {
        var msg = 'Synchronized Upload Done! Video synced with ' + cueCount + ' transcript line' + (cueCount === 1 ? '' : 's') + ' (Length: ' + durationSec + 's).';
        setInlineAlert(syncDoneAlert, '✓ ' + msg);
        showTranscriptToast('Synchronized Upload Done', msg, 'success');
    }

    function handleTranscriptSyncResponse(result, uploadedFileName) {
        if (result.ok && result.body && result.body.status === 'ok') {
            var cues = result.body.cues || [];
            var syncDur = result.body.transcript_duration_seconds || 0;
            if (transcriptInput && result.body.text_content) {
                transcriptInput.value = result.body.text_content;
            }
            if (targetLengthInput && syncDur) {
                targetLengthInput.value = syncDur;
            }
            if (modalTargetLengthInput && syncDur) {
                modalTargetLengthInput.value = syncDur;
            }
            if (syncToggle) {
                syncToggle.checked = true;
            }
            if (playerController) {
                playerController.setCues(cues, syncDur);
            }
            if (transcriptFeedback) {
                transcriptFeedback.className = 'small text-success fw-semibold';
                transcriptFeedback.textContent = 'Synced ' + cues.length + ' lines (' + syncDur + 's).';
            }
            if (modalFeedback) {
                modalFeedback.className = 'small text-success fw-semibold';
                modalFeedback.textContent = 'Upload & synchronization completed!';
            }
            if (uploadedFileName) {
                notifyUploadDone(uploadedFileName);
            }
            notifySynchronizedDone(cues.length, syncDur);

            if (modalEl && window.bootstrap && window.bootstrap.Modal) {
                var instance = window.bootstrap.Modal.getInstance(modalEl);
                if (instance) {
                    setTimeout(function () { instance.hide(); }, 450);
                }
            }
        } else {
            var errMsg = (result.body && result.body.message) || 'Could not sync transcript.';
            if (transcriptFeedback) {
                transcriptFeedback.className = 'small text-danger';
                transcriptFeedback.textContent = errMsg;
            }
            if (modalFeedback) {
                modalFeedback.className = 'small text-danger';
                modalFeedback.textContent = errMsg;
            }
            showTranscriptToast('Transcript Sync Error', errMsg, 'danger');
        }
    }

    function uploadAndSyncTranscript(options) {
        if (!config.generateTranscriptUrl) return;
        var file = options.file || null;
        var rawText = (options.rawText || '').trim();
        var targetLen = options.targetLen || '';
        var pWrap = options.progressWrap || inlineProgressWrap;
        var pBar = options.progressBar || inlineProgressBar;
        var feedbackEl = options.feedbackEl || transcriptFeedback;
        var triggerBtn = options.triggerBtn || null;

        if (!file && !rawText) {
            var emptyErr = 'Please select a .vtt, .srt, or .txt file or paste transcript text.';
            if (feedbackEl) {
                feedbackEl.className = 'small text-danger';
                feedbackEl.textContent = emptyErr;
            }
            return;
        }

        if (triggerBtn) triggerBtn.disabled = true;
        if (uploadDoneAlert) uploadDoneAlert.classList.add('d-none');
        if (syncDoneAlert) syncDoneAlert.classList.add('d-none');
        if (feedbackEl) {
            feedbackEl.className = 'small text-muted';
            feedbackEl.textContent = 'Uploading transcript and syncing with video...';
        }
        updateProgressBar(pWrap, pBar, 15);

        var formData = new FormData();
        if (file) {
            formData.append('transcript_file', file);
        } else {
            formData.append('raw_text', rawText);
        }
        if (targetLen) {
            formData.append('target_duration_seconds', String(targetLen));
        }

        var xhr = new XMLHttpRequest();
        xhr.open('POST', config.generateTranscriptUrl, true);
        xhr.setRequestHeader('X-CSRFToken', config.csrfToken || '');

        xhr.upload.onprogress = function (e) {
            if (e.lengthComputable && e.total > 0) {
                var pct = (e.loaded / e.total) * 100;
                updateProgressBar(pWrap, pBar, pct);
            }
        };

        xhr.onreadystatechange = function () {
            if (xhr.readyState !== 4) return;
            if (triggerBtn) triggerBtn.disabled = false;
            updateProgressBar(pWrap, pBar, 100);

            var parsed = null;
            try {
                parsed = JSON.parse(xhr.responseText || '{}');
            } catch (e) {
                parsed = { message: 'Server returned an unexpected response (HTTP ' + xhr.status + ').' };
            }
            var ok = xhr.status >= 200 && xhr.status < 300;
            handleTranscriptSyncResponse({ ok: ok, body: parsed }, file ? file.name : null);
        };

        xhr.onerror = function () {
            if (triggerBtn) triggerBtn.disabled = false;
            var netErr = 'Network error uploading transcript file.';
            if (feedbackEl) {
                feedbackEl.className = 'small text-danger';
                feedbackEl.textContent = netErr;
            }
            showTranscriptToast('Upload Failed', netErr, 'danger');
        };

        xhr.send(formData);
    }

    function triggerTranscriptGeneration(createDefault) {
        if (!config.generateTranscriptUrl) return;
        var rawText = transcriptInput ? transcriptInput.value : '';
        var targetLen = targetLengthInput && targetLengthInput.value ? parseInt(targetLengthInput.value, 10) : null;

        if (transcriptFeedback) {
            transcriptFeedback.className = 'small text-muted';
            transcriptFeedback.textContent = 'Syncing video with transcript cues...';
        }

        fetch(config.generateTranscriptUrl, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': config.csrfToken || ''
            },
            body: JSON.stringify({
                raw_text: rawText,
                target_duration_seconds: targetLen,
                create_default: Boolean(createDefault)
            })
        })
        .then(function (res) { return res.json().then(function (d) { return { ok: res.ok, body: d }; }); })
        .then(function (result) {
            handleTranscriptSyncResponse(result, null);
        })
        .catch(function () {
            if (transcriptFeedback) {
                transcriptFeedback.className = 'small text-danger';
                transcriptFeedback.textContent = 'Network error syncing transcript.';
            }
        });
    }

    if (uploadTranscriptBtn && transcriptFileInput) {
        uploadTranscriptBtn.addEventListener('click', function () {
            var file = transcriptFileInput.files && transcriptFileInput.files[0];
            uploadAndSyncTranscript({
                file: file,
                rawText: transcriptInput ? transcriptInput.value : '',
                targetLen: targetLengthInput ? targetLengthInput.value : '',
                progressWrap: inlineProgressWrap,
                progressBar: inlineProgressBar,
                feedbackEl: transcriptFeedback,
                triggerBtn: uploadTranscriptBtn
            });
        });
    }

    if (modalUploadBtn) {
        modalUploadBtn.addEventListener('click', function () {
            var file = modalFileInput && modalFileInput.files ? modalFileInput.files[0] : null;
            var text = modalTextInput ? modalTextInput.value : '';
            var targetLen = modalTargetLengthInput ? modalTargetLengthInput.value : '';
            uploadAndSyncTranscript({
                file: file,
                rawText: text,
                targetLen: targetLen,
                progressWrap: modalProgressWrap,
                progressBar: modalProgressBar,
                feedbackEl: modalFeedback,
                triggerBtn: modalUploadBtn
            });
        });
    }

    if (genTranscriptBtn) {
        genTranscriptBtn.addEventListener('click', function () {
            triggerTranscriptGeneration(false);
        });
    }

    if (genOutlineBtn) {
        genOutlineBtn.addEventListener('click', function () {
            triggerTranscriptGeneration(true);
        });
    }

    // Instructor / Admin Direct Video Upload Modal Handler
    var modalVideoUploadBtn = document.getElementById('btn-modal-upload-video');
    var modalVideoFileInput = document.getElementById('modal-video-file-input');
    var modalVideoUrlInput = document.getElementById('modal-video-url-input');
    var modalVideoProgressWrap = document.getElementById('modal-video-progress-wrap');
    var modalVideoProgressBar = document.getElementById('modal-video-progress-bar');
    var modalVideoFeedback = document.getElementById('modal-video-feedback');

    if (modalVideoUploadBtn && config.uploadVideoUrl) {
        modalVideoUploadBtn.addEventListener('click', function () {
            var file = modalVideoFileInput && modalVideoFileInput.files ? modalVideoFileInput.files[0] : null;
            var urlVal = modalVideoUrlInput ? modalVideoUrlInput.value.trim() : '';
            if (!file && !urlVal) {
                if (modalVideoFeedback) {
                    modalVideoFeedback.className = 'small text-danger';
                    modalVideoFeedback.textContent = 'Please select a video file or enter a video URL.';
                }
                return;
            }

            modalVideoUploadBtn.disabled = true;
            if (modalVideoFeedback) {
                modalVideoFeedback.className = 'small text-muted';
                modalVideoFeedback.textContent = 'Uploading video...';
            }
            updateProgressBar(modalVideoProgressWrap, modalVideoProgressBar, 10);

            var fd = new FormData();
            if (file) fd.append('raw_video', file);
            if (urlVal) fd.append('video_url', urlVal);

            var xhr = new XMLHttpRequest();
            xhr.open('POST', config.uploadVideoUrl, true);
            xhr.setRequestHeader('X-CSRFToken', config.csrfToken || '');

            xhr.upload.onprogress = function (e) {
                if (e.lengthComputable && e.total > 0) {
                    updateProgressBar(modalVideoProgressWrap, modalVideoProgressBar, (e.loaded / e.total) * 100);
                }
            };

            xhr.onreadystatechange = function () {
                if (xhr.readyState !== 4) return;
                modalVideoUploadBtn.disabled = false;
                updateProgressBar(modalVideoProgressWrap, modalVideoProgressBar, 100);
                var data = {};
                try { data = JSON.parse(xhr.responseText || '{}'); } catch (e) {}
                if (xhr.status >= 200 && xhr.status < 300 && data.status === 'ok') {
                    showTranscriptToast('Video Upload Done', data.message || 'Video uploaded successfully!', 'success');
                    if (modalVideoFeedback) {
                        modalVideoFeedback.className = 'small text-success fw-semibold';
                        modalVideoFeedback.textContent = data.message || 'Video uploaded! Loading player...';
                    }
                    setTimeout(function () { window.location.reload(); }, 600);
                } else {
                    var err = data.message || ('Upload failed (HTTP ' + xhr.status + ').');
                    if (modalVideoFeedback) {
                        modalVideoFeedback.className = 'small text-danger';
                        modalVideoFeedback.textContent = err;
                    }
                    showTranscriptToast('Video Upload Error', err, 'danger');
                }
            };

            xhr.onerror = function () {
                modalVideoUploadBtn.disabled = false;
                if (modalVideoFeedback) {
                    modalVideoFeedback.className = 'small text-danger';
                    modalVideoFeedback.textContent = 'Network error uploading video.';
                }
            };

            xhr.send(fd);
        });
    }

    // Mark Lecture Completed Button (for embedded or text lectures)
    var markCompleteBtn = document.getElementById('btn-mark-completed');
    if (markCompleteBtn && config.markCompletedUrl) {
        markCompleteBtn.addEventListener('click', function () {
            fetch(config.markCompletedUrl, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': config.csrfToken || ''
                }
            })
            .then(function (res) { return res.json(); })
            .then(function (data) {
                if (data.status === 'ok') {
                    markCompleteBtn.textContent = 'Completed ✓';
                    markCompleteBtn.classList.remove('btn-dark');
                    markCompleteBtn.classList.add('btn-secondary');
                    var indicator = document.getElementById('lesson-completion-indicator');
                    if (indicator) {
                        indicator.classList.remove('d-none');
                        indicator.classList.add('bg-dark', 'text-white');
                        indicator.textContent = 'Completed ✓';
                    }
                }
            })
            .catch(function () {});
        });
    }

    // Save Study Note API Call
    var saveNoteBtn = document.getElementById('save-note-btn');
    var noteInput = document.getElementById('note-input');
    var notesList = document.getElementById('notes-list');

    if (saveNoteBtn && noteInput && config.saveNoteUrl) {
        saveNoteBtn.addEventListener('click', function () {
            var text = noteInput.value.trim();
            if (!text) return;
            var currentSec = Math.floor(video ? video.currentTime : 0);

            fetch(config.saveNoteUrl, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': config.csrfToken || ''
                },
                body: JSON.stringify({
                    timestamp_seconds: currentSec,
                    note_text: text
                })
            })
            .then(function (res) { return res.json(); })
            .then(function (data) {
                if (data.status === 'ok') {
                    noteInput.value = '';
                    var noNotes = document.getElementById('no-notes-text');
                    if (noNotes) noNotes.remove();

                    var item = document.createElement('div');
                    item.className = 'p-2.5 bg-white rounded border mb-2 d-flex justify-content-between align-items-center';

                    var leftWrap = document.createElement('div');
                    var timeBadge = document.createElement('span');
                    timeBadge.className = 'badge bg-light text-dark border me-2';
                    timeBadge.textContent = (data.timestamp !== undefined ? data.timestamp : currentSec) + 's';

                    var noteSpan = document.createElement('span');
                    noteSpan.className = 'text-secondary small';
                    noteSpan.textContent = data.text || text;

                    leftWrap.appendChild(timeBadge);
                    leftWrap.appendChild(noteSpan);

                    var timeMeta = document.createElement('span');
                    timeMeta.className = 'text-muted small';
                    timeMeta.textContent = data.created_at || '';

                    item.appendChild(leftWrap);
                    item.appendChild(timeMeta);
                    if (notesList) notesList.prepend(item);
                }
            })
            .catch(function () {});
        });
    }

    // Save Q&A Thread API Call
    var saveQaBtn = document.getElementById('save-qa-btn');
    var qaTitleInput = document.getElementById('qa-title-input');
    var qaBodyInput = document.getElementById('qa-body-input');
    var qaThreadsList = document.getElementById('qa-threads-list');

    if (saveQaBtn && qaTitleInput && qaBodyInput && config.createThreadUrl) {
        saveQaBtn.addEventListener('click', function () {
            var title = qaTitleInput.value.trim();
            var body = qaBodyInput.value.trim();
            if (!title || !body) return;

            fetch(config.createThreadUrl, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': config.csrfToken || ''
                },
                body: JSON.stringify({
                    title: title,
                    body: body
                })
            })
            .then(function (res) { return res.json(); })
            .then(function (data) {
                if (data.status === 'ok') {
                    qaTitleInput.value = '';
                    qaBodyInput.value = '';
                    var noQa = document.getElementById('no-qa-text');
                    if (noQa) noQa.remove();

                    var item = document.createElement('div');
                    item.className = 'p-3 bg-white rounded border mb-2';

                    var headerRow = document.createElement('div');
                    headerRow.className = 'd-flex justify-content-between align-items-center mb-1';

                    var titleWrap = document.createElement('span');
                    titleWrap.className = 'fw-bold text-dark small';
                    var threadLink = document.createElement('a');
                    threadLink.href = '/discussions/thread/' + encodeURIComponent(data.thread_id) + '/';
                    threadLink.className = 'text-dark text-decoration-none';
                    threadLink.textContent = data.title || title;
                    titleWrap.appendChild(threadLink);

                    var statusBadge = document.createElement('span');
                    statusBadge.className = 'badge bg-light text-secondary border';
                    statusBadge.style.fontSize = '0.65rem';
                    statusBadge.textContent = 'New';

                    headerRow.appendChild(titleWrap);
                    headerRow.appendChild(statusBadge);

                    var bodyEl = document.createElement('p');
                    bodyEl.className = 'text-secondary small mb-1';
                    bodyEl.textContent = body;

                    var metaEl = document.createElement('div');
                    metaEl.className = 'text-muted small';
                    metaEl.style.fontSize = '0.75rem';
                    metaEl.textContent = 'By ' + (data.author || 'You') + ' • Just now';

                    item.appendChild(headerRow);
                    item.appendChild(bodyEl);
                    item.appendChild(metaEl);

                    if (qaThreadsList) qaThreadsList.prepend(item);
                }
            })
            .catch(function () {});
        });
    }
});
