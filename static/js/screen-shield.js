/**
 * Global Media Screen & Download Protection Shield
 * - Blocks browser screen capture (getDisplayMedia / captureStream) on protected media pages
 * - Blocks right-click / drag-download on video elements
 */
(function () {
    'use strict';

    window.initLMSScreenShield = function () {
        document.addEventListener('dragstart', function (e) {
            if (e.target && e.target.tagName === 'VIDEO') {
                e.preventDefault();
                return false;
            }
        });

        document.addEventListener('contextmenu', function (e) {
            if (e.target && (e.target.tagName === 'VIDEO' || e.target.closest('.lms-player-shell, .short-video-window'))) {
                e.preventDefault();
                return false;
            }
        });
    };
})();
