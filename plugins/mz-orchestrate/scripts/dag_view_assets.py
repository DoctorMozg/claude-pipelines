"""Stylesheet and scripts inlined into dag_view.py's page."""

FONTS = (
    '<link rel="preconnect" href="https://fonts.googleapis.com">'
    '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
    '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Archivo:wdth,wght'
    "@62..125,100..900&family=Readex+Pro:wght@160..700&family=JetBrains+Mono:wght@400;500"
    '&display=swap">'
)

# Enamel is the brand's dark theme; it applies when chosen or when the system asks for dark.
DARK = """
  color-scheme:dark;
  --bg:#0e0f12;
  --bg-alt:#131519;
  --surface:#1a1c21;
  --sunk:#0a0b0d;
  --rule:#2c2f36;
  --rule-strong:#3d424b;
  --edge:#7c818a;
  --ink:#f3f4f2;
  --ink-soft:#c9ced3;
  --ink-dim:#9aa0a9;
  --signal:#cba344;
  --signal-text:#cba344;
  --signal-tint:#2a2618;
  --read:#6fb3c4;
  --read-text:#6fb3c4;
  --idle:#6b717b;
  --ok:#84d5af;
  --warn:#edb77d;
  --danger:#f08a78;
  --focus:#cba344;
  --selection:#4a3f1c;
"""
DARK_RULES = (
    f':root[data-theme="enamel"]{{{DARK}}}\n'
    f'@media (prefers-color-scheme:dark){{:root[data-theme="auto"]{{{DARK}}}}}\n'
)

# The page is regenerated on every liveness step, so the theme choice lives in localStorage.
THEME_RESTORE = (
    "<script>try{var t=localStorage.getItem('dag-view-theme');"
    "if(t==='paper'||t==='enamel')document.documentElement.dataset.theme=t}catch(e){}</script>"
)
THEME_TOGGLE = (
    "<script>(function(){var r=document.documentElement,b=document.querySelector('.theme'),"
    "m=matchMedia('(prefers-color-scheme: dark)');"
    "function dark(){return r.dataset.theme==='enamel'||(r.dataset.theme==='auto'&&m.matches)}"
    "function label(){b.textContent=dark()?'Light theme':'Dark theme'}"
    "b.addEventListener('click',function(){r.dataset.theme=dark()?'paper':'enamel';"
    "try{localStorage.setItem('dag-view-theme',r.dataset.theme)}catch(e){}label()});"
    "m.addEventListener('change',label);label();b.hidden=false})()</script>"
)

