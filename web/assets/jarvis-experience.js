/* Jarvis Obsidian — money atmosphere, jackpot wins, and compact navigation. */
(() => {
  if (window.__jarvisExperienceV1) return;
  window.__jarvisExperienceV1 = true;

  const css = [
    '.topbar .brand #menuToggle{display:grid!important;place-items:center!important;flex:0 0 44px!important;width:44px!important;height:44px!important;min-width:44px!important;min-height:44px!important;visibility:visible!important;opacity:1!important;pointer-events:auto!important;position:relative!important;z-index:100!important;border:1px solid #45dfff88!important;border-radius:12px!important;background:linear-gradient(145deg,#13283a,#101522)!important;box-shadow:0 0 18px #45dfff20!important}',
    '.topbar .brand #menuToggle .menu-lines{display:grid!important;gap:5px!important}',
    '.topbar .brand #menuToggle .menu-lines i{display:block!important;width:19px!important;height:2px!important;border-radius:2px!important;background:#c5f7ff!important;box-shadow:0 0 8px #45dfff88!important}',
    'body.member-owner #quickAdminNav:not([hidden]){display:inline-flex!important;align-items:center!important}',
    '#drawer.drawer{display:flex!important;flex-direction:column!important;overflow-y:auto!important;overscroll-behavior:contain!important}',
    '.jarvis-drawer-label{padding:13px 11px 4px;color:#55dfff;font-size:8px;font-weight:950;letter-spacing:.19em;text-transform:uppercase}',
    '#drawer .nav-item{min-height:46px!important;border-radius:11px!important;font-size:11px!important}',
        '.topbar{position:relative!important;z-index:100!important}',
        '#menuToggle.menu-trigger{display:grid!important;place-items:center!important;flex:0 0 44px!important;width:44px!important;height:44px!important;min-width:44px!important;min-height:44px!important;visibility:visible!important;opacity:1!important;pointer-events:auto!important;position:relative!important;z-index:1002!important}',
        '#drawer.drawer{display:flex!important;visibility:visible!important;pointer-events:auto!important;position:fixed!important;inset:0 auto 0 0!important;width:min(360px,88vw)!important;max-height:100dvh!important;overflow-y:auto!important;flex-direction:column!important;gap:7px!important;padding:18px 14px 28px!important;transform:translateX(-110%)!important;transition:transform .24s ease!important;z-index:1001!important;background:linear-gradient(180deg,#151d31 0%,#0b101b 48%,#090c14 100%)!important;border-right:1px solid #45dfff44!important;box-shadow:20px 0 60px #0009!important}',
        'body.menu-open #drawer.drawer{transform:translateX(0)!important}',
        '#drawerShade.drawer-shade{display:block!important;visibility:hidden!important;pointer-events:none!important;position:fixed!important;inset:0!important;z-index:1000!important;background:#02050bd9!important;backdrop-filter:blur(5px)!important;opacity:0!important;transition:opacity .2s ease!important}',
        'body.menu-open #drawerShade.drawer-shade{visibility:visible!important;pointer-events:auto!important;opacity:1!important}',
    '.jarvis-money-atmosphere{position:fixed;inset:0;overflow:hidden;pointer-events:none;z-index:0;opacity:.34}',
    'body:before{opacity:.07!important}body:after{opacity:.035!important}',
    '.jarvis-money-float{position:absolute;left:var(--x);top:var(--y);font-size:var(--size);opacity:.68;filter:drop-shadow(0 4px 12px #0008);animation:jarvisMoneyDrift var(--duration) ease-in-out var(--delay) infinite alternate}',
    '@keyframes jarvisMoneyDrift{0%{transform:translate3d(0,16px,0) rotate(-12deg);opacity:.22}50%{opacity:.75}100%{transform:translate3d(var(--dx),-48px,0) rotate(14deg);opacity:.4}}',
    '.shell{position:relative;z-index:1}',
    '.jarvis-jackpot{position:fixed;inset:0;z-index:100500;display:grid;place-items:center;padding:18px;background:radial-gradient(circle at center,#183c2bf0 0,#07100df5 58%,#020605fa 100%);opacity:0;visibility:hidden;pointer-events:none;transition:opacity .22s ease,visibility .22s ease;overflow:hidden}',
    '.jarvis-jackpot.active{opacity:1;visibility:visible;pointer-events:auto}',
    '.jarvis-jackpot-card{position:relative;z-index:2;width:min(620px,94vw);padding:clamp(22px,5vw,42px);text-align:center;border:2px solid #f3d36a;border-radius:26px;background:linear-gradient(145deg,#193b2b,#0b1713 72%);box-shadow:0 0 35px #f5d65b66,0 0 120px #3cff9b33,inset 0 0 35px #fff1}',
    '.jarvis-jackpot-art{display:block;width:100%;height:auto;max-height:68vh;object-fit:contain;border-radius:18px;filter:drop-shadow(0 0 26px #ffbf35aa)}',
    '.jarvis-jackpot-kicker{color:#ffe89a;font-size:clamp(10px,2vw,14px);font-weight:950;letter-spacing:.24em}',
    '.jarvis-jackpot-title{margin:12px 0 6px;color:#fff5c7;font-size:clamp(34px,9vw,76px);font-weight:1000;line-height:.98;letter-spacing:-.055em;text-shadow:0 0 24px #ffda5eaa;animation:jarvisBoomPulse .55s ease-in-out infinite alternate}',
    '@keyframes jarvisBoomPulse{from{transform:scale(1);filter:drop-shadow(0 0 8px #ffdb58)}to{transform:scale(1.09);filter:drop-shadow(0 0 28px #ffdb58)}}',
    '.jarvis-jackpot-sub{color:#a8f6c8;font-size:clamp(12px,2.7vw,18px);font-weight:850;letter-spacing:.1em}',
    '.jarvis-jackpot-prize{margin-top:16px;font-size:clamp(38px,10vw,82px);line-height:1.1}',
    '.jarvis-jackpot-particle{position:absolute;z-index:1;left:var(--x);top:var(--y);font-size:var(--size);animation:jarvisJackpotFly var(--duration) cubic-bezier(.12,.72,.2,1) var(--delay) both;filter:drop-shadow(0 6px 12px #0009)}',
    '@keyframes jarvisJackpotFly{0%{transform:translate3d(0,70vh,0) rotate(-35deg) scale(.4);opacity:0}12%{opacity:1}100%{transform:translate3d(var(--dx),-115vh,0) rotate(380deg) scale(1.35);opacity:0}}',
    '@media(prefers-reduced-motion:reduce){.jarvis-money-float,.jarvis-jackpot-particle{animation:none!important}.jarvis-jackpot{transition:none!important}}',
    '@media(max-width:900px){.topbar .brand #menuToggle{display:grid!important}.topbar{z-index:80!important}#drawer.drawer{z-index:95!important}#drawerShade.drawer-shade{z-index:94!important}}'
  ].join('\n');
  const style = document.createElement('style');
  style.id = 'jarvis-experience-v1-style';
  style.textContent = css;
  document.head.appendChild(style);

  function addAtmosphere() {
    if (document.getElementById('jarvisMoneyAtmosphere')) return;
    const layer = document.createElement('div');
    layer.id = 'jarvisMoneyAtmosphere';
    layer.className = 'jarvis-money-atmosphere';
    layer.setAttribute('aria-hidden', 'true');
    const symbols = ['💸','💵','💰','🪙','💲','💸','🤑','💰'];
    symbols.forEach((symbol, i) => {
      const item = document.createElement('span');
      item.className = 'jarvis-money-float';
      item.textContent = symbol;
      item.style.setProperty('--x', (5 + ((i * 13) % 91)) + '%');
      item.style.setProperty('--y', (9 + ((i * 19) % 78)) + '%');
      item.style.setProperty('--size', (15 + (i % 4) * 7) + 'px');
      item.style.setProperty('--duration', (8 + (i % 5) * 2) + 's');
      item.style.setProperty('--delay', (-i * 1.7) + 's');
      item.style.setProperty('--dx', ((i % 2 ? 1 : -1) * (18 + i * 2)) + 'px');
      layer.appendChild(item);
    });
    document.body.prepend(layer);
  }

  function organizeDrawer() {
    const drawer = document.getElementById('drawer');
    if (!drawer || drawer.dataset.jarvisGrouped === '1') return;
    drawer.dataset.jarvisGrouped = '1';
    const groups = [
      {label:'START HERE', ids:['radar','paper']},
      {label:'MARKET TOOLS', ids:['five','charts','book','intelligence','crypto-combo']},
      {label:'TRACKING & RESULTS', ids:['performance','portfolio','parlays','logs']},
      {label:'YOUR ACCOUNT', ids:['profile','settings','billing']}
    ];
    groups.forEach(group => {
      const first = drawer.querySelector('.nav-item[data-view="' + group.ids[0] + '"]');
      if (!first) return;
      const heading = document.createElement('div');
      heading.className = 'jarvis-drawer-label';
      heading.textContent = group.label;
      drawer.insertBefore(heading, first);
    });
  }

  function soundAllowed() {
    try { if (typeof jarvisAlertsEnabled !== 'undefined') return !!jarvisAlertsEnabled; } catch (_) {}
    try { return localStorage.getItem('obsidian_jarvis_alerts_enabled_v1') !== 'false'; }
    catch (_) { return true; }
  }

  let audioContext = null;
  function getJackpotAudioContext() {
    const AudioContextClass = window.AudioContext || window.webkitAudioContext;
    if (!AudioContextClass) return null;
    try { if (!audioContext && typeof jarvisAudioContext !== 'undefined') audioContext = jarvisAudioContext; } catch (_) {}
    audioContext = audioContext || new AudioContextClass();
    try { if (typeof jarvisAudioContext !== 'undefined') jarvisAudioContext = audioContext; } catch (_) {}
    return audioContext;
  }
  function unlockJackpotAudio() {
    if (!soundAllowed()) return;
    try {
      const context = getJackpotAudioContext();
      if (context && context.state === 'suspended') context.resume().catch(() => {});
    } catch (_) {}
  }
  document.addEventListener('pointerdown', unlockJackpotAudio, {passive:true});
  document.addEventListener('keydown', unlockJackpotAudio);

  function playCashJackpot() {
    if (!soundAllowed()) return;
    try {
      const context = getJackpotAudioContext();
      if (!context) return;
      if (context.state === 'suspended') {
        context.resume().catch(() => {});
        if (context.state !== 'running') return;
      }
      const now = audioContext.currentTime;
      const notes = [784, 988, 1175, 1568, 1318, 1568, 1760, 2093];
      notes.forEach((frequency, index) => {
        const start = now + index * 0.105;
        const oscillator = audioContext.createOscillator();
        const gain = audioContext.createGain();
        oscillator.type = index < 4 ? 'triangle' : 'sine';
        oscillator.frequency.setValueAtTime(frequency, start);
        oscillator.frequency.exponentialRampToValueAtTime(frequency * 0.72, start + 0.19);
        gain.gain.setValueAtTime(0.0001, start);
        gain.gain.exponentialRampToValueAtTime(index < 4 ? 0.14 : 0.095, start + 0.018);
        gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.23);
        oscillator.connect(gain);
        gain.connect(audioContext.destination);
        oscillator.start(start);
        oscillator.stop(start + 0.25);
      });
      const bell = audioContext.createOscillator();
      const bellGain = audioContext.createGain();
      bell.type = 'square';
      bell.frequency.setValueAtTime(1046, now + 0.86);
      bellGain.gain.setValueAtTime(0.0001, now + 0.86);
      bellGain.gain.exponentialRampToValueAtTime(0.035, now + 0.89);
      bellGain.gain.exponentialRampToValueAtTime(0.0001, now + 1.32);
      bell.connect(bellGain);
      bellGain.connect(audioContext.destination);
      bell.start(now + 0.86);
      bell.stop(now + 1.34);
    } catch (_) {}
  }

  function ensureWinToast() {
    if (!document.getElementById('jarvisWinToastStyle')) {
      const style = document.createElement('style');
      style.id = 'jarvisWinToastStyle';
      style.textContent = `
        .jarvis-win-toast{position:fixed;z-index:2147483000;top:calc(env(safe-area-inset-top,0px) + 16px);right:18px;width:min(390px,calc(100vw - 36px));padding:17px 18px 14px;border:1px solid rgba(101,240,189,.32);border-radius:18px;background:linear-gradient(145deg,rgba(14,25,30,.98),rgba(8,12,18,.98));box-shadow:0 22px 70px rgba(0,0,0,.5),0 0 32px rgba(101,240,189,.1);backdrop-filter:blur(18px);color:#effff7;opacity:0;transform:translateY(-14px) scale(.985);pointer-events:none;transition:opacity .28s ease,transform .28s ease;overflow:hidden;font-family:inherit}
        .jarvis-win-toast.active{opacity:1;transform:translateY(0) scale(1)}
        .jarvis-win-toast:before{content:"";position:absolute;inset:0 auto 0 0;width:3px;background:linear-gradient(180deg,#e7bd79,#65f0bd)}
        .jarvis-win-toast__top{display:flex;align-items:center;gap:9px;margin-bottom:10px}
        .jarvis-win-toast__check{width:22px;height:22px;border-radius:50%;display:grid;place-items:center;background:rgba(101,240,189,.14);border:1px solid rgba(101,240,189,.55);color:#8cf4c5;font-size:13px;font-weight:800}
        .jarvis-win-toast__eyebrow{font-size:9px;font-weight:800;letter-spacing:.16em;color:#e5bd7d;text-transform:uppercase}
        .jarvis-win-toast__brand{margin-left:auto;font-size:9px;letter-spacing:.12em;color:#8292a3;font-weight:700}
        .jarvis-win-toast__title{font-size:18px;line-height:1.2;font-weight:850;letter-spacing:.04em;color:#f6fff9}
        .jarvis-win-toast__detail{margin-top:5px;font-size:12px;line-height:1.45;color:#a8bac5}
        .jarvis-win-toast__rail{height:2px;margin-top:13px;border-radius:2px;background:linear-gradient(90deg,#65f0bd,#e7bd79,transparent);opacity:.8}
        @media(max-width:600px){.jarvis-win-toast{top:calc(env(safe-area-inset-top,0px) + 10px);left:10px;right:10px;width:auto;padding:14px 15px 12px;border-radius:15px}.jarvis-win-toast__title{font-size:16px}}
        @media(prefers-reduced-motion:reduce){.jarvis-win-toast{transition:none}}
      `;
      document.head.appendChild(style);
    }
    let toast = document.getElementById('jarvisWinToast');
    if (!toast) {
      toast = document.createElement('div');
      toast.id = 'jarvisWinToast';
      toast.className = 'jarvis-win-toast';
      toast.setAttribute('role', 'status');
      toast.setAttribute('aria-live', 'polite');
      toast.innerHTML = '<div class="jarvis-win-toast__top"><span class="jarvis-win-toast__check">✓</span><span class="jarvis-win-toast__eyebrow">SETTLED · VERIFIED</span><span class="jarvis-win-toast__brand">JARVIS OBSIDIAN</span></div><div class="jarvis-win-toast__title"></div><div class="jarvis-win-toast__detail"></div><div class="jarvis-win-toast__rail"></div>';
      document.body.appendChild(toast);
    }
    return toast;
  }

  function showWinNotification(delta) {
    if (!('Notification' in window) || Notification.permission !== 'granted' || document.hidden) return;
    const count = Math.max(1, Math.floor(Number(delta) || 1));
    const title = count > 1 ? 'JARVIS · ' + count + ' WINS VERIFIED' : 'JARVIS · WIN CONFIRMED';
    const body = count > 1
      ? count + ' settled paper positions were verified as wins.'
      : 'A settled paper position closed as a verified win.';
    const options = {
      body,
      icon: '/assets/jarvis-app-icon-180.png',
      badge: '/assets/jarvis-app-icon-180.png',
      tag: 'jarvis-win-' + Date.now(),
      renotify: true,
      requireInteraction: true,
      data: {url: '/'}
    };
    if (navigator.serviceWorker && navigator.serviceWorker.ready) {
      navigator.serviceWorker.ready
        .then(registration => registration.showNotification(title, options))
        .catch(() => { try { new Notification(title, options); } catch (_) {} });
    } else {
      try { new Notification(title, options); } catch (_) {}
    }
  }

  function celebrateWin(delta) {
    const count = Math.max(1, Math.floor(Number(delta) || 1));
    // Browser notification delivery is independent of the in-page celebration.
    showWinNotification(count);
    if (showJackpotOverlay(count)) {
      playCashJackpot();
      return Promise.resolve();
    }
    const toast = ensureWinToast();
    if (!toast) return Promise.resolve();
    toast.querySelector('.jarvis-win-toast__title').textContent =
      count > 1 ? 'JACKPOT · ' + count + ' VERIFIED WINS' : 'WIN CONFIRMED';
    toast.querySelector('.jarvis-win-toast__detail').textContent =
      count > 1 ? count + ' settled paper wins have been verified.' : 'A settled paper position closed as a verified win.';
    toast.classList.remove('active');
    void toast.offsetWidth;
    toast.classList.add('active');
    playCashJackpot();
    if (window.__jarvisWinToastTimer) window.clearTimeout(window.__jarvisWinToastTimer);
    return new Promise(resolve => {
      window.__jarvisWinToastTimer = window.setTimeout(() => {
        toast.classList.remove('active');
        resolve();
      }, 3200);
    });
  }

  function showJackpotOverlay(delta) {
    const overlay = document.getElementById('jarvisJackpot');
    if (!overlay) return false;
    const count = Math.max(1, Math.floor(Number(delta) || 1));
    const detail = overlay.querySelector('[data-jackpot-count]');
    if (detail) {
      detail.textContent = count > 1
        ? count + ' VERIFIED WINS · SCOREBOARD UPDATED'
        : 'WIN VERIFIED · SCOREBOARD UPDATED';
    }
    overlay.classList.remove('active');
    void overlay.offsetWidth;
    overlay.classList.add('active');
    overlay.setAttribute('aria-hidden', 'false');
    if (window.__jarvisJackpotTimer) window.clearTimeout(window.__jarvisJackpotTimer);
    window.__jarvisJackpotTimer = window.setTimeout(() => {
      overlay.classList.remove('active');
      overlay.setAttribute('aria-hidden', 'true');
    }, 2600);
    return true;
  }

  function installWinGate() {
    if (window.__jarvisWinFetchGate) return;
    window.__jarvisWinFetchGate = true;
    let winGatePromise = Promise.resolve();
    const pendingWins = Object.create(null);
    const originalFetch = window.fetch.bind(window);
    window.fetch = async function(input, init) {
      const response = await originalFetch(input, init);
      const rawUrl = typeof input === 'string' ? input : (input && input.url) || '';
      const url = String(rawUrl);
      if (!response.ok || !(/\/api\/v1\/practice\/performance(?:\?|$)/.test(url) || /\/api\/v1\/paper\/dashboard(?:\?|$)/.test(url))) return response;
      try {
        const payload = await response.clone().json();
        const stats = payload.account || payload.run || {};
        const wins = Number(stats.wins);
        if (!Number.isFinite(wins)) return response;
        const identity = (document.getElementById('accountUser')?.textContent || 'jarvis-member').trim().toLowerCase();
        const key = 'jarvis-win-baseline-v1:' + identity;
        let previous = null;
        try { previous = localStorage.getItem(key); } catch (_) {}
        if (previous === null) {
          try { localStorage.setItem(key, String(wins)); } catch (_) {}
        } else {
          const oldWins = Number(previous);
          if (Number.isFinite(oldWins) && wins > oldWins) {
            if (Number(pendingWins[key] || 0) >= wins) {
              await winGatePromise;
            } else {
              const previousPending = Number(pendingWins[key] || oldWins);
              pendingWins[key] = wins;
              winGatePromise = winGatePromise.then(() => celebrateWin(Math.max(1, wins - previousPending)));
              await winGatePromise;
              try { localStorage.setItem(key, String(wins)); } catch (_) {}
            }
          } else if (!Number.isFinite(oldWins) || wins < oldWins) {
            try { localStorage.setItem(key, String(wins)); } catch (_) {}
          }
        }
      } catch (_) {}
      return response;
    };
  }

  function createJackpotOverlay() {
    if (document.getElementById('jarvisJackpot')) return;
    const overlay = document.createElement('div');
    overlay.id = 'jarvisJackpot';
    overlay.className = 'jarvis-jackpot';
    overlay.setAttribute('role', 'status');
    overlay.setAttribute('aria-live', 'assertive');
    overlay.setAttribute('aria-hidden', 'true');
    overlay.innerHTML = '<div class="jarvis-jackpot-card"><div class="jarvis-jackpot-kicker">SETTLED · VERIFIED PAPER WIN</div><img class="jarvis-jackpot-art" src="/assets/jarvis-boom-jackpot.svg" alt="BOOM · JACKPOT · VERIFIED WIN"><div class="jarvis-jackpot-sub" data-jackpot-count>WIN VERIFIED · SCOREBOARD UPDATED</div><div class="jarvis-jackpot-sub">ACCURACY BEFORE ACTIVITY · EVIDENCE BEFORE CONFIDENCE</div></div>';
    document.body.appendChild(overlay);
  }

  function boot() {
    addAtmosphere();
    organizeDrawer();
    createJackpotOverlay();
    installWinGate();
    const toggle = document.getElementById('jarvisAlertsToggle');
    if (toggle) toggle.setAttribute('aria-label', 'Enable Jarvis alert sounds and browser notifications');
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, {once:true});
  else boot();
})();