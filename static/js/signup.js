/* ===== SIGNUP PAGE JS ===== */
document.addEventListener('DOMContentLoaded', function () {
    'use strict';

    var form = document.getElementById('signup-form');
    var submitBtn = document.getElementById('btn-submit-signup');
    var pwd1 = document.getElementById('id_password1');
    var pwd2 = document.getElementById('id_password2');
    var generateBtn = document.getElementById('btn-generate-password');
    var toggleBtn = document.getElementById('btn-toggle-password');
    var strengthWrap = document.getElementById('password-strength-wrap');
    var strengthBar = document.getElementById('password-strength-bar');
    var strengthLabel = document.getElementById('password-strength-label');
    var generatedNote = document.getElementById('password-generated-note');

    function randomIndex(max) {
        if (window.crypto && typeof window.crypto.getRandomValues === 'function') {
            var buf = new Uint32Array(1);
            var limit = Math.floor(0x100000000 / max) * max;
            var rand;
            do {
                window.crypto.getRandomValues(buf);
                rand = buf[0];
            } while (rand >= limit);
            return rand % max;
        }
        return Math.floor(Math.random() * max);
    }

    function generateStrongPassword(length) {
        var upper = 'ABCDEFGHJKLMNPQRSTUVWXYZ';
        var lower = 'abcdefghijkmnopqrstuvwxyz';
        var digits = '23456789';
        var symbols = '!@#$%^&*-_=+?';
        var allChars = upper + lower + digits + symbols;
        var targetLen = Math.max(12, length || 16);

        var chars = [
            upper[randomIndex(upper.length)],
            lower[randomIndex(lower.length)],
            digits[randomIndex(digits.length)],
            symbols[randomIndex(symbols.length)]
        ];
        while (chars.length < targetLen) {
            chars.push(allChars[randomIndex(allChars.length)]);
        }
        for (var i = chars.length - 1; i > 0; i--) {
            var j = randomIndex(i + 1);
            var tmp = chars[i];
            chars[i] = chars[j];
            chars[j] = tmp;
        }
        return chars.join('');
    }

    function updateStrengthMeter(value) {
        if (!strengthWrap || !strengthBar || !strengthLabel) {
            return;
        }
        if (!value) {
            strengthWrap.classList.add('d-none');
            strengthBar.style.width = '0%';
            return;
        }
        strengthWrap.classList.remove('d-none');

        var score = 0;
        if (value.length >= 8) score += 1;
        if (value.length >= 12) score += 1;
        if (/[a-z]/.test(value)) score += 1;
        if (/[A-Z]/.test(value)) score += 1;
        if (/\d/.test(value)) score += 1;
        if (/[^A-Za-z0-9]/.test(value)) score += 1;

        var pct = 25;
        var barClass = 'bg-danger';
        var text = 'Weak';
        if (score >= 6) {
            pct = 100;
            barClass = 'bg-success';
            text = 'Strong';
        } else if (score >= 4) {
            pct = 75;
            barClass = 'bg-info';
            text = 'Good';
        } else if (score >= 3) {
            pct = 50;
            barClass = 'bg-warning';
            text = 'Fair';
        }

        strengthBar.className = 'progress-bar ' + barClass;
        strengthBar.style.width = pct + '%';
        strengthBar.setAttribute('aria-valuenow', String(pct));
        strengthLabel.textContent = text;
    }

    if (pwd1) {
        pwd1.addEventListener('input', function () {
            if (generatedNote) {
                generatedNote.textContent = '';
            }
            updateStrengthMeter(pwd1.value);
        });
    }

    if (toggleBtn && pwd1) {
        toggleBtn.addEventListener('click', function () {
            var nextType = pwd1.type === 'password' ? 'text' : 'password';
            pwd1.type = nextType;
            if (pwd2) {
                pwd2.type = nextType;
            }
            toggleBtn.textContent = nextType === 'text' ? 'Hide' : 'Show';
        });
    }

    if (generateBtn && pwd1) {
        generateBtn.addEventListener('click', function () {
            var strongPwd = generateStrongPassword(16);
            pwd1.value = strongPwd;
            if (pwd2) {
                pwd2.value = strongPwd;
            }
            pwd1.type = 'text';
            if (pwd2) {
                pwd2.type = 'text';
            }
            if (toggleBtn) {
                toggleBtn.textContent = 'Hide';
            }
            pwd1.dispatchEvent(new Event('input', { bubbles: true }));
            if (pwd2) {
                pwd2.dispatchEvent(new Event('input', { bubbles: true }));
            }
            if (generatedNote) {
                generatedNote.textContent = 'Strong 16-char password filled in both fields.';
            }
        });
    }

    if (form && submitBtn) {
        form.addEventListener('submit', function () {
            // Prevent multiple rapid clicks causing race conditions
            submitBtn.disabled = true;
            submitBtn.textContent = 'Registering Account...';
        });
    }
});
