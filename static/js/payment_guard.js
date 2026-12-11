/* ===== PAYMENT_GUARD.JS — 10-Minute Checkout Session Timer & Post-Payment Back-to-Home Guard ===== */
(function () {
    'use strict';

    function readPaidFlag(key) {
        try {
            return sessionStorage.getItem(key) === '1';
        } catch (err) {
            return false;
        }
    }

    function writePaidFlag(key) {
        try {
            sessionStorage.setItem(key, '1');
        } catch (err) {
            // Ignore storage restrictions
        }
    }

    function scrubPaymentEntriesFromNavStack() {
        try {
            var raw = sessionStorage.getItem('lmsTabNavStack_v1');
            if (!raw) return;
            var stack = JSON.parse(raw);
            if (!stack || !Array.isArray(stack.entries)) return;
            var filtered = stack.entries.filter(function (entry) {
                var u = (entry && entry.url) || '';
                return !(
                    u.indexOf('/payments/checkout') !== -1 ||
                    u.indexOf('/payments/session/') !== -1 ||
                    u.indexOf('/payments/process/') !== -1 ||
                    u.indexOf('/payments/sslcommerz/') !== -1 ||
                    u.indexOf('/payments/shurjopay/') !== -1
                );
            });
            stack.entries = filtered;
            stack.index = filtered.length - 1;
            sessionStorage.setItem('lmsTabNavStack_v1', JSON.stringify(stack));
            if (window.LMSNavHistory && typeof window.LMSNavHistory.updateHistoryButtons === 'function') {
                window.LMSNavHistory.updateHistoryButtons();
            }
        } catch (err) {
            // Ignore storage parse issues
        }
    }

    function formatClock(totalSeconds) {
        var mins = Math.floor(totalSeconds / 60);
        var secs = totalSeconds % 60;
        return (mins < 10 ? '0' : '') + mins + ':' + (secs < 10 ? '0' : '') + secs;
    }

    function initCheckoutSessionGuard(el) {
        var orderId = el.getAttribute('data-order-id') || '';
        var courseSlug = el.getAttribute('data-course-slug') || '';
        var homeUrl = el.getAttribute('data-home-url') || '/courses/';
        var baseCheckoutUrl = el.getAttribute('data-checkout-url') || window.location.pathname;
        var remainingSec = parseInt(el.getAttribute('data-remaining-seconds') || '600', 10);
        if (isNaN(remainingSec) || remainingSec < 0) remainingSec = 0;

        function redirectIfAlreadyPaid(event) {
            if ((orderId && readPaidFlag('lmsPaidOrder_' + orderId)) ||
                (courseSlug && readPaidFlag('lmsPaidCourse_' + courseSlug))) {
                window.location.replace(homeUrl);
                return true;
            }
            if (event && event.persisted) {
                window.location.reload();
                return true;
            }
            return false;
        }

        if (redirectIfAlreadyPaid(null)) return;

        // Lock address bar to this order session (?sid=...) so reloads/revisits after 10 minutes return 404
        try {
            var params = new URLSearchParams(window.location.search);
            params.delete('fresh');
            if (orderId) params.set('sid', orderId);
            var query = params.toString();
            var sessionUrl = baseCheckoutUrl + (query ? ('?' + query) : '');
            window.history.replaceState(window.history.state || {}, '', sessionUrl);
        } catch (err) {
            // Ignore history state issues
        }

        window.addEventListener('pageshow', redirectIfAlreadyPaid);

        var countdownEl = document.getElementById('paymentSessionCountdown');
        var targetMs = Date.now() + (remainingSec * 1000);
        var timerHandle = null;

        function expireSessionPage() {
            if (timerHandle) {
                clearInterval(timerHandle);
                timerHandle = null;
            }
            var expiredUrl = baseCheckoutUrl + (orderId ? ('?sid=' + encodeURIComponent(orderId)) : '');
            window.location.replace(expiredUrl);
        }

        function tick() {
            var secsLeft = Math.max(0, Math.ceil((targetMs - Date.now()) / 1000));
            if (countdownEl) {
                countdownEl.textContent = formatClock(secsLeft);
            }
            if (secsLeft <= 0) {
                expireSessionPage();
            }
        }

        tick();
        timerHandle = setInterval(tick, 1000);
    }

    function initPostPaymentBackGuard(el) {
        var orderId = el.getAttribute('data-order-id') || '';
        var courseSlug = el.getAttribute('data-course-slug') || '';
        var homeUrl = el.getAttribute('data-home-url') || '/courses/';

        if (orderId) writePaidFlag('lmsPaidOrder_' + orderId);
        if (courseSlug) writePaidFlag('lmsPaidCourse_' + courseSlug);
        scrubPaymentEntriesFromNavStack();

        try {
            window.history.replaceState({ lmsPostPaymentGuard: true }, '', window.location.href);
            window.history.pushState({ lmsPostPaymentGuardTrap: true }, '', window.location.href);
        } catch (err) {
            // Ignore history issues
        }

        window.addEventListener('popstate', function () {
            window.location.replace(homeUrl);
        });
    }

    function init() {
        var checkoutEl = document.querySelector('[data-payment-checkout="true"]');
        if (checkoutEl) {
            initCheckoutSessionGuard(checkoutEl);
        }
        var postPaymentEl = document.querySelector('[data-post-payment="true"]');
        if (postPaymentEl) {
            initPostPaymentBackGuard(postPaymentEl);
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
