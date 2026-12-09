// Shared runtime of the SGON video pages. Load after /__ffkit/ffkit-page.js, before the page script.
// Under ffkit, Chrome calls window.__seek(t) per frame and the page draws from t alone (no CSS
// animations, no timers), so two renders give the same frames. Opened in a normal browser, the page
// previews itself: ?t=1.5 holds one frame, otherwise it loops; ?params={...} overrides the defaults.
(function () {
  "use strict";
  const underFfkit = typeof window.__seek === "function";
  const query = new URLSearchParams(location.search);

  function readParams(defaults) {
    let given = window.__params || {};
    if (!underFfkit && query.has("params")) given = JSON.parse(query.get("params"));
    const params = { ...defaults, ...given };
    for (const [key, fallback] of Object.entries(defaults)) {
      if (fallback !== null && typeof fallback !== "object" && typeof params[key] !== typeof fallback) {
        throw new Error(`sgon video: params.${key} should be a ${typeof fallback}, got ${JSON.stringify(params[key])}`);
      }
    }
    return params;
  }

  // Safe areas as fractions of the frame (top, right, bottom, left), from ffkit's aspect_safe.json.
  // 9:16 is the strictest of YouTube, Reels and TikTok: 288 / 192 / 672 / 120 px of 1080x1920.
  const SAFE = {
    "9:16": [0.15, 0.177778, 0.35, 0.111111],
    "4:5": [0.06, 0.06, 0.1, 0.06], // LinkedIn and grid crops publish no UI zones; a conservative house margin.
    "16:9": [0.05, 0.05, 0.05, 0.05], // EBU R95 graphics-safe.
    "1:1": [0.05, 0.05, 0.05, 0.05],
  };

  function aspectOf(w, h) {
    const r = h / w;
    if (r > 1.5) return "9:16";
    if (r > 1.1) return "4:5";
    if (r > 0.85) return "1:1";
    return "16:9";
  }

  // One video unit is one pixel of a 1080-px short side; brand strokes are doubled at video scale.
  function frame() {
    const w = innerWidth, h = innerHeight;
    const u = Math.min(w, h) / 1080;
    const aspect = aspectOf(w, h);
    const [st, sr, sb, sl] = SAFE[aspect];
    const safe = { top: st * h, right: w - sr * w, bottom: h - sb * h, left: sl * w };
    safe.width = safe.right - safe.left;
    safe.height = safe.bottom - safe.top;
    const root = document.documentElement.style;
    root.setProperty("--u", `${u}px`);
    root.setProperty("--safe-t", `${safe.top}px`);
    root.setProperty("--safe-l", `${safe.left}px`);
    root.setProperty("--safe-w", `${safe.width}px`);
    root.setProperty("--safe-h", `${safe.height}px`);
    document.documentElement.dataset.aspect = aspect;
    return { w, h, u, aspect, safe };
  }

  // cubic-bezier solver, so the page's curves match the brand motion tokens exactly.
  function bezier(x1, y1, x2, y2) {
    const cx = 3 * x1, bx = 3 * (x2 - x1) - cx, ax = 1 - cx - bx;
    const cy = 3 * y1, by = 3 * (y2 - y1) - cy, ay = 1 - cy - by;
    const sx = (t) => ((ax * t + bx) * t + cx) * t;
    const sy = (t) => ((ay * t + by) * t + cy) * t;
    const dx = (t) => (3 * ax * t + 2 * bx) * t + cx;
    return (x) => {
      if (x <= 0) return 0;
      if (x >= 1) return 1;
      let t = x;
      for (let i = 0; i < 8; i++) {
        const err = sx(t) - x;
        const d = dx(t);
        if (Math.abs(err) < 1e-6 || Math.abs(d) < 1e-6) break;
        t -= err / d;
      }
      return sy(Math.min(1, Math.max(0, t)));
    };
  }

  const EASE = {
    key: bezier(0.2, 0.7, 0.2, 1), // ease-out: a key released
    press: bezier(0.5, 0, 0.75, 0), // ease-in for exits
    track: bezier(0.65, 0, 0.35, 1), // ease-in-out for traces
    linear: (x) => x,
  };

  // Morse timing: every duration is a multiple of the 60 ms unit.
  const UNIT = 0.06;
  const DUR = { dot: UNIT, dash: 3 * UNIT, word: 7 * UNIT, phrase: 21 * UNIT };

  /** Progress 0..1 of a segment that starts at `start` and lasts `dur`, eased. */
  function seg(t, start, dur, ease = EASE.key) {
    if (dur <= 0) return t >= start ? 1 : 0;
    return ease(Math.min(1, Math.max(0, (t - start) / dur)));
  }

  /** 1 while on screen, easing in at the start and out over the last `exit` seconds. */
  function presence(t, duration, enter = DUR.word, exit = DUR.word) {
    return Math.min(seg(t, 0, enter), 1 - seg(t, duration - exit, exit, EASE.press));
  }

  const ITU = {
    A: ".-", B: "-...", C: "-.-.", D: "-..", E: ".", F: "..-.", G: "--.", H: "....", I: "..", J: ".---",
    K: "-.-", L: ".-..", M: "--", N: "-.", O: "---", P: ".--.", Q: "--.-", R: ".-.", S: "...", T: "-",
    U: "..-", V: "...-", W: ".--", X: "-..-", Y: "-.--", Z: "--..", 0: "-----", 1: ".----", 2: "..---",
    3: "...--", 4: "....-", 5: ".....", 6: "-....", 7: "--...", 8: "---..", 9: "----.",
  };

  /** Morse marks of text with their key-down times in seconds: [{kind, at, letter}]. */
  function morse(text, start = 0) {
    const marks = [];
    let at = start;
    String(text).toUpperCase().split(/\s+/).filter(Boolean).forEach((word, w) => {
      if (w) at += 4 * UNIT;
      [...word].forEach((ch, c) => {
        const code = ITU[ch];
        if (!code) throw new Error(`sgon video: no Morse code for ${JSON.stringify(ch)}`);
        if (c) at += 2 * UNIT;
        for (const sym of code) {
          marks.push({ kind: sym === "." ? "dot" : "dash", at, letter: ch });
          at += (sym === "." ? 1 : 3) * UNIT + UNIT;
        }
      });
    });
    return marks;
  }

  /** Draws a Morse row into a container: dots gold, dashes in currentColor. Returns the bars. */
  function morseRow(el, text, unitPx) {
    el.replaceChildren();
    el.classList.add("v-morse");
    el.style.setProperty("--mu", `${unitPx}px`);
    let prev = null;
    return morse(text).map((m) => {
      if (prev && m.letter !== prev.letter) el.append(Object.assign(document.createElement("i"), { className: "gap" }));
      const bar = document.createElement("i");
      bar.className = m.kind;
      el.append(bar);
      prev = m;
      return { el: bar, ...m };
    });
  }

  function setText(el, text) { el.textContent = text; return el; }

  function start({ defaults, setup, render, durationOf }) {
    const params = readParams(defaults);
    if (!(params.duration > 0) && durationOf) params.duration = durationOf(params);
    if (params.duration > 0) window.__duration = params.duration;
    const f = frame();
    let scene = null;
    window.render = (t) => { if (scene) render(t, params, f, scene); };
    // Faces load before setup, because pages measure rendered lines to split them.
    const faces = ['800 100px "Archivo"', '600 24px "Archivo"', '400 24px "Readex Pro"', '600 24px "Readex Pro"'];
    window.__ready = Promise.all(faces.map((face) => document.fonts.load(face, params.sample || "SGON ابج")))
      .then(() => document.fonts.ready)
      .then(() => { scene = setup(params, f) || {}; return scene.ready; })
      .then(() => window.render(0));

    if (underFfkit) return;
    // Preview in a normal browser: hold ?t= or loop with a short hold at the end.
    window.__ready.then(() => {
      if (query.has("t")) { window.render(+query.get("t")); return; }
      const loop = (window.__duration || 3) + 0.8;
      const t0 = performance.now();
      const tick = () => {
        window.render(Math.min(((performance.now() - t0) / 1000) % loop, window.__duration || 3));
        requestAnimationFrame(tick);
      };
      tick();
    });
  }

  window.Stage = { start, seg, presence, EASE, DUR, UNIT, morse, morseRow, setText, bezier, SAFE };
})();
