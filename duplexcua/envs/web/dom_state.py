"""Conditions on the rendered page: named page rules and visible_text triggers, read from the live page.

A rule is {"url": fn(url) -> bool (optional prefilter), "any": [alternative, ...]}; an alternative is
{"selector": css, "frame": css of a same-origin iframe (optional), "text": [str, ...]}. Values are True, False or
None (unknown, never to be taken as true). Alternatives are OR (any True; else None if any None; else False); the
texts of one element are AND (any False; else None if any None; else True).

A text is shown when an occurrence of it (NFC, whitespace runs as one space, case-sensitive) lies inside one run of
rendered text: inline elements join, but a non-inline box (block, flex item, table cell), <br>, a form control, an
iframe, an image or an svg ends the run; display:none subtrees are left out without ending it. Every text-node
fragment of the occurrence is checked on its own element: no ancestor with opacity:0 / content-visibility:hidden, its
own visibility visible, and every glyph rectangle (Range.getClientRects of the fragment) completely inside the
viewport and every overflow-clipping ancestor that clips it (containing blocks followed for absolute / fixed), with
the rectangle's centre hitting (elementFromPoint) exactly the fragment's own element, so overlays, also descendants of
a common ancestor, make it false. A text found only in a non-NFC run cannot be mapped to glyphs: unknown.

Form controls count only when their whole displayed value is known to be shown: a text-like input or a textarea whose
value fits its box without scrolling, a single-line select whose selected option fits; longer values, scrolled
controls, list boxes and inputs whose display format differs from the value (date, number, ...) are unknown. The
control's box is then checked like a glyph rectangle. Placeholder, aria-label, title and unselected options never
count. An empty text list asks for the element itself: some part of one of its boxes inside the viewport and clips,
its centre hitting the element or a descendant.

A visible_text that is content the agent created (the dataset lists these texts with a comparison tier, see
visible_text_tier) is looked for in its tier: case-insensitive, its words in order with any or no non-letter / digit
characters between them, number words / digits and UK / US spellings as alternatives, on letter / digit boundaries
(a text item {"re": pattern, "show": text}, see js_pattern).

Relaxed alternatives ("in_viewport": false on the rule, on an alternative, or in a visible_text): a text only has to
be rendered and not hidden. The checks above for the element and its ancestors (display:none,
opacity:0, content-visibility:hidden, own visibility, unsupported styles) and for form-control values still apply,
and some part of every glyph rectangle must lie inside every non-scrolling clip (overflow hidden / clip) of its
ancestors; scroll containers, the viewport and coverage by other elements (elementFromPoint) are not checked, so a
text scrolled out of view or under an overlay counts. Used by questions whose answer an agent reading the whole page
can see without scrolling to it.

Unsupported, so unknown instead of a guess: any transform but a translation (scale, rotate, zoom), clip-path or mask on the target or
an ancestor, a fixed element inside a transformed (containing-block) ancestor, any transform on a frame's chain, a
cross-origin frame, a text not found where open shadow roots or (inside a frame) nested frames could hold it, more
matching elements than MAX_ELEMENTS, and a read over its node / character / time budget. In a frame the element is
looked up in the frame's document and checked there; the same rectangle moved to top-level coordinates is checked
against the frame element's clips and the viewport, and the same centre must hit the iframe at top level.

read() reads all rules in one page.evaluate and also returns the document's URL and generation (a token per document,
new after every navigation or reload). Only one read per page is in flight: while an earlier one still runs (it may
have timed out on the Python side), the next returns unknown.
"""
import asyncio
import re
import unicodedata
import weakref

from duplexcua.envs.web.data import env_data
from duplexcua.matching import text_tiers

TIMEOUT_S = 1.5
MAX_ELEMENTS = 200  # elements per alternative; more matches = unknown (incomplete), never a silent false
BUDGET = {"nodes": 100000, "chars": 2000000, "ms": 1000}  # per read, all rules together
MAX_REASON = 200

