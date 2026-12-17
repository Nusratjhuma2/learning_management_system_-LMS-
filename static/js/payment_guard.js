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
                    u.indexOf('/payments/portal/') !== -1 ||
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
        var isPortal = el.getAttribute('data-is-portal') === 'true';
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

        // Lock address bar to this order session (?sid=...) on checkout so reloads/revisits after 10 minutes return 404
        if (!isPortal) {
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
            var expiredUrl = isPortal
                ? baseCheckoutUrl
                : (baseCheckoutUrl + (orderId ? ('?sid=' + encodeURIComponent(orderId)) : ''));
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

    function initHoldToPayGateways() {
        var form = document.getElementById('checkoutPaymentForm');
        var cards = document.querySelectorAll('[data-hold-gateway="true"]');
        var holdWindow = document.getElementById('gatewayHoldWindow');
        if (!form || !cards.length || !holdWindow) {
            return;
        }

        var holdTitle = document.getElementById('gatewayHoldTitle');
        var holdStatus = document.getElementById('gatewayHoldStatus');
        var holdBar = document.getElementById('gatewayHoldBar');
        var holdSpinner = document.getElementById('gatewayHoldSpinner');
        var holdHint = document.getElementById('gatewayHoldHint');
        var instructionEl = document.getElementById('holdGatewayInstruction');
        var defaultInstruction = 'Tap and hold any payment option for 2 seconds to open the payment portal.';

        var HOLD_DURATION_MS = 2000;
        var activeCard = null;
        var startTime = 0;
        var rafId = null;
        var submitted = false;

        function setCardProgress(card, pct) {
            if (!card) {
                return;
            }
            var fill = card.querySelector('.hold-progress-fill');
            if (fill) {
                fill.style.width = pct + '%';
            }
        }

        function setInstruction(message, isWarning) {
            if (!instructionEl) {
                return;
            }
            instructionEl.textContent = message;
            instructionEl.classList.remove('alert-primary', 'alert-warning');
            instructionEl.classList.add(isWarning ? 'alert-warning' : 'alert-primary');
        }

        function resetHold(earlyRelease) {
            if (rafId) {
                window.cancelAnimationFrame(rafId);
                rafId = null;
            }
            if (activeCard) {
                activeCard.classList.remove('is-holding');
                setCardProgress(activeCard, 0);
            }
            activeCard = null;
            startTime = 0;

            if (!submitted) {
                holdWindow.classList.add('d-none');
                if (holdBar) {
                    holdBar.style.width = '0%';
                    holdBar.setAttribute('aria-valuenow', '0');
                }
                if (holdSpinner) {
                    holdSpinner.classList.add('d-none');
                }
                if (earlyRelease) {
                    setInstruction('Hold cancelled early. Tap and hold any payment option for 2 full seconds to open the portal.', true);
                }
            }
        }

        function completeHold(card) {
            if (submitted) {
                return;
            }
            submitted = true;
            if (rafId) {
                window.cancelAnimationFrame(rafId);
                rafId = null;
            }
            setCardProgress(card, 100);
            var label = card.getAttribute('data-gateway-label') || 'Payment Portal';
            if (holdTitle) {
                holdTitle.textContent = 'Opening ' + label + '...';
            }
            if (holdStatus) {
                holdStatus.textContent = 'Redirecting to secure payment portal...';
            }
            if (holdBar) {
                holdBar.style.width = '100%';
                holdBar.setAttribute('aria-valuenow', '100');
            }
            if (holdSpinner) {
                holdSpinner.classList.remove('d-none');
            }
            if (holdHint) {
                holdHint.textContent = 'Please wait, connecting to gateway';
            }
            form.submit();
        }

        function tick() {
            if (!activeCard || submitted) {
                return;
            }
            var elapsed = performance.now() - startTime;
            var pct = Math.min(100, (elapsed / HOLD_DURATION_MS) * 100);
            var remainingSec = Math.max(0, (HOLD_DURATION_MS - elapsed) / 1000).toFixed(1);

            setCardProgress(activeCard, pct);
            if (holdBar) {
                holdBar.style.width = pct.toFixed(1) + '%';
                holdBar.setAttribute('aria-valuenow', Math.round(pct).toString());
            }
            if (holdStatus) {
                holdStatus.textContent = 'Keep holding for ' + remainingSec + 's to open portal...';
            }

            if (elapsed >= HOLD_DURATION_MS) {
                completeHold(activeCard);
                return;
            }
            rafId = window.requestAnimationFrame(tick);
        }

        function beginHold(card) {
            if (submitted || activeCard === card) {
                return;
            }
            resetHold(false);

            var radio = card.querySelector('input[type="radio"]');
            if (radio) {
                radio.checked = true;
            }

            activeCard = card;
            startTime = performance.now();
            card.classList.add('is-holding');
            setInstruction(defaultInstruction, false);

            var label = card.getAttribute('data-gateway-label') || 'Payment Portal';
            if (holdTitle) {
                holdTitle.textContent = label;
            }
            if (holdStatus) {
                holdStatus.textContent = 'Keep holding for 2.0s to open portal...';
            }
            if (holdHint) {
                holdHint.textContent = 'Release early to cancel';
            }
            if (holdSpinner) {
                holdSpinner.classList.add('d-none');
            }
            if (holdBar) {
                holdBar.style.width = '0%';
                holdBar.setAttribute('aria-valuenow', '0');
            }
            holdWindow.classList.remove('d-none');

            rafId = window.requestAnimationFrame(tick);
        }

        for (var i = 0; i < cards.length; i++) {
            (function (card) {
                card.addEventListener('contextmenu', function (e) {
                    e.preventDefault();
                });

                card.addEventListener('pointerdown', function (e) {
                    if (e.pointerType === 'mouse' && e.button !== 0) {
                        return;
                    }
                    beginHold(card);
                });

                card.addEventListener('keydown', function (e) {
                    if (e.key === ' ' || e.key === 'Enter') {
                        e.preventDefault();
                        if (!e.repeat) {
                            beginHold(card);
                        }
                    }
                });
            })(cards[i]);
        }

        window.addEventListener('pointerup', function () {
            if (activeCard && !submitted) {
                resetHold(true);
            }
        });
        window.addEventListener('pointercancel', function () {
            if (activeCard && !submitted) {
                resetHold(true);
            }
        });
        window.addEventListener('blur', function () {
            if (activeCard && !submitted) {
                resetHold(true);
            }
        });
        window.addEventListener('keyup', function (e) {
            if ((e.key === ' ' || e.key === 'Enter') && activeCard && !submitted) {
                resetHold(true);
            }
        });
    }

    function initCopySendMoneyNumber() {
        var copyBtn = document.getElementById('copySendMoneyBtn');
        if (!copyBtn) {
            return;
        }
        copyBtn.addEventListener('click', function () {
            var value = copyBtn.getAttribute('data-copy-value') || '';
            if (!value) {
                return;
            }
            function markCopied() {
                var originalText = copyBtn.textContent;
                copyBtn.textContent = 'Copied!';
                window.setTimeout(function () {
                    copyBtn.textContent = originalText;
                }, 1800);
            }
            if (navigator.clipboard && navigator.clipboard.writeText) {
                navigator.clipboard.writeText(value).then(markCopied).catch(function () {
                    copyBtn.textContent = value;
                });
                return;
            }
            var tempInput = document.createElement('textarea');
            tempInput.value = value;
            tempInput.setAttribute('readonly', '');
            tempInput.style.position = 'absolute';
            tempInput.style.left = '-9999px';
            document.body.appendChild(tempInput);
            tempInput.select();
            try {
                document.execCommand('copy');
                markCopied();
            } finally {
                document.body.removeChild(tempInput);
            }
        });
    }

    function init() {
        var checkoutEl = document.querySelector('[data-payment-checkout="true"]');
        if (checkoutEl) {
            initCheckoutSessionGuard(checkoutEl);
            initHoldToPayGateways();
        }
        initCopySendMoneyNumber();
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