CSS = (
    """
:root{
  color-scheme:light;
  --bg:#f3f4f2;
  --bg-alt:#e9eceb;
  --surface:#ffffff;
  --sunk:#eceeed;
  --rule:#dce0e2;
  --rule-strong:#c3c9ce;
  --edge:#7c818a;
  --ink:#0e0f12;
  --ink-soft:#3f4650;
  --ink-dim:#5a626c;
  --signal:#cba344;
  --signal-text:#7a5e14;
  --signal-tint:#fbf6e8;
  --read:#2b7a8c;
  --read-text:#236878;
  --idle:#8f98a3;
  --ok:#1b6b46;
  --warn:#895217;
  --danger:#a3301c;
  --focus:#0e0f12;
  --selection:#e2c878;
  --font-display:Archivo,"Readex Pro",system-ui,sans-serif;
  --font-body:"Readex Pro",system-ui,sans-serif;
  --font-code:"JetBrains Mono",ui-monospace,SFMono-Regular,Menlo,monospace;
  --r-hair:1px;
  --r-print:2px;
  --maxw-app:1640px;
  --gutter:clamp(16px,3.2vw,32px);
  --panel-w:min(600px,100vw);
}
"""
    + DARK_RULES
    + """*,*::before,*::after{box-sizing:border-box}
html{font-family:var(--font-body);font-size:100%;line-height:20px;background:var(--bg);
color:var(--ink);font-variant-numeric:tabular-nums;font-synthesis:none;
-webkit-font-smoothing:antialiased;-webkit-text-size-adjust:100%}
body{margin:0;font-size:14px;line-height:20px}
::selection{background:var(--selection)}
.page{max-width:var(--maxw-app);margin:0 auto;padding:32px var(--gutter) 64px;
transition:margin-right 200ms}
@media (min-width:1280px){body.panel-open .page{margin-right:var(--panel-w)}}
h1,h2,h3{font-family:var(--font-display);margin:0}
h1{font-size:clamp(28px,3.2vw,40px);line-height:1.1;font-weight:800;letter-spacing:-.025em;
margin-bottom:12px;overflow-wrap:anywhere}
h2{font-size:20px;line-height:28px;font-weight:700;letter-spacing:-.015em;margin:48px 0 16px}
h3{font-size:16px;line-height:24px;font-weight:700;letter-spacing:-.01em}
a{color:var(--read-text);text-decoration:none}
a:hover{text-decoration:underline}
a:focus-visible,summary:focus-visible,button:focus-visible,input:focus-visible{
outline:2px solid var(--focus);outline-offset:2px}
code,.mono{font-family:var(--font-code);font-size:13px}
.muted{color:var(--ink-dim)}
.top{display:flex;flex-wrap:wrap;align-items:flex-start;justify-content:space-between;
gap:0 16px}
.top h1{flex:1 1 280px}
.theme,.btn{flex:none;font:500 13px/20px var(--font-body);color:var(--ink);
background:transparent;border:1px solid var(--rule-strong);border-radius:var(--r-print);
padding:4px 12px;cursor:pointer;transition:border-color 180ms}
.theme{margin:6px 0 12px}
.theme:hover,.btn:hover{border-color:var(--ink)}
.meta{display:flex;flex-wrap:wrap;gap:4px 24px;color:var(--ink-dim)}
.meta b{color:var(--ink);font-weight:600}
.k,.kv dt,.tag,.pill,.sev{font-family:var(--font-display);font-size:12px;line-height:16px;
font-weight:600;letter-spacing:.08em;text-transform:uppercase;font-variation-settings:"wdth" 88}
.k,.kv dt{color:var(--ink-dim)}
.st-pending,.st-unknown,.st-skipped{--s:var(--idle);--st:var(--ink-dim)}
.st-running,.st-open{--s:var(--read);--st:var(--read-text)}
.st-done,.st-verified,.st-merged,.st-landed{--s:var(--ok);--st:var(--ok)}
.st-blocked{--s:var(--warn);--st:var(--warn)}
.st-failed{--s:var(--danger);--st:var(--danger)}
.pill{display:inline-flex;align-items:center;gap:8px;color:var(--st);white-space:nowrap}
.pill::before{content:"";width:7px;height:7px;background:var(--s);flex:none}
.tag{display:inline-block;color:var(--ink-dim);border:1px solid var(--rule-strong);
border-radius:var(--r-hair);padding:0 4px;font-size:11px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:32px;
margin:24px 0 0}
.stat{border-top:2px solid var(--ink);padding-top:12px;min-width:0}
button.stat{all:unset;display:block;border-top:2px solid var(--ink);padding-top:12px;
min-width:0;cursor:pointer}
button.stat:hover .k{color:var(--ink)}
button.stat:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
.stat .k{display:block}
.stat b{display:block;font-family:var(--font-display);font-size:clamp(24px,2.4vw,32px);
line-height:1.1;font-weight:800;letter-spacing:-.02em;margin:8px 0 4px}
.stat .sub{display:block;color:var(--ink-dim);font-size:13px;line-height:20px}
.bar{display:flex;height:8px;gap:2px;margin:12px 0 8px;background:var(--sunk)}
.seg{background:var(--s);min-width:4px}
.seg[class*="rv-"]{background:var(--rv)}
.seg.st-pending,.seg.st-skipped,.seg.st-unknown{opacity:.6}
.legend{display:flex;flex-wrap:wrap;gap:0 16px;list-style:none;margin:0;padding:0;
color:var(--ink-dim);font-size:13px}
.legend li{display:flex;align-items:center;gap:6px;white-space:nowrap}
.dot{display:inline-block;width:7px;height:7px;background:var(--s)}
.frame{--tick:12px;--tick-color:var(--ink);position:relative;margin:0 0 40px;padding:8px;
background:
linear-gradient(var(--tick-color) 0 0) top left/var(--tick) 1px,
linear-gradient(var(--tick-color) 0 0) top left/1px var(--tick),
linear-gradient(var(--tick-color) 0 0) top right/var(--tick) 1px,
linear-gradient(var(--tick-color) 0 0) top right/1px var(--tick),
linear-gradient(var(--tick-color) 0 0) bottom left/var(--tick) 1px,
linear-gradient(var(--tick-color) 0 0) bottom left/1px var(--tick),
linear-gradient(var(--tick-color) 0 0) bottom right/var(--tick) 1px,
linear-gradient(var(--tick-color) 0 0) bottom right/1px var(--tick);
background-repeat:no-repeat}
.frame[data-coord]::after{content:attr(data-coord);position:absolute;bottom:-24px;right:0;
font-family:var(--font-display);font-size:11px;font-weight:600;letter-spacing:.08em;
text-transform:uppercase;font-variation-settings:"wdth" 78;color:var(--ink-dim);white-space:nowrap}
.tools{display:flex;flex-wrap:wrap;align-items:center;gap:8px 16px;margin:0 0 12px}
.tools input{font:13px/20px var(--font-body);color:var(--ink);background:var(--surface);
border:1px solid var(--rule-strong);border-radius:var(--r-print);padding:4px 10px;
width:min(320px,100%)}
.tools .hint{color:var(--ink-dim);font-size:13px}
.graph{overflow-x:auto}
.graph svg{display:block}
.pin{display:inline-flex;align-items:center;gap:6px;padding:3px 6px;
font-family:var(--font-display);font-size:12px;line-height:16px;font-weight:600;
letter-spacing:.08em;text-transform:uppercase;font-variation-settings:"wdth" 88;
color:var(--ink);white-space:nowrap}
.pin::before{content:"";width:7px;height:7px;background:var(--pin-color,var(--ink));flex:none}
svg text{font-family:var(--font-display);font-size:12px;font-weight:500;fill:var(--ink)}
svg .mono{font-family:var(--font-code)}
svg .dim{fill:var(--ink-dim)}
svg .lane-rule{stroke:var(--rule);stroke-width:1}
svg .grid{stroke:var(--rule);stroke-width:1}
svg .col-band{fill:var(--signal-tint)}
svg .col-pin{fill:var(--signal)}
svg .col-head{font-size:11px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;
font-variation-settings:"wdth" 88;fill:var(--ink-dim)}
svg .now .col-head{fill:var(--ink)}
svg [data-k]{cursor:pointer;outline:none}
svg [data-k]:hover .n-base,svg [data-k]:hover .c-box{stroke:var(--ink)}
svg [data-k]:focus-visible .n-base,svg [data-k]:focus-visible .c-box{stroke:var(--focus);
stroke-width:2}
svg [data-k].sel .n-base,svg [data-k].sel .c-box{stroke:var(--signal);stroke-width:2}
svg .wave-k:hover .col-head,svg .wave-k.sel .col-head{fill:var(--ink)}
svg .n-base{fill:var(--surface);stroke:var(--rule-strong);stroke-width:1}
svg .n-bar{fill:var(--s)}
svg .n-id{font-family:var(--font-code);font-size:12px;font-weight:500}
svg .n-st,svg .p-tx{font-size:10px;font-weight:600;letter-spacing:.06em;text-transform:uppercase;
font-variation-settings:"wdth" 78;fill:var(--st)}
svg .n-title{fill:var(--ink-dim)}
svg .n-kind{fill:none;stroke:var(--edge)}
svg .n-kind-t,svg .n-more{font-size:10px;fill:var(--ink-dim)}
svg .st-skipped .n-id,svg .st-skipped .n-title{text-decoration:line-through}
svg .st-skipped .n-base,svg .tier-unfinalized .n-base{stroke-dasharray:3 3}
svg .rv{fill:var(--rv);stroke:var(--rv);stroke-width:1}
svg .rv-pending{fill:none}
svg .dim-out{opacity:.25}
svg .edge{fill:none;stroke:var(--ink-dim);stroke-width:1.25}
svg .edge.cross{stroke-dasharray:5 4}
svg.focus .edge{opacity:.2}
svg.focus .edge.hl{opacity:1;stroke:var(--ink);stroke-width:2}
svg .arrow{fill:var(--ink-dim)}
svg .c-box{fill:var(--surface);stroke:var(--ink-dim);stroke-width:1}
svg .c-box.planned{stroke-dasharray:4 3}
svg .c-head{font-size:13px;font-weight:700}
svg .p-mark{fill:var(--s)}
svg .stack-link{fill:none;stroke:var(--ink-dim);stroke-width:1.5}
.rv-passed{--rv:var(--ok)}
.rv-failed{--rv:var(--danger)}
.rv-unavailable{--rv:var(--warn)}
.rv-pending,.rv-running{--rv:var(--read)}
.key{display:flex;flex-wrap:wrap;align-items:center;gap:8px 24px;margin:0;color:var(--ink-dim);
font-size:13px}
.key>span{display:inline-flex;align-items:center;gap:8px}
.key .pin{--pin-color:var(--s);padding:0;color:var(--ink-dim)}
.key svg{overflow:visible}
.panel{position:fixed;top:0;right:0;bottom:0;width:var(--panel-w);z-index:20;
background:var(--surface);border-left:1px solid var(--rule-strong);overflow-y:auto;
overscroll-behavior:contain;transform:translateX(100%);visibility:hidden;
transition:transform 200ms,visibility 0s 200ms;box-shadow:-12px 0 32px rgba(0,0,0,.08)}
.panel.open{transform:none;visibility:visible;transition:transform 200ms}
@media (prefers-reduced-motion:reduce){.panel,.page{transition:none}}
.p-head{position:sticky;top:0;z-index:1;background:var(--surface);padding:16px 20px 12px;
border-bottom:1px solid var(--rule-strong)}
.p-row{display:flex;align-items:flex-start;justify-content:space-between;gap:12px}
.p-title{font-family:var(--font-code);font-size:16px;line-height:24px;font-weight:500;
overflow-wrap:anywhere;margin:2px 0 4px}
.p-sub{color:var(--ink-dim);overflow-wrap:anywhere}
.p-badges{display:flex;flex-wrap:wrap;align-items:center;gap:6px 12px;margin-top:8px}
.p-body{padding:4px 20px 48px}
.p-body h3{font-size:13px;line-height:20px;letter-spacing:.06em;text-transform:uppercase;
color:var(--ink-dim);margin:24px 0 8px;display:flex;align-items:center;gap:8px}
.kv{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:6px 20px;margin:0}
.kv dt{align-self:baseline}
.kv dd{margin:0;min-width:0;overflow-wrap:anywhere}
.chips{display:flex;flex-wrap:wrap;gap:4px}
.chip{display:inline-flex;align-items:center;gap:6px;font:12px/16px var(--font-code);
padding:1px 6px;border:1px solid var(--rule-strong);border-radius:var(--r-hair);
background:var(--surface);color:var(--ink);overflow-wrap:anywhere;cursor:pointer}
button.chip:hover{border-color:var(--ink)}
.chip::before{content:"";width:7px;height:7px;background:var(--s);flex:none}
.runs{display:flex;flex-wrap:wrap;gap:3px;align-items:center}
.runs i{display:inline-block;width:8px;height:8px;background:var(--rv);border:1px solid var(--rv)}
.runs i.rv-pending,.runs i.rv-running{background:transparent}
.runs-sum{display:inline-flex;flex-wrap:wrap;align-items:center;gap:4px 8px}
.runs-txt{color:var(--ink-dim);font:400 13px/20px var(--font-body);letter-spacing:0;
text-transform:none}
details.card{border:1px solid var(--rule);border-radius:var(--r-print);margin:0 0 8px;
background:var(--surface)}
details.card[open]{border-color:var(--rule-strong)}
details.card>summary{display:flex;flex-wrap:wrap;align-items:center;gap:4px 12px;
padding:8px 12px;cursor:pointer;list-style:none}
details.card>summary::-webkit-details-marker{display:none}
details.card>summary:hover{background:var(--bg-alt)}
details.card>summary::before{content:"";width:5px;height:5px;flex:none;
border-right:1.5px solid var(--ink-dim);border-bottom:1.5px solid var(--ink-dim);
transform:rotate(-45deg)}
details.card[open]>summary::before{transform:rotate(45deg)}
details.card.flash{outline:2px solid var(--signal);outline-offset:1px}
.card-body{padding:4px 12px 12px;border-top:1px solid var(--rule)}
.card-body .kv{margin:8px 0}
.sev{font-size:11px;padding:0 4px;border-radius:var(--r-hair);border:1px solid currentColor}
.sev-critical{color:var(--danger)}
.sev-major{color:var(--warn)}
.sev-minor{color:var(--ink-dim)}
ul.finds{list-style:none;margin:8px 0;padding:0}
ul.finds li{padding:4px 0 4px 10px;border-left:2px solid var(--rule-strong);margin:0 0 4px;
overflow-wrap:anywhere;font-size:13px}
ul.finds li.sev-line-critical{border-color:var(--danger)}
ul.finds li.sev-line-major{border-color:var(--warn)}
details.file{margin:4px 0 0}
details.file>summary{cursor:pointer;font:12px/20px var(--font-code);color:var(--read-text);
overflow-wrap:anywhere}
details.file>summary .muted{font-family:var(--font-body)}
pre.spec,pre.text{margin:8px 0 0;padding:12px;background:var(--sunk);border:1px solid var(--rule);
border-radius:var(--r-print);font:12px/18px var(--font-code);white-space:pre-wrap;
overflow-wrap:anywhere}
pre.text{max-height:520px;overflow:auto}
pre .l-critical{color:var(--danger);font-weight:500}
pre .l-major{color:var(--warn);font-weight:500}
pre .l-verdict{background:var(--signal-tint);font-weight:500}
.file-note{font-size:12px;color:var(--ink-dim);margin-top:4px}
.empty{color:var(--ink-dim);font-size:13px}
.row-list{list-style:none;margin:0;padding:0;border-top:1px solid var(--rule)}
.row-list li{border-bottom:1px solid var(--rule)}
.row-list button{all:unset;box-sizing:border-box;display:flex;flex-wrap:wrap;gap:4px 12px;
align-items:baseline;width:100%;padding:8px 4px;cursor:pointer}
.row-list button:hover{background:var(--bg-alt)}
.row-list button:focus-visible{outline:2px solid var(--focus);outline-offset:-2px}
@media (max-width:600px){.kv{grid-template-columns:minmax(0,1fr);gap:0}.kv dt{margin-top:8px}}
footer{margin-top:48px;color:var(--ink-dim);font-size:13px}
"""
)

