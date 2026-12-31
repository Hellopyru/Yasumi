/* ============================================================
   YASUMI — HUD application
   Vanilla JS, no build step. Served at /static/app.js.
   ============================================================ */
(function () {
  "use strict";

  /* ---------------- helpers ---------------- */
  function $(id) { return document.getElementById(id); }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function timeAgo(epoch) {
    if (!epoch) return "";
    var s = Math.max(0, (Date.now() / 1000) - epoch);
    if (s < 60) return "just now";
    if (s < 3600) return Math.floor(s / 60) + "m ago";
    if (s < 86400) return Math.floor(s / 3600) + "h ago";
    if (s < 604800) return Math.floor(s / 86400) + "d ago";
    var d = new Date(epoch * 1000);
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  }

  function fmtNum(x, digits) {
    if (x === null || x === undefined || isNaN(x)) return "—";
    return Number(x).toLocaleString(undefined, {
      minimumFractionDigits: digits === undefined ? 2 : digits,
      maximumFractionDigits: digits === undefined ? 2 : digits
    });
  }

  function getJSON(url, timeoutMs) {
    // Without a timeout a hung request never settles, so a poll built on this
    // would stop updating entirely rather than reporting a failure. Abort so
    // the caller always gets a decision.
    var ctl = typeof AbortController !== "undefined" ? new AbortController() : null;
    var timer = ctl ? setTimeout(function () { ctl.abort(); }, timeoutMs || 8000) : null;
    return fetch(url, ctl ? { signal: ctl.signal } : undefined).then(function (r) {
      if (timer) clearTimeout(timer);
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }, function (err) {
      if (timer) clearTimeout(timer);
      throw err;
    });
  }

  let userScrolledUp = false;
  let scrollBtn = null;
  let doneSoundAudioCtx = null;

  function playDoneSound() {
    try {
      if (!window.AudioContext && !window.webkitAudioContext) return;
      if (!doneSoundAudioCtx) {
        doneSoundAudioCtx = new (window.AudioContext || window.webkitAudioContext)();
      }
      if (doneSoundAudioCtx.state === 'suspended') {
        doneSoundAudioCtx.resume();
      }
      var osc = doneSoundAudioCtx.createOscillator();
      var gain = doneSoundAudioCtx.createGain();
      
      osc.type = 'sine'; // Bell-like
      osc.frequency.setValueAtTime(880, doneSoundAudioCtx.currentTime); 
      osc.frequency.exponentialRampToValueAtTime(1760, doneSoundAudioCtx.currentTime + 0.1); 
      
      gain.gain.setValueAtTime(0, doneSoundAudioCtx.currentTime);
      gain.gain.linearRampToValueAtTime(0.3, doneSoundAudioCtx.currentTime + 0.05); 
      gain.gain.exponentialRampToValueAtTime(0.001, doneSoundAudioCtx.currentTime + 2.0); 
      
      osc.connect(gain);
      gain.connect(doneSoundAudioCtx.destination);
      osc.start();
      osc.stop(doneSoundAudioCtx.currentTime + 2.0);
    } catch (e) {
      console.warn("Done sound failed:", e);
    }
  }

  function initScrollTracking() {
    scrollBtn = $("scroll-update-btn");
    var v = $("view-home");
    if (!v) return;
    
    v.addEventListener("scroll", function() {
      if (v.scrollHeight - v.scrollTop - v.clientHeight > 20) {
        userScrolledUp = true;
      } else {
        userScrolledUp = false;
        if (scrollBtn) scrollBtn.classList.add("hidden");
      }
    });

    if (scrollBtn) {
      scrollBtn.addEventListener("click", function() {
        userScrolledUp = false;
        scrollBtn.classList.add("hidden");
        scrollToBottom();
      });
    }
  }
  
  setTimeout(initScrollTracking, 10);

  function scrollToBottom() {
    var v = $("view-home");
    if (!v) return;
    
    if (!userScrolledUp) {
      v.scroll({ top: v.scrollHeight, behavior: 'smooth' });
    } else if (Chat && Chat.streaming) {
      if (scrollBtn) {
        scrollBtn.textContent = "UPDATE";
        scrollBtn.classList.remove("done");
        scrollBtn.classList.remove("hidden");
      }
    }
  }

  /* ---------------- rich message rendering (code blocks) ---------------- */
  var LANG_MAP = {
    html: { label: "HTML", ext: ".html" }, htm: { label: "HTML", ext: ".html" },
    xml: { label: "XML", ext: ".xml" }, svg: { label: "SVG", ext: ".svg" },
    js: { label: "JavaScript", ext: ".js" }, javascript: { label: "JavaScript", ext: ".js" },
    jsx: { label: "JavaScript (JSX)", ext: ".jsx" },
    ts: { label: "TypeScript", ext: ".ts" }, tsx: { label: "TypeScript (TSX)", ext: ".tsx" },
    py: { label: "Python", ext: ".py" }, python: { label: "Python", ext: ".py" },
    css: { label: "CSS", ext: ".css" }, scss: { label: "SCSS", ext: ".scss" },
    json: { label: "JSON", ext: ".json" },
    yaml: { label: "YAML", ext: ".yaml" }, yml: { label: "YAML", ext: ".yaml" },
    sh: { label: "Shell", ext: ".sh" }, bash: { label: "Shell", ext: ".sh" },
    zsh: { label: "Shell", ext: ".sh" }, shell: { label: "Shell", ext: ".sh" },
    sql: { label: "SQL", ext: ".sql" },
    md: { label: "Markdown", ext: ".md" }, markdown: { label: "Markdown", ext: ".md" },
    c: { label: "C", ext: ".c" }, cpp: { label: "C++", ext: ".cpp" }, "c++": { label: "C++", ext: ".cpp" },
    java: { label: "Java", ext: ".java" }, go: { label: "Go", ext: ".go" }, rs: { label: "Rust", ext: ".rs" },
    rb: { label: "Ruby", ext: ".rb" }, php: { label: "PHP", ext: ".php" },
    swift: { label: "Swift", ext: ".swift" }, kt: { label: "Kotlin", ext: ".kt" },
    applescript: { label: "AppleScript", ext: ".applescript" }
  };
  function langLabel(lang) {
    var e = LANG_MAP[(lang || "").toLowerCase()];
    return e ? e.label : (lang ? lang.toUpperCase() : "CODE");
  }
  function langExt(lang) {
    var e = LANG_MAP[(lang || "").toLowerCase()];
    return e ? e.ext : ".txt";
  }

  function escapeHtml(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  // Best-effort, safe (escape-first) syntax tinting — not a real parser,
  // just enough to make code read like it does in an actual editor.
  function highlightCode(text, lang) {
    var src = escapeHtml(text);
    var saved = [];
    function stash(cls, s) {
      // token wraps the index as "x<digits>" so the number pass (\b\d+\b)
      // can't match inside a token and destroy an earlier stash - the "x"
      // glues to the digits (no word boundary); NUL keeps it collision-safe
      var token = "\u0000x" + saved.length + "\u0000";
      saved.push('<span class="tok-' + cls + '">' + s + "</span>");
      return token;
    }
    var key = (lang || "").toLowerCase();

    if (key === "html" || key === "htm" || key === "xml" || key === "svg") {
      src = src.replace(/&lt;!--[\s\S]*?--&gt;/g, function (m) { return stash("comment", m); });
      src = src.replace(/"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'/g, function (m) { return stash("string", m); });
      src = src.replace(/(&lt;\/?)([a-zA-Z][\w:-]*)/g, function (m, p1, p2) {
        return p1 + '<span class="tok-tag">' + p2 + "</span>";
      });
      src = src.replace(/([a-zA-Z_:][\w:-]*)(=)(\u0000x\d+\u0000)/g, function (m, name, eq, val) {
        return '<span class="tok-attr">' + name + "</span>" + eq + val;
      });
    } else if (key === "css" || key === "scss") {
      src = src.replace(/\/\*[\s\S]*?\*\//g, function (m) { return stash("comment", m); });
      src = src.replace(/"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'/g, function (m) { return stash("string", m); });
      src = src.replace(/([.#]?[a-zA-Z_-][\w-]*)(\s*[:{])/g, function (m, name, tail) {
        return '<span class="tok-prop">' + name + "</span>" + tail;
      });
      src = src.replace(/(#[0-9a-fA-F]{3,8}\b|\b\d+\.?\d*(px|em|rem|%|vh|vw|s|deg)?\b)/g, function (m) {
        return stash("num", m);
      });
    } else if (key === "json") {
      src = src.replace(/"(?:[^"\\]|\\.)*"(?=\s*:)/g, function (m) { return stash("attr", m); });
      src = src.replace(/"(?:[^"\\]|\\.)*"/g, function (m) { return stash("string", m); });
      src = src.replace(/\b(true|false|null)\b/g, function (m) { return stash("kw", m); });
      src = src.replace(/-?\b\d+\.?\d*\b/g, function (m) { return stash("num", m); });
    } else {
      src = src.replace(/(^|[^:])\/\/[^\n]*|^#[^\n]*|\/\*[\s\S]*?\*\//gm, function (m) { return stash("comment", m); });
      src = src.replace(/"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|`(?:[^`\\]|\\.)*`/g, function (m) { return stash("string", m); });
      src = src.replace(/\b\d+\.?\d*\b/g, function (m) { return stash("num", m); });
      var kw = "function|const|let|var|if|else|for|while|return|def|class|import|from|export|" +
        "default|new|this|self|True|False|None|true|false|null|undefined|public|private|static|" +
        "void|int|str|string|print|async|await|try|catch|except|finally|switch|case|break|" +
        "continue|elif|in|of|is|not|and|or|lambda|yield|with|as|fn|impl|struct|enum|interface|" +
        "type|func|package";
      src = src.replace(new RegExp("\\b(" + kw + ")\\b", "g"), function (m) { return stash("kw", m); });
    }

    for (var i = 0; i < saved.length; i++) {
      src = src.split("\u0000x" + i + "\u0000").join(saved[i]);
    }
    return src;
  }

  var ICON_COPY = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ' +
    'stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="12" height="12" rx="2"/>' +
    '<path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
  var ICON_CHECK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" ' +
    'stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>';
  var ICON_DOWNLOAD = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ' +
    'stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>' +
    '<polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';

  function buildTranslationBlock(text) {
    var wrap = el("div", "translation-block");
    try {
      var data = JSON.parse(text);
      
      var leftPane = el("div", "translation-pane source-pane");
      var leftHead = el("div", "translation-head", data.source_lang || "Source");
      var leftBody = el("div", "translation-body", data.source_text || "");
      leftPane.appendChild(leftHead);
      leftPane.appendChild(leftBody);
      
      var rightPane = el("div", "translation-pane target-pane");
      var rightHead = el("div", "translation-head", data.target_lang || "Target");
      var rightBody = el("div", "translation-body", data.target_text || "");
      rightPane.appendChild(rightHead);
      rightPane.appendChild(rightBody);
      
      wrap.appendChild(leftPane);
      wrap.appendChild(rightPane);
    } catch (e) {
      wrap.style.padding = "12px";
      wrap.style.color = "var(--txt1, #1a1918)";
      wrap.style.whiteSpace = "pre-wrap";
      wrap.textContent = "Translating...\n\n" + text;
    }
    return wrap;
  }

  function buildCodeBlock(lang, text) {
    var wrap = el("div", "code-block");
    var head = el("div", "code-block-head");
    head.appendChild(el("span", "code-block-lang", langLabel(lang)));
    var actions = el("div", "code-block-actions");
    var dlBtn = el("button", "cb-btn cb-dl");
    dlBtn.type = "button"; dlBtn.title = "Download"; dlBtn.innerHTML = ICON_DOWNLOAD;
    var cpBtn = el("button", "cb-btn cb-copy");
    cpBtn.type = "button"; cpBtn.title = "Copy"; cpBtn.innerHTML = ICON_COPY;
    actions.appendChild(dlBtn);
    actions.appendChild(cpBtn);
    head.appendChild(actions);
    wrap.appendChild(head);

    var pre = el("pre", "code-block-body");
    var codeEl = document.createElement("code");
    codeEl.innerHTML = highlightCode(text, lang);
    pre.appendChild(codeEl);
    wrap.appendChild(pre);

    cpBtn.addEventListener("click", function () {
      function mark() {
        cpBtn.innerHTML = ICON_CHECK;
        cpBtn.classList.add("done");
        setTimeout(function () { cpBtn.innerHTML = ICON_COPY; cpBtn.classList.remove("done"); }, 1200);
      }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(mark, mark);
      } else {
        mark();
      }
    });
    dlBtn.addEventListener("click", function () {
      var blob = new Blob([text], { type: "text/plain" });
      var url = URL.createObjectURL(blob);
      var a = document.createElement("a");
      a.href = url;
      a.download = "snippet" + langExt(lang);
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
    });

    return wrap;
  }

  // splits raw assistant text into alternating plain-text / fenced-code
  // segments; a still-open trailing fence (mid-stream) renders as an
  // in-progress code block so it doesn't flash as raw ``` text first
  function splitCodeBlocks(raw) {
    var blocks = [];
    var re = /```([a-zA-Z0-9_+-]*)[ \t]*\n?([\s\S]*?)```/g;
    var lastIndex = 0, m;
    while ((m = re.exec(raw))) {
      if (m.index > lastIndex) blocks.push({ type: "text", text: raw.slice(lastIndex, m.index) });
      blocks.push({ type: "code", lang: m[1], text: m[2] });
      lastIndex = re.lastIndex;
    }
    var rest = raw.slice(lastIndex);
    var openIdx = rest.indexOf("```");
    if (openIdx !== -1) {
      if (openIdx > 0) blocks.push({ type: "text", text: rest.slice(0, openIdx) });
      var after = rest.slice(openIdx + 3);
      var nl = after.indexOf("\n");
      var lang = "", body = after;
      if (nl !== -1) { lang = after.slice(0, nl).trim(); body = after.slice(nl + 1); }
      blocks.push({ type: "code", lang: lang, text: body });
    } else if (rest) {
      blocks.push({ type: "text", text: rest });
    }
    return blocks;
  }

  function parseMarkdown(text, container) {
    var docSplit = text.split(/\n\s*---\s*\n/);
    
    for (var i = 0; i < docSplit.length; i++) {
      var part = docSplit[i];
      var isDoc = (i > 0 || (docSplit.length === 1 && part.length > 500));
      var partContainer = container;
      
      if (isDoc) {
        partContainer = el("div", "document-card");
        container.appendChild(partContainer);
      }
      
      var lines = part.split("\n");
      for (var j = 0; j < lines.length; j++) {
        var line = lines[j];
        
        var titleMatch = line.match(/^\s*\*\*([^\*]+)\*\*\s*$/);
        if (titleMatch) {
          var h = document.createElement("div");
          h.className = "markdown-title-block";
          h.textContent = titleMatch[1];
          partContainer.appendChild(h);
        } else {
          var inlineRe = /(\[([^\]]+)\]\((https?:\/\/[^\s\)]+)\))|(\*\*([^\*]+)\*\*)/g;
          var lastIndex = 0, m;
          var p = document.createElement("span");
          var hasInline = false;
          
          while ((m = inlineRe.exec(line))) {
            hasInline = true;
            if (m.index > lastIndex) {
              p.appendChild(document.createTextNode(line.slice(lastIndex, m.index)));
            }
            if (m[1]) {
              var a = document.createElement("a");
              a.href = m[3];
              a.className = "source-bubble";
              a.target = "_blank";
              a.innerHTML = '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" class="feather feather-external-link"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"></path><polyline points="15 3 21 3 21 9"></polyline><line x1="10" y1="14" x2="21" y2="3"></line></svg> ' + m[2];
              p.appendChild(a);
            } else if (m[4]) {
              var b = document.createElement("strong");
              b.className = "markdown-bold";
              b.textContent = m[5];
              p.appendChild(b);
            }
            lastIndex = inlineRe.lastIndex;
          }
          if (lastIndex < line.length) {
            p.appendChild(document.createTextNode(line.slice(lastIndex)));
          }
          
          if (hasInline) {
             partContainer.appendChild(p);
          } else {
             partContainer.appendChild(document.createTextNode(line));
          }
        }
        
        if (j < lines.length - 1) {
          partContainer.appendChild(document.createTextNode("\n"));
        }
      }
    }
  }

  function renderRich(node, raw) {
    node.innerHTML = "";
    splitCodeBlocks(raw).forEach(function (b) {
      if (b.type === "code") {
        if (b.lang === "translation") {
          node.appendChild(buildTranslationBlock(b.text));
        } else {
          node.appendChild(buildCodeBlock(b.lang, b.text));
        }
      } else if (b.text) {
        parseMarkdown(b.text, node);
      }
    });
  }

  function newMsgTextNode() {
    var n = el("div", "msg-text", "");
    n._raw = "";
    return n;
  }

  var toastTimer = null;
  function toast(text) {
    var t = $("toast");
    t.textContent = text;
    t.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.classList.remove("show"); }, 1700);
  }

  /* ---------------- router ---------------- */
  var VIEW_LABELS = { home: "HOME", trade: "TRADE", events: "EVENTS",
                      history: "HISTORY", config: "CONFIG" };
  var opened = {};   // lazy first-open init flags

  function switchView(name) {
    if (name === "config") { Settings.open(); return; }
    var items = document.querySelectorAll(".nav-item");
    for (var i = 0; i < items.length; i++) {
      items[i].classList.toggle("active", items[i].getAttribute("data-view") === name);
    }
    var views = document.querySelectorAll(".view");
    for (var j = 0; j < views.length; j++) {
      views[j].classList.toggle("active", views[j].id === "view-" + name);
    }
    $("view-name").textContent = VIEW_LABELS[name] || name.toUpperCase();

    if (name === "trade") {
      if (!opened.trade) { opened.trade = true; Trade.loadWatchlist(); Trade.loadTicker(); }
      Trade.startLive();
      // canvas has real width only once the view is visible — redraw now
      setTimeout(function () { if (Trade.chartData) Trade.drawChart(); }, 30);
    } else {
      Trade.stopLive();
    }
    if (name === "events" && !opened.events) { opened.events = true; News.init(); }
    if (name === "history") { History.load(); }
  }

  let navAudioCtx = null;
  function playNavSound(index) {
    try {
      if (!window.AudioContext && !window.webkitAudioContext) return;
      if (!navAudioCtx) {
        navAudioCtx = new (window.AudioContext || window.webkitAudioContext)();
      }
      if (navAudioCtx.state === 'suspended') {
        navAudioCtx.resume();
      }
      var osc = navAudioCtx.createOscillator();
      var gain = navAudioCtx.createGain();
      osc.type = 'square';
      // Retro pitch scale based on the button index
      osc.frequency.setValueAtTime(440 + (index * 60), navAudioCtx.currentTime);
      // Fast attack and decay for a subtle 'blip'
      gain.gain.setValueAtTime(0.05, navAudioCtx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, navAudioCtx.currentTime + 0.1);
      
      osc.connect(gain);
      gain.connect(navAudioCtx.destination);
      osc.start();
      osc.stop(navAudioCtx.currentTime + 0.1);
    } catch (e) {
      console.warn("Audio feedback failed:", e);
    }
  }

  document.querySelectorAll(".nav-item").forEach(function (btn, index) {
    btn.addEventListener("click", function () {
      switchView(btn.getAttribute("data-view"));
      
      playNavSound(index);
      
      // Light haptic feedback
      if (navigator.vibrate) {
        navigator.vibrate(10);
      }
    });
  });

  /* ---------------- stats readouts ---------------- */
  var STAT_COLORS = {
    cpu: "var(--accent)", gpu: "var(--accent2)",
    mem: "var(--accent3)", net: "var(--accent5)"
  };
  var Stats = {
    timer: null,
    ws: null,
    wantOn: false,
    // readouts live behind Settings > General > "System readouts". When
    // visible, telemetry streams over a persistent WebSocket (no repeated
    // TCP setup); if the socket can't open or drops, we fall back to HTTP
    // polling so the meters still update.
    setVisible: function (on) {
      Stats.wantOn = !!on;
      document.documentElement.classList.toggle("stats-on", !!on);
      Stats.stopPolling();
      Stats.closeWS();
      if (on) Stats.connect();
    },
    connect: function () {
      try {
        var proto = location.protocol === "https:" ? "wss://" : "ws://";
        var sock = new WebSocket(proto + location.host + "/ws/telemetry");
        Stats.ws = sock;
        sock.onmessage = function (e) {
          try { Stats.apply(JSON.parse(e.data)); } catch (err) {}
        };
        sock.onerror = function () { try { sock.close(); } catch (e) {} };
        sock.onclose = function () {
          if (Stats.ws === sock) Stats.ws = null;
          // dropped while still wanted → fall back to polling
          if (Stats.wantOn && !Stats.timer) Stats.startPolling();
        };
      } catch (e) {
        Stats.startPolling();
      }
    },
    closeWS: function () {
      if (Stats.ws) {
        var s = Stats.ws; Stats.ws = null;
        try { s.onclose = null; s.close(); } catch (e) {}
      }
    },
    startPolling: function () {
      if (Stats.timer) return;
      Stats.tick();
      Stats.timer = setInterval(Stats.tick, 2000);
    },
    stopPolling: function () {
      if (Stats.timer) { clearInterval(Stats.timer); Stats.timer = null; }
    },
    tick: function () {
      getJSON("/api/stats").then(Stats.apply)
        .catch(function () { /* server briefly unreachable */ });
    },
    apply: function (s) {
      Stats.set("cpu", s.cpu);
      Stats.set("gpu", s.gpu);
      Stats.set("mem", s.mem);
      Stats.set("net", s.net ? s.net.pct : 0);
      if (s.net) {
        $("stat-net").title = "↓ " + fmtNum(s.net.down_kbps, 1) + " KB/s · ↑ " +
                              fmtNum(s.net.up_kbps, 1) + " KB/s";
      }
    },
    set: function (key, val) {
      var pct = Math.max(0, Math.min(100, Number(val) || 0));
      $("stat-" + key).textContent = pct.toFixed(0) + "%";
      var bar = $("bar-" + key);
      bar.style.width = pct + "%";
      bar.style.background = pct > 85 ? "var(--neg)" :
                             pct > 65 ? "var(--warn)" :
                             (STAT_COLORS[key] || "var(--accent)");
    }
  };

  /* ---------------- engine status ---------------- */
  var Status = {
    data: null,
    start: function () {
      Status.tick();
      setInterval(Status.tick, 10000);
    },
    tick: function () {
      getJSON("/api/status").then(function (st) {
        Status.data = st;
        $("engine-dot").className = "dot " + (st.engine_online ? "online" : "offline");
        $("engine-model").textContent = st.engine_online ? st.model : "engine offline";
        if (st.tagline) $("tagline").textContent = st.tagline;
      }).catch(function () {
        $("engine-dot").className = "dot offline";
        $("engine-model").textContent = "server offline";
      });
    }
  };

  /* ---------------- HOME · chat ---------------- */
  /* ---------------- typing prediction (neural engine) ----------------
     The server-side n-gram model (core/neural.py) learns from every
     message; while the user types, the likely continuation appears as
     dim ghost text after the cursor — Tab accepts it. */
  var Predict = {
    timer: null,
    seq: 0,          // race guard: only the newest request may render
    current: "",     // the suggestion currently on screen

    onInput: function () {
      $("neural-suggestion-pill").classList.add("hidden");
      Predict.clear();
      clearTimeout(Predict.timer);
      Predict.timer = setTimeout(Predict.request, 140);
    },

    request: function () {
      var input = $("chat-input");
      var text = input.value;
      if (!text.trim()) return;
      var mySeq = ++Predict.seq;
      getJSON("/api/neural/predict?text=" + encodeURIComponent(text))
        .then(function (r) {
          if (mySeq !== Predict.seq) return;           // superseded
          if ($("chat-input").value !== text) return;  // user kept typing
          Predict.show(r.completion || "");
        })
        .catch(function () {});
    },

    show: function (completion) {
      Predict.current = completion;
      var input = $("chat-input");
      $("ghost-typed").textContent = input.value;
      $("ghost-suggest").textContent = completion;
      $("ghost-text").scrollTop = input.scrollTop;
    },

    clear: function () {
      Predict.current = "";
      $("ghost-typed").textContent = "";
      $("ghost-suggest").textContent = "";
    },

    accept: function () {
      if (!Predict.current) return false;
      var input = $("chat-input");
      input.value += Predict.current;
      Predict.clear();
      input.style.height = "auto";
      input.style.height = Math.min(input.scrollHeight, 96) + "px";
      Chat.updateSendButton();
      Predict.onInput();   // chain: predict what comes after the accept
      return true;
    }
  };

  /* ---------------- shell-command permission gate ----------------
     The backend pauses a raw shell command and streams a
     permission_request; we show a strict Allow/Deny modal and POST the
     decision to /api/permissions/confirm to unblock (or cancel) it. */
  var Permission = {
    ask: function (ev) {
      var overlay = $("perm-modal");
      // tool-aware copy: a shell command vs. a file write read differently
      if (ev.tool === "write_file" || ev.kind === "file") {
        $("perm-title").textContent = "Allow Yasumi to write this file?";
        $("perm-sub").textContent = "Yasumi wants to save a new file to its " +
          "workspace folder. Review it and choose.";
      } else {
        $("perm-title").textContent = "Run this command?";
        $("perm-sub").textContent = "Yasumi wants to run a shell command on " +
          "your Mac. Review it and choose.";
      }
      $("perm-command").textContent = ev.command || "(nothing to show)";
      overlay.classList.add("show");
      var done = false;
      function decide(allow) {
        if (done) return;
        done = true;
        overlay.classList.remove("show");
        fetch("/api/permissions/confirm", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ token: ev.token, allow: allow })
        }).catch(function () {});
      }
      $("perm-allow").onclick = function () { decide(true); };
      $("perm-deny").onclick = function () { decide(false); };
    }
  };

  var Chat = {
    sessionId: null,
    streaming: false,
    controller: null,   // AbortController for the in-flight /api/chat request
    queue: [],          // {text, el} queued while a reply is streaming
    lastReplyWasLong: false,   // guards against the model re-continuing a
                               // just-finished long reply on the next turn

    init: function () {
      var input = $("chat-input");
      $("chat-send").addEventListener("click", function () {
        var hasText = input.value.trim().length > 0;
        if (Chat.streaming && !hasText) { Chat.stop(); return; }
        Chat.send();
      });
      $("chat-new").addEventListener("click", Chat.reset);
      input.addEventListener("keydown", function (e) {
        if (e.key === "Enter" && !e.shiftKey) {
          e.preventDefault();
          Chat.send();
        } else if (e.key === "Tab" && !e.shiftKey && Predict.current) {
          e.preventDefault();
          Predict.accept();
        } else if (e.key === "Escape" && Predict.current) {
          Predict.clear();
        }
      });
      input.addEventListener("input", function () {
        input.style.height = "auto";
        input.style.height = Math.min(input.scrollHeight, 96) + "px";
        Chat.updateSendButton();
        Predict.onInput();
      });
      input.addEventListener("scroll", function () {
        $("ghost-text").scrollTop = input.scrollTop;
      });
      document.querySelectorAll(".chip").forEach(function (chip) {
        chip.addEventListener("click", function () {
          input.value = chip.getAttribute("data-msg") || chip.textContent;
          Chat.send();
        });
      });
    },

    reset: function () {
      if (Chat.controller) Chat.controller.abort();
      Chat.queue = [];
      Chat.sessionId = null;
      var box = $("chat-messages");
      box.innerHTML = "";
      box.classList.remove("has-messages");
      $("chat-empty").style.display = "";
    },

    showMessages: function () {
      $("chat-empty").style.display = "none";
      $("chat-messages").classList.add("has-messages");
    },

    addUser: function (text) {
      Chat.showMessages();
      var box = $("chat-messages");
      box.appendChild(el("div", "msg user", text));
      scrollToBottom();
    },

    addAssistant: function () {
      var box = $("chat-messages");
      var wrap = el("div", "msg assistant thinking");
      wrap.appendChild(el("div", "who micro-label", "YASUMI"));
      wrap.appendChild(newMsgTextNode());
      var think = el("div", "think-line");
      think.appendChild(el("span", "think-orb"));
      think.appendChild(el("span", "think-word", "Thinking"));
      wrap.appendChild(think);
      box.appendChild(wrap);
      scrollToBottom();
      return wrap;
    },

    // update the shimmer status word and keep it below the latest content
    setThink: function (row, word) {
      var line = row.querySelector(".think-line");
      if (!line) return;
      line.querySelector(".think-word").textContent = word;
      row.appendChild(line);
    },

    setBusy: function (busy) {
      if (Chat.streaming && !busy) {
        playDoneSound();
        if (userScrolledUp && scrollBtn) {
          scrollBtn.textContent = "DONE";
          scrollBtn.classList.add("done");
        }
      }
      Chat.streaming = busy;
      // the input stays enabled while busy so the user can keep typing —
      // a message sent now gets queued instead of blocked (see send()) —
      // only the send/stop button's face reacts to the busy state.
      Chat.updateSendButton();
    },

    updateSendButton: function () {
      var hasText = $("chat-input").value.trim().length > 0;
      var showStop = Chat.streaming && !hasText;
      var btn = $("chat-send");
      btn.classList.toggle("stop-mode", showStop);
      btn.title = showStop ? "Stop" : (Chat.streaming ? "Queue" : "Send");
      $("send-icon").classList.toggle("hidden", showStop);
      $("stop-icon").classList.toggle("hidden", !showStop);
    },

    stop: function () {
      if (Chat.controller) Chat.controller.abort();
    },

    fetchNeuralSuggestion: function() {
      var pill = $("neural-suggestion-pill");
      var textEl = $("neural-suggestion-text");
      pill.classList.add("hidden");
      if (!Chat.sessionId) return;
      getJSON("/api/neural/suggest_next?session_id=" + encodeURIComponent(Chat.sessionId))
        .then(function(res) {
          if (res.suggestion) {
            textEl.textContent = res.suggestion;
            pill.classList.remove("hidden");
            pill.onclick = function() {
              var input = $("chat-input");
              input.value = res.suggestion;
              input.style.height = "auto";
              input.style.height = Math.min(input.scrollHeight, 96) + "px";
              pill.classList.add("hidden");
              Chat.send();
            };
          }
        }).catch(function(){});
    },

    loadSession: function (session) {
      Chat.reset();
      Chat.sessionId = session.id;
      Chat.showMessages();
      var box = $("chat-messages");
      (session.messages || []).forEach(function (m) {
        if (m.role === "user") {
          box.appendChild(el("div", "msg user", m.content));
        } else if (m.role === "assistant" && m.content) {
          var wrap = el("div", "msg assistant");
          wrap.appendChild(el("div", "who micro-label", "YASUMI"));
          var node = newMsgTextNode();
          node._raw = m.content;
          renderRich(node, m.content);
          wrap.appendChild(node);
          box.appendChild(wrap);
        }
      });
      box.scrollTop = box.scrollHeight;
      switchView("home");
    },

    /* ---- queueing: a message sent while busy is shown right away and
       held, never dropped and never run in parallel with the current
       reply — the next turn only starts once this one is fully done. */
    enqueue: function (text) {
      Chat.showMessages();
      var box = $("chat-messages");
      var bubble = el("div", "msg user queued");
      bubble.appendChild(document.createTextNode(text));
      bubble.appendChild(el("span", "queued-badge", "QUEUED"));
      box.appendChild(bubble);
      box.scrollTop = box.scrollHeight;
      Chat.queue.push({ text: text, el: bubble });
    },

    processQueue: function () {
      if (Chat.streaming || !Chat.queue.length) return;
      // everything that piled up while the last reply was running goes
      // in as one group, in order — the model sees them together and can
      // either call out how they connect or just work through them one
      // after another, per THINKING_RULES in core/yasumi.py.
      var batch = Chat.queue.splice(0, Chat.queue.length);
      batch.forEach(function (item) {
        // queued → executing: the badge starts shimmering so the user
        // sees their message is being worked on, not sitting idle
        item.el.classList.remove("queued");
        item.el.classList.add("executing");
        var badge = item.el.querySelector(".queued-badge");
        if (badge) badge.textContent = "RUNNING";
      });
      Chat.executing = batch;
      if (batch.length === 1) {
        Chat.run(Chat.withContinuationGuard(batch[0].text));
        return;
      }
      var list = batch.map(function (b, i) { return (i + 1) + ". " + b.text; }).join("\n");
      var combined = "(" + batch.length + " requests queued while you " +
        "were busy)\n" + list + "\n\n(";
      if (Chat.lastReplyWasLong) {
        // trailing, not leading — a small model weighs the instruction
        // closest to where it must start answering more heavily
        Chat.lastReplyWasLong = false;
        combined += "the above are NEW, separate requests — your " +
          "previous reply already finished and is not to be continued " +
          "or rewritten; address only the numbered requests above";
      } else {
        combined += "handle every one of the above";
      }
      combined += ", in order, using tools as needed for each; say up " +
        "front if any of them are connected to each other, otherwise " +
        "just work through them one after another)";
      Chat.run(combined);
    },

    // a 7B local model can drift into re-continuing whatever it just
    // finished writing, especially after a long reply — nudge it back
    // on THIS one turn, then clear the flag so ordinary turns stay clean
    withContinuationGuard: function (text) {
      if (!Chat.lastReplyWasLong) return text;
      Chat.lastReplyWasLong = false;
      // trailing, not leading — a small model weighs the instruction
      // closest to where it must start answering more heavily
      return text + "\n\n(the above is a new, separate request — your " +
        "previous reply already finished and is not to be continued or " +
        "rewritten; answer only what is asked directly above)";
    },

    send: function () {
      var input = $("chat-input");
      var text = input.value.trim();
      if (!text) return;
      input.value = "";
      input.style.height = "auto";
      Predict.clear();

      if (Chat.streaming) {
        Chat.enqueue(text);
        Chat.updateSendButton();
        return;
      }
      Chat.addUser(text);
      text = Chat.withContinuationGuard(text);
      Chat.run(text);
    },

    run: function (text) {
      var row = Chat.addAssistant();
      var textNode = row.querySelector(".msg-text");
      var box = $("chat-messages");
      Chat.setBusy(true);
      Chat.controller = new AbortController();

      fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text, session_id: Chat.sessionId }),
        signal: Chat.controller.signal
      }).then(function (res) {
        if (!res.ok || !res.body) throw new Error("HTTP " + res.status);
        var reader = res.body.getReader();
        var decoder = new TextDecoder();
        var buffer = "";

        function handle(line) {
          if (!line.trim()) return;
          var ev;
          try { ev = JSON.parse(line); } catch (e) { return; }
          if (ev.type === "session") {
            Chat.sessionId = ev.session_id;
          } else if (ev.type === "token") {
            row.classList.remove("thinking");
            row.classList.remove("acting");
            textNode._raw += ev.text;
            if (!textNode._renderPending) {
              textNode._renderPending = true;
              requestAnimationFrame(function() {
                renderRich(textNode, textNode._raw);
                textNode._renderPending = false;
                scrollToBottom();
              });
            }
          } else if (ev.type === "tool") {
            row.classList.remove("thinking");
            // multi-step work: quicker shimmer + live status word
            row.classList.add("acting");
            var thinkMsg = "Working — " + ev.name;
            if (ev.name === "deliberate") thinkMsg = "Planning steps";
            else if (ev.name === "process" && ev.args && ev.args.status) thinkMsg = ev.args.status;
            else if (ev.name === "process") thinkMsg = "Message processing and logic analyzing...";
            Chat.setThink(row, thinkMsg);
            var chip = el("div", "tool-chip");
            chip.appendChild(el("span", "tool-name", "⚙ " + ev.name));
            var argstr = "";
            try { argstr = JSON.stringify(ev.args); } catch (e) { argstr = ""; }
            if (argstr && argstr !== "{}") {
              chip.appendChild(document.createTextNode(
                " " + (argstr.length > 80 ? argstr.slice(0, 80) + "…" : argstr)));
            }
            row.insertBefore(chip, textNode);
            // stream any post-tool text into a fresh text node
            textNode = newMsgTextNode();
            row.appendChild(textNode);
            scrollToBottom();
          } else if (ev.type === "tool_result") {
            var chips = row.querySelectorAll(".tool-chip");
            var last = chips[chips.length - 1];
            if (last && ev.result) {
              var out = ev.result.length > 160 ? ev.result.slice(0, 160) + "…" : ev.result;
              last.appendChild(el("span", "tool-out", out));
            }
            scrollToBottom();
          } else if (ev.type === "permission_request") {
            // the server has paused a shell command — ask before it runs
            Chat.setThink(row, "Waiting for your OK");
            Permission.ask(ev);
          } else if (ev.type === "error") {
            row.classList.remove("thinking");
            row.classList.remove("acting");
            row.appendChild(el("div", "msg-error", ev.message));
          }
        }

        function pump() {
          return reader.read().then(function (r) {
            if (r.done) {
              handle(buffer);
              return null;
            }
            buffer += decoder.decode(r.value, { stream: true });
            var lines = buffer.split("\n");
            buffer = lines.pop();
            lines.forEach(handle);
            return pump();
          });
        }
        return pump();
      }).catch(function (err) {
        row.classList.remove("thinking");
        row.classList.remove("acting");
        if (err.name !== "AbortError") {
          row.appendChild(el("div", "msg-error", "Connection lost: " + err.message));
        } else if (!textNode.textContent.trim()) {
          // stopped before any text arrived — say so instead of leaving a
          // silent, empty assistant bubble
          textNode.textContent = "(stopped)";
        }
      }).finally(function () {
        row.classList.remove("thinking");
        row.classList.remove("acting");
        (Chat.executing || []).forEach(function (item) {
          item.el.classList.remove("executing");
          var badge = item.el.querySelector(".queued-badge");
          if (badge) badge.remove();
        });
        Chat.executing = null;
        Chat.controller = null;
        var totalLen = 0;
        row.querySelectorAll(".msg-text").forEach(function (n) {
          totalLen += n.textContent.length;
        });
        Chat.lastReplyWasLong = totalLen > 400;
        Chat.setBusy(false);
        $("chat-input").focus();
        if (!Chat.queue.length && (!Config.current || !Config.current.neural || Config.current.neural.show_suggestions !== false)) {
          Chat.fetchNeuralSuggestion();
        }
        Chat.processQueue();   // strictly sequential — the next turn only
                                // starts once this one has fully finished
      });
    }
  };

  /* ---------------- TRADE  (Yahoo-Finance-style) ---------------- */
  var Trade = {
    symbol: null,
    range: "1D",
    chartData: null,
    lastPrice: null,
    tickerBuilt: false,
    tickerSymbols: null,
    liveTimer: null,
    chartTimer: null,
    pulseTimer: null,
    loadToken: 0,    // bumped on every load() — stale analyze responses are dropped
    chartToken: 0,   // bumped on every loadRange() — stale chart responses/tweens are dropped

    init: function () {
      $("trade-analyze").addEventListener("click", function () {
        var sym = $("trade-symbol").value.trim().toUpperCase();
        if (sym) Trade.load(sym);
      });
      
      var btnRunPrediction = $("btn-run-prediction");
      if (btnRunPrediction) {
        btnRunPrediction.addEventListener("click", function() {
          var input = $("chat-input");
          input.value = "predict market analysis";
          // switch to home view
          document.querySelector(".nav-item[data-view='home']").click();
          Chat.send();
        });
      }
      $("trade-symbol").addEventListener("keydown", function (e) {
        if (e.key === "Enter") Trade.load($("trade-symbol").value);
      });
      document.querySelectorAll(".range-tab").forEach(function (tab) {
        tab.addEventListener("click", function () {
          Trade.setRange(tab.getAttribute("data-range"));
        });
      });
      window.addEventListener("resize", function () {
        if (Trade.chartData) Trade.drawChart();
      });

      var canvas = $("trade-chart");
      canvas.addEventListener("mousemove", function(e) {
        if (!Trade.chartData || !Trade.chartData.close || Trade.chartData.close.length === 0) return;
        var rect = canvas.getBoundingClientRect();
        var x = e.clientX - rect.left;
        var padL = 8, padR = 66;
        var plotW = canvas.width / (window.devicePixelRatio || 1) - padL - padR;
        var n = Trade.chartData.close.length;
        var rawIndex = (x - padL) / plotW * (n > 1 ? (n - 1) : 1);
        var idx = Math.max(0, Math.min(n - 1, Math.round(rawIndex)));
        if (Trade.hoverIndex !== idx) {
          Trade.hoverIndex = idx;
          Trade.isHovering = true;
          Trade.drawChart();
        }
      });
      canvas.addEventListener("mouseleave", function() {
        if (Trade.isHovering) {
          Trade.isHovering = false;
          Trade.hoverIndex = null;
          Trade.drawChart();
        }
      });

      // default symbol so the view isn't empty on first open
      Trade.load("AAPL");
    },

    /* ---- live polling while the Trade view is open ---- */
    startLive: function () {
      Trade.stopLive();
      Trade.liveTimer = setInterval(function () {
        Trade.refreshTicker();
        if (Trade.symbol) Trade.refreshQuote();
      }, 4000);
      Trade.chartTimer = setInterval(function () {
        if (Trade.symbol) Trade.loadRange(true);
      }, 15000);
    },

    stopLive: function () {
      clearInterval(Trade.liveTimer); Trade.liveTimer = null;
      clearInterval(Trade.chartTimer); Trade.chartTimer = null;
    },

    refreshQuote: function () {
      if (!Trade.symbol) return;
      getJSON("/api/trade/quote?symbol=" + encodeURIComponent(Trade.symbol))
        .then(function (q) {
          if (!q || !q.ok) return;
          Trade.renderHeader(q, Trade.symbol);
        })
        .catch(function () {});
    },

    /* ---- sliding portfolio ticker (top of Trade) ---- */
    loadTicker: function () { Trade.refreshTicker(); },

    refreshTicker: function () {
      getJSON("/api/trade/watchlist").then(function (list) {
        var valid = (list || []).filter(function (q) { return q && q.ok; });
        if (!valid.length) return;
        var track = $("ticker-track");
        // a symbol that merely blips once (ok:false for one poll) must not
        // stay missing forever — rebuild whenever the SET of live symbols
        // actually changes, not just on the very first successful poll.
        var symbols = valid.map(function (q) { return q.symbol; }).join(",");
        if (!Trade.tickerBuilt || symbols !== Trade.tickerSymbols) {
          track.innerHTML = "";
          valid.concat(valid).forEach(function (q) {
            track.appendChild(Trade.buildTickerItem(q));
          });
          Trade.tickerBuilt = true;
          Trade.tickerSymbols = symbols;
          return;
        }
        // update existing nodes in place so the CSS scroll never restarts
        var bySym = {};
        valid.forEach(function (q) { bySym[q.symbol] = q; });
        track.querySelectorAll(".ticker-item").forEach(function (node) {
          var q = bySym[node.getAttribute("data-sym")];
          if (q) Trade.fillTickerItem(node, q);
        });
      }).catch(function () {});
    },

    buildTickerItem: function (q) {
      var item = el("div", "ticker-item");
      item.setAttribute("data-sym", q.symbol);
      item.appendChild(el("span", "ti-sym"));
      item.appendChild(el("span", "ti-price mono"));
      item.appendChild(el("span", "ti-chg"));
      Trade.fillTickerItem(item, q);
      item.addEventListener("click", function () {
        $("trade-symbol").value = q.symbol;
        Trade.load(q.symbol);
      });
      return item;
    },

    fillTickerItem: function (item, q) {
      var pct = Number(q.change_pct) || 0;
      item.querySelector(".ti-sym").textContent = q.symbol;
      item.querySelector(".ti-price").textContent = fmtNum(q.price);
      var chgEl = item.querySelector(".ti-chg");
      chgEl.textContent = (pct >= 0 ? "▲ " : "▼ ") + Math.abs(pct).toFixed(2) + "%";
      chgEl.className = "ti-chg " + (pct >= 0 ? "up" : "down");
    },

    loadWatchlist: function () {
      getJSON("/api/trade/watchlist").then(function (list) {
        var wrap = $("trending-list");
        wrap.innerHTML = "";
        (list || []).forEach(function (q) {
          if (!q || !q.ok) return;
          var row = el("div", "trending-row");
          var left = el("div", "tr-left");
          left.appendChild(el("div", "tr-sym", q.symbol));
          left.appendChild(el("div", "tr-name", q.name || ""));
          var right = el("div", "tr-right");
          right.appendChild(el("span", "tr-price", fmtNum(q.price)));
          var pct = Number(q.change_pct) || 0;
          var chg = Number(q.change) || 0;
          right.appendChild(el("span", "tr-chg " + (pct >= 0 ? "up" : "down"),
            (chg >= 0 ? "+" : "") + fmtNum(chg) + " (" +
            (pct >= 0 ? "+" : "") + pct.toFixed(2) + "%)"));
          row.appendChild(left);
          row.appendChild(right);
          row.addEventListener("click", function () {
            $("trade-symbol").value = q.symbol;
            Trade.load(q.symbol);
          });
          wrap.appendChild(row);
        });
      }).catch(function () {});
    },

    load: function (symbol) {
      symbol = (symbol || "").trim().toUpperCase();
      if (!symbol) return;
      Trade.symbol = symbol;
      Trade.lastPrice = null;   // new instrument — don't tween from the old one
      var myLoad = ++Trade.loadToken;
      $("trade-status").textContent = "Loading " + symbol + "…";

      // quote header + signal come from analyze; chart comes from the range endpoint
      getJSON("/api/trade/analyze?symbol=" + encodeURIComponent(symbol))
        .then(function (r) {
          // a newer load() has since fired (user switched symbols while this
          // request was in flight) — this response is stale, drop it
          if (myLoad !== Trade.loadToken) return;
          if (!r.ok) {
            $("trade-status").textContent = r.error || "Could not load " + symbol + ".";
            $("trade-result").classList.add("hidden");
            $("trade-result").classList.remove("revealed");
            return;
          }
          $("trade-status").textContent = "";
          var wasHidden = $("trade-result").classList.contains("hidden");
          $("trade-result").classList.remove("hidden");
          if (wasHidden) {
            requestAnimationFrame(function () {
              $("trade-result").classList.add("revealed");
            });
          }
          Trade.renderHeader(r.quote || {}, symbol);
          Trade.renderStats(r.quote || {});
          Trade.renderSignal(r);
          Trade.loadRange();
        })
        .catch(function (err) {
          if (myLoad !== Trade.loadToken) return;
          $("trade-status").textContent = "Could not load " + symbol + ": " + err.message;
        });
    },

    setRange: function (range) {
      Trade.range = range;
      document.querySelectorAll(".range-tab").forEach(function (t) {
        t.classList.toggle("active", t.getAttribute("data-range") === range);
      });
      Trade.loadRange();
    },

    loadRange: function (animate) {
      if (!Trade.symbol) return;
      var canvas = $("trade-chart");
      var isLiveRefresh = !!animate && !!Trade.chartData;
      var myChart = ++Trade.chartToken;   // invalidates any in-flight request/tween
      if (!isLiveRefresh) {
        $("chart-loading").classList.remove("hidden");
        canvas.classList.add("fading");
      }
      getJSON("/api/trade/chart?symbol=" + encodeURIComponent(Trade.symbol) +
              "&range=" + encodeURIComponent(Trade.range))
        .then(function (c) {
          // a newer loadRange() (range switch, symbol switch, or the next
          // live-poll tick) has since started — this response is stale
          if (myChart !== Trade.chartToken) return;
          $("chart-loading").classList.add("hidden");
          if (!c.ok) {
            if (!isLiveRefresh) Trade.chartData = null;
            canvas.classList.remove("fading");
            return;
          }
          var old = Trade.chartData;
          if (isLiveRefresh && old && old.close && c.close &&
              old.close.length === c.close.length && old.range === c.range) {
            Trade.animateChartTo(old, c, myChart);
          } else {
            Trade.chartData = c;
            Trade.drawChart();
            canvas.classList.remove("fading");
          }
        })
        .catch(function () {
          if (myChart !== Trade.chartToken) return;
          $("chart-loading").classList.add("hidden");
          canvas.classList.remove("fading");
        });
    },

    /* smoothly tween the price line from its last values to fresh ones,
       instead of hard-cutting to the new series every live refresh */
    animateChartTo: function (from, to, myChart) {
      var fromClose = from.close.slice();
      var toClose = to.close.slice();
      var start = null;
      var DUR = 600;
      function step(ts) {
        // a newer loadRange() superseded this tween — stop touching
        // chartData/redrawing so it can't clobber whatever came after it
        if (myChart !== Trade.chartToken) return;
        if (!start) start = ts;
        var t = Math.min(1, (ts - start) / DUR);
        var e = t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
        if (t >= 1) {
          Trade.chartData = to;
        } else {
          var frame = {};
          for (var k in to) if (Object.prototype.hasOwnProperty.call(to, k)) frame[k] = to[k];
          frame.close = fromClose.map(function (v, i) {
            return (v == null || toClose[i] == null) ? toClose[i] : v + (toClose[i] - v) * e;
          });
          Trade.chartData = frame;
        }
        Trade.drawChart();
        if (t < 1) requestAnimationFrame(step);
      }
      requestAnimationFrame(step);
    },

    tweenText: function (elNode, from, to, decimals, ms) {
      var start = null;
      function step(ts) {
        if (!start) start = ts;
        var t = Math.min(1, (ts - start) / ms);
        var e = t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
        elNode.textContent = fmtNum(from + (to - from) * e, decimals);
        if (t < 1) requestAnimationFrame(step);
      }
      requestAnimationFrame(step);
    },

    renderHeader: function (q, symbol) {
      $("q-exchange").textContent = symbol + " · " + (q.currency || "USD");
      $("q-name").textContent = (q.name && q.name !== symbol)
        ? q.name + " (" + symbol + ")" : symbol;

      var priceEl = $("q-price");
      var rowEl = priceEl.parentElement;
      var newPrice = Number(q.price);
      if (isFinite(newPrice)) {
        if (Trade.lastPrice != null && newPrice !== Trade.lastPrice) {
          Trade.tweenText(priceEl, Trade.lastPrice, newPrice, 2, 500);
          rowEl.classList.remove("pulse-up", "pulse-down");
          void rowEl.offsetWidth;   // restart the flash on back-to-back changes
          rowEl.classList.add(newPrice >= Trade.lastPrice ? "pulse-up" : "pulse-down");
          clearTimeout(Trade.pulseTimer);
          Trade.pulseTimer = setTimeout(function () {
            rowEl.classList.remove("pulse-up", "pulse-down");
          }, 900);
        } else {
          priceEl.textContent = fmtNum(newPrice);
        }
        Trade.lastPrice = newPrice;
      }

      var chg = Number(q.change) || 0;
      var pct = Number(q.change_pct) || 0;
      var up = chg >= 0;
      $("q-change").textContent = (up ? "+" : "") + fmtNum(chg) +
        "  (" + (up ? "+" : "") + pct.toFixed(2) + "%)";
      $("q-change").className = "q-change " + (up ? "up" : "down");
      var now = new Date();
      $("q-asof").innerHTML = '<span class="live-dot"></span>As of ' +
        now.toLocaleTimeString([], { hour: "numeric", minute: "2-digit", second: "2-digit" }) +
        " · live quote";
    },

    renderStats: function (q) {
      function rangeStr(lo, hi) {
        if (lo == null || hi == null) return "—";
        return fmtNum(lo) + " – " + fmtNum(hi);
      }
      function bigNum(v) {
        if (v == null) return "—";
        v = Number(v);
        if (v >= 1e12) return (v / 1e12).toFixed(2) + "T";
        if (v >= 1e9) return (v / 1e9).toFixed(2) + "B";
        if (v >= 1e6) return (v / 1e6).toFixed(2) + "M";
        if (v >= 1e3) return (v / 1e3).toFixed(2) + "K";
        return String(v);
      }
      var items = [
        ["Previous Close", q.previous_close != null ? fmtNum(q.previous_close) : "—"],
        ["Open", q.open != null ? fmtNum(q.open) : "—"],
        ["Day's Range", rangeStr(q.day_low, q.day_high)],
        ["52 Week Range", rangeStr(q.year_low, q.year_high)],
        ["Volume", bigNum(q.volume)],
        ["Avg. Volume", bigNum(q.avg_volume)],
        ["Market Cap", bigNum(q.market_cap)],
        ["Currency", q.currency || "USD"]
      ];
      var grid = $("stats-grid");
      grid.innerHTML = "";
      items.forEach(function (it) {
        var cell = el("div", "stat-item");
        cell.appendChild(el("span", "stat-key", it[0]));
        cell.appendChild(el("span", "stat-val", it[1]));
        grid.appendChild(cell);
      });
    },

    renderSignal: function (r) {
      var sig = r.signal || {};
      var pill = $("ta-signal");
      var dir = sig.direction || "neutral";
      pill.textContent = dir.toUpperCase();
      pill.className = "signal-pill " +
        (dir === "bullish" ? "bull" : dir === "bearish" ? "bear" : "flat");
      $("ta-score").textContent = "SCORE " + (sig.score > 0 ? "+" : "") + (sig.score || 0);
      var conf = Math.round((Number(sig.confidence) || 0) * 100);
      $("ta-conf-fill").style.width = conf + "%";
      $("ta-conf-label").textContent = conf + "% CONFIDENCE";

      var ul = $("ta-reasons");
      ul.innerHTML = "";
      (sig.reasons || []).forEach(function (reason) {
        ul.appendChild(el("li", null, reason));
      });

      var ind = r.indicators || {};
      var lv = r.levels || {};
      var cells = [
        ["RSI 14", ind.rsi14, 1], ["MACD", ind.macd, 3],
        ["SMA 20", ind.sma20, 2], ["SMA 50", ind.sma50, 2],
        ["SUPPORT", lv.support, 2], ["RESISTANCE", lv.resistance, 2]
      ];
      var grid = $("ta-indicators");
      grid.innerHTML = "";
      cells.forEach(function (c) {
        var cell = el("div", "ind-cell");
        cell.appendChild(el("span", "micro-label", c[0]));
        cell.appendChild(el("span", "mono", fmtNum(c[1], c[2])));
        grid.appendChild(cell);
      });
    },

    fmtTick: function (epoch, intraday) {
      var d = new Date(epoch * 1000);
      if (intraday) {
        return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
      }
      if (Trade.range === "5Y" || Trade.range === "ALL") {
        return String(d.getFullYear());
      }
      return d.toLocaleDateString([], { month: "short", day: "numeric" });
    },

    drawChart: function () {
      var c = Trade.chartData;
      if (!c) return;
      var canvas = $("trade-chart");
      var dpr = window.devicePixelRatio || 1;
      var cssW = canvas.clientWidth || canvas.parentElement.clientWidth || 900;
      var cssH = 380;
      canvas.width = cssW * dpr;
      canvas.height = cssH * dpr;
      var ctx = canvas.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, cssW, cssH);

      var close = c.close || [];
      var vols = c.volume || [];
      var times = c.times || [];
      var n = close.length;
      if (!n) return;

      var up = (Number(c.change) || 0) >= 0;
      var lineColor = up ? "#22c55e" : "#f87171";
      var fillTop = up ? "rgba(34,197,94,0.22)" : "rgba(248,113,113,0.20)";
      var fillBot = up ? "rgba(34,197,94,0.0)" : "rgba(248,113,113,0.0)";

      var padL = 8, padR = 66, padT = 12, padB = 20;  // padB = x-label strip
      var volH = 40, volGap = 16;
      var volBottom = cssH - padB;          // volume bars grow up from here
      var volTop = volBottom - volH;
      var priceB = volTop - volGap;         // bottom of the price area
      var plotW = cssW - padL - padR;

      // y-scale over price (+ baseline for the dashed line)
      var vals = [];
      for (var i = 0; i < n; i++) if (close[i] != null) vals.push(close[i]);
      if (c.baseline != null) vals.push(c.baseline);
      var yMin = Math.min.apply(null, vals), yMax = Math.max.apply(null, vals);
      var span = (yMax - yMin) || 1;
      yMin -= span * 0.08; yMax += span * 0.08;

      function X(i) { return padL + (i / Math.max(n - 1, 1)) * plotW; }
      function Y(v) { return padT + (1 - (v - yMin) / (yMax - yMin)) * (priceB - padT); }

      // horizontal gridlines + right-axis price labels
      ctx.font = "11px 'SF Mono', Menlo, monospace";
      ctx.textAlign = "left";
      var steps = 6;
      for (var g = 0; g <= steps; g++) {
        var val = yMax - ((yMax - yMin) * g) / steps;
        var gy = Y(val);
        ctx.strokeStyle = "rgba(255,255,255,0.08)";
        ctx.lineWidth = 1;
        ctx.beginPath(); ctx.moveTo(padL, gy); ctx.lineTo(cssW - padR, gy); ctx.stroke();
        ctx.fillStyle = "rgba(139,147,167,0.9)";
        ctx.fillText(fmtNum(val, val >= 1000 ? 0 : 2), cssW - padR + 8, gy + 4);
      }

      // volume bars along the bottom
      var maxVol = 0;
      for (var v = 0; v < vols.length; v++) if (vols[v] > maxVol) maxVol = vols[v];
      if (maxVol > 0) {
        var bw = Math.max(1, plotW / n * 0.7);
        for (var b = 0; b < n; b++) {
          if (vols[b] == null) continue;
          var bh = (vols[b] / maxVol) * volH;
          var rising = b === 0 || close[b] >= close[b - 1];
          var isHovered = Trade.isHovering && Trade.hoverIndex === b;
          if (rising) {
            ctx.fillStyle = isHovered ? "rgba(34,197,94,0.6)" : "rgba(34,197,94,0.28)";
          } else {
            ctx.fillStyle = isHovered ? "rgba(248,113,113,0.6)" : "rgba(248,113,113,0.26)";
          }
          ctx.fillRect(X(b) - bw / 2, volBottom - bh, bw, bh);
        }
      }

      // baseline (previous close for intraday) — dashed reference
      if (c.baseline != null) {
        var by = Y(c.baseline);
        ctx.strokeStyle = "rgba(139,147,167,0.5)";
        ctx.setLineDash([4, 4]);
        ctx.lineWidth = 1;
        ctx.beginPath(); ctx.moveTo(padL, by); ctx.lineTo(cssW - padR, by); ctx.stroke();
        ctx.setLineDash([]);
        // baseline pill on the right axis
        ctx.fillStyle = "rgba(139,147,167,0.9)";
        ctx.fillText(fmtNum(c.baseline), cssW - padR + 8, by + 4);
      }

      // area fill under the price line
      var grad = ctx.createLinearGradient(0, padT, 0, priceB);
      grad.addColorStop(0, fillTop);
      grad.addColorStop(1, fillBot);
      ctx.beginPath();
      var started = false, firstX = 0, lastX = 0;
      for (var p = 0; p < n; p++) {
        if (close[p] == null) continue;
        var x = X(p), y = Y(close[p]);
        if (!started) { ctx.moveTo(x, y); firstX = x; started = true; }
        else ctx.lineTo(x, y);
        lastX = x;
      }
      ctx.lineTo(lastX, priceB);
      ctx.lineTo(firstX, priceB);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();

      // price line
      ctx.beginPath();
      started = false;
      for (var q2 = 0; q2 < n; q2++) {
        if (close[q2] == null) continue;
        var lx = X(q2), ly = Y(close[q2]);
        if (!started) { ctx.moveTo(lx, ly); started = true; }
        else ctx.lineTo(lx, ly);
      }
      ctx.strokeStyle = lineColor;
      ctx.lineWidth = 1.8;
      ctx.lineJoin = "round";
      ctx.stroke();

      // last-price marker + pill on the right axis
      var lastY = Y(close[n - 1]);
      ctx.fillStyle = lineColor;
      ctx.beginPath(); ctx.arc(X(n - 1), lastY, 3, 0, Math.PI * 2); ctx.fill();
      var pillW = 58, pillH = 18;
      ctx.fillStyle = lineColor;
      ctx.fillRect(cssW - padR + 4, lastY - pillH / 2, pillW, pillH);
      ctx.fillStyle = "#0a0c10";
      ctx.font = "11px 'SF Mono', Menlo, monospace";
      ctx.fillText(fmtNum(close[n - 1]), cssW - padR + 9, lastY + 4);

      // x-axis time labels (edge labels aligned inward so they don't clip)
      ctx.fillStyle = "rgba(139,147,167,0.9)";
      var ticks = 5;
      for (var tk = 0; tk <= ticks; tk++) {
        var idx = Math.round((n - 1) * tk / ticks);
        if (times[idx] == null) continue;
        ctx.textAlign = tk === 0 ? "left" : (tk === ticks ? "right" : "center");
        ctx.fillText(Trade.fmtTick(times[idx], c.intraday), X(idx), cssH - 5);
      }

      // crosshair & tooltip
      if (Trade.isHovering && Trade.hoverIndex != null && close[Trade.hoverIndex] != null) {
        var hx = X(Trade.hoverIndex);
        var hy = Y(close[Trade.hoverIndex]);
        var ht = times[Trade.hoverIndex];
        var hv = vols[Trade.hoverIndex] || 0;

        // vertical line
        ctx.strokeStyle = "rgba(255,255,255,0.3)";
        ctx.setLineDash([4, 4]);
        ctx.lineWidth = 1;
        ctx.beginPath(); ctx.moveTo(hx, padT); ctx.lineTo(hx, cssH - padB); ctx.stroke();
        ctx.setLineDash([]);

        // point marker
        ctx.fillStyle = "#fff";
        ctx.strokeStyle = lineColor;
        ctx.lineWidth = 2;
        ctx.beginPath(); ctx.arc(hx, hy, 4, 0, Math.PI * 2); ctx.fill(); ctx.stroke();

        // tooltip
        var tPrice = fmtNum(close[Trade.hoverIndex]);
        var tVol = "Vol: " + ((hv >= 1000000) ? (hv / 1000000).toFixed(1) + "M" : (hv >= 1000 ? (hv / 1000).toFixed(1) + "K" : hv));
        var tTime = ht ? Trade.fmtTick(ht, c.intraday) : "";
        var tW = 90;
        var tH = 50;
        var tX = hx + 10;
        var tY = hy - tH / 2;
        if (tX + tW > cssW - padR) {
          tX = hx - tW - 10; // flip to left if near edge
        }
        ctx.fillStyle = "rgba(10,12,16,0.95)";
        ctx.strokeStyle = "rgba(255,255,255,0.1)";
        ctx.lineWidth = 1;
        
        // draw box
        ctx.beginPath();
        if (ctx.roundRect) {
          ctx.roundRect(tX, tY, tW, tH, 6);
        } else {
          ctx.rect(tX, tY, tW, tH);
        }
        ctx.fill(); ctx.stroke();

        // text
        ctx.fillStyle = "#fff";
        ctx.textAlign = "left";
        ctx.font = "bold 12px 'SF Mono', Menlo, monospace";
        ctx.fillText(tPrice, tX + 8, tY + 18);
        ctx.fillStyle = "rgba(255,255,255,0.6)";
        ctx.font = "10px 'SF Mono', Menlo, monospace";
        ctx.fillText(tTime, tX + 8, tY + 32);
        ctx.fillText(tVol, tX + 8, tY + 44);
      }

      ctx.textAlign = "left";
    }
  };

  /* ---------------- EVENTS · news ---------------- */
  var News = {
    active: null,   // null = ALL

    init: function () {
      $("news-refresh").addEventListener("click", function () {
        News.load(News.active, true);
      });
      getJSON("/api/news/sources").then(function (sources) {
        var wrap = $("news-filters");
        wrap.innerHTML = "";
        var all = el("button", "filter-chip active", "ALL");
        all.addEventListener("click", function () { News.setFilter(null, all); });
        wrap.appendChild(all);
        (sources || []).forEach(function (s) {
          var chip = el("button", "filter-chip", s.label.toUpperCase());
          chip.style.setProperty("--chip-color", s.color);
          chip.addEventListener("click", function () { News.setFilter(s.id, chip); });
          wrap.appendChild(chip);
        });
      }).catch(function () {});
      News.load(null, false);
    },

    setFilter: function (id, chipEl) {
      News.active = id;
      document.querySelectorAll(".filter-chip").forEach(function (c) {
        c.classList.remove("active");
      });
      chipEl.classList.add("active");
      News.load(id, false);
    },

    load: function (source, force) {
      $("news-status").textContent = "Loading headlines…";
      $("news-errors").textContent = "";
      var url = "/api/news" + (source ? "?source=" + encodeURIComponent(source) : "");
      if (force) url += (source ? "&" : "?") + "force=true";
      getJSON(url).then(function (r) {
        $("news-status").textContent = (r.items && r.items.length) ? "" : "No headlines right now.";
        var errs = Object.keys(r.errors || {});
        if (errs.length) {
          $("news-errors").textContent = "Unreachable: " + errs.join(", ");
        }
        var grid = $("news-grid");
        grid.innerHTML = "";
        (r.items || []).forEach(function (item) { grid.appendChild(News.card(item)); });
      }).catch(function (err) {
        $("news-status").textContent = "Could not load news: " + err.message;
      });
    },

    card: function (item) {
      var card = el("article", "news-card");
      if (item.image) {
        var img = el("img", "news-thumb");
        img.src = item.image;
        img.loading = "lazy";
        img.alt = "";
        img.addEventListener("error", function () { img.remove(); });
        card.appendChild(img);
      }
      var body = el("div", "news-body");
      var meta = el("div", "news-meta");
      var src = el("span", "news-source", item.source_label || item.source);
      var color = News.colorOf(item.source);
      if (color) src.style.color = color;
      meta.appendChild(src);
      meta.appendChild(el("span", "news-time", timeAgo(item.published)));
      body.appendChild(meta);
      var title = el("div", "news-title");
      var a = el("a", null, item.title);
      a.href = item.link;
      a.target = "_blank";
      a.rel = "noopener";
      title.appendChild(a);
      body.appendChild(title);
      if (item.summary) body.appendChild(el("div", "news-summary", item.summary));
      card.appendChild(body);
      return card;
    },

    _colors: null,
    colorOf: function (id) {
      if (!News._colors) {
        News._colors = {};
        document.querySelectorAll(".filter-chip").forEach(function (c) {
          var col = c.style.getPropertyValue("--chip-color");
          if (col) News._colors[c.textContent] = col;
        });
      }
      var map = { forbes: "#c9a227", ign: "#d5383d", verge: "#5a4fff",
                  apple: "#a6b1bb", nyt: "#e8e8e8" };
      return map[id];
    }
  };

  /* ---------------- HISTORY ---------------- */
  var History = {
    init: function () {
      $("history-clear").addEventListener("click", function () {
        if (!confirm("Delete ALL conversations?")) return;
        fetch("/api/history", { method: "DELETE" }).then(function () {
          toast("History cleared");
          History.load();
          Chat.reset();
        });
      });
    },

    load: function () {
      getJSON("/api/history").then(function (sessions) {
        var list = $("history-list");
        list.innerHTML = "";
        $("history-status").textContent = sessions.length ? "" : "No conversations yet.";
        sessions.forEach(function (s) {
          var row = el("div", "history-row");
          var main = el("div", "hist-main");
          main.appendChild(el("div", "hist-title", s.title || "Untitled"));
          if (s.preview) main.appendChild(el("div", "hist-preview", s.preview));
          row.appendChild(main);
          row.appendChild(el("div", "hist-meta mono",
            s.message_count + " msgs · " + timeAgo(s.updated)));
          var del = el("button", "hist-del", "✕");
          del.title = "Delete conversation";
          del.addEventListener("click", function (e) {
            e.stopPropagation();
            if (!confirm("Delete this conversation?")) return;
            fetch("/api/history/" + s.id, { method: "DELETE" }).then(function () {
              if (Chat.sessionId === s.id) Chat.reset();
              History.load();
            });
          });
          row.appendChild(del);
          row.addEventListener("click", function () {
            getJSON("/api/history/" + s.id).then(Chat.loadSession)
              .catch(function () { toast("Could not open conversation"); });
          });
          list.appendChild(row);
        });
      }).catch(function () {
        $("history-status").textContent = "Could not load history.";
      });
    }
  };

  /* ---------------- SETTINGS MODAL ---------------- */
  var Settings = {
    init: function () {
      $("sm-close").addEventListener("click", Settings.close);
      document.querySelector(".sm-backdrop").addEventListener("click", Settings.close);
      document.addEventListener("keydown", function (e) {
        if (e.key === "Escape") Settings.close();
      });
      document.querySelectorAll(".sm-item").forEach(function (item) {
        item.addEventListener("click", function () { Settings.show(item); });
      });
      $("sm-search").addEventListener("input", Settings.filter);
      $("deps-recheck").addEventListener("click", Settings.loadDeps);
      $("perm-grant").addEventListener("click", Settings.grantPermissions);
    },

    open: function () {
      $("settings-modal").classList.add("open");
      Config.load();
      Settings.loadDeps();
      Settings.loadPermissions();
    },

    close: function () {
      $("settings-modal").classList.remove("open");
    },

    show: function (item) {
      document.querySelectorAll(".sm-item").forEach(function (i) {
        i.classList.remove("active");
      });
      item.classList.add("active");
      var panel = item.getAttribute("data-panel");
      document.querySelectorAll(".sm-panel").forEach(function (p) {
        p.classList.toggle("active", p.getAttribute("data-panel") === panel);
      });
    },

    filter: function () {
      var q = $("sm-search").value.trim().toLowerCase();
      var first = null;
      document.querySelectorAll(".sm-item").forEach(function (item) {
        var hay = (item.textContent + " " +
                   (item.getAttribute("data-keys") || "")).toLowerCase();
        var show = !q || hay.indexOf(q) !== -1;
        item.style.display = show ? "" : "none";
        if (show && !first) first = item;
      });
      document.querySelectorAll(".sm-group").forEach(function (group) {
        var any = false;
        group.querySelectorAll(".sm-item").forEach(function (i) {
          if (i.style.display !== "none") any = true;
        });
        group.style.display = any ? "" : "none";
      });
      if (q && first && !first.classList.contains("active")) Settings.show(first);
    },

    loadDeps: function () {
      var list = $("deps-list");
      list.innerHTML = "";
      list.appendChild(el("div", "set-desc", "Checking…"));
      getJSON("/api/doctor").then(function (d) {
        list.innerHTML = "";
        function row(title, desc, ok, okText, badText) {
          var r = el("div", "set-row");
          var info = el("div", "set-info");
          info.appendChild(el("div", "set-title", title));
          info.appendChild(el("div", "set-desc", desc));
          r.appendChild(info);
          r.appendChild(el("span", "dep-pill " + (ok ? "ok" : "bad"),
                           ok ? okText : badText));
          list.appendChild(r);
        }
        var pmNames = { brew: "Homebrew", choco: "Chocolatey", winget: "winget" };
        var pmLabel = pmNames[d.package_manager] || "Package manager";
        var pmMiss = (d.os === "Windows")
          ? "Not found — install Chocolatey or enable winget"
          : (d.os === "macOS" ? "Not found — install from brew.sh"
                              : "Not found — use your distro package manager");
        row(pmLabel, d.package_manager_path || pmMiss,
            !!d.package_manager_path, "INSTALLED", "MISSING");
        row("Yasumi Core Engine", d.ollama || "Not installed — internal core missing",
            !!d.ollama, "INSTALLED", "MISSING");
        row("Engine", "Local inference server", d.engine_running,
            "RUNNING", "OFFLINE");
        Object.keys(d.models || {}).forEach(function (m) {
          row("Model · " + m, "Loaded in Yasumi Core", d.models[m],
              "READY", "MISSING");
        });
      }).catch(function () {
        list.innerHTML = "";
        list.appendChild(el("div", "set-desc",
                            "Could not reach the doctor endpoint."));
      });
    },

    renderPermissions: function (status) {
      var list = $("perm-list");
      list.innerHTML = "";
      function row(title, desc, ok) {
        var r = el("div", "set-row");
        var info = el("div", "set-info");
        info.appendChild(el("div", "set-title", title));
        info.appendChild(el("div", "set-desc", desc));
        r.appendChild(info);
        var label = ok === true ? "GRANTED" : ok === false ? "NOT GRANTED" : "UNKNOWN";
        var cls = ok === true ? "ok" : ok === false ? "bad" : "unknown";
        r.appendChild(el("span", "dep-pill " + cls, label));
        list.appendChild(r);
      }
      row("Accessibility", "UI scripting of other apps (System Events).",
          status.accessibility);
      row("Screen Recording", "Needed for take_screenshot.",
          status.screen_recording);
      row("Automation", "Sending commands to Safari, Mail, Calendar, Notes, " +
          "Terminal, Spotify, and every other app Yasumi can drive. macOS " +
          "asks per app — Grant All pokes every one that's currently open.", null);
      row("Full Disk Access", "No prompt API exists — grant manually if a " +
          "tool needs it.", null);
    },

    loadPermissions: function () {
      getJSON("/api/permissions").then(Settings.renderPermissions).catch(function () {});
    },

    grantPermissions: function () {
      $("perm-note").textContent = "Requesting…";
      fetch("/api/permissions/grant", { method: "POST" })
        .then(function (r) { return r.json(); })
        .then(function (r) {
          Settings.renderPermissions(r.status || {});
          $("perm-note").textContent = r.note || "Done.";
          toast("Check for system permission dialogs");
        })
        .catch(function () { $("perm-note").textContent = "Request failed."; });
    }
  };

  /* ---------------- CONFIG ---------------- */
  var Config = {
    current: null,
    saveTimer: null,
    wired: false,

    load: function () {
      getJSON("/api/config").then(function (cfg) {
        Config.current = cfg;
        // general
        $("cfg-name").value = cfg.assistant.name;
        $("ui-show_stats").checked = !!(cfg.ui && cfg.ui.show_stats);
        $("ui-darker_lite").checked = !!(cfg.ui && cfg.ui.darker_lite);
        if (cfg.ui && cfg.ui.darker_lite) {
          document.body.classList.add("theme-darker-lite");
        }
        // engine
        $("cfg-temp").value = cfg.engine.temperature;
        $("cfg-temp-value").textContent = Number(cfg.engine.temperature).toFixed(2);
        $("cfg-maxctx").value = cfg.engine.max_context_messages;
        $("cfg-maxrounds").value = cfg.engine.max_tool_rounds || 4;
        
        // device profile
        var device = cfg.device || {};
        Config.setDeviceProfileSeg(device.profile || "performance");
        
        // capabilities
        ["computer_control", "web_access", "learning", "shell_commands"]
          .forEach(function (cap) {
            $("cap-" + cap).checked = !!cfg.capabilities[cap];
          });
        // neural
        var neural = cfg.neural || {};
        Config.setPowerSeg(neural.power || "balanced");
        $("neural-predict").checked = neural.predict_while_typing !== false;
        $("neural-suggestions").checked = neural.show_suggestions !== false;
        if (!Config.wired) { Config.wire(); Config.wired = true; }
      }).catch(function () {
        $("cfg-status").textContent = "Could not load configuration.";
      });

      getJSON("/api/config/models").then(function (r) {
        var sel = $("cfg-model");
        sel.innerHTML = "";
        var models = r.models || [];
        var current = Config.current ? Config.current.engine.model : null;
        if (current && models.indexOf(current) === -1) models.unshift(current);
        models.forEach(function (m) {
          var opt = el("option", null, m);
          opt.value = m;
          if (m === current) opt.selected = true;
          sel.appendChild(opt);
        });
      }).catch(function () {});

      getJSON("/api/status").then(function (st) {
        $("about-name").textContent = st.name;
        $("about-version").textContent = st.version;
        $("about-model").textContent = st.model;
        $("about-status").textContent = st.engine_online ? "online" : "offline";
        $("about-status").style.color = st.engine_online ? "var(--pos)" : "var(--neg)";
      }).catch(function () {});

      getJSON("/api/neural/status").then(function (n) {
        $("neural-vocab").textContent = (n.vocabulary || 0).toLocaleString();
        $("neural-patterns").textContent = (n.patterns || 0).toLocaleString();
        $("neural-learned").textContent = (n.learned_messages || 0).toLocaleString();
      }).catch(function () {});

      Config.loadMemory();
    },

    setPowerSeg: function (power) {
      document.querySelectorAll("#neural-power button").forEach(function (b) {
        b.classList.toggle("active", b.getAttribute("data-val") === power);
      });
    },
    
    setDeviceProfileSeg: function (profile) {
      document.querySelectorAll("#cfg-device-profile button").forEach(function (b) {
        b.classList.toggle("active", b.getAttribute("data-val") === profile);
      });
    },

    wire: function () {
      $("cfg-name").addEventListener("change", function () {
        var name = $("cfg-name").value.trim() || "Yasumi";
        Config.save({ assistant: { name: name } });
      });
      $("ui-show_stats").addEventListener("change", function () {
        var on = $("ui-show_stats").checked;
        Stats.setVisible(on);   // apply immediately, save in background
        Config.save({ ui: { show_stats: on } });
      });
      $("ui-darker_lite").addEventListener("change", function () {
        var on = $("ui-darker_lite").checked;
        document.body.classList.toggle("theme-darker-lite", on);
        Config.save({ ui: { darker_lite: on } });
      });
      $("cfg-maxrounds").addEventListener("change", function () {
        Config.save({ engine: { max_tool_rounds: Number($("cfg-maxrounds").value) || 4 } });
      });
      $("cfg-model").addEventListener("change", function () {
        Config.save({ engine: { model: $("cfg-model").value } });
      });
      $("cfg-temp").addEventListener("input", function () {
        $("cfg-temp-value").textContent = Number($("cfg-temp").value).toFixed(2);
        Config.save({ engine: { temperature: Number($("cfg-temp").value) } });
      });
      $("cfg-maxctx").addEventListener("change", function () {
        Config.save({ engine: { max_context_messages: Number($("cfg-maxctx").value) || 24 } });
      });
      ["computer_control", "web_access", "learning", "shell_commands"]
        .forEach(function (cap) {
          $("cap-" + cap).addEventListener("change", function () {
            var patch = { capabilities: {} };
            patch.capabilities[cap] = $("cap-" + cap).checked;
            Config.save(patch);
          });
        });
      document.querySelectorAll("#neural-power button").forEach(function (b) {
        b.addEventListener("click", function () {
          var power = b.getAttribute("data-val");
          Config.setPowerSeg(power);
          Config.save({ neural: { power: power } });
        });
      });
      document.querySelectorAll("#cfg-device-profile button").forEach(function (b) {
        b.addEventListener("click", function () {
          var profile = b.getAttribute("data-val");
          Config.setDeviceProfileSeg(profile);
          Config.save({ device: { profile: profile } });
        });
      });
      $("neural-predict").addEventListener("change", function () {
        Config.save({ neural: {
          predict_while_typing: $("neural-predict").checked } });
      });
      $("neural-suggestions").addEventListener("change", function () {
        Config.save({ neural: {
          show_suggestions: $("neural-suggestions").checked } });
      });
      $("memory-forget-all").addEventListener("click", function () {
        if (!confirm("Forget everything Yasumi has learned about you?")) return;
        fetch("/api/memory", { method: "DELETE" }).then(function () {
          toast("Memory cleared");
          Config.loadMemory();
        });
      });
      $("data-clear-history").addEventListener("click", function () {
        if (!confirm("Delete ALL conversations?")) return;
        fetch("/api/history", { method: "DELETE" }).then(function () {
          toast("History cleared");
          Chat.reset();
        });
      });
    },

    save: function (patch) {
      clearTimeout(Config.saveTimer);
      Config.saveTimer = setTimeout(function () {
        fetch("/api/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(patch)
        }).then(function (r) {
          if (r.ok) { toast("Saved"); Status.tick(); }
          else toast("Save failed");
        }).catch(function () { toast("Save failed"); });
      }, 400);
    },

    loadMemory: function () {
      getJSON("/api/memory").then(function (memories) {
        var list = $("memory-list");
        list.innerHTML = "";
        if (!memories.length) {
          list.appendChild(el("div", "mem-empty",
            "Nothing learned yet — Yasumi remembers durable facts as you chat."));
          return;
        }
        memories.forEach(function (m) {
          var row = el("div", "memory-row");
          row.appendChild(el("div", "mem-text", m.text));
          row.appendChild(el("div", "mem-date", timeAgo(m.created)));
          var del = el("button", "hist-del", "✕");
          del.title = "Forget this";
          del.addEventListener("click", function () {
            fetch("/api/memory/" + m.id, { method: "DELETE" }).then(function () {
              Config.loadMemory();
            });
          });
          row.appendChild(del);
          list.appendChild(row);
        });
      }).catch(function () {});
    }
  };

  /* ---------------- boot ---------------- */
  Chat.init();
  Trade.init();
  History.init();
  Settings.init();
  
  var mono = document.querySelector(".monogram");
  if (mono) {
    mono.style.cursor = "pointer";
    mono.addEventListener("click", function () {
      var zen = document.documentElement.classList.toggle("zen");
      try { localStorage.setItem("yasumi-zen", zen ? "1" : "0"); } catch (e) {}
    });
  }
  try {
    if (localStorage.getItem("yasumi-zen") === "1") {
      document.documentElement.classList.add("zen");
    }
  } catch (e) {}

  Status.start();
  
  // system readouts only if enabled in Settings > General
  getJSON("/api/config").then(function (cfg) {
    Config.current = cfg;
    Stats.setVisible(!!(cfg.ui && cfg.ui.show_stats));
  }).catch(function () { Stats.setVisible(false); });



  /* ---------------- onboarding modal ---------------- */
  try {
    var obModal = $("onboarding-modal");
    var obSeen = localStorage.getItem("yasumi-onboarding-seen");
    
    function playRetroStartSound() {
      try {
        var AudioCtx = window.AudioContext || window.webkitAudioContext;
        if (!AudioCtx) return;
        var actx = new AudioCtx();
        var osc = actx.createOscillator();
        var gain = actx.createGain();
        osc.type = "square";
        osc.connect(gain);
        gain.connect(actx.destination);
        
        var now = actx.currentTime;
        osc.frequency.setValueAtTime(440, now);
        osc.frequency.setValueAtTime(554.37, now + 0.1);
        osc.frequency.setValueAtTime(659.25, now + 0.2);
        osc.frequency.setValueAtTime(880, now + 0.3);
        
        gain.gain.setValueAtTime(0, now);
        gain.gain.linearRampToValueAtTime(0.1, now + 0.05);
        gain.gain.setValueAtTime(0.1, now + 0.4);
        gain.gain.linearRampToValueAtTime(0, now + 0.5);
        
        osc.start(now);
        osc.stop(now + 0.5);
      } catch(e) {}
    }

    if (obModal && obSeen !== "1") {
      obModal.style.display = "block";
      
      var agreeBtn = $("ob-agree-btn");
      if (agreeBtn) {
        agreeBtn.addEventListener("click", function() {
          if (this.disabled) return;
          this.disabled = true;
          // Play slight attention/warning sound
          try {
            var actx = new (window.AudioContext || window.webkitAudioContext)();
            var osc = actx.createOscillator();
            var gain = actx.createGain();
            osc.type = "sawtooth";
            osc.frequency.setValueAtTime(150, actx.currentTime);
            osc.frequency.setValueAtTime(200, actx.currentTime + 0.1);
            gain.gain.setValueAtTime(0.1, actx.currentTime);
            gain.gain.linearRampToValueAtTime(0, actx.currentTime + 0.2);
            osc.connect(gain);
            gain.connect(actx.destination);
            osc.start();
            osc.stop(actx.currentTime + 0.2);
          } catch(e) {}

          var cautionModal = $("caution-modal");
          if (cautionModal) cautionModal.style.display = "flex";
        });
      }

      var cautionBtn = $("caution-agree-btn");
      if (cautionBtn) {
        cautionBtn.addEventListener("click", function() {
          if (this.disabled) return;
          this.disabled = true;
          playRetroStartSound();
          var cautionModal = $("caution-modal");
          if (cautionModal) cautionModal.style.display = "none";
          obModal.style.display = "none";
          try { localStorage.setItem("yasumi-onboarding-seen", "1"); } catch (e) {}
          
          // Fun retro game sound when AI is loading
          var loadingActx;
          var loadingOsc;
          try {
            loadingActx = new (window.AudioContext || window.webkitAudioContext)();
            loadingOsc = loadingActx.createOscillator();
            var gain = loadingActx.createGain();
            loadingOsc.type = "square";
            loadingOsc.frequency.setValueAtTime(300, loadingActx.currentTime);
            // Simulate an arpeggio loop by changing frequency repeatedly
            for (var i = 0; i < 20; i++) {
              loadingOsc.frequency.setValueAtTime(300 + (i % 3) * 100, loadingActx.currentTime + (i * 0.05));
            }
            gain.gain.setValueAtTime(0.05, loadingActx.currentTime);
            loadingOsc.connect(gain);
            gain.connect(loadingActx.destination);
            loadingOsc.start();
          } catch(e) {}

          setTimeout(function() {
            if (loadingOsc) {
              try { loadingOsc.stop(); } catch(e) {}
            }
            if (Chat && typeof Chat.addAssistant === "function") {
               Chat.showMessages();
               var box = $("chat-messages");
               var wrap = el("div", "msg assistant");
               wrap.appendChild(el("div", "who micro-label", "YASUMI"));
               var textNode = newMsgTextNode();
               textNode.innerHTML = "Hello human!";
               wrap.appendChild(textNode);
               box.appendChild(wrap);
               scrollToBottom();
            }
          }, 1000); // Increased delay slightly to let the loading sound play
        });
      }
    }
  } catch (e) {}

  /* ---------------- ambient mouse parallax ---------------- */
  window.addEventListener("mousemove", function (e) {
    var cx = (e.clientX / window.innerWidth - 0.5) * 30;
    var cy = (e.clientY / window.innerHeight - 0.5) * 30;
    var orb1 = document.querySelector(".orb-1");
    var orb2 = document.querySelector(".orb-2");
    var orb3 = document.querySelector(".orb-3");
    if (orb1) orb1.style.transform = "translate(" + (cx * 0.8) + "px, " + (cy * 0.8) + "px)";
    if (orb2) orb2.style.transform = "translate(" + (-cx * 0.6) + "px, " + (-cy * 0.6) + "px)";
    if (orb3) orb3.style.transform = "translate(" + (cx * 0.4) + "px, " + (-cy * 0.4) + "px)";
  });
})();
