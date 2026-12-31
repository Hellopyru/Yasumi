/* Yasumi boot sequence — HyperOS-style startup animation.
   Phases: seed orb pulse → bokeh bloom (light orbs drifting through the
   dark) → orbs converge into the dot-ring mark around the feather →
   "Yasumi" appears, then "Vision Nash" glows in → the wordmark morphs
   into the HOME view wordmark while the sidebar/topbar slide in.
   Startup elements live on in HOME: the ambient orb field keeps drifting
   behind the empty chat (#home-orbs) and the wordmark gets one glow
   sweep. The feather mark is cloned from the sidebar monogram, so boot
   and HUD share one logo. Skips on click/key; prefers-reduced-motion
   collapses to a short static hold. window.YasumiBoot.play() replays.
   Dev hooks: ?boot=0 disables, ?boot=freeze:2.4 holds the t=2.4s frame. */
(function () {
  "use strict";

  // hoisted out of every canvas draw loop so the transparent gradient stop
  // is allocated once, not thousands of times per second
  var BOOT_TRANSPARENT = "rgba(0,0,0,0)";

  var TIMING = {
    seed:     1.5,   // lone orb pulsing in the dark
    bloom:    1.9,   // burst into drifting bokeh orbs
    converge: 1.6,   // orbs assemble the ring mark
    word:     2.7,   // "Yasumi" → "Vision Nash" while ring breathes
    exit:     0.7    // overlay fade (fast-skip path)
  };
  var RING_DOTS_OUTER = 18;
  var RING_DOTS_INNER = 11;
  var AMBIENT_ORBS = 9;     // stay drifting around the dark areas
  var BLOOM_ORBS = 26;      // free orbs beyond the ones that form the ring

  /* deterministic pseudo-random so the mark looks designed, not shuffled */
  function mulberry(seed) {
    return function () {
      seed |= 0; seed = (seed + 0x6D2B79F5) | 0;
      var t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  function cssColor(varName, fallbackHex) {
    var v = getComputedStyle(document.documentElement)
      .getPropertyValue(varName).trim();
    var m = /^#([0-9a-f]{6})$/i.exec(v);
    var hex = m ? m[1] : fallbackHex;
    return [parseInt(hex.slice(0, 2), 16),
            parseInt(hex.slice(2, 4), 16),
            parseInt(hex.slice(4, 6), 16)];
  }

  function cssAccent() { return cssColor("--accent", "7c9cff"); }

  function cssPalette() {
    return [
      cssColor("--accent", "7c9cff"),
      cssColor("--accent2", "58e0c0"),
      cssColor("--accent3", "ffb454"),
      cssColor("--accent5", "a78bfa")
    ];
  }

  function lerp(a, b, t) { return a + (b - a) * t; }
  function clamp01(t) { return t < 0 ? 0 : (t > 1 ? 1 : t); }
  function easeInOut(t) { return t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2; }
  function easeOut(t) { return 1 - Math.pow(1 - t, 3); }

  function featherClone(prefix) {
    var src = document.querySelector(".monogram svg");
    if (!src) return null;
    var el = src.cloneNode(true);
    // gradient ids must be unique per document or refs resolve wrong
    el.innerHTML = el.innerHTML.replace(/fe-/g, prefix + "fe-");
    return el;
  }

  function buildOverlay() {
    var el = document.createElement("div");
    el.id = "boot";
    el.innerHTML =
      '<canvas id="boot-canvas"></canvas>' +
      '<div class="boot-feather"></div>' +
      '<div class="boot-text">' +
      '  <div class="boot-word"><span class="bw-main">Yasumi</span>' +
      '<span class="bw-suffix">Vision Nash<span class="bw-dot"></span></span></div>' +
      '  <div class="boot-tag">On-device intelligence</div>' +
      '</div>';
    document.body.appendChild(el);
    var feather = featherClone("boot-");
    if (feather) el.querySelector(".boot-feather").appendChild(feather);
    return el;
  }

  /* ------------------------------------------------------------------ */
  /* HOME orb field — the startup orbs living on behind the empty chat  */
  /* ------------------------------------------------------------------ */
  var homeOrbsStarted = false;
  function startHomeOrbs() {
    if (homeOrbsStarted) return;
    var canvas = document.getElementById("home-orbs");
    if (!canvas) return;
    if (window.matchMedia &&
        window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    homeOrbsStarted = true;

    var ctx = canvas.getContext("2d");
    var palette = cssPalette();
    var rand = mulberry(8842);
    var waves = [];
    var numWaves = 3;
    for (var i = 0; i < numWaves; i++) {
      var white = rand() < 0.22;
      var cr = white ? [225, 232, 255] : palette[i % palette.length];
      var rgb = cr[0] + "," + cr[1] + "," + cr[2];
      waves.push({
        speed: 0.1 + rand() * 0.1,
        frequency: 0.4 + rand() * 0.5,
        amplitude: 0.15 + rand() * 0.15,
        yOffset: 0.5 + (i / numWaves) * 0.4,
        rgb: rgb,
        phaseOffset: rand() * Math.PI * 2
      });
    }
    var dpr = Math.min(2, window.devicePixelRatio || 1);

    function tick(now) {
      requestAnimationFrame(tick);
      var w = canvas.clientWidth, h = canvas.clientHeight;
      if (!w || !h || document.hidden) return;   // view hidden → skip work
      if (canvas.width !== w * dpr || canvas.height !== h * dpr) {
        canvas.width = w * dpr; canvas.height = h * dpr;
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      var t = now / 1000;
      
      for (var k = 0; k < waves.length; k++) {
        var wData = waves[k];
        var phase = t * wData.speed + wData.phaseOffset;
        
        ctx.beginPath();
        ctx.moveTo(0, h);
        
        var topY = h;
        for (var x = 0; x <= w; x += 10) {
            var normX = x / w;
            var yPos = h * wData.yOffset + h * wData.amplitude * Math.sin(normX * Math.PI * 2 * wData.frequency + phase);
            ctx.lineTo(x, yPos);
            if (yPos < topY) topY = yPos;
        }
        ctx.lineTo(w, h);
        ctx.closePath();
        
        var g = ctx.createLinearGradient(0, topY, 0, h);
        g.addColorStop(0, "rgba(" + wData.rgb + ",0.12)");
        g.addColorStop(1, "rgba(" + wData.rgb + ",0.01)");
        
        ctx.fillStyle = g;
        ctx.fill();
        
        ctx.strokeStyle = "rgba(" + wData.rgb + ",0.25)";
        ctx.lineWidth = 1.5;
        
        ctx.beginPath();
        for (var x = 0; x <= w; x += 10) {
            var normX = x / w;
            var yPos = h * wData.yOffset + h * wData.amplitude * Math.sin(normX * Math.PI * 2 * wData.frequency + phase);
            if (x === 0) ctx.moveTo(x, yPos);
            else ctx.lineTo(x, yPos);
        }
        ctx.stroke();
      }
    }
    requestAnimationFrame(tick);
  }

  /* ------------------------------------------------------------------ */
  /* the boot sequence                                                   */
  /* ------------------------------------------------------------------ */
  function play() {
    if (document.getElementById("boot")) return;
    var overlay = buildOverlay();
    
    // Hide default DOM text/logo, we will handle it with pure canvas particles
    var textEl = overlay.querySelector(".boot-text");
    if(textEl) textEl.style.display = "none";
    var featherEl = overlay.querySelector(".boot-feather");
    if(featherEl) featherEl.style.display = "none";

    var canvas = overlay.querySelector("#boot-canvas");
    var ctx = canvas.getContext("2d", { alpha: false });
    var dpr = Math.min(2, window.devicePixelRatio || 1);
    var w = window.innerWidth;
    var h = window.innerHeight;
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    canvas.style.width = w + "px";
    canvas.style.height = h + "px";
    ctx.scale(dpr, dpr);

    // Extract text pixels for "YASUMI"
    var off = document.createElement("canvas");
    off.width = w; off.height = h;
    var octx = off.getContext("2d");
    octx.font = "900 72px -apple-system, BlinkMacSystemFont, 'SF Pro Display', sans-serif";
    octx.fillStyle = "white";
    octx.textAlign = "center";
    octx.textBaseline = "middle";
    octx.letterSpacing = "8px"; // Note: might not work in older webkit, but safe
    octx.fillText("YASUMI", w/2, h/2);
    
    var imgData = octx.getImageData(0, 0, w, h).data;
    var particles = [];
    var cppChars = ['{', '}', ';', '*', '+', '-', '=', '<', '>', '0', '1', '&', '|'];
    
    // Sample every 3rd pixel to ensure crisp 60fps performance with text rendering
    var step = 3;
    for(var y = 0; y < h; y += step) {
      for(var x = 0; x < w; x += step) {
        var idx = (y * w + x) * 4;
        if(imgData[idx+3] > 128) {
           var angle = Math.random() * Math.PI * 2;
           // Start from far off-screen
           var radius = Math.max(w, h) * (0.8 + Math.random() * 0.5);
           var char = cppChars[Math.floor(Math.random() * cppChars.length)];
           particles.push({
             tx: x, ty: y, // Target
             sx: w/2 + Math.cos(angle) * radius, // Start
             sy: h/2 + Math.sin(angle) * radius,
             vx: (Math.random() - 0.5) * 800, // Velocity for explosion
             vy: (Math.random() - 0.5) * 800,
             baseSize: Math.random() * 4 + 6, // Font size roughly 6-10px
             char: char
           });
        }
      }
    }

    var startTime = null;
    var raf;
    var appRevealed = false;
    var morphTarget = null;
    var morphWm = null;
    
    function frame(now) {
      if (!startTime) startTime = now;
      var t = (now - startTime) / 1000;
      
      var convergeTime = 1.4;
      var shineTime = 2.2;
      var morphDuration = 1.2;
      var totalTime = shineTime + morphDuration;

      if(t > totalTime) {
        finish();
        return;
      }

      ctx.clearRect(0, 0, w, h);
      
      // Fade out background smoothly during morph
      var bgAlpha = 1.0;
      if (t > shineTime) {
         bgAlpha = 1.0 - ((t - shineTime) / morphDuration);
         if (bgAlpha < 0) bgAlpha = 0;
      }
      ctx.fillStyle = "rgba(0,0,0," + bgAlpha + ")";
      ctx.fillRect(0, 0, w, h);

      ctx.textAlign = "center";
      ctx.textBaseline = "middle";

      // Calculate morph state once per frame
      var morphProg = 0, easeMorph = 0;
      if (t >= shineTime) {
          morphProg = (t - shineTime) / morphDuration;
          if (morphProg > 1) morphProg = 1;
          
          if (!morphTarget) {
             document.documentElement.classList.remove("booting");
             overlay.classList.add("boot-morph");
             morphWm = document.querySelector("#view-home .wordmark");
             if (morphWm) {
               void morphWm.offsetHeight; // force layout
               var rect = morphWm.getBoundingClientRect();
               morphTarget = {
                 scale: 54 / 72, // 54px target font size vs 72px canvas font size
                 cx: rect.left + rect.width / 2,
                 cy: rect.top + rect.height / 2
               };
               morphWm.style.opacity = "0"; // Start hidden
             } else {
               morphTarget = { scale: 1, cx: w/2, cy: h/2 };
             }
             appRevealed = true;
          }
          
          // easeInOutCubic
          easeMorph = morphProg < 0.5 ? 4 * morphProg * morphProg * morphProg : 1 - Math.pow(-2 * morphProg + 2, 3) / 2;
          if (morphWm) morphWm.style.opacity = easeMorph;
      }

      // Draw particles
      for(var i = 0; i < particles.length; i++) {
        var p = particles[i];
        var x, y, alpha = 1.0, size = p.baseSize;
        var r = 255, g = 255, b = 255;

        if (t < convergeTime) {
          // 1. Scattered C++ code converging
          var prog = t / convergeTime;
          // Exponential ease out
          var ease = prog === 1 ? 1 : 1 - Math.pow(2, -10 * prog);
          x = p.sx + (p.tx - p.sx) * ease;
          y = p.sy + (p.ty - p.sy) * ease;
          alpha = Math.min(1.0, prog * 2);
          r = 124; g = 156; b = 255; // start blueish
          if (prog > 0.5) {
             var mix = (prog - 0.5) * 2;
             r = 124 + (255 - 124) * mix;
             g = 156 + (255 - 156) * mix;
          }
        } else if (t < shineTime) {
          // 2. Solid logo + Shine sweep
          x = p.tx; y = p.ty;
          var shineProg = (t - convergeTime) / (shineTime - convergeTime);
          var shinePos = (w/2 - 200) + 400 * shineProg; 
          var dist = Math.abs(x - shinePos);
          if (dist < 30) {
             size = p.baseSize + (30 - dist)/4; // Text gets slightly larger
             r = 124; g = 156; b = 255; // Cyan/blue shine
             alpha = 1.0;
          } else {
             alpha = 0.8;
          }
        } else {
          // 3. Morph to Chat
          var relX = p.tx - w/2;
          var relY = p.ty - h/2;
          var currentScale = 1.0 + (morphTarget.scale - 1.0) * easeMorph;
          var currentCx = w/2 + (morphTarget.cx - w/2) * easeMorph;
          var currentCy = h/2 + (morphTarget.cy - h/2) * easeMorph;
          
          x = currentCx + relX * currentScale;
          y = currentCy + relY * currentScale;
          
          // Crossfade exactly with the real wordmark
          alpha = Math.max(0, 0.8 - easeMorph);
          r = 255; g = 255; b = 255; 
          size = p.baseSize * currentScale;
        }

        ctx.font = size + "px monospace";
        ctx.fillStyle = "rgba(" + r + "," + g + "," + b + "," + alpha + ")";
        ctx.fillText(p.char, x, y);
      }
      
      raf = requestAnimationFrame(frame);
    }
    
    function finish() {
      cancelAnimationFrame(raf);
      if (!appRevealed) {
         document.documentElement.classList.remove("booting");
         overlay.classList.add("boot-done");
      }
      if (morphWm) morphWm.style.opacity = ""; // clear inline style
      setTimeout(function() {
        if(overlay.parentNode) overlay.parentNode.removeChild(overlay);
      }, 1000);
    }
    
    raf = requestAnimationFrame(frame);
  }

  // To freeze at a specific point for debugging layout:
  // setTimeout(function() { window.__boot_freeze(4.0); }, 500);
  window.__boot_freeze = function (t) { freeze = t; };

  if (document.readyState === "complete") play();
  else window.addEventListener("load", play);
})();