# Builds every panel node with textContent: page data comes from untrusted DAG and run files.
APP = r"""
(() => {
  const D = JSON.parse(document.getElementById("dag-data").textContent);
  const panel = document.getElementById("panel");
  const svg = document.querySelector(".graph svg");
  const head = panel.querySelector(".p-head-body");
  const body = panel.querySelector(".p-body");
  const sevRe = new RegExp(D.severity, "i");
  const files = {};
  const waiting = {};
  let current = null;

  // Each detail file is a script that calls back here; file:// pages can't fetch() siblings.
  window.__dagFile = (key, data) => {
    files[key] = data;
    (waiting[key] || []).forEach((done) => done(data));
    delete waiting[key];
  };
  function load(key, done) {
    if (files[key]) return done(files[key]);
    if (waiting[key]) return waiting[key].push(done);
    waiting[key] = [done];
    const script = document.createElement("script");
    script.src = `${D.filesDir}/${key}.js`;
    script.onerror = () => {
      (waiting[key] || []).forEach((cb) => cb(null));
      delete waiting[key];
    };
    document.head.appendChild(script);
  }

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = String(text);
    return node;
  }
  function add(parent, ...children) {
    for (const child of children) {
      if (child == null) continue;
      parent.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
    }
    return parent;
  }
  function link(url, text) {
    if (!/^(https?:|file:)/.test(url || "")) return el("span", null, text);
    const a = el("a", null, text);
    a.href = url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    return a;
  }
  const pill = (status, cls) => el("span", `pill ${cls || "st-pending"}`, status);
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const lines = (n) => (n == null ? null : `${n} lines`);
  const h3 = (text, extra) => add(el("h3", null, text), extra);
  function size(n) {
    if (n < 1024) return `${n} B`;
    if (n < 1048576) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / 1048576).toFixed(1)} MB`;
  }
  function kv(rows) {
    const dl = el("dl", "kv");
    for (const [label, value, cls] of rows) {
      if (value == null || value === "") continue;
      add(dl, el("dt", null, label), add(el("dd", cls || null), value));
    }
    return dl;
  }
  function chip(key, label, cls) {
    const button = el("button", `chip ${cls || ""}`, label);
    button.type = "button";
    button.addEventListener("click", () => open(key));
    return button;
  }
  const shipChip = (id) => (id ? chip(`s:${id}`, id, (D.ships[id] || {}).cls) : null);
  function unitChips(ids) {
    if (!ids.length) return el("span", "empty", "none");
    const wrap = el("div", "chips");
    ids.forEach((id) => wrap.appendChild(chip(`u:${id}`, id, (D.units[id] || {}).cls)));
    return wrap;
  }
  function runs(groupIds) {
    const dots = el("span", "runs");
    let passed = 0;
    let failed = 0;
    for (const id of groupIds) {
      const group = D.groups[id];
      if (!group) continue;
      const dot = el("i", `rv-${group.status}`);
      dot.title = `${id}: ${group.status}`;
      dots.appendChild(dot);
      if (group.status === "passed") passed++;
      if (group.status === "failed") failed++;
    }
    const text = `${plural(groupIds.length, "run")} · ${passed} passed · ${failed} failed`;
    return add(el("span", "runs-sum"), dots, el("span", "runs-txt", text));
  }

  function level(line) {
    const match = sevRe.exec(line);
    return match ? D.levels[match[1].toLowerCase()] : null;
  }
  function lineClass(line) {
    const found = level(line);
    if (found === "critical" || found === "major") return `l-${found}`;
    return /VERDICT:/.test(line) ? "l-verdict" : null;
  }
  function fileText(data) {
    const pre = el("pre", "text");
    const all = data.text.split("\n");
    all.forEach((line, i) => {
      const cls = lineClass(line);
      const text = line + (i < all.length - 1 ? "\n" : "");
      pre.appendChild(cls ? el("span", cls, text) : document.createTextNode(text));
    });
    return pre;
  }
  function fileView(ref) {
    const box = el("details", "file");
    box.appendChild(add(el("summary"), `${ref.name} `, el("span", "muted", size(ref.bytes))));
    box.addEventListener("toggle", function show() {
      if (!box.open) return;
      box.removeEventListener("toggle", show);
      const note = el("div", "file-note", "Loading…");
      box.appendChild(note);
      load(ref.key, (data) => {
        note.textContent = "";
        if (!data) {
          add(note, "Detail file not found next to this page. ", link(ref.uri, "Open the file"));
          return;
        }
        box.insertBefore(fileText(data), note);
        if (data.truncated) {
          const part = data.tail ? "Last" : "First";
          add(note, `${part} ${size(data.text.length)} of ${size(data.bytes)}. `);
        }
        add(note, link(ref.uri, "Open the full file"));
      });
    });
    return box;
  }
  function filesBlock(refs) {
    if (!refs.length) return el("div", "empty", "none");
    return add(el("div"), ...refs.map(fileView));
  }
  function sevBadges(findings) {
    const wrap = el("span", "p-badges");
    for (const name of ["critical", "major", "minor"]) {
      const count = findings[name];
      if (count) wrap.appendChild(el("span", `sev sev-${name}`, `${count} ${name}`));
    }
    return wrap;
  }

  function reviewCard(id, opened) {
    const g = D.groups[id];
    const card = el("details", "card");
    card.dataset.g = id;
    card.open = opened;
    const summary = add(el("summary"), add(el("span", "runs"), el("i", `rv-${g.status}`)));
    add(summary, el("b", "mono", id), pill(g.status, g.cls));
    if (g.disposition && g.disposition !== "pending") {
      add(summary, el("span", "tag", g.disposition.replace(/_/g, " ")));
    }
    if (g.raw_verdict) add(summary, el("span", "tag", `raw ${g.raw_verdict}`));
    else if (g.findings.verdict) add(summary, el("span", "tag", `verdict ${g.findings.verdict}`));
    if (g.superseded) add(summary, el("span", "tag", "superseded"));
    add(summary, sevBadges(g.findings));
    if (g.repair) add(summary, el("span", "tag", "repair"));
    if (g.when) add(summary, el("span", "muted", g.when));
    const inner = el("div", "card-body");
    add(inner, kv([
      ["Units", unitChips(g.units)],
      ["Shipment", shipChip(g.shipment)],
      ["Disposition", g.disposition],
      ["Raw verdict", g.raw_verdict],
      ["Changed", lines(g.changed_lines)],
      ["Isolation", g.isolation],
      ["Failure", g.failure],
      ["Size alerts", g.size_alerts.join("; ")],
    ]));
    if (g.findings.top.length) {
      const list = el("ul", "finds");
      for (const text of g.findings.top) {
        list.appendChild(el("li", `sev-line-${level(text) || "major"}`, text));
      }
      add(inner, el("div", "k", "Blocking findings"), list);
    }
    add(inner, el("div", "k", "Files"), filesBlock(g.files));
    return add(card, summary, inner);
  }
  function checkCard(id) {
    const c = D.checks[id];
    const card = el("details", "card");
    const exit = c.timed_out ? "timed out" : `exit ${c.exit_code == null ? "?" : c.exit_code}`;
    const dot = el("i", c.ok ? "rv-passed" : "rv-failed");
    const summary = add(el("summary"), add(el("span", "runs"), dot));
    add(summary, el("b", "mono", id), el("span", "muted", exit));
    if (c.duration) add(summary, el("span", "muted", c.duration));
    if (c.reused) add(summary, el("span", "tag", "reused"));
    const checkRows = [["Command", c.command, "mono"]];
    if (c.cache_reason) {
      const hitNote = c.reuse_count ? ` (${c.reuse_count}x, saved ${c.time_saved || "0s"})` : "";
      checkRows.push(["Cache", `${c.cache_reason}${hitNote}`]);
    }
    const inner = add(el("div", "card-body"), kv(checkRows));
    if (c.tail.length) add(inner, el("pre", "text", c.tail.join("\n")));
    if (c.log) add(inner, el("div", "k", "Log"), fileView(c.log));
    return add(card, summary, inner);
  }
  function reviewsBlock(ids) {
    if (!ids.length) return el("div", "empty", "No review runs yet.");
    const last = ids[ids.length - 1];
    const known = ids.filter((id) => D.groups[id]);
    return add(el("div"), ...known.map((id) => reviewCard(id, id === last)));
  }
  function checksBlock(ids) {
    if (!ids.length) return el("div", "empty", "none");
    const failedFirst = ids.slice().sort((a, b) => D.checks[a].ok - D.checks[b].ok);
    return add(el("div"), ...failedFirst.map(checkCard));
  }

  function setHead(kind, title, sub, badges) {
    add(head, el("div", "k", kind), el("div", "p-title", title));
    if (sub) head.appendChild(el("div", "p-sub", sub));
    head.appendChild(add(el("div", "p-badges"), ...badges));
  }
  function unitPanel(id) {
    const u = D.units[id];
    if (!u) return false;
    setHead("Unit", id, u.title, [
      pill(u.status, u.cls),
      u.kind ? el("span", "tag", u.kind) : null,
      u.planning_tier && u.planning_tier !== "finalized"
        ? el("span", "tag", u.planning_tier)
        : null,
      u.freshness && u.freshness !== "current" ? el("span", "tag", `fresh:${u.freshness}`) : null,
      u.skill ? el("span", "mono muted", u.skill) : null,
      u.verdict ? el("span", "tag", `verdict ${u.verdict}`) : null,
    ]);
    add(body, h3("Reviews", u.groups.length ? runs(u.groups) : null), reviewsBlock(u.groups));
    add(body, h3("Facts"), kv([
      ["Shipment", shipChip(u.shipment)],
      ["Wave", chip(`w:${u.wave}`, `Wave ${u.wave}`)],
      ["Planning tier", u.planning_tier],
      ["Freshness", u.freshness],
      ["Spec revisions", u.spec_revisions ? String(u.spec_revisions) : null],
      [
        "Serialized behind",
        u.serialized_behind && u.serialized_behind.length
          ? unitChips(u.serialized_behind)
          : null,
      ],
      ["Backend", u.backend],
      ["Tries", String(u.attempts)],
      ["Est / actual", u.timing],
      ["Depends on", unitChips(u.deps)],
      ["Needed by", unitChips(u.dependents)],
      ["Owns", u.owns, "mono"],
      ["Verify", u.verify, "mono"],
      ["Base commit", u.base, "mono"],
      ["Head commit", u.head, "mono"],
      ["Note", u.note],
    ]));
    if (u.budget) {
      const b = u.budget;
      add(body, h3("Time budget"), kv([
        ["Status", b.status],
        ["Target", b.target],
        ["Durations", b.durations],
        ["Evidenced waits", b.waits],
        ["Extensions", b.extensions],
        ["Worker reminders", b.deliveries],
        ["Worker ETA", b.eta],
      ]));
    }
    if (u.merge) {
      const m = u.merge;
      add(body, h3("Merge"), kv([
        ["Changed", lines(m.changed_lines)],
        ["Repairs", `${m.repairs_used} of ${m.repairs_allowed} used`],
        ["Size alerts", m.size_alerts.join("; ")],
        ["Merge commit", m.merge_commit, "mono"],
      ]));
    }
    add(body, h3("Checks"), checksBlock(u.checks), h3("Worker files"), filesBlock(u.files));
    add(body, h3("Spec"), el("pre", "spec", u.spec));
    return true;
  }
  function shipPanel(id) {
    const s = D.ships[id];
    if (!s) return false;
    const pr = s.pr_url ? link(s.pr_url, s.pr_label) : el("span", "muted", s.pr_label);
    setHead("Shipment", id, s.title, [pill(s.status, s.cls), pr]);
    add(body, h3("Reviews", s.groups.length ? runs(s.groups) : null), reviewsBlock(s.groups));
    add(body, h3("Facts"), kv([
      ["Base", s.base, "mono"],
      ["Branch", s.branch, "mono"],
      ["Standalone", s.standalone],
      ["Diff", lines(s.diff_lines)],
      ["Oversize", s.oversize_reason],
      ["Landed", s.landed, "mono"],
      ["Note", s.note],
      ["Units", unitChips(s.units)],
    ]));
    add(body, h3("Checks"), checksBlock(s.checks), h3("Shipment files"), filesBlock(s.files));
    return true;
  }
  function wavePanel(number) {
    const w = D.waves[number - 1];
    if (!w) return false;
    setHead("Wave", `Wave ${number}`, w.current ? "current wave" : null, [pill(w.state, w.cls)]);
    const list = el("ul", "row-list");
    for (const id of w.units) {
      const u = D.units[id];
      const row = el("button");
      row.type = "button";
      add(row, el("b", "mono", id), pill(u.status, u.cls));
      add(row, u.groups.length ? runs(u.groups) : null, el("span", "muted", u.title));
      row.addEventListener("click", () => open(`u:${id}`));
      list.appendChild(add(el("li"), row));
    }
    add(body, h3(`Units (${w.units.length})`), list);
    return true;
  }
  function runPanel() {
    const ids = Object.keys(D.groups);
    setHead("Run", D.task, "Every review run and check", [ids.length ? runs(ids) : null]);
    const m = D.metrics || {};
    if (m.verification) {
      const v = m.verification;
      const w = m.waiting || {};
      const rndTxt = `${m.review_rounds || 0} (${m.first_pass || 0} 1st, ${m.repeats || 0} rep)`;
      const verTxt =
        `${v.checks_passed || 0}/${v.checks_total || 0} passed · ` +
        `${v.cache_hits || 0} hits (saved ${v.time_saved_label || "0s"})`;
      const waitTxt =
        `${w.units_waiting || 0} units · ${(w.awaiting_gates || []).length} gates · ` +
        `${(w.quota_waits || []).length} quota`;
      add(body, h3("Shipment focus"), kv([
        ["Accepted", `${m.accepted_clean || 0} clean · ${m.accepted_deferred || 0} deferred`],
        ["Review rounds", rndTxt],
        ["Open blockers", String(m.open_blockers || 0)],
        ["Deferrals", `${m.auto_deferrals || 0} auto · ${m.owner_deferrals || 0} owner`],
        ["Reopened", String(m.reopened || 0)],
        ["Verification", verTxt],
        ["Waiting", waitTxt],
      ]));
    }
    const ad = m.adaptive || {};
    if (ad.instrumented) {
      const fr = ad.freshness || {};
      const rf = ad.refresh || {};
      const am = ad.amendments_by_cause || {};
      const advs =
        (ad.advisories || [])
          .filter((a) => a.intervention_ready !== false)
          .map((a) => a.kind)
          .join(", ") || "none";
      const frText =
        `${fr.current || 0} ok · ${fr.needs_check || 0} check · ` +
        `${fr.needs_refresh || 0} refresh · ${fr.blocked || 0} blocked`;
      const rfText =
        `${rf.count} (calls ${rf.agent_calls}, tokens ${rf.tokens}, ` +
        `cache ${rf.cache_hits} hits)`;
      add(body, h3("Adaptive & drift"), kv([
        ["Freshness", frText],
        ["Spec refreshes", rfText],
        ["Amendments", String(am.total)],
        ["Advisories", advs],
      ]));
    }
    const bg = m.budgets || {};
    if (bg.instrumented) {
      const bt = bg.totals || {};
      const cp = bg.critical_path || {};
      const ch = bt.deliveries_by_channel || {};
      const chTxt =
        Object.keys(ch)
          .sort()
          .map((k) => `${k}:${ch[k]}`)
          .join(", ") || "none";
      const cpUnits = (cp.path_units || []).length ? unitChips(cp.path_units) : "none";
      const revMap = bg.reviews || {};
      const revKeys = Object.keys(revMap).sort();
      const revStatusTxt =
        `${bt.review_active_count || 0} active · ${bt.review_paused_count || 0} paused · ` +
        `${bt.review_completed_count || 0} completed · ${bt.review_overdue_count || 0} overdue`;
      const unitOvdTxt =
        (bt.overdue_count || 0) > 0
          ? `${bt.overdue_count} overdue`
          : (bt.completed_overrun_count || 0) > 0
            ? `0 overdue (${bt.completed_overrun_count} completed overrun)`
            : "0 overdue";
      add(body, h3("Time budgets & critical-path ETA"), kv([
        ["Critical-path ETA", cp.eta_label || "0m"],
        ["Critical path", cpUnits],
        [
          "Unit status",
          `${bt.active_count || 0} active · ${bt.paused_count || 0} paused · ${unitOvdTxt}`,
        ],
        ["Review budgets", revKeys.length ? revStatusTxt : "none"],
        ["Extensions granted", String(bt.extensions_granted_count || 0)],
        ["Worker deliveries", `${bt.deliveries_total || 0} (${chTxt})`],
      ]));
      if (revKeys.length) {
        const revRows = revKeys.map((rk) => {
          const rb = revMap[rk] || {};
          const actM = Math.round(((rb.active_seconds || 0) / 60) * 10) / 10;
          const tgtM = Math.round(((rb.effective_target_seconds || 0) / 60) * 10) / 10;
          const covTxt =
            rb.coverage_complete === true
              ? "coverage ok"
              : rb.coverage_complete === false
                ? "coverage incomplete"
                : "coverage pending";
          return [rk, `${rb.status || "active"} · ${actM}m/${tgtM}m · ${covTxt}`];
        });
        add(body, h3("Reviewer budget entries"), kv(revRows));
      }
    }
    add(body, h3("Reviews"), reviewsBlock(ids), h3("Checks"), checksBlock(Object.keys(D.checks)));
    return true;
  }
  const PANELS = {
    "u:": unitPanel,
    "s:": shipPanel,
    "w:": (v) => wavePanel(Number(v)),
    "r:": runPanel,
  };

  function mark(key) {
    svg.querySelectorAll(".sel").forEach((n) => n.classList.remove("sel"));
    svg.querySelectorAll(".edge.hl").forEach((n) => n.classList.remove("hl"));
    svg.classList.remove("focus");
    if (!key) return;
    svg.querySelectorAll("[data-k]").forEach((n) => n.classList.toggle("sel", n.dataset.k === key));
    if (!key.startsWith("u:")) return;
    const id = key.slice(2);
    svg.classList.add("focus");
    svg.querySelectorAll(".edge").forEach((e) => {
      if (e.dataset.a === id || e.dataset.b === id) e.classList.add("hl");
    });
  }
  function open(key, group) {
    head.textContent = "";
    body.textContent = "";
    const build = PANELS[key.slice(0, 2)];
    if (!build || !build(key.slice(2))) return close();
    current = key;
    panel.classList.add("open");
    document.body.classList.add("panel-open");
    mark(key);
    history.replaceState(null, "", `#${encodeURIComponent(key)}`);
    panel.scrollTop = 0;
    const card = group && body.querySelector(`details.card[data-g="${CSS.escape(group)}"]`);
    if (card) {
      card.open = true;
      card.classList.add("flash");
      card.scrollIntoView({ block: "nearest" });
      setTimeout(() => card.classList.remove("flash"), 1200);
    }
    panel.querySelector(".p-close").focus({ preventScroll: true });
  }
  function close() {
    panel.classList.remove("open");
    document.body.classList.remove("panel-open");
    mark(null);
    const node = current && svg.querySelector(`[data-k="${CSS.escape(current)}"]`);
    current = null;
    if (node) node.focus({ preventScroll: true });
    history.replaceState(null, "", location.pathname + location.search);
  }
  function activate(event) {
    const node = event.target.closest("[data-k]");
    const dot = event.target.closest("[data-g]");
    if (node) open(node.dataset.k, dot ? dot.dataset.g : null);
  }

  panel.querySelector(".p-close").addEventListener("click", close);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && current) close();
  });
  document.addEventListener("click", (e) => {
    if (e.target.closest(".panel, a")) return;
    if (e.target.closest("svg [data-k], button[data-k]")) activate(e);
  });
  svg.addEventListener("keydown", (e) => {
    if ((e.key === "Enter" || e.key === " ") && e.target.closest("[data-k]")) {
      e.preventDefault();
      activate(e);
    }
  });

  const search = document.getElementById("find");
  search.addEventListener("input", () => {
    const query = search.value.trim().toLowerCase();
    svg.querySelectorAll('[data-k^="u:"]').forEach((node) => {
      const id = node.dataset.k.slice(2);
      const hit = !query || `${id} ${D.units[id].title}`.toLowerCase().includes(query);
      node.classList.toggle("dim-out", !hit);
    });
  });
  search.addEventListener("keydown", (e) => {
    const hit = svg.querySelector('[data-k^="u:"]:not(.dim-out)');
    if (e.key !== "Enter" || !hit || !search.value.trim()) return;
    open(hit.dataset.k);
    hit.scrollIntoView({ block: "nearest", inline: "center" });
  });

  // The page is rebuilt on every liveness step; the hash keeps the open panel across reloads.
  let saved = "";
  try {
    saved = decodeURIComponent(location.hash.slice(1));
  } catch (error) {
    console.warn("dag view: ignoring a malformed URL hash", error);
  }
  if (saved) open(saved);
})();
"""
