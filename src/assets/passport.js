/* DegreeStep - the Scholarship Passport Index: look up a passport, compare it with another, read the map, search the table.
   The page works without this file; the first passport's card, the map and the whole table are already in it. */
(function () {
  "use strict";
  var box = document.getElementById("spi-data"), D;
  try { D = JSON.parse(box.textContent); } catch (err) { return; }
  var by = {}, rows = D.rows.map(function (r) {
    return (by[r[0]] = { slug: r[0], name: r[1], code: r[2], rank: r[3], joint: r[4], n: r[5], lv: [r[6], r[7], r[8]], dem: r[9], colours: r[10].split(" ") });
  });
  var $ = function (id) { return document.getElementById(id); };
  var a = $("spi-a"), b = $("spi-b"), tip = $("spi-tip"), map = $("spi-map");

  function el(tag, cls, text) { var x = document.createElement(tag); if (cls) x.className = cls; if (text != null) x.textContent = text; return x; }
  function ordinal(n) { var t = n % 100; return n + (t > 10 && t < 20 ? "th" : ["th", "st", "nd", "rd"][n % 10] || "th"); }
  function place(x) { return (x.joint ? "joint " : "") + ordinal(x.rank); }
  function cap(s) { return s.charAt(0).toUpperCase() + s.slice(1); }
  function bar(n, of, colour) { var o = el("span", "spi-bar"), i = el("i"); i.style.width = (100 * n / of).toFixed(1) + "%"; i.style.background = colour; o.appendChild(i); return o; }
  function flag(x) {
    var ns = "http://www.w3.org/2000/svg", s = document.createElementNS(ns, "svg"), u = document.createElementNS(ns, "use"), c = x.code.toLowerCase();
    s.setAttribute("class", "flag flag-" + c); s.setAttribute("viewBox", "0 0 30 20"); s.setAttribute("aria-hidden", "true");
    u.setAttribute("href", D.flags + "#" + c); s.appendChild(u); return s;
  }
  function named(tag, x) { var h = el(tag); h.appendChild(flag(x)); h.appendChild(document.createTextNode(x.name)); return h; }
  // in a message the flag is a character, which phones draw themselves
  function emoji(x) { return String.fromCodePoint(127397 + x.code.charCodeAt(0), 127397 + x.code.charCodeAt(1)); }

  function paint(card, x) {
    card.textContent = "";
    var rank = el("p", "spi-rank"), total = el("p", "spi-total"), list = el("ul", "spi-levels"), go = el("p", "spi-go");
    rank.appendChild(el("b", "", cap(place(x)))); rank.appendChild(document.createTextNode(" of " + D.count));
    total.appendChild(el("b", "", x.n)); total.appendChild(document.createTextNode(" of " + D.total + " scholarships"));
    D.levels.forEach(function (lv, i) {
      var li = el("li"); li.appendChild(el("span", "", lv[0])); li.appendChild(bar(x.lv[i], lv[1], x.colours[i % x.colours.length]));
      li.appendChild(el("span", "", x.lv[i] + " of " + lv[1])); list.appendChild(li);
    });
    var see = el("a", "btn btn-primary", "See all " + x.n + " \u2192"); see.href = "../scholarships/?nat=" + encodeURIComponent(x.name); go.appendChild(see);
    if (x.dem) { var more = el("a", "btn btn-line", "For " + x.dem + " students"); more.href = "../for/" + x.slug + "/"; go.appendChild(more); }
    [rank, named("h2", x), total, list, go].forEach(function (n) { card.appendChild(n); });
    card.hidden = false;
  }

  // the Share button passes on the passport being looked at, with its own link
  function share(x, y) {
    var s = document.querySelector("details[data-share]"); if (!s) return;
    var url = D.url + "?country=" + x.slug + (y ? "&with=" + y.slug : "");
    var text = y ? emoji(x) + " " + x.name + " " + x.n + ", " + emoji(y) + " " + y.name + " " + y.n + ": scholarships each passport opens, out of " + D.total + ". Where is yours?"
      : emoji(x) + " " + x.name + " is " + place(x) + " of " + D.count + " in the Scholarship Passport Index, with " + x.n + " of " + D.total + " scholarships open. Where is yours?";
    var q = encodeURIComponent, title = s.getAttribute("data-title");
    s.setAttribute("data-url", url); s.setAttribute("data-text", text);
    var to = ["https://wa.me/?text=" + q(text + "\n" + url), "https://www.facebook.com/sharer/sharer.php?u=" + q(url),
      "https://x.com/intent/post?text=" + q(text) + "&url=" + q(url), "https://www.linkedin.com/sharing/share-offsite/?url=" + q(url),
      "https://t.me/share/url?url=" + q(url) + "&text=" + q(text), "mailto:?subject=" + q(title) + "&body=" + q(text + "\n\n" + url)];
    s.querySelectorAll(".share-panel a").forEach(function (link, i) { if (to[i]) link.href = to[i]; });
  }

  function show(keep) {
    var x = by[a.value] || rows[0], y = by[b.value];
    if (y === x) { y = null; b.value = ""; }
    paint($("spi-card-a"), x);
    if (y) paint($("spi-card-b"), y); else $("spi-card-b").hidden = true;
    document.querySelectorAll(".spi-on").forEach(function (n) { n.classList.remove("spi-on"); });
    [x, y].forEach(function (z) {
      if (!z) return;
      var t = map.querySelector('[data-p="' + z.slug + '"]'), r = $("p-" + z.slug);
      if (t) t.classList.add("spi-on"); if (r) r.classList.add("spi-on");
    });
    share(x, y);
    if (keep) try { history.replaceState(null, "", "?country=" + x.slug + (y ? "&with=" + y.slug : "")); } catch (err) {}
  }

  Array.prototype.slice.call(a.options).forEach(function (o) { b.appendChild(new Option(o.text, o.value)); });
  $("spi-b-box").hidden = false;
  var p = new URLSearchParams(location.search), start = by[p.get("country")], saved = null;
  if (!start) {
    try { saved = localStorage.getItem("scholar-departures:nationality"); } catch (err) {}
    start = rows.filter(function (x) { return x.name === saved; })[0];
  }
  if (start) a.value = start.slug;
  if (by[p.get("with")]) b.value = p.get("with");
  a.addEventListener("change", function () { show(true); });
  b.addEventListener("change", function () { show(true); });
  show(false);

  /* the map: hover or focus names a tile, a tap looks it up */
  function name(t) {
    var x = by[t.getAttribute("data-p")], r = t.getBoundingClientRect();
    tip.textContent = "";
    tip.appendChild(named("b", x));
    tip.appendChild(el("span", "", cap(place(x)) + " \u00b7 " + x.n + " of " + D.total));
    tip.hidden = false;
    var w = tip.offsetWidth, left = Math.max(8, Math.min(r.left + r.width / 2 - w / 2, document.documentElement.clientWidth - w - 8));
    tip.style.left = left + "px";
    tip.style.top = (r.top - tip.offsetHeight - 8 < 4 ? r.bottom + 8 : r.top - tip.offsetHeight - 8) + "px";
  }
  var tile = function (e) { return e.target.closest ? e.target.closest("a.spi-tile") : null; };
  map.addEventListener("pointerover", function (e) { var t = tile(e); if (t && e.pointerType === "mouse") name(t); });
  map.addEventListener("pointerleave", function () { tip.hidden = true; });
  map.addEventListener("focusin", function (e) { var t = tile(e); if (t && t.matches(":focus-visible")) name(t); });
  map.addEventListener("focusout", function () { tip.hidden = true; });
  window.addEventListener("scroll", function () { tip.hidden = true; }, { passive: true });
  map.addEventListener("click", function (e) {
    var t = tile(e); if (!t) return;
    e.preventDefault(); tip.hidden = true;
    a.value = t.getAttribute("data-p"); show(true);
    var top = document.querySelector(".spi-tool").getBoundingClientRect().top;
    var calm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (top < 0) window.scrollTo({ top: window.pageYOffset + top - 12, behavior: calm ? "auto" : "smooth" });
  });
  // on a phone the map is wider than the screen: open it on the passport being looked at
  var frame = map.parentNode, on = map.querySelector(".spi-on");
  if (on && frame.scrollWidth > frame.clientWidth) frame.scrollLeft = on.offsetLeft - frame.clientWidth / 2;

  /* the table: the first 25, all of them, or a search */
  var table = $("spi-table"), all = $("spi-all"), q = $("spi-q"), region = $("spi-r"), cut = true;
  var trs = Array.prototype.slice.call(table.tBodies[0].rows);
  var plain = function (s) { return s.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, ""); };
  function sift() {
    var want = plain(q.value.trim()), r = region.value, n = 0;
    trs.forEach(function (tr) {
      var ok = (!want || plain(tr.cells[1].textContent).indexOf(want) >= 0) && (!r || tr.getAttribute("data-r") === r);
      if (ok) n++;
      tr.hidden = !ok || (cut && !want && !r && n > 25);
    });
    $("spi-none").hidden = n > 0;
    all.hidden = !cut || !!want || !!r;
  }
  $("spi-find").hidden = false;
  q.addEventListener("input", sift);
  region.addEventListener("change", sift);
  all.addEventListener("click", function () { cut = false; sift(); });
  sift();
})();
