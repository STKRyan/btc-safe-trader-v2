(() => {
  if (window.__jarvisAssistantInstalled) return;
  window.__jarvisAssistantInstalled = true;
  const css = [
    "#jarvisAssistantLauncher{position:fixed;left:14px;bottom:calc(70px + env(safe-area-inset-bottom));z-index:10000;display:flex;align-items:center;gap:10px;min-height:50px;padding:8px 17px 8px 10px;border:1px solid #38e9a4aa;border-radius:999px;background:linear-gradient(120deg,#092c24f5,#101b2af7 72%);color:#f2fff9;box-shadow:0 9px 30px #000b,0 0 24px #31e99a22;backdrop-filter:blur(16px);cursor:pointer;font:inherit;transition:transform .2s,border-color .2s}",
    "#jarvisAssistantLauncher:hover{transform:translateY(-2px);border-color:#71ffc2}",
    "#jarvisAssistantLauncher .ja-orb{width:31px;height:31px;display:grid;place-items:center;border-radius:11px;background:linear-gradient(145deg,#16a56b,#0a5c45);font-size:19px;box-shadow:0 0 16px #2af0a366}",
    "#jarvisAssistantLauncher .ja-copy{display:grid;gap:2px;text-align:left;line-height:1.1}#jarvisAssistantLauncher .ja-copy b{font-size:11px;font-weight:950;letter-spacing:.11em}#jarvisAssistantLauncher .ja-copy small{font-size:8px;font-weight:800;letter-spacing:.1em;color:#9ee9c5}",
    "#jarvisAssistantPanel{position:fixed;left:14px;bottom:calc(128px + env(safe-area-inset-bottom));z-index:10001;width:min(410px,calc(100vw - 28px));height:min(590px,calc(100dvh - 165px));min-height:340px;display:none;flex-direction:column;overflow:hidden;border:1px solid #3ceca477;border-radius:19px;background:linear-gradient(155deg,#101d29f7,#090f19f8 58%,#101a28f8);color:#edf8f4;box-shadow:0 22px 70px #000d,0 0 34px #24e99520;backdrop-filter:blur(22px)}",
    "#jarvisAssistantPanel.open{display:flex;animation:jaEnter .2s ease-out}@keyframes jaEnter{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:translateY(0)}}#jarvisAssistantPanel *{box-sizing:border-box}",
    "body.menu-open #jarvisAssistantLauncher,body.menu-open #jarvisAssistantPanel,body.menu-open .obsidian-discord-link{display:none!important;pointer-events:none!important}",
    "#jarvisAssistantPanel .ja-head{display:flex;align-items:center;gap:10px;padding:14px 15px;border-bottom:1px solid #ffffff16;background:linear-gradient(100deg,#102a24,#111d2b)}",
    "#jarvisAssistantPanel .ja-avatar{width:37px;height:37px;display:grid;place-items:center;flex:0 0 37px;border-radius:13px;background:linear-gradient(145deg,#16a56b,#0a5c45);font-size:20px;box-shadow:0 0 18px #23e99a40}",
    "#jarvisAssistantPanel .ja-heading{min-width:0;flex:1}#jarvisAssistantPanel .ja-heading b{display:block;font-size:12px;font-weight:950;letter-spacing:.14em}#jarvisAssistantPanel .ja-heading small{display:block;margin-top:4px;color:#91b7a8;font-size:8px;font-weight:800;letter-spacing:.09em}",
    "#jarvisAssistantPanel .ja-online{display:inline-block;width:7px;height:7px;margin-right:5px;border-radius:50%;background:#37ef9c;box-shadow:0 0 9px #37ef9c}",
    "#jarvisAssistantPanel .ja-head button{width:31px;height:31px;border:1px solid #ffffff24;border-radius:9px;background:#ffffff0b;color:#e8fff4;font-size:17px;cursor:pointer}",
    "#jarvisAssistantPanel .ja-board{padding:10px 13px;background:#0a121c;border-bottom:1px solid #ffffff12}#jarvisAssistantPanel .ja-board b{display:block;color:#6fe9b1;font-size:8px;letter-spacing:.17em}#jarvisAssistantPanel .ja-board span{display:block;margin-top:4px;color:#a8b8c8;font-size:10px;line-height:1.4}",
    "#jarvisAssistantPanel .ja-messages{display:flex;flex:1;flex-direction:column;gap:11px;overflow-y:auto;padding:14px 12px 10px;overscroll-behavior:contain;scrollbar-width:thin}",
    "#jarvisAssistantPanel .ja-msg{max-width:91%;padding:10px 12px;border:1px solid #ffffff13;border-radius:13px;background:#142131;color:#dce8f3;font-size:12px;line-height:1.55;white-space:pre-wrap;overflow-wrap:anywhere}#jarvisAssistantPanel .ja-msg.user{align-self:flex-end;border-color:#258f65aa;background:linear-gradient(145deg,#104d39,#123528);color:#edfff6}#jarvisAssistantPanel .ja-msg.assistant{align-self:flex-start}",
    "#jarvisAssistantPanel .ja-msg .ja-name{display:block;margin-bottom:4px;color:#69e6aa;font-size:8px;font-weight:950;letter-spacing:.14em}",
    "#jarvisAssistantPanel .ja-sources{display:flex;flex-wrap:wrap;gap:6px;margin-top:9px}#jarvisAssistantPanel .ja-sources a{max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding:5px 8px;border:1px solid #3e9271;border-radius:999px;color:#a7f2ce;text-decoration:none;font-size:9px}",
    "#jarvisAssistantPanel .ja-typing{align-self:flex-start;color:#8fae9f;font-size:10px;padding:4px 7px}",
    "#jarvisAssistantPanel .ja-suggestions{display:flex;gap:6px;overflow-x:auto;padding:3px 12px 10px;scrollbar-width:none}#jarvisAssistantPanel .ja-suggestions button{flex:0 0 auto;padding:7px 9px;border:1px solid #315242;border-radius:999px;background:#0d211b;color:#a9e8c8;font-size:9px;font-weight:800;cursor:pointer}",
    "#jarvisAssistantPanel .ja-compose{display:flex;align-items:flex-end;gap:8px;padding:11px;border-top:1px solid #ffffff16;background:#0b121d}#jarvisAssistantPanel .ja-compose textarea{flex:1;min-width:0;max-height:110px;min-height:42px;resize:none;padding:11px 12px;border:1px solid #344a5a;border-radius:12px;outline:none;background:#101d2a;color:#f1f8fc;font:12px/1.4 sans-serif}#jarvisAssistantPanel .ja-compose textarea:focus{border-color:#38d996;box-shadow:0 0 0 2px #38d99620}#jarvisAssistantPanel .ja-compose textarea::placeholder{color:#75899b}",
    "#jarvisAssistantPanel .ja-send{width:43px;height:42px;flex:0 0 43px;border:1px solid #2ce08e;border-radius:12px;background:linear-gradient(145deg,#169a62,#087148);color:#fff;font-size:17px;font-weight:900;cursor:pointer}#jarvisAssistantPanel .ja-send:disabled{opacity:.45;cursor:wait}#jarvisAssistantPanel .ja-foot{padding:0 13px 9px;background:#0b121d;color:#758a9b;font-size:8px;text-align:center}",
    "@media(max-width:650px){#jarvisAssistantLauncher{left:10px;bottom:calc(64px + env(safe-area-inset-bottom));min-height:45px;padding:7px 12px 7px 8px;gap:8px}#jarvisAssistantLauncher .ja-orb{width:28px;height:28px;flex-basis:28px;font-size:16px}#jarvisAssistantLauncher .ja-copy b{font-size:10px}#jarvisAssistantLauncher .ja-copy small{font-size:7px}#jarvisAssistantPanel{left:10px;right:10px;bottom:calc(116px + env(safe-area-inset-bottom));width:auto;height:min(610px,calc(100dvh - 145px));min-height:320px;border-radius:17px}}",
    "@media(prefers-reduced-motion:reduce){#jarvisAssistantPanel.open{animation:none}#jarvisAssistantLauncher{transition:none}}"
  ].join("\n");
  const style = document.createElement("style"); style.id = "jarvis-assistant-styles"; style.textContent = css; document.head.appendChild(style);

  const launcher = document.createElement("button");
  launcher.id = "jarvisAssistantLauncher"; launcher.type = "button";
  launcher.setAttribute("aria-label", "Ask Jarvis"); launcher.setAttribute("aria-expanded", "false");
  launcher.innerHTML = '<span class="ja-orb" aria-hidden="true"><svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 11.5a7.5 7.5 0 0 1-7.5 7.5H6l-3 2v-6.5A7.5 7.5 0 0 1 10.5 7h2A7.5 7.5 0 0 1 20 14.5z" transform="translate(0 -2)"/><path d="M8 10h.01M12 10h.01M16 10h.01"/></svg></span><span class="ja-copy"><b>ASK JARVIS</b><small>YOUR PERSONAL ASSISTANT</small></span>';

  const panel = document.createElement("section");
  panel.id = "jarvisAssistantPanel"; panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-label", "Jarvis assistant message board");
  panel.innerHTML = [
    '<header class="ja-head"><div class="ja-avatar" aria-hidden="true">✳</div>',
    '<div class="ja-heading"><b>JARVIS ASSISTANT</b><small><i class="ja-online"></i>OBSIDIAN INTELLIGENCE · READY TO HELP</small></div>',
    '<button type="button" data-ja-clear aria-label="Clear conversation" title="Clear conversation">↺</button>',
    '<button type="button" data-ja-close aria-label="Close assistant">×</button></header>',
    '<div class="ja-board"><b>PERSONAL INTELLIGENCE BOARD</b><span>Ask about markets, strategy, risk, research, or anything else. Jarvis checks available live data and verifies current facts when needed.</span></div>',
    '<div class="ja-messages" aria-live="polite" aria-relevant="additions"></div>',
    '<div class="ja-suggestions"><button type="button">Explain BTC Initial</button><button type="button">Compare BTC 5m vs 15m</button><button type="button">What is flip risk?</button><button type="button">Latest crypto news</button></div>',
    '<form class="ja-compose"><textarea rows="1" maxlength="3000" aria-label="Message Jarvis" placeholder="Ask Jarvis anything…"></textarea><button class="ja-send" type="submit" aria-label="Send message">➤</button></form>',
    '<div class="ja-foot">Live context when available · Research-backed answers · No guaranteed trading outcomes</div>'
  ].join("");
  document.body.append(launcher, panel);

  const messages = panel.querySelector(".ja-messages"), form = panel.querySelector("form");
  const input = panel.querySelector("textarea"), send = panel.querySelector(".ja-send");
  const history = []; let busy = false, signedIn = false;

  function appendMessage(role, text, sources) {
    const bubble = document.createElement("div"); bubble.className = "ja-msg " + (role === "user" ? "user" : "assistant");
    const name = document.createElement("span"); name.className = "ja-name"; name.textContent = role === "user" ? "YOU" : "JARVIS";
    const body = document.createElement("div"); body.textContent = text; bubble.append(name, body);
    if (Array.isArray(sources) && sources.length) {
      const wrap = document.createElement("div"); wrap.className = "ja-sources";
      sources.slice(0, 6).forEach(source => {
        if (!source || typeof source.url !== "string" || !source.url.startsWith("https://")) return;
        const a = document.createElement("a"); a.href = source.url; a.target = "_blank"; a.rel = "noopener noreferrer";
        a.textContent = source.title || "Source"; a.title = source.url; wrap.appendChild(a);
      });
      if (wrap.childNodes.length) bubble.appendChild(wrap);
    }
    messages.appendChild(bubble); messages.scrollTop = messages.scrollHeight; return bubble;
  }
  function csrf() {
    const part = document.cookie.split(";").map(x => x.trim()).find(x => x.startsWith("obsidian_csrf="));
    if (!part) return "";
    try { return decodeURIComponent(part.slice("obsidian_csrf=".length)); } catch (_) { return part.slice("obsidian_csrf=".length); }
  }
  async function refreshSession() {
    try { const r = await fetch("/api/v1/auth/me", {credentials:"same-origin",cache:"no-store"}); signedIn = r.ok; }
    catch (_) { signedIn = false; }
    const status = panel.querySelector(".ja-heading small");
    if (status) status.innerHTML = signedIn
      ? '<i class="ja-online"></i>OBSIDIAN INTELLIGENCE · READY TO HELP'
      : '<i class="ja-online" style="background:#e6a64a;box-shadow:0 0 8px #e6a64a"></i>SIGN IN TO START A PRIVATE CHAT';
  }
  function openPanel() { panel.classList.add("open"); launcher.setAttribute("aria-expanded","true"); refreshSession(); input.focus({preventScroll:true}); }
  function closePanel() { panel.classList.remove("open"); launcher.setAttribute("aria-expanded","false"); }

  async function submitMessage(value) {
    const question = String(value || "").trim(); if (!question || busy) return;
    if (!signedIn) {
      appendMessage("assistant","Please sign in and verify your email first. Your Jarvis conversation is private to your account.");
      document.getElementById("accountOpen")?.click(); return;
    }
    appendMessage("user",question); history.push({role:"user",text:question});
    input.value = ""; input.style.height = "42px"; busy = true; send.disabled = true;
    const typing = document.createElement("div"); typing.className = "ja-typing"; typing.textContent = "Jarvis is checking the available evidence…";
    messages.appendChild(typing); messages.scrollTop = messages.scrollHeight;
    try {
      const response = await fetch("/api/v1/jarvis/chat", {
        method:"POST",credentials:"same-origin",cache:"no-store",
        headers:{"Content-Type":"application/json","X-CSRF-Token":csrf()},
        body:JSON.stringify({message:question,history:history.slice(-10,-1)})
      });
      let data = {}; try { data = await response.json(); } catch (_) {}
      if (!response.ok) throw new Error(data.detail || "Jarvis could not answer right now.");
      const answer = String(data.answer || "").trim(); if (!answer) throw new Error("Jarvis returned an empty answer. Please try again.");
      history.push({role:"assistant",text:answer}); if (history.length > 20) history.splice(0,history.length-20);
      appendMessage("assistant",answer,data.sources || []);
    } catch (error) { appendMessage("assistant",error.message || "Jarvis is temporarily unavailable. Please try again."); }
    finally { typing.remove(); busy = false; send.disabled = false; input.focus({preventScroll:true}); }
  }

  launcher.addEventListener("click",() => panel.classList.contains("open") ? closePanel() : openPanel());
  panel.querySelector("[data-ja-close]").addEventListener("click",closePanel);
  panel.querySelector("[data-ja-clear]").addEventListener("click",() => { history.length=0; messages.replaceChildren(); appendMessage("assistant","Conversation cleared. What would you like to explore?"); });
  form.addEventListener("submit",event => { event.preventDefault(); submitMessage(input.value); });
  input.addEventListener("input",() => { input.style.height="42px"; input.style.height=Math.min(input.scrollHeight,110)+"px"; });
  input.addEventListener("keydown",event => { if(event.key==="Enter"&&!event.shiftKey){event.preventDefault();form.requestSubmit();} });
  panel.querySelectorAll(".ja-suggestions button").forEach(button => button.addEventListener("click",() => submitMessage(button.textContent)));
  window.addEventListener("obsidian-session-ready",refreshSession);
  document.addEventListener("keydown",event => { if(event.key==="Escape"&&panel.classList.contains("open"))closePanel(); });
  appendMessage("assistant","I'm Jarvis. Ask me about the live markets, any strategy column, your risk checks, research, or something completely different. I'll explain what I know, show where the information comes from, and tell you when something cannot be verified.");
  refreshSession();
})();