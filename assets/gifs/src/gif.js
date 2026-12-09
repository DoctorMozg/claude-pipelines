// README GIF runtime on top of stage.js. A page calls G.start() with its command, its captioned
// steps and its own setup/render; G builds the band, body and caption foot and draws them from t alone.
(function () {
  "use strict";
  const { seg, DUR, EASE } = Stage;

  function el(tag, cls, parent, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    if (parent) parent.append(node);
    return node;
  }

  // Replaces every <i data-icon="name"> with the Lucide SVG from kit/icons, so pages stay declarative.
  function icons(root = document) {
    const slots = [...root.querySelectorAll("[data-icon]")];
    return Promise.all(slots.map(async (slot) => {
      const name = slot.dataset.icon;
      const res = await fetch(`kit/icons/${name}.svg`);
      if (!res.ok) throw new Error(`gif: no icon kit/icons/${name}.svg (HTTP ${res.status})`);
      slot.classList.add("g-icon");
      slot.innerHTML = (await res.text()).replace(/<!--.*?-->/s, "");
    }));
  }

  /** Fade in and drop 4px over a dash: the brand's "row arriving". Returns the progress. */
  function show(node, t, at, dur = DUR.dash * 2) {
    const k = seg(t, at, dur);
    node.style.opacity = k;
    node.style.translate = `0 ${(1 - k) * -8}px`;
    return k;
  }

  /** Strokes an SVG path from 0 to k of its length (traces draw, they never fade). */
  function draw(path, k) {
    const len = path.getTotalLength();
    path.style.strokeDasharray = `${len} ${len}`;
    path.style.strokeDashoffset = len * (1 - k);
    return path.getPointAtLength(len * k);
  }

  /** Types text into node at a fixed rate starting at `at`; returns true while typing. */
  function type(node, text, t, at, rate = 0.05) {
    const n = Math.max(0, Math.min(text.length, Math.floor((t - at) / rate)));
    node.textContent = text.slice(0, n);
    return t >= at && n < text.length;
  }

  function start({ cmd, steps, duration, setup, render, typeAt = 0.3 }) {
    if (!Array.isArray(steps) || !steps.length) throw new Error("gif: steps must be a non-empty array of {at, caption}");
    const tail = DUR.word * 3; // hold the last frame before the loop restarts
    Stage.start({
      defaults: { duration: duration + tail },
      setup(p, f) {
        const stage = document.querySelector(".g-stage");
        if (!stage) throw new Error("gif: the page needs a .g-stage element");
        stage.style.transform = `scale(${f.w / 1920})`;
        const band = el("div", "g-band", stage);
        el("span", "g-prompt", band, ">");
        const cmdNode = el("span", "g-cmd", band);
        const cursor = el("span", "g-cursor", band);
        const lockup = el("img", "g-lockup", band);
        lockup.src = "kit/mozg-pipelines-lockup-enamel.svg";
        lockup.alt = "";
        const ticks = el("div", "g-ticks", stage.querySelector(".g-body"));
        for (let i = 0; i < 4; i++) el("i", "", ticks);
        const foot = el("div", "g-foot", stage);
        const capBox = el("div", "g-caption", foot);
        const caps = steps.map((s) => el("p", "", capBox, s.caption));
        const stepNode = el("span", "g-step", foot);
        const scene = setup ? setup(p, f) || {} : {};
        const ready = Promise.all([icons(stage), lockup.decode(), scene.ready]);
        return { ...scene, ready, g: { cmdNode, cursor, caps, stepNode } };
      },
      render(t, p, f, s) {
        const typing = type(s.g.cmdNode, cmd, t, typeAt);
        s.g.cursor.style.opacity = typing || t < typeAt ? 1 : 0;
        let cur = 0;
        steps.forEach((st, i) => { if (t >= st.at) cur = i; });
        s.g.caps.forEach((c, i) => {
          const next = steps[i + 1] ? steps[i + 1].at : Infinity;
          c.style.opacity = i === cur ? seg(t, steps[i].at, DUR.dash * 2) : 0;
          if (t >= next) c.style.opacity = 0;
        });
        s.g.stepNode.textContent = `Step ${cur + 1} / ${steps.length}`;
        if (render) render(t, p, f, s);
      },
    });
  }

  window.G = { start, show, draw, type, icons, el, seg, DUR, EASE };
})();