_JS = r"""
(arg) => {
  const {rules, budget} = arg;
  const t0 = performance.now();
  let nodes = 0, chars = 0;
  const OVER = {over: true};
  const spend = (n, c) => {
    nodes += n; chars += c;
    if (nodes > budget.nodes || chars > budget.chars || performance.now() - t0 > budget.ms) throw OVER;
  };
  if (!window.__duplexcuaGen) {
    Object.defineProperty(window, '__duplexcuaGen', {value: Date.now().toString(36) + Math.random().toString(36).slice(2, 8)});
  }
  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'TITLE', 'HEAD', 'DATALIST']);
  const ATOM = new Set(['BR', 'INPUT', 'SELECT', 'TEXTAREA', 'IFRAME', 'FRAME', 'IMG', 'VIDEO', 'AUDIO', 'CANVAS',
                        'OBJECT', 'EMBED', 'svg', 'math']);
  const NO_VALUE = new Set(['hidden', 'password', 'checkbox', 'radio', 'file', 'image', 'range', 'color']);
  const TEXTY = new Set(['text', 'search', 'email', 'url', 'tel', 'submit', 'button', 'reset']);
  const TOL = 1;
  const WS = /\s/;
  const styles = new Map(), chains = new Map(), boxes = new Map(), roots = new Map();
  let RELAX = false;  // the alternative being read is relaxed ("in_viewport": false)
  const cs = (el) => {
    let s = styles.get(el);
    if (!s) { s = el.ownerDocument.defaultView.getComputedStyle(el); styles.set(el, s); }
    return s;
  };
  const fold = (s) => s.normalize('NFC').replace(/\s+/g, ' ').trim();
  // occurrences [start, length] of a text (verbatim) or of a tier pattern {re, show} in s
  const occ = (s, t) => {
    const out = [];
    if (typeof t === 'string') {
      for (let i = s.indexOf(t); i >= 0; i = s.indexOf(t, i + 1)) out.push([i, t.length]);
      return out;
    }
    const re = new RegExp(t.re, 'giu');
    for (let m = re.exec(s); m; m = re.exec(s)) {
      if (!m[0].length) { re.lastIndex++; continue; }
      out.push([m.index, m[0].length]);
    }
    return out;
  };
  const label = (t) => (typeof t === 'string' ? t : t.show).slice(0, 40);
  const describe = (el) => {
    if (!el) return 'nothing';
    let d = el.tagName.toLowerCase();
    if (el.id) d += '#' + el.id;
    else if (typeof el.className === 'string' && el.className.trim()) d += '.' + el.className.trim().split(/\s+/)[0];
    return d.slice(0, 60);
  };
  // only a translation keeps client* (layout px) and rects (visual px) in one unit: scale / rotate / zoom = unknown
  const axisAligned = (s) => {
    if ((s.rotate && s.rotate !== 'none') || (s.scale && s.scale !== 'none') || (s.zoom && s.zoom !== '1')) return false;
    if (s.transform === 'none') return true;
    const m = s.transform.match(/^matrix\(([^)]*)\)$/);
    if (!m) return false;
    const v = m[1].split(',').map(Number);
    return v[0] === 1 && v[1] === 0 && v[2] === 0 && v[3] === 1;
  };
  // [hidden reason, unsupported reason] over el and all its ancestors in its document
  const chain = (el) => {
    let r = chains.get(el);
    if (r) return r;
    const s = cs(el);
    let hid = null, unk = null;
    if (s.display === 'none') hid = 'display:none on ' + describe(el);
    else if (parseFloat(s.opacity) === 0) hid = 'opacity:0 on ' + describe(el);
    else if (s.contentVisibility === 'hidden') hid = 'content-visibility:hidden on ' + describe(el);
    if (!axisAligned(s)) unk = 'transform on ' + describe(el);
    else if (s.clipPath && s.clipPath !== 'none') unk = 'clip-path on ' + describe(el);
    else if ((s.maskImage && s.maskImage !== 'none') || (s.webkitMaskImage && s.webkitMaskImage !== 'none'))
      unk = 'mask on ' + describe(el);
    const p = el.parentElement ? chain(el.parentElement) : [null, null];
    r = [hid || p[0], unk || p[1]];
    chains.set(el, r);
    return r;
  };
  const holdsFixed = (s) => s.transform !== 'none' || s.perspective !== 'none' || s.filter !== 'none'
    || /paint|layout|strict|content/.test(s.contain || '') || /transform|perspective|filter/.test(s.willChange || '');
  const fits = (r, l, t, rr, b) => r.l >= l - TOL && r.t >= t - TOL && r.r <= rr + TOL && r.b <= b + TOL;
  const cut = (r, l, t, rr, b) => {
    const o = {l: Math.max(r.l, l), t: Math.max(r.t, t), r: Math.min(r.r, rr), b: Math.min(r.b, b)};
    return o.l < o.r && o.t < o.b ? o : null;
  };
  // r against e's overflow clip: whole (r unchanged) / partial (the visible part); [rect or null, reason]
  const clipBy = (e, r, doc, partial) => {
    if (e === doc.body || e === doc.documentElement) return [r, null];
    const s = cs(e);
    if (s.display === 'inline' || s.display === 'contents') return [r, null];
    const cx = s.overflowX !== 'visible', cy = s.overflowY !== 'visible';
    if (!cx && !cy) return [r, null];
    if (RELAX) {  // relaxed: scroll containers do not hide, other clips only need to leave some part of r
      if (/auto|scroll/.test(s.overflowX) || /auto|scroll/.test(s.overflowY)) return [r, null];
      partial = true;
    }
    const b = e.getBoundingClientRect();
    const l = b.left + e.clientLeft, t = b.top + e.clientTop;
    const box = [cx ? l : -Infinity, cy ? t : -Infinity, cx ? l + e.clientWidth : Infinity, cy ? t + e.clientHeight : Infinity];
    const o = partial ? cut(r, ...box) : (fits(r, ...box) ? r : null);
    return o ? [o, null] : [null, 'clipped by ' + describe(e)];
  };
  // r (doc coordinates) of content of el (own: el's own overflow clips it too) against every clip and the viewport:
  // [value true/false/null, reason, rect]
  const inside = (r, el, own, doc, partial) => {
    const de = doc.documentElement, win = doc.defaultView;
    let w;
    if (own) { [r, w] = clipBy(el, r, doc, partial); if (!r) return [false, w]; }
    for (let cur = el; cur && cur !== de;) {
      const pos = cs(cur).position;
      let next = cur.parentElement;
      if (pos === 'fixed') {
        for (let a = next; a; a = a.parentElement) if (holdsFixed(cs(a))) return [null, 'fixed inside ' + describe(a)];
        break;
      }
      if (pos === 'absolute') {
        while (next && next !== de && cs(next).position === 'static' && !holdsFixed(cs(next))) next = next.parentElement;
      }
      if (!next || next === de) break;
      [r, w] = clipBy(next, r, doc, partial);
      if (!r) return [false, w];
      cur = next;
    }
    if (RELAX) return [true, null, r];
    const vw = Math.min(win.innerWidth, de.clientWidth), vh = Math.min(win.innerHeight, de.clientHeight);
    const o = partial ? cut(r, 0, 0, vw, vh) : (fits(r, 0, 0, vw, vh) ? r : null);
    return o ? [true, null, o] : [false, 'not fully in the viewport'];
  };
  // one rectangle q of el: [value, reason, top-level rect]. exact: the centre must hit el itself (glyphs, controls)
  const shown = (el, q, ctx, own, exact, partial) => {
    let [v, w, r] = inside({l: q.left, t: q.top, r: q.right, b: q.bottom}, el, own, ctx.doc, partial);
    if (v !== true) return [v, w];
    if (RELAX) return [true, null, [Math.round(r.l + ctx.dx), Math.round(r.t + ctx.dy), Math.round(r.r - r.l), Math.round(r.b - r.t)]];
    const x = (r.l + r.r) / 2, y = (r.t + r.b) / 2;
    const hit = ctx.doc.elementFromPoint(x, y);
    if (!hit || (exact ? hit !== el : !(hit === el || el.contains(hit)))) return [false, 'covered by ' + describe(hit)];
    if (ctx.frame) {
      const R = {l: r.l + ctx.dx, t: r.t + ctx.dy, r: r.r + ctx.dx, b: r.b + ctx.dy};
      [v, w] = inside(R, ctx.frame, false, document, false);
      if (v !== true) return [v, 'frame ' + w];
      const top = document.elementFromPoint(x + ctx.dx, y + ctx.dy);
      if (top !== ctx.frame) return [false, 'frame covered by ' + describe(top)];
    }
    return [true, null, [Math.round(r.l + ctx.dx), Math.round(r.t + ctx.dy), Math.round(r.r - r.l), Math.round(r.b - r.t)]];
  };
  const elementOk = (el) => {
    const [hid, unk] = chain(el);
    if (hid) return [false, hid];
    if (unk) return [null, unk];
    const v = cs(el).visibility;
    return v === 'visible' ? [true] : [false, 'visibility:' + v + ' on ' + describe(el)];
  };
  // every rect of every fragment must be shown: [value, reason, first rect]
  const allShown = (el, rects, ctx, own, exact) => {
    let first = null, n = 0;
    for (const q of rects) {
      if (q.width <= 0 || q.height <= 0) continue;
      n++;
      const [v, w, r] = shown(el, q, ctx, own, exact, false);
      if (v !== true) return [v, w];
      first = first || r;
    }
    return n ? [true, null, first] : [false, 'no rendered box for ' + describe(el)];
  };
  // runs of rendered text under root: [{s: string, at: [[node, offset], ...]}]
  const container = (el, root) => {
    let c = boxes.get(el);
    if (c) return c;
    const d = cs(el).display;
    c = el === root || (d !== 'inline' && d !== 'contents') || !el.parentElement ? el : container(el.parentElement, root);
    boxes.set(el, c);
    return c;
  };
  const runsOf = (root, info) => {
    const out = [];
    let cur = null, box = null;
    const visit = (node) => {
      for (let n = node.firstChild; n; n = n.nextSibling) {
        if (n.nodeType === 3) {
          spend(1, n.data.length);
          const c = container(n.parentElement, root);
          if (c !== box || !cur) { cur = {c: [], at: [], last: ' '}; out.push(cur); box = c; }
          const d = n.data;
          for (let i = 0; i < d.length; i++) {
            const ch = WS.test(d[i]) ? ' ' : d[i];
            if (ch === ' ' && cur.last === ' ') continue;
            cur.c.push(ch); cur.at.push([n, i]); cur.last = ch;
          }
        } else if (n.nodeType === 1) {
          spend(1, 0);
          if (SKIP.has(n.tagName)) continue;
          if (ATOM.has(n.tagName)) { box = null; continue; }
          if (cs(n).display === 'none') continue;
          if (n.shadowRoot) info.shadow = true;
          visit(n);
        }
      }
    };
    visit(root);
    for (const r of out) { r.s = r.c.join(''); delete r.c; }
    return out;
  };
  const rootInfo = (root, ctx) => {
    let info = roots.get(root);
    if (!info) {
      info = {shadow: !!root.shadowRoot, nested: !!(ctx.frame && ctx.doc.querySelector('iframe, frame')), runs: null,
              controls: null};
      roots.set(root, info);
    }
    return info;
  };
  const controlsOf = (root) => {
    const all = [...root.querySelectorAll('input, textarea, select')];
    if (root.matches('input, textarea, select')) all.unshift(root);
    spend(all.length, 0);
    return all.filter((c) => !(c.tagName === 'INPUT' && NO_VALUE.has(c.type)));
  };
  let canvas = null;
  const textWidth = (text, el) => {
    canvas = canvas || document.createElement('canvas');
    const g = canvas.getContext('2d');
    g.font = cs(el).font;
    return g.measureText(text).width;
  };
  // a control whose displayed value may contain text: [value, reason, rect] or null when its value does not
  const control = (c, text, ctx) => {
    const sel = c.tagName === 'SELECT';
    const opt = sel ? c.selectedOptions[0] : null;
    const value = sel ? (opt ? opt.text : '') : c.value;
    if (!occ(fold(value), text).length) return null;
    if (sel && (c.multiple || c.size > 1)) return [null, 'list box ' + describe(c)];
    if (c.tagName === 'INPUT' && !TEXTY.has(c.type)) return [null, c.type + ' input ' + describe(c) + ' displays its own format'];
    let [v, w] = elementOk(c);
    if (v !== true) return [v, w];
    if (sel) {
      if (textWidth(value, c) > c.clientWidth - 20 + TOL) return [null, 'selected option may be cut in ' + describe(c)];
    } else if (c.scrollWidth > c.clientWidth + TOL || c.scrollHeight > c.clientHeight + TOL) {
      return [null, 'value of ' + describe(c) + ' is larger than its box'];
    }
    return allShown(c, [c.getBoundingClientRect()], ctx, false, true);
  };
  // one occurrence [i, i + len) of a run: every text-node fragment shown
  const occurrence = (run, i, len, ctx) => {
    const parts = [];
    for (let k = i; k < i + len; k++) {
      const [n, o] = run.at[k];
      const p = parts[parts.length - 1];
      if (p && p[0] === n) p[2] = o + 1; else parts.push([n, o, o + 1]);
    }
    let first = null;
    for (const [n, a, b] of parts) {
      if (!n.data.slice(a, b).trim()) continue;
      const el = n.parentElement;
      let [v, w] = elementOk(el);
      if (v !== true) return [v, w];
      const range = ctx.doc.createRange();
      range.setStart(n, a);
      range.setEnd(n, b);
      let r;
      [v, w, r] = allShown(el, range.getClientRects(), ctx, true, true);
      if (v !== true) return [v, w];
      first = first || r;
    }
    return [true, null, first];
  };
  const COMBINING = /\p{M}/u;
  // a text under root: [value, reason, rect]
  const findText = (root, text, ctx) => {
    const info = rootInfo(root, ctx);
    let unknown = null, why = 'text not found';
    info.controls = info.controls || controlsOf(root);
    for (const c of info.controls) {
      const res = control(c, text, ctx);
      if (!res) continue;
      if (res[0] === true) return res;
      if (res[0] === null) unknown = unknown || res[1]; else why = res[1];
    }
    info.runs = info.runs || runsOf(root, info);
    for (const run of info.runs) {
      let found = false;
      for (const [i, len] of occ(run.s, text)) {
        if (COMBINING.test(run.s[i + len] || '')) continue;  // in NFC the last character differs
        found = true;
        const res = occurrence(run, i, len, ctx);
        if (res[0] === true) return res;
        if (res[0] === null) unknown = unknown || res[1]; else why = res[1];
      }
      if (!found && run.s.normalize('NFC') !== run.s && occ(run.s.normalize('NFC'), text).length) {
        unknown = unknown || 'text only in a non-NFC run';
      }
    }
    if (!unknown && why === 'text not found' && (info.shadow || info.nested)) {
      unknown = 'not found; ' + (info.shadow ? 'open shadow roots' : 'nested frames') + ' not searched';
    }
    return unknown ? [null, unknown] : [false, why];
  };
  const frameCtx = (sel) => {
    if (!sel) return {doc: document, frame: null, dx: 0, dy: 0};
    const f = document.querySelector(sel);
    if (!f) return {value: false, reason: 'frame ' + sel + ' not found'};
    if (f.tagName !== 'IFRAME' && f.tagName !== 'FRAME') return {value: null, reason: sel + ' is not a frame'};
    let doc = null;
    try { doc = f.contentDocument; } catch (e) { doc = null; }
    if (!doc || !doc.body) return {value: null, reason: 'frame ' + sel + ' not accessible'};
    const [v, w] = elementOk(f);
    if (v !== true) return {value: v, reason: 'frame ' + w};
    for (let a = f; a; a = a.parentElement) {
      if (cs(a).transform !== 'none') return {value: null, reason: 'transform on the frame chain at ' + describe(a)};
    }
    const b = f.getBoundingClientRect(), s = cs(f);
    return {doc, frame: f, dx: b.left + f.clientLeft + parseFloat(s.paddingLeft),
            dy: b.top + f.clientTop + parseFloat(s.paddingTop)};
  };
  const evalElement = (el, texts, ctx) => {
    if (!texts.length) {
      const [v, w] = elementOk(el);
      if (v !== true) return [v, describe(el) + ': ' + w];
      let why = 'no rendered box';
      for (const q of el.getClientRects()) {
        if (q.width <= 0 || q.height <= 0) continue;
        const [x, w2, r] = shown(el, q, ctx, false, false, true);
        if (x === true) return [true, null, {el: describe(el), shown: [{rect: r}]}];
        if (x === null) return [null, describe(el) + ': ' + w2];
        why = w2;
      }
      return [false, describe(el) + ': ' + why];
    }
    const out = [];
    let unknown = null;
    for (const t of texts) {
      const [v, w, r] = findText(el, t, ctx);
      if (v === false) return [false, JSON.stringify(label(t)) + ' ' + w];
      if (v === null) unknown = unknown || JSON.stringify(label(t)) + ' ' + w;
      else out.push({text: label(t), rect: r});
    }
    return unknown ? [null, unknown] : [true, null, {el: describe(el), shown: out}];
  };
  const evalAlt = (alt) => {
    RELAX = !!alt.relaxed;
    let ctx, all;
    try {
      ctx = frameCtx(alt.frame);
      if (!ctx.doc) return {value: ctx.value, reason: ctx.reason};
      all = ctx.doc.querySelectorAll(alt.selector);
    } catch (e) {
      if (e === OVER) throw e;
      return {value: null, reason: 'bad selector ' + (alt.frame || '') + ' ' + alt.selector};
    }
    if (!all.length) return {value: false, reason: 'no ' + alt.selector};
    const texts = alt.text.map((t) => (typeof t === 'string' ? fold(t) : t)).filter((t) => t);
    let best = null, unknown = null;
    for (let i = 0; i < all.length && i < %(max)d; i++) {
      spend(1, 0);
      const [v, w, ev] = evalElement(all[i], texts, ctx);
      if (v === true) return {value: true, reason: 'shown in ' + ev.el, evidence: ev};
      if (v === null) unknown = unknown || w; else best = best || w;
    }
    if (all.length > %(max)d) return {value: null, reason: 'incomplete: ' + all.length + ' matches, ' + %(max)d + ' checked'};
    return unknown ? {value: null, reason: unknown} : {value: false, reason: best};
  };
  const out = {};
  for (const [name, alts] of Object.entries(rules)) {
    const reasons = [];
    let res = null, unknown = false;
    try {
      for (let i = 0; i < alts.length && !res; i++) {
        const r = evalAlt(alts[i]);
        if (r.value === true) res = {value: true, reason: 'alt' + i + ': ' + r.reason, evidence: {alt: i, ...r.evidence}};
        else { if (r.value === null) unknown = true; reasons.push('alt' + i + ': ' + r.reason); }
      }
    } catch (e) {
      if (e !== OVER) throw e;
      res = {value: null, reason: 'budget exhausted (' + nodes + ' nodes, ' + chars + ' chars)', evidence: {}};
    }
    out[name] = res || {value: unknown ? null : false, reason: reasons.join('; ').slice(0, %(reason)d), evidence: {}};
  }
  return {href: location.href, gen: window.__duplexcuaGen, out, ms: Math.round(performance.now() - t0)};
}
""" % {"max": MAX_ELEMENTS, "reason": MAX_REASON}

_inflight = weakref.WeakKeyDictionary()  # page -> its page.evaluate still running


def fold(text: str) -> str:
    """A text to look for: NFC, runs of whitespace as one space, trimmed (the page side folds it again the same way)."""
    return unicodedata.normalize("NFC", " ".join(text.split()))


def visible_text_tier(text: str) -> str | None:
    """The comparison tier ("text" or "name") of a visible_text the dataset lists as agent-created, else None."""
    return env_data("visible_text_tiers.json").get(text)


def _js(s):
    """A literal for a JavaScript u-mode RegExp (only syntax characters may be escaped there)."""
    return re.sub(r"([\^$\\.*+?()\[\]{}|/])", r"\\\1", s)


_SEP, _SEP1 = r"[^\p{L}\p{N}]*", r"[^\p{L}\p{N}]+"
_CJK_AM, _CJK_PM = "\u4e0a\u5348|\u65e9\u4e0a", "\u4e0b\u5348|\u665a\u4e0a"  # written halves of the day


def _js_time(t):
    """Every way of writing the time token t ("T", h, m) / ("T?", h12, m) that text_tiers.tokens reads as it."""
    kind, h, m = t
    hours = [h % 24] if kind == "T" else [h % 12, h % 12 + 12]
    out = []
    for hh in hours:
        h12, half = hh % 12 or 12, "a" if hh < 12 else "p"
        # the bare hh:mm only when no half of the day is written next to it: 9:30 is not 9:30 p.m.; the written
        # halves are their own alternatives below
        out.append(f"(?<!{_CJK_PM}|{_CJK_AM})0?{hh}:{m:02d}"
                   f"(?!{_SEP}[ap]\\.?{_SEP}m(?![\\p{{L}}\\p{{N}}]))")
        mins = f":{m:02d}" if m else "(?::00)?"
        out.append(f"0?{h12}{mins}{_SEP}{half}\\.?{_SEP}m\\.?")
        out.append(f"(?:{_CJK_AM if half == 'a' else _CJK_PM})0?{h12}:{m:02d}")
        if m == 0:
            word = [w for w, d in text_tiers.NUMBER_WORDS.items() if d == str(h12)]
            out.append(f"(?:{h12}{''.join('|' + w for w in word)}){_SEP}o['\u2019]?{_SEP}clock")
    return "(?:" + "|".join(out) + ")"


def js_pattern(text: str, tier: str) -> str | None:
    """A JavaScript RegExp source (flags giu) for a visible_text in its tier, built from the tokens of
    text_tiers.tokens: words with their number-word / UK-US alternatives, numbers with their inner . : , / verbatim
    (9:30 is not 9.30), times in every equal writing (09:30 = 9:30, 10:00 = 10 AM = ten o'clock), hard fragments
    verbatim but case-insensitive; between two words any non-letter / digit run or none (stand-up = standup),
    elsewhere at least one; letter / digit boundaries at both ends. None when the text has no tokens."""
    toks = text_tiers.tokens(text, plain_kinds=text_tiers.FRAGMENT_KINDS if tier == "name" else ())
    if not toks:
        return None
    num = {d: w for w, d in text_tiers.NUMBER_WORDS.items()}
    us_uk = {}
    for k, v in text_tiers.AMERICAN_SPELLING.items():
        us_uk.setdefault(v, []).append(k)
    parts = []
    for t in toks:
        if isinstance(t, tuple) and t[0] in ("T", "T?"):
            parts.append(("x", _js_time(t)))
        elif isinstance(t, tuple):  # ("F", "kind:text")
            kind, _, f = t[1].partition(":")
            if kind == "version":
                core, label, n = f.split("|")
                f = _js(core) + (f"[-. ]?{_js(label)}[-. ]?{n}" if label else "")
                parts.append(("x", f"v?{f}" if not core.startswith("v") else f))
            else:
                parts.append(("x", _js(f)))
        elif t.isalnum():
            forms = {t, num.get(t, t), *us_uk.get(t, [])}
            parts.append(("w" if t.isalpha() else "x",
                          "(?:" + "|".join(sorted((_js(x) for x in forms), key=len, reverse=True)) + ")"))
        else:  # a number with inner punctuation (1.82, 9:30 left as a number, -1)
            parts.append(("x", _js(t)))
    out = parts[0][1]
    for (k0, _), (k1, p) in zip(parts, parts[1:]):
        out += (_SEP if k0 == k1 == "w" else _SEP1) + p
    return r"(?<![\p{L}\p{N}])" + out + r"(?![\p{L}\p{N}])"


def _tiered(text):
    """A visible_text in its tier: {"re", "show"} for content the agent created, else the text itself."""
    tier = visible_text_tier(text)
    pattern = js_pattern(text, tier) if tier else None
    return {"re": pattern, "show": text} if pattern else text


def visible_text_spec(vt: dict) -> dict:
    """The visible_text trigger key {"all": [...], "within": css, "frame": css, "in_viewport": false (optional)} as a
    rule (no within = the body)."""
    rule = {"any": [{"selector": vt.get("within") or "body", "frame": vt.get("frame"),
                     "text": [_tiered(t) for t in vt["all"]]}]}
    if vt.get("in_viewport") is False:
        rule["in_viewport"] = False
    return rule


def unknown(specs: dict, url: str | None, reason: str, gen: str | None = None) -> dict:
    """A read whose rules are all unknown."""
    return {"url": url, "gen": gen, "error": reason,
            "rules": {n: {"value": None, "reason": reason, "url": url, "evidence": {}} for n in specs}}


def _retrieve(task):  # a read given up on (timeout, cancelled caller) must not log "exception never retrieved"
    if not task.cancelled():
        task.exception()


async def read(page, specs: dict, timeout_s: float = TIMEOUT_S) -> dict:
    """{name: rule} -> {"url", "gen", "error", "rules": {name: {"value", "reason", "url", "evidence"}}}: one
    page.evaluate for every rule; url and gen (the document's generation token) come from that same read. No rule
    to read: only the URL (gen None). Unknown for everything: no page, an earlier read still running, a timeout, any
    exception (execution context destroyed by a navigation, page closed, a predicate's url bug), or the URL changed
    while it was read."""
    url = None
    try:
        if page is None:
            return unknown(specs, None, "no active page")
        url = page.url
        rules, todo = {}, {}
        for name, spec in specs.items():
            if spec.get("url") is not None and not spec["url"](url):
                rules[name] = {"value": False, "reason": "url prefilter", "url": url, "evidence": {}}
            else:
                todo[name] = [{"selector": a["selector"], "frame": a.get("frame"),
                               "text": [t for t in a.get("text") or [] if isinstance(t, dict) or fold(t)],
                               "relaxed": spec.get("in_viewport") is False or a.get("in_viewport") is False}
                              for a in spec["any"]]
        if not todo:
            return {"url": url, "gen": None, "error": None, "rules": rules}
        busy = _inflight.get(page)
        if busy is not None and not busy.done():
            return unknown(specs, url, "an earlier read of this page is still running")
        task = asyncio.ensure_future(page.evaluate(_JS, {"rules": todo, "budget": BUDGET}))
        task.add_done_callback(_retrieve)
        _inflight[page] = task
        res = await asyncio.wait_for(asyncio.shield(task), timeout_s)
        if res["href"] != url or page.url != url:  # navigated around the read: URL and DOM would not belong together
            return unknown(specs, res["href"], f"navigated while reading ({url} -> {res['href']})", res["gen"])
        rules.update({n: {**r, "url": url} for n, r in res["out"].items()})
        return {"url": url, "gen": res["gen"], "error": None, "rules": rules}
    except asyncio.TimeoutError:
        return unknown(specs, url, f"timeout after {timeout_s} s")
    except Exception as exc:
        return unknown(specs, url, f"{type(exc).__name__}: {str(exc)[:120]}")


async def evaluate(page, specs: dict, timeout_s: float = TIMEOUT_S) -> dict:
    """{name: rule} -> {name: {"value", "reason", "url", "evidence"}} (read() without the document fields)."""
    return (await read(page, specs, timeout_s))["rules"]
