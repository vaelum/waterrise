// Added by the service at the end of every report it serves (service._report):
// the half of element comments that lives in the report's frame. The frame has
// an opaque origin and no network (REPORT_CSP), so this only talks to the page
// that frames it, through postMessage; the page writes the comment.
//
// page -> frame  {wr: 'pick', on}            pick mode on or off
//                {wr: 'marks', marks: [...]}  pins for comments on elements: {id, n, selector, text, tag, open}
//                {wr: 'show', id}            scroll to that comment's element and flash it
// frame -> page  {wr: 'ready'}
//                {wr: 'picked', anchor: {selector, text, tag}}
//                {wr: 'pick-off'}            the reader left pick mode (Escape)
//                {wr: 'mark', id}            the reader clicked a pin
//
// Whatever the report's own scripts post looks the same to the page: a pick
// only fills the comment box, the reader still writes and sends the comment.
(function () {
  'use strict';
  if (window.parent === window) return;  // opened on its own: nothing to talk to
  var parent = window.parent;
  function post(msg) { msg.wr = msg.wr || ''; parent.postMessage(msg, '*'); }

  // Everything drawn sits in one shadow root: the report's styles cannot reach
  // it, and it adds nothing a selector of the report's could match.
  var host = document.createElement('wr-overlay');
  host.setAttribute('aria-hidden', 'true');
  host.style.cssText = 'position:absolute;top:0;left:0;width:0;height:0;z-index:2147483647;pointer-events:none;';
  var root = host.attachShadow({ mode: 'closed' });
  root.innerHTML = '<style>' +
    '.box{position:absolute;border:2px solid #2563eb;background:rgba(37,99,235,.08);border-radius:3px;pointer-events:none;box-sizing:border-box;transition:all .05s}' +
    '.tag{position:absolute;font:600 11px/1.6 system-ui,sans-serif;color:#fff;background:#2563eb;padding:0 6px;border-radius:3px;white-space:nowrap;pointer-events:none}' +
    '.pin{position:absolute;min-width:20px;height:20px;padding:0 5px;box-sizing:border-box;border-radius:10px 10px 10px 2px;' +
    'font:700 11px/20px system-ui,sans-serif;text-align:center;color:#fff;background:#d97706;cursor:pointer;pointer-events:auto;' +
    'box-shadow:0 1px 3px rgba(0,0,0,.35);border:0}' +
    '.pin.done{background:#6b7280}' +
    '.flash{position:absolute;border:2px solid #d97706;border-radius:3px;pointer-events:none;box-sizing:border-box;animation:f 1.6s ease-out forwards}' +
    '@keyframes f{0%{background:rgba(217,119,6,.25)}100%{background:transparent;border-color:transparent}}' +
    '</style><div class="box" hidden></div><div class="tag" hidden></div><div class="pins"></div><div class="fx"></div>';
  var box = root.querySelector('.box'), tag = root.querySelector('.tag');
  var pinsEl = root.querySelector('.pins'), fx = root.querySelector('.fx');
  function attach() { if (!host.isConnected) document.documentElement.appendChild(host); }

  // ---- where an element is, and how to find it again ----------------------- //

  function textOf(el) { return (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 160); }

  function cssEscape(s) { return window.CSS && CSS.escape ? CSS.escape(s) : String(s).replace(/[^\w-]/g, '\\$&'); }

  // An id where the element (or an ancestor) has a unique one, then
  // tag:nth-of-type steps down from there: short, and readable by an agent.
  function selectorOf(el) {
    var steps = [];
    while (el && el.nodeType === 1 && el !== document.documentElement) {
      if (el.id && document.querySelectorAll('#' + cssEscape(el.id)).length === 1) {
        steps.unshift('#' + cssEscape(el.id));
        return steps.join(' > ');
      }
      var name = el.tagName.toLowerCase();
      if (name === 'body') { steps.unshift('body'); break; }
      var n = 1, sib = el;
      while ((sib = sib.previousElementSibling)) if (sib.tagName === el.tagName) n++;
      steps.unshift(name + ':nth-of-type(' + n + ')');
      el = el.parentElement;
    }
    return steps.join(' > ');
  }

  // The selector if it still names an element with the same start of text;
  // else the first element of that tag whose text starts the same (the report
  // was rewritten around it); else whatever the selector names.
  function find(a) {
    var el = null;
    try { el = a.selector ? document.querySelector(a.selector) : null; } catch (e) { el = null; }
    var want = (a.text || '').slice(0, 40);
    if (el && (!want || textOf(el).slice(0, 40) === want)) return el;
    if (want && a.tag) {
      var all = document.getElementsByTagName(a.tag);
      for (var i = 0; i < all.length; i++) if (textOf(all[i]).slice(0, 40) === want) return all[i];
    }
    return el;
  }

  function rectOf(el) {
    var r = el.getBoundingClientRect();
    return { top: r.top + window.scrollY, left: r.left + window.scrollX, width: r.width, height: r.height };
  }

  // ---- pick mode ------------------------------------------------------------ //

  var picking = false, hovered = null;

  function pickable(el) {
    while (el && el.nodeType !== 1) el = el.parentNode;
    if (!el || el === host || el === document.documentElement || el === document.body) return null;
    return el;
  }

  function outline(el) {
    hovered = el;
    if (!el) { box.hidden = tag.hidden = true; return; }
    var r = rectOf(el);
    box.style.cssText = 'top:' + r.top + 'px;left:' + r.left + 'px;width:' + r.width + 'px;height:' + r.height + 'px';
    tag.textContent = el.tagName.toLowerCase() + (el.id ? '#' + el.id : '');
    tag.style.cssText = 'top:' + Math.max(0, r.top - 18) + 'px;left:' + r.left + 'px';
    box.hidden = tag.hidden = false;
  }

  function setPicking(on) {
    picking = !!on;
    document.documentElement.style.cursor = picking ? 'crosshair' : '';
    if (!picking) outline(null);
  }

  // Capture phase, so the report's own handlers (a link, a tab, a chart) do
  // not also act on the click that picks.
  document.addEventListener('mousemove', function (e) {
    if (picking) outline(pickable(e.target));
  }, true);
  ['click', 'mousedown', 'mouseup', 'pointerdown', 'pointerup'].forEach(function (type) {
    document.addEventListener(type, function (e) {
      if (!picking) return;
      e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation();
      if (type !== 'click') return;
      var el = pickable(e.target);
      if (!el) return;
      post({ wr: 'picked', anchor: { selector: selectorOf(el), text: textOf(el), tag: el.tagName.toLowerCase() } });
      setPicking(false);
    }, true);
  });
  document.addEventListener('keydown', function (e) {
    if (picking && e.key === 'Escape') { setPicking(false); post({ wr: 'pick-off' }); }
  }, true);

  // ---- pins ----------------------------------------------------------------- //

  var marks = [];

  function drawPins() {
    attach();
    pinsEl.textContent = '';
    // Several comments on one element share a pin, numbered by the first.
    var at = new Map();
    marks.forEach(function (m) {
      var el = find(m);
      if (!el) return;
      var slot = at.get(el);
      if (slot) { slot.ids.push(m.id); slot.open = slot.open || m.open; slot.count++; return; }
      at.set(el, { ids: [m.id], n: m.n, open: m.open, count: 1 });
    });
    at.forEach(function (slot, el) {
      var r = rectOf(el);
      // At the end of its text, not the far edge of a full-width block.
      var range = document.createRange();
      range.selectNodeContents(el);
      var t = range.getBoundingClientRect();
      if (t.width && t.right + window.scrollX < r.left + r.width) r.width = t.right + window.scrollX - r.left + 14;
      var pin = document.createElement('button');
      pin.className = 'pin' + (slot.open ? '' : ' done');
      pin.textContent = slot.count > 1 ? slot.n + '+' : String(slot.n);
      pin.style.cssText = 'top:' + Math.max(0, r.top - 10) + 'px;left:' + Math.max(0, r.left + r.width - 10) + 'px';
      pin.addEventListener('click', function (e) { e.preventDefault(); e.stopPropagation(); post({ wr: 'mark', id: slot.ids[0] }); });
      pinsEl.appendChild(pin);
    });
  }

  function show(id) {
    var m = marks.filter(function (x) { return x.id === id; })[0];
    var el = m && find(m);
    if (!el) return;
    el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    setTimeout(function () {
      var r = rectOf(el), f = document.createElement('div');
      f.className = 'flash';
      f.style.cssText = 'top:' + r.top + 'px;left:' + r.left + 'px;width:' + r.width + 'px;height:' + r.height + 'px';
      fx.appendChild(f);
      setTimeout(function () { f.remove(); }, 1700);
    }, 350);
  }

  var redraw = null;
  function later() { clearTimeout(redraw); redraw = setTimeout(drawPins, 80); }
  window.addEventListener('resize', later);
  if (window.ResizeObserver) new ResizeObserver(later).observe(document.documentElement);

  window.addEventListener('message', function (e) {
    if (e.source !== parent || !e.data || typeof e.data.wr !== 'string') return;
    var d = e.data;
    if (d.wr === 'pick') setPicking(d.on);
    else if (d.wr === 'marks') { marks = Array.isArray(d.marks) ? d.marks : []; drawPins(); }
    else if (d.wr === 'show') show(d.id);
  });

  function ready() { attach(); post({ wr: 'ready' }); }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', ready);
  else ready();
})();
