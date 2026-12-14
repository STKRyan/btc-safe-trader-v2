(() => {
  const root = document.getElementById("whaleIndicatorRoot");
  if (!root || window.__jarvisWhaleIndicatorInstalled) return;
  window.__jarvisWhaleIndicatorInstalled = true;

  // The authenticated stream is the production website's existing, plan-gated feed.
  // Only executed Coinbase whale/mega-whale prints count as verified directional flow.
  const state = { status: "CONNECTING", events: [], lastObservedAt: 0, socket: null, retry: null, ping: null, freshness: null, stopped: false };
  const WINDOW_MS = 5 * 60 * 1000;
  const STALE_MS = 30 * 1000;
  const el = (tag, cls, value) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (value !== undefined) node.textContent = value;
    return node;
  };
  const money = value => {
    const n = Number(value) || 0;
    if (n >= 1e9) return "$" + (n / 1e9).toFixed(2) + "B";
    if (n >= 1e6) return "$" + (n / 1e6).toFixed(2) + "M";
    if (n >= 1e3) return "$" + (n / 1e3).toFixed(1) + "K";
    return "$" + n.toFixed(0);
  };
  const timeLabel = value => {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "Unavailable" : date.toLocaleTimeString();
  };
  function acceptWhaleEvent(event) {
    if (!event || event.type !== "coinbase_whale_alert") return;
    const alert = event.alert && typeof event.alert === "object" ? event.alert : {};
    const side = String(event.side || alert.side || "").toUpperCase();
    const kind = String(event.event_type || "").toUpperCase();
    const executed = event.executed === true || alert.executed === true;
    const notional = Number(event.notional_usd ?? alert.notional_usd);
    const timestamp = Number(event.received_ts || alert.received_ts);
    const id = String(event.source_event_id || alert.trade_id || "");
    if (!executed || !["BUY", "SELL"].includes(side) || !kind.includes("WHALE") ||
        !Number.isFinite(notional) || notional < 1000000 ||
        !Number.isFinite(timestamp) || timestamp <= 0 || !id) return;
    if (state.events.some(item => item.id === id)) return;
    const observedAt = timestamp < 1e12 ? timestamp * 1000 : timestamp;
    state.events.push({ id, side, notional, observedAt, source: "Coinbase executed whale prints" });
    state.events = state.events.filter(item => Date.now() - item.observedAt <= WINDOW_MS);
    state.lastObservedAt = Math.max(state.lastObservedAt, observedAt);
    render();
  }
  function render() {
    root.replaceChildren();
    const now = Date.now();
    state.events = state.events.filter(item => now - item.observedAt <= WINDOW_MS);
    const buys = state.events.filter(item => item.side === "BUY").reduce((sum, item) => sum + item.notional, 0);
    const sells = state.events.filter(item => item.side === "SELL").reduce((sum, item) => sum + item.notional, 0);
    const total = buys + sells;
    const imbalance = total > 0 ? (buys - sells) / total : 0;
    const age = state.lastObservedAt ? now - state.lastObservedAt : Infinity;
    const stale = !state.lastObservedAt || !Number.isFinite(age) || age > STALE_MS;
    const direction = !total || stale ? "UNAVAILABLE" : Math.abs(imbalance) < 0.12 ? "NEUTRAL" : imbalance > 0 ? "BULLISH" : "BEARISH";
    const directionClass = direction === "BULLISH" ? "bullish" : direction === "BEARISH" ? "bearish" : direction === "NEUTRAL" ? "neutral" : "unknown";

    const header = el("div", "whale-head");
    const identity = el("div", "whale-identity");
    const heading = el("div", "whale-heading");
    heading.append(el("h3", "", "WHALE ACTIVITY"), el("p", "whale-subtitle", "VERIFIED EXECUTED BTC WHALE FLOW · 5-MIN WINDOW"));
    identity.append(el("span", "whale-glyph", "🐋"), heading);
    const label = state.status === "CONNECTED" ? "AUTHENTICATED STREAM" : state.status;
    header.append(identity, el("span", "whale-status", label));

    const primary = el("div", "whale-primary " + directionClass);
    primary.append(el("span", "whale-kicker", "DIRECTIONAL PRESSURE"));
    primary.append(el("strong", "whale-direction", stale ? (state.lastObservedAt ? "STALE OBSERVATION" : "AWAITING VERIFIED PRINTS") : direction));
    const note = stale
      ? (state.lastObservedAt ? "No new executed whale print has arrived in the last 30 seconds. Historical five-minute totals are shown below." : "No verified executed whale prints received yet. This panel does not infer whales from ordinary volume or order-book walls.")
      : direction === "NEUTRAL" ? "Executed whale buying and selling are currently balanced."
      : direction + " pressure from actual executed whale-sized trades.";
    primary.append(el("p", "whale-note", note));

    const metrics = el("div", "whale-metrics");
    const rows = [
      ["BUY NOTIONAL · 5M", money(buys)],
      ["SELL NOTIONAL · 5M", money(sells)],
      ["NET IMBALANCE", total ? (imbalance * 100).toFixed(1) + "%" : "—"],
      ["EXECUTED PRINTS", String(state.events.length)],
      ["WINDOW VOLUME", money(total)],
      ["LAST PRINT", state.lastObservedAt ? timeLabel(state.lastObservedAt) : "Never"]
    ];
    rows.forEach(([name, value]) => {
      const metric = el("div", "whale-metric");
      metric.append(el("span", "whale-kicker", name), el("b", "", value));
      metrics.append(metric);
    });
    const footer = el("div", "whale-footer");
    footer.append(el("span", "", "SOURCE: COINBASE EXECUTED WHALE ALERTS (PREMIUM / INSANE STREAM)"));
    footer.append(el("span", "", "WHALE THRESHOLD: ≥ $1M · NO PREDICTIVE WIN-RATE CLAIM"));
    root.append(header, primary, metrics, footer);
  }
  function connect() {
    if (state.stopped) return;
    try {
      const protocol = location.protocol === "https:" ? "wss:" : "ws:";
      const socket = new WebSocket(protocol + "//" + location.host + "/api/v1/stream");
      state.socket = socket;
      socket.onopen = () => {
        state.status = "CONNECTED";
        render();
        clearInterval(state.ping);
        state.ping = setInterval(() => {
          if (socket.readyState === WebSocket.OPEN) socket.send("ping");
        }, 20000);
      };
      socket.onmessage = message => {
        let event;
        try { event = JSON.parse(message.data); } catch (_) { return; }
        acceptWhaleEvent(event);
      };
      socket.onerror = () => { state.status = "STREAM ERROR"; render(); };
      socket.onclose = event => {
        clearInterval(state.ping);
        if (state.stopped) return;
        state.status = event.code === 4401 ? "SIGN IN REQUIRED" : event.code === 4403 ? "ACCESS UNAVAILABLE" : "RECONNECTING";
        render();
        state.retry = setTimeout(connect, 3000);
      };
    } catch (_) {
      state.status = "STREAM ERROR";
      render();
      state.retry = setTimeout(connect, 3000);
    }
  }
  render();
  connect();
  state.freshness = setInterval(render, 5000);
  window.addEventListener("pagehide", () => {
    state.stopped = true;
    clearTimeout(state.retry);
    clearInterval(state.ping);
    clearInterval(state.freshness);
    if (state.socket) state.socket.close();
  }, { once: true });
})();