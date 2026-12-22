(function () {
  "use strict";

  var RM = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  /* Phones (narrow screens, any brand) get the filter pane folded under one button and a month row that
     scrolls sideways. Rotating the phone re-checks it. */
  var PHONE_MQ = window.matchMedia("(max-width: 640px)");
  var SCHOOLS = window.SCHOLAR_DATA || [];
  var DIR = window.SCHOLAR_SCHOOLS || [];
  var HORIZON_DAYS = 120;
  var PER_PAGE_ALL = 6;       // routes per page with no filter on
  var PER_PAGE_FILTERED = 3;  // routes per page once any filter is on
  var PER_PAGE_DIR = 10;      // schools per page in the directory
  var STORAGE_KEY = "scholar-departures:saved";

  /* Premium settings come from site.json at build time. With no Gumroad
     product configured, premium is off and every tool is free. There is no
     admin key or demo key in the page: the real admin is the GitHub repo. */
  var CONFIG = (function () {
    try { return JSON.parse(document.getElementById("sd-config").textContent); }
    catch (e) { return {}; }
  })();
  var PREMIUM = CONFIG.premium || {};
  /* Where the site's root is from this page: the board lives at /scholarships/, so
     its links to route pages go up a level. */
  var ROOT = typeof CONFIG.root === "string" ? CONFIG.root : "";
  /* search-start: words, not whole phrases.
     9 Nov 2026: "Free application fee" found nothing, because the board looked for the whole phrase in one route.
     Now each word counts on its own, small words are ignored, generic words ("free", "scholarship", "university")
     only rank the results, and common names map to how the data is written ("uk" → United Kingdom, "masters" →
     Master's). Guides and lists that cover the words show above the routes. */
  var SEARCH_STOP = " a an and the for in on at of to with from by my i me we you how what which where who is are can do does need want get best top list any all no not or vs 2025 2026 2027 2028 ";
  var SEARCH_SOFT = " free fully full funded funding fund scholarship scholarships grant grants study studies abroad international student students program programs programme programmes course courses degree degrees apply applying application applications fee fees tuition cost costs cheap low university universities college colleges school schools opportunity opportunities money paid ";
  var SEARCH_SYN = { uk: ["united kingdom"], britain: ["united kingdom"], england: ["united kingdom"], scotland: ["united kingdom"],
    us: ["united states", "usa"], usa: ["united states"], america: ["united states", "usa"], american: ["united states", "usa"],
    holland: ["netherlands"], dutch: ["netherlands"], german: ["germany"], french: ["france"], swiss: ["switzerland"],
    swedish: ["sweden"], turkey: ["turkiye"], korea: ["south korea"], chinese: ["china"], japanese: ["japan"],
    masters: ["master"], msc: ["master"], ma: ["master"], mba: ["master", "business"], postgraduate: ["master", "phd"],
    bachelors: ["bachelor"], undergraduate: ["bachelor"], undergrad: ["bachelor"], bsc: ["bachelor"],
    doctorate: ["phd"], doctoral: ["phd"], postdoc: ["phd"],
    nursing: ["medicine"], nurse: ["nursing", "medicine"], medical: ["medicine"], health: ["medicine"],
    cs: ["computer"], computing: ["computer"], economics: ["business"], finance: ["business"],
    free: ["tuition free", "waiver", "full scholarship"], fee: ["waiver"], fees: ["fee", "waiver"] };
  // "scholarships for ghanaians" is about who can apply, so a nationality word applies the nationality filter instead
  var SEARCH_NAT = { ghanaian: "Ghana", nigerian: "Nigeria", kenyan: "Kenya", ugandan: "Uganda", tanzanian: "Tanzania",
    rwandan: "Rwanda", ethiopian: "Ethiopia", cameroonian: "Cameroon", zambian: "Zambia", zimbabwean: "Zimbabwe",
    malawian: "Malawi", egyptian: "Egypt", moroccan: "Morocco", algerian: "Algeria", tunisian: "Tunisia", sudanese: "Sudan",
    somali: "Somalia", senegalese: "Senegal", ivorian: "Côte d'Ivoire", liberian: "Liberia", gambian: "Gambia",
    "sierra leonean": "Sierra Leone", "south african": "South Africa", botswanan: "Botswana", motswana: "Botswana",
    namibian: "Namibia", mozambican: "Mozambique", angolan: "Angola", togolese: "Togo", beninese: "Benin",
    burkinabe: "Burkina Faso", malian: "Mali", indian: "India", pakistani: "Pakistan", bangladeshi: "Bangladesh",
    nepali: "Nepal", nepalese: "Nepal", "sri lankan": "Sri Lanka", indonesian: "Indonesia", filipino: "Philippines",
    vietnamese: "Vietnam", iranian: "Iran", iraqi: "Iraq", syrian: "Syria", jordanian: "Jordan", lebanese: "Lebanon",
    yemeni: "Yemen", afghan: "Afghanistan", burmese: "Myanmar", cambodian: "Cambodia", brazilian: "Brazil",
    mexican: "Mexico", colombian: "Colombia", peruvian: "Peru", chilean: "Chile", argentinian: "Argentina",
    argentine: "Argentina", haitian: "Haiti", jamaican: "Jamaica", ukrainian: "Ukraine" };
  function searchNorm(t) {  // " word word ": lower case, no accents, words only
    return " " + String(t || "").toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "").replace(/[^a-z0-9]+/g, " ").trim() + " ";
  }
  function searchTerms(q) {  // all: the words that count; hard: the ones a result must match; soft: generic words that only rank;
    var text = searchNorm(q), nat = "";  // nat: a nationality named in the search ("ghanaians")
    Object.keys(SEARCH_NAT).forEach(function (k) {
      var m = text.match(new RegExp(" " + k + "s? "));
      if (m && !nat) { nat = SEARCH_NAT[k]; text = text.replace(m[0], " "); }
    });
    var words = text.split(" ").filter(function (w) { return w && SEARCH_STOP.indexOf(" " + w + " ") === -1; });
    return { all: words, nat: nat,
             hard: words.filter(function (w) { return SEARCH_SOFT.indexOf(" " + w + " ") === -1; }),
             soft: words.filter(function (w) { return SEARCH_SOFT.indexOf(" " + w + " ") !== -1; }) };
  }
  function termHits(hay, w) {  // hay is searchNorm() text; a word matches the start of a word, so "usa" never matches "Busan"
    var forms = [w].concat(SEARCH_SYN[w] || []);
    if (w.length > 4 && /ies$/.test(w)) forms.push(w.slice(0, -3) + "y");
    else if (w.length > 3 && /s$/.test(w)) forms.push(w.slice(0, -1));
    return forms.some(function (f) { return hay.indexOf(" " + f + (f.length <= 2 ? " " : "")) !== -1; });
  }
  function routeScore(hay, terms, home) {  // -1: not a match; otherwise a rank: higher is a better match
    if (!terms.all.length) return 0;
    if (terms.hard.length && !terms.hard.every(function (w) { return termHits(hay, w); })) return -1;
    var soft = terms.soft.filter(function (w) { return termHits(hay, w); }).length;
    // generic words alone: a route needs at least two of them ("free application fee"), or the one if only one was typed
    if (!terms.hard.length && soft < Math.min(2, terms.soft.length)) return -1;
    var direct = terms.hard.filter(function (w) { return hay.indexOf(" " + w) !== -1; }).length;  // the word itself, not a synonym
    var local = home ? terms.hard.filter(function (w) { return termHits(home, w); }).length : 0;  // the route's own country
    return soft + direct + 2 * local;
  }
  function pageScore(hay, terms) {  // guides and lists: how many of the words they cover
    return terms.all.filter(function (w) { return termHits(hay, w); }).length;
  }
  /* search-end */
  var PREMIUM_ENABLED = !!(PREMIUM.gumroadProductId && PREMIUM.purchaseUrl);
  var LIC_KEY = "scholar-departures:license";

  var TYPE_COLORS = {
    "Tuition-Free": "#7FD1AE",
    "Full Scholarship": "#B3A1E8",
    "Need-Based Aid": "#7EB8E8",
    "Merit": "#E3C892",
    "Low Tuition": "#6FC7C0",
    "Fee Waiver": "#E8919E",
    "Tuition Waiver": "#EDA56F"
  };
  var REGIONS = ["Europe", "USA", "Canada", "Asia", "Africa", "Oceania", "Global"];
  var LEVELS = ["Bachelor's", "Master's", "PhD"];
  var TYPES = Object.keys(TYPE_COLORS);
  // who pays: the link words the home page uses (?kind=Universities), and what the pane calls them
  var KINDS = { Universities: "school", Programmes: "program" };
  var MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
                "September", "October", "November", "December"];
  var MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"];
  var WD = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"];
  var FIELDS = ["Engineering & Tech", "Computer Science", "Natural Sciences", "Medicine & Health",
                "Business & Economics", "Social Sciences & Law", "Arts & Humanities", "Agriculture & Environment"];
  // each field's guide page, at subjects/<slug>/ (content/subjects/<slug>.html)
  var FIELD_PAGE = {
    "Engineering & Tech": "engineering-technology", "Computer Science": "computer-science", "Natural Sciences": "natural-sciences",
    "Medicine & Health": "medicine-health", "Business & Economics": "business-economics", "Social Sciences & Law": "social-sciences-law",
    "Arts & Humanities": "arts-humanities", "Agriculture & Environment": "agriculture-environment"
  };

  /* Who can apply: each route's "open" holds positions in this list (build.py writes both from data/eligibility.json) */
  var COUNTRIES = window.SCHOLAR_COUNTRIES || [];
  var NAT_KEY = "scholar-departures:nationality";
  function openFor(s, nat) {
    var o = s.open;
    if (nat < 0 || !o) return nat < 0 ? "yes" : "check";
    if (o.x) return o.x.indexOf(nat) === -1 ? "yes" : "no";
    if (o.o) return o.o.indexOf(nat) === -1 ? "no" : "yes";
    return "check";
  }

  /* ============ data + status ============ */
  var now = new Date();
  var t0 = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  // only confirmed dates count: each carries its year, and a date that has passed is never moved to next year
  function computeStatus(deadlines) {
    var ahead = [];
    (deadlines || []).forEach(function (dl) {
      if (!dl.y) return;
      var d = new Date(dl.y, dl.m - 1, dl.d);
      if (d >= t0) ahead.push({ date: d, label: dl["for"] });
    });
    if (!ahead.length) return { daysUntil: 9999, status: "closed", nextDate: null };
    ahead.sort(function (a, b) { return a.date - b.date; });
    var next = ahead[0].date, then = ahead[1];
    var days = Math.round((next - t0) / 86400000);
    return { daysUntil: days, status: days <= HORIZON_DAYS ? "approaching" : "closed", nextDate: next,
             round: ahead[0].label, thenRound: then && then.label, thenDate: then && then.date };
  }
  var enriched = SCHOOLS.map(function (s) {
    var x = Object.assign({}, s, s.rolling
      ? { daysUntil: 9999, status: "rolling", nextDate: null }
      : computeStatus(s.deadlines));
    x._mk = x.nextDate ? x.nextDate.getFullYear() + "-" + pad2(x.nextDate.getMonth() + 1) : "none";
    x.opensDate = s.opens ? new Date(s.opens.y, s.opens.m - 1, s.opens.d) : null;
    // dated routes by date, then the ones open year-round, then "varies", then the ones not yet announced
    x._order = x.nextDate ? x.daysUntil : 10000 + (x.status === "rolling" ? 0 : s.varies ? 1 : 2);
    return x;
  });

  /* ============ state ============ */
  // each pane group holds the boxes ticked in it: a route needs one of them in every group that has any
  var state = {
    q: "", level: new Set(), type: new Set(), region: new Set(), kind: new Set(), field: new Set(), month: "",
    savedOnly: false, saved: loadSaved(), page: 1, nat: loadNat()
  };
  var lastToggled = null;
  var lastFilterKey = "";

  function loadSaved() {
    try {
      var raw = localStorage.getItem(STORAGE_KEY);
      var arr = raw ? JSON.parse(raw) : [];
      return new Set(Array.isArray(arr) ? arr : []);
    } catch (e) { return new Set(); }
  }
  function persistSaved() {
    try { localStorage.setItem(STORAGE_KEY, JSON.stringify(Array.from(state.saved))); } catch (e) {}
  }
  // your nationality is remembered on this device, like your shortlist; it is never sent anywhere
  function loadNat() {
    try { return COUNTRIES.indexOf(localStorage.getItem(NAT_KEY) || ""); } catch (e) { return -1; }
  }
  function persistNat() {
    try {
      if (state.nat < 0) localStorage.removeItem(NAT_KEY); else localStorage.setItem(NAT_KEY, COUNTRIES[state.nat]);
    } catch (e) {}
  }

  /* ============ helpers ============ */
  function esc(str) {
    return String(str == null ? "" : str).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  /* Only https links may reach an href: the data file is updated by a bot. */
  function safeUrl(u) {
    return /^https:\/\/[^\s"'<>]+$/i.test(String(u || "")) ? String(u) : "#";
  }
  /* Which slice of a list a page shows; an out-of-range page is pulled back in. */
  function paginate(total, page, perPage) {
    var pages = Math.max(1, Math.ceil(total / perPage));
    var p = Math.min(Math.max(1, page | 0), pages);
    var start = (p - 1) * perPage;
    return { page: p, pages: pages, start: start, end: Math.min(start + perPage, total) };
  }
  /* "7–12", or just "13" when a page holds one item, or "0" when nothing matches. */
  function rangeText(pg) {
    if (pg.end === 0) return "0";
    return pg.end - pg.start === 1 ? String(pg.end) : (pg.start + 1) + "–" + pg.end;
  }
  /* Page buttons to draw: first, last and the current page's neighbours, with
     "gap" where pages are skipped (a single skipped page is shown instead). */
  function pageList(page, pages) {
    var want = [1, page - 1, page, page + 1, pages].filter(function (n, i, a) {
      return n >= 1 && n <= pages && a.indexOf(n) === i;
    }).sort(function (a, b) { return a - b; });
    var out = [];
    want.forEach(function (n, i) {
      var prev = want[i - 1];
      if (i && n - prev === 2) out.push(n - 1);
      else if (i && n - prev > 2) out.push("gap");
      out.push(n);
    });
    return out;
  }
  function fmtDate(d, withYear) {
    var opts = { month: "short", day: "numeric" };
    if (withYear) opts.year = "numeric";
    return d.toLocaleDateString("en-US", opts);
  }


  var I = {
    cal: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/></svg>',
    cap: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 10v6M2 10l10-5 10 5-10 5z"/><path d="M6 12v5c3 3 9 3 12 0v-5"/></svg>',
    check: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"/></svg>',
    ext: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/></svg>',
    bm: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m19 21-7-4-7 4V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v16z"/></svg>',
    bmFill: '<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="m19 21-7-4-7 4V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v16z"/></svg>',
    lock: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>',
    zap: '<svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor"><path d="M13 2 3 14h7l-1 8 11-13h-8l1-7z"/></svg>',
    calplus: '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18M12 14v4M10 16h4"/></svg>',
    cols: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><path d="M12 3v18"/></svg>',
    x: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18M6 6l12 12"/></svg>',
    calBig: '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" role="img" aria-label="No fixed date"><rect x="3" y="5" width="18" height="16" rx="2"/><path d="M16 3v4M8 3v4M3 11h18"/></svg>',
    xs: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>'
  };

  /* ============ filter pane ============ */
  // The schools directory keeps its dropdowns, each as wide as the label it shows (a plain select takes the width of
  // its longest option, so "All subjects" would fill a phone's row).
  var fitCtx = document.createElement("canvas").getContext("2d");
  function fitSelect(el) {
    var opt = el.options[el.selectedIndex];
    if (!opt || !fitCtx) return;
    var cs = getComputedStyle(el);
    fitCtx.font = cs.fontWeight + " " + cs.fontSize + " " + cs.fontFamily;
    el.style.width = Math.ceil(fitCtx.measureText(opt.textContent).width + parseFloat(cs.paddingLeft) +
                               parseFloat(cs.paddingRight) + 2) + "px";
  }
  window.addEventListener("resize", function () { document.querySelectorAll(".fsel").forEach(fitSelect); });

  function kindOf(s) { return s.kind === "program" ? "program" : "school"; }
  var FACETS = [
    { key: "level", box: "fLevel", opts: LEVELS.map(function (v) { return [v, v]; }),
      has: function (s, v) { return (s.levels || []).indexOf(v) !== -1; } },
    { key: "type", box: "fType", dot: true, opts: TYPES.map(function (v) { return [v, v]; }),
      has: function (s, v) { return (s.types || []).indexOf(v) !== -1; } },
    { key: "region", box: "fRegion", opts: REGIONS.map(function (v) { return [v, v]; }),
      has: function (s, v) { return s.region === v; } },
    { key: "kind", box: "fKind", opts: [["school", "Universities"], ["program", "Organisations"]],
      has: function (s, v) { return kindOf(s) === v; } },
    { key: "field", box: "fField", opts: FIELDS.map(function (v) { return [v, v]; }),
      has: function (s, v) { return (s.fields || []).indexOf(v) !== -1; } }
  ];
  // the boxes are drawn once; each render only moves the ticks and the counts, so focus stays where it was
  FACETS.forEach(function (f) {
    var box = document.getElementById(f.box);
    f.inputs = {}; f.nums = {}; f.rows = {};
    f.opts.forEach(function (o) {
      var row = document.createElement("label");
      row.className = "fopt";
      var input = document.createElement("input");
      input.type = "checkbox"; input.value = o[0];
      input.addEventListener("change", function () {
        if (input.checked) state[f.key].add(o[0]); else state[f.key].delete(o[0]);
        render();
      });
      row.appendChild(input);
      if (f.dot) {
        var dot = document.createElement("span");
        dot.className = "fdot"; dot.setAttribute("aria-hidden", "true");
        dot.style.setProperty("--tc", TYPE_COLORS[o[0]]);
        row.appendChild(dot);
      }
      var name = document.createElement("span");
      name.className = "fname"; name.textContent = o[1];
      var num = document.createElement("span");
      num.className = "fnum";
      row.appendChild(name); row.appendChild(num);
      box.appendChild(row);
      f.inputs[o[0]] = input; f.nums[o[0]] = num; f.rows[o[0]] = row;
    });
  });
  function facetLabel(f, v) {
    for (var i = 0; i < f.opts.length; i++) if (f.opts[i][0] === v) return f.opts[i][1];
    return v;
  }
  // passes every ticked group except `skip` ("month" leaves out the month chips)
  function facetOk(s, skip) {
    for (var i = 0; i < FACETS.length; i++) {
      var f = FACETS[i], sel = state[f.key];
      if (f.key === skip || !sel.size) continue;
      var hit = false;
      sel.forEach(function (v) { if (!hit && f.has(s, v)) hit = true; });
      if (!hit) return false;
    }
    return skip === "month" || !state.month || s._mk === state.month;
  }

  /* months with a deadline, soonest first, then the routes with no fixed date */
  function monthTitle(k) { return k === "none" ? "No fixed date" : MONTHS[+k.slice(5) - 1] + " " + k.slice(0, 4); }
  function monthShort(k) { return k === "none" ? "No fixed date" : MONTHS[+k.slice(5) - 1].slice(0, 3) + " " + k.slice(0, 4); }
  var monthKeys = [];
  enriched.forEach(function (s) { if (monthKeys.indexOf(s._mk) === -1) monthKeys.push(s._mk); });
  monthKeys.sort(function (a, b) { return a === "none" ? 1 : b === "none" ? -1 : a < b ? -1 : 1; });
  var monthBox = document.getElementById("months");
  monthBox.innerHTML = "";  // the build drew them for the first paint; these ones count your filters
  var monthBtns = [""].concat(monthKeys).map(function (k) {
    var b = document.createElement("button");
    b.type = "button"; b.className = "mchip";
    var label = document.createElement("span");
    label.textContent = k ? monthShort(k) : "All months";
    var num = document.createElement("span");
    num.className = "mnum";
    b.appendChild(label); b.appendChild(num);
    b.addEventListener("click", function () {
      state.month = state.month === k ? "" : k;
      render();
      if (PHONE_MQ.matches) b.scrollIntoView({ block: "nearest", inline: "center", behavior: RM ? "auto" : "smooth" });
    });
    monthBox.appendChild(b);
    return { k: k, el: b, num: num };
  });

  var natSel = document.getElementById("natSel");
  COUNTRIES.forEach(function (c, i) { var o = document.createElement("option"); o.value = String(i); o.textContent = c; natSel.appendChild(o); });
  natSel.value = state.nat < 0 ? "" : String(state.nat);
  natSel.addEventListener("change", function () {
    state.nat = natSel.value === "" ? -1 : Number(natSel.value);
    persistNat(); render();
  });

  document.getElementById("q").addEventListener("input", function (e) { state.q = e.target.value; render(); });
  document.getElementById("savedBtn").addEventListener("click", function () { state.savedOnly = !state.savedOnly; render(); });
  document.getElementById("clearBtn").addEventListener("click", clearAll);

  // on a phone the pane folds under one button, so the list starts near the top
  var pane = document.getElementById("pane"), paneToggle = document.getElementById("paneToggle");
  function setPane(open) {
    pane.classList.toggle("open", open);
    paneToggle.setAttribute("aria-expanded", String(open));
  }
  paneToggle.addEventListener("click", function () { setPane(!pane.classList.contains("open")); });
  document.getElementById("paneDone").addEventListener("click", function () {
    setPane(false);
    document.getElementById("months").scrollIntoView({ behavior: RM ? "auto" : "smooth", block: "start" });
  });

  function clearAll() {
    state.q = ""; state.month = ""; state.savedOnly = false;
    FACETS.forEach(function (f) { state[f.key].clear(); });
    document.getElementById("q").value = "";
    render();
  }

  /* ============ list items ============ */
  // the flag's two letters ("DE"), which every screen can show
  function isoCode(flag) {
    var n = Array.from(String(flag || "")).map(function (c) { return c.codePointAt(0) - 0x1F1E6; });
    return n.length === 2 && n.every(function (x) { return x >= 0 && x < 26; }) ? String.fromCharCode(65 + n[0], 65 + n[1]) : "";
  }
  function statusOf(s) {
    if (s.nextDate) {
      var n = s.daysUntil;
      return [n === 0 ? "Closes today" : n === 1 ? "Closes tomorrow" : "Closes in " + (s.approx ? "about " : "") + n + " days",
              n <= 7 ? "soon" : n <= 30 ? "near" : "far"];
    }
    if (s.status === "rolling") return ["Open year-round", "far"];
    if (s.varies) return ["Deadline varies", "none"];
    return ["Next call not yet announced", "none"];
  }
  // a date closes one round, not the school: which round it is, and the next one after it
  function roundNote(s) {
    var parts = [];
    if (s.opensDate && s.opensDate > t0) parts.push("Opens " + fmtDate(s.opensDate));
    if (s.round) {
      var first = s.round.charAt(0).toUpperCase() + s.round.substring(1);
      parts.push(s.thenDate ? first + " · then " + (s.thenRound ? s.thenRound + " " : "") + fmtDate(s.thenDate) : first);
    }
    return parts.join(" · ");
  }
  function itemHTML(s) {
    var isSaved = state.saved.has(s.name);
    var pop = lastToggled === s.name ? " pop" : "";
    var d = s.nextDate, st = statusOf(s), note = roundNote(s), code = isoCode(s.flag);
    var href = esc(ROOT) + 'routes/' + esc(s.slug) + '/';
    var check = state.nat >= 0 && openFor(s, state.nat) === "check"
      ? '<span class="natcheck" title="' + esc((s.open && s.open.c) || "Confirm your country on the scholarship page") + '">Check your country</span>' : "";
    var tile = d
      ? '<div class="tile"><span class="t-mon">' + MON[d.getMonth()] + '</span><span class="t-day">' + d.getDate() +
        '</span><span class="t-wd">' + WD[d.getDay()] + "</span></div>"
      : '<div class="tile none">' + I.calBig + "</div>";
    var levels = (s.levels || []).join(", ");
    return '<article class="item' + (isSaved ? " saved" : "") + '">' + tile +
      '<div class="ibody"><h3><a class="iname" href="' + href + '">' + esc(s.name) + "</a></h3>" +
      '<p class="imeta">' + (code ? '<span class="icode">' + code + "</span>" : "") + esc(s.country) +
        (levels ? " · " + esc(levels) : "") + check + "</p>" +
      '<p class="ifund">' + esc(s.funding) + "</p>" +
      '<div class="itypes">' + (s.types || []).map(function (t) {
        return '<span class="ity" style="--tc:' + (TYPE_COLORS[t] || "var(--faint)") + '">' + esc(t) + "</span>";
      }).join("") + "</div></div>" +
      '<div class="iside"><span class="ist ' + st[1] + '">' + st[0] + "</span>" +
        (note ? '<span class="round">' + esc(note) + "</span>" : "") +
        '<div class="iact"><button type="button" class="bookmark' + (isSaved ? " saved" : "") + pop + '" data-save="' + esc(s.name) +
          '" aria-pressed="' + isSaved + '" aria-label="' + (isSaved ? "Remove " : "Save ") + esc(s.name) + '">' + (isSaved ? I.bmFill : I.bm) + "</button>" +
        '<a class="iview" href="' + href + '" aria-label="View ' + esc(s.name) + '">View</a></div></div></article>';
  }

  /* ============ render ============ */
  function routeHay(s) {
    return s._hay || (s._hay = searchNorm([s.name, s.country, s.region, s.funding, (s.types || []).join(" "), (s.levels || []).join(" "),
      (s.fields || []).join(" "), s.kind === "program" ? "programme scholarship award" : "university school institution",
      DIR_ALIASES[s.country] || ""].join(" ")));
  }
  function routeHome(s) {  // the route's country, so "germany" ranks German routes above ones that only mention Germany
    return s._home || (s._home = searchNorm(s.country + " " + (DIR_ALIASES[s.country] || "")));
  }
  var SEARCH_PAGES = (CONFIG.pages || []).map(function (p) {
    return { t: p.t, d: p.d, u: p.u, hay: searchNorm(p.t + " " + p.d + " " + (p.k || "")), title: searchNorm(p.t),
             country: p.u.indexOf("countries/") === 0 ? searchNorm(p.k) : "" };
  });
  function pageHitList(terms) {  // guides and lists that cover the search, best first
    // "scholarships for ghanaians" is about the routes open to Ghanaians, not a topic a guide answers
    if (!terms.all.length || (terms.nat && !terms.hard.length)) return [];
    return SEARCH_PAGES.map(function (p, i) {
      var covered = pageScore(p.hay, terms);
      var hardCovered = terms.hard.filter(function (w) { return termHits(p.hay, w); }).length;
      var inTitle = terms.all.filter(function (w) { return p.title.indexOf(" " + w) !== -1; }).length;  // the words as typed
      // a country guide only ranks high when the search names that country
      var offTopic = p.country && !terms.hard.some(function (w) { return termHits(p.country, w); }) ? 2 : 0;
      return { p: p, i: i, ok: terms.hard.length ? hardCovered === terms.hard.length : covered >= Math.min(2, terms.soft.length),
               rank: covered + inTitle - offTopic };
    }).filter(function (h) { return h.ok; })
      .sort(function (a, b) { return b.rank - a.rank || a.i - b.i; }).slice(0, 3);
  }
  function renderPageHits(terms) {
    var box = document.getElementById("pageHits");
    if (!box) return 0;
    var hits = pageHitList(terms);
    box.hidden = !hits.length;
    box.innerHTML = hits.length ? '<p class="page-hits-head">Guides and lists</p><div class="page-hits-list">' +
      hits.map(function (h) {
        return '<a class="page-hit" href="' + esc(ROOT + h.p.u) + '"><b>' + esc(h.p.t) + "</b><span>" + esc(h.p.d) + "</span></a>";
      }).join("") + "</div>" : "";
    return hits.length;
  }

  function render() {
    var terms = searchTerms(state.q);
    var scores = {};
    var pageHits = renderPageHits(terms);
    // a nationality typed in the search ("for ghanaians") filters like the nationality menu, unless one is already chosen
    var natQ = state.nat < 0 && terms.nat ? COUNTRIES.indexOf(terms.nat) : -1;
    var base = enriched.filter(function (s) {
      if (terms.all.length) {
        var score = routeScore(routeHay(s), terms, routeHome(s));
        if (score < 0) return false;
        scores[s.slug] = score;
      }
      if (natQ >= 0 && openFor(s, natQ) === "no") return false;
      if (state.savedOnly && !state.saved.has(s.name)) return false;
      return openFor(s, state.nat) !== "no";
    });

    // each box counts what you would see if you ticked it, with everything else kept
    FACETS.forEach(function (f) {
      var pool = base.filter(function (s) { return facetOk(s, f.key); });
      f.opts.forEach(function (o) {
        var n = pool.filter(function (s) { return f.has(s, o[0]); }).length, on = state[f.key].has(o[0]);
        f.inputs[o[0]].checked = on;
        f.nums[o[0]].textContent = n;
        f.rows[o[0]].classList.toggle("zero", !n && !on);
      });
    });
    var inMonths = base.filter(function (s) { return facetOk(s, "month"); });
    monthBtns.forEach(function (m) {
      var n = m.k ? inMonths.filter(function (s) { return s._mk === m.k; }).length : inMonths.length, on = state.month === m.k;
      m.el.setAttribute("aria-pressed", String(on));
      m.el.disabled = !n && !on;
      m.num.textContent = n;
    });

    var out = inMonths.filter(function (s) { return !state.month || s._mk === state.month; })
      .map(function (s, i) { return [s, i]; })
      .sort(function (a, b) {  // a search ranks best matches first; otherwise the soonest deadline comes first
        var x = a[0], y = b[0];
        return (terms.all.length ? (scores[y.slug] || 0) - (scores[x.slug] || 0) : 0) || x._order - y._order || a[1] - b[1];
      })
      .map(function (p) { return p[0]; });

    var active = [];
    FACETS.forEach(function (f) {
      state[f.key].forEach(function (v) { active.push({ label: facetLabel(f, v), drop: function () { state[f.key].delete(v); } }); });
    });
    if (state.month) active.push({ label: monthShort(state.month), drop: function () { state.month = ""; } });
    var hasFilters = !!(state.q.trim() || active.length || state.savedOnly);

    // a new filter starts again at page 1; saving or unsaving a route keeps your page
    var filterKey = [state.q.trim().toLowerCase(), state.month, state.savedOnly, state.nat].concat(FACETS.map(function (f) {
      return Array.from(state[f.key]).sort().join(",");
    })).join("|");
    if (filterKey !== lastFilterKey) { state.page = 1; lastFilterKey = filterKey; }
    var pg = paginate(out.length, state.page, hasFilters ? PER_PAGE_FILTERED : PER_PAGE_ALL);
    state.page = pg.page;
    var shown = out.slice(pg.start, pg.end);

    var grid = document.getElementById("grid");
    if (!out.length) {
      var msg = state.savedOnly && state.saved.size === 0 ? "Nothing saved yet"
        : pageHits ? "No scholarships match all these words" : "No scholarships match these filters";
      grid.innerHTML = '<div class="empty"><p>' + msg + '</p><button type="button" id="emptyClear">Clear all filters</button></div>';
      document.getElementById("emptyClear").addEventListener("click", clearAll);
    } else {
      // grouped by the month each deadline falls in; a search lists best matches first, so it has no months
      var grouped = !terms.all.length, perMonth = {}, html = "", cur = null;
      out.forEach(function (s) { perMonth[s._mk] = (perMonth[s._mk] || 0) + 1; });
      shown.forEach(function (s) {
        if (grouped && s._mk !== cur) {
          if (cur !== null) html += "</section>";
          cur = s._mk;
          html += '<section class="mgroup"><div class="mg-head"><h2>' + monthTitle(cur) + "</h2><span>" + perMonth[cur] +
            (perMonth[cur] === 1 ? " scholarship" : " scholarships") + "</span></div>";
        }
        html += itemHTML(s);
      });
      grid.innerHTML = html + (cur !== null ? "</section>" : "");
    }
    renderPager(document.getElementById("gridPager"), pg, function (p) {
      state.page = p;
      render();
      afterPageTurn("gridPager", document.getElementById("months"));
    });
    lastToggled = null;

    var n = out.length, word = n === 1 ? " scholarship" : " scholarships";
    document.getElementById("paneDone").textContent = n ? "Show " + n + word : "No matches";
    document.getElementById("count").innerHTML = !n ? "No matching scholarships"
      : "<b>" + n + "</b>" + word + (natQ >= 0 ? " open to citizens of " + esc(COUNTRIES[natQ]) : state.nat >= 0 ? " open to you" : "");
    var chips = document.getElementById("chips");
    chips.innerHTML = "";
    if (state.q.trim()) active.unshift({ label: "“" + state.q.trim() + "”", drop: function () {
      state.q = ""; document.getElementById("q").value = "";
    } });
    active.forEach(function (a) {
      var b = document.createElement("button");
      b.type = "button"; b.className = "fchip";
      b.setAttribute("aria-label", "Remove filter " + a.label);
      b.innerHTML = "<span>" + esc(a.label) + "</span>" + I.xs;
      b.addEventListener("click", function () { a.drop(); render(); });
      chips.appendChild(b);
    });
    var ticked = active.length - (state.q.trim() ? 1 : 0);
    document.getElementById("fCount").textContent = ticked ? "(" + ticked + ")" : "";
    document.getElementById("fCountPhone").textContent = ticked ? "(" + ticked + ")" : "";
    document.getElementById("clearBtn").hidden = !hasFilters;

    var fields = Array.from(state.field), guide = document.getElementById("fieldGuide");
    var guidePage = fields.length === 1 && FIELD_PAGE[fields[0]];
    guide.hidden = !guidePage;
    if (guidePage) {
      guide.href = ROOT + "subjects/" + guidePage + "/";
      guide.textContent = "Read our guide to funding in " + fields[0] + " →";
    }
    var sb = document.getElementById("savedBtn");
    sb.classList.toggle("active", state.savedOnly);
    sb.setAttribute("aria-pressed", String(state.savedOnly));
    document.getElementById("savedLabel").textContent = "Saved" + (state.saved.size ? " (" + state.saved.size + ")" : "");
  }

  /* ============ pager ============ */
  function renderPager(el, pg, onGo) {
    if (!el) return;
    if (pg.pages <= 1) { el.innerHTML = ""; el.hidden = true; return; }
    el.hidden = false;
    var html = '<button type="button" class="pg-step" data-go="' + (pg.page - 1) + '"' + (pg.page === 1 ? " disabled" : "") +
      ' aria-label="Previous page">\u2039<span class="pg-word"> Prev</span></button>';
    pageList(pg.page, pg.pages).forEach(function (n) {
      html += n === "gap"
        ? '<span class="pg-gap" aria-hidden="true">\u2026</span>'
        : '<button type="button" class="pg-num" data-go="' + n + '"' + (n === pg.page ? ' aria-current="page"' : "") +
          ' aria-label="Page ' + n + '">' + pad2(n) + "</button>";
    });
    html += '<button type="button" class="pg-step" data-go="' + (pg.page + 1) + '"' + (pg.page === pg.pages ? " disabled" : "") +
      ' aria-label="Next page"><span class="pg-word">Next </span>\u203A</button>' +
      '<span class="pg-status">Page ' + pad2(pg.page) + " of " + pad2(pg.pages) + "</span>";
    el.innerHTML = html;
    el.querySelectorAll("[data-go]").forEach(function (b) {
      b.addEventListener("click", function () { onGo(+b.getAttribute("data-go")); });
    });
  }
  /* After a page turn: bring the top of the list into view and keep keyboard focus on the pager. */
  function afterPageTurn(pagerId, anchor) {
    var cur = document.querySelector("#" + pagerId + " [aria-current]");
    if (cur) cur.focus({ preventScroll: true });
    if (anchor) anchor.scrollIntoView({ behavior: RM ? "auto" : "smooth", block: "start" });
  }

  /* ============ schools directory ============ */
  var SLUG_BY_NAME = {};
  SCHOOLS.forEach(function (s) { SLUG_BY_NAME[s.name] = s.slug; });
  // The page carries the schools we curate. The full directory, the same list of about 10,000 universities as the
  // app, loads from app/schools.json once the directory comes near the screen or someone searches it.
  var DIR_REGIONS = ["All", "Africa", "Asia", "Europe", "North America", "South America", "Oceania"];
  var DIR_CONTINENT = { USA: "North America", Canada: "North America" };
  var DIR_ALIASES = { "United States": "usa us america", "United Kingdom": "uk britain great britain england scotland wales",
    "Netherlands": "holland", "Türkiye": "turkey", "Côte d'Ivoire": "ivory coast", "Czechia": "czech republic",
    "South Korea": "korea", "United Arab Emirates": "uae", "Democratic Republic of the Congo": "drc congo" };
  function dirWords(t) {  // " word word ": search matches the start of a word, so "usa" never matches "Busan"
    return " " + t.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/[^a-z0-9]+/g, " ").trim() + " ";
  }
  function dirEntry(s) {  // curated rows and app rows in one shape
    var x = { name: s.name, country: s.country, city: s.city || "", flag: s.flag || "", link: s.link || s.url,
              continent: s.continent || DIR_CONTINENT[s.region] || s.region,
              route: s.route || (s.atlasName && SLUG_BY_NAME[s.atlasName]) || "", offers: s.offers || null,
              page: s.page || s.slug || "" };  // page: the university’s page on DegreeStep
    x.hay = dirWords(x.name + " " + x.country + " " + x.city + " " + (DIR_ALIASES[x.country] || ""));
    return x;
  }
  function sortDir(list) {
    return list.sort(function (a, b) {
      return a.country === b.country ? a.name.localeCompare(b.name) : a.country.localeCompare(b.country);
    });
  }
  var dirSorted = sortDir(DIR.map(dirEntry));
  var dirFull = false, dirLoading = false, dirRetryAt = 0;
  var dirState = { q: "", region: "All", country: "", level: "", field: "", page: 1 };
  var lastDirKey = "";
  var dirRegionSel = document.getElementById("dirRegionSel"), dirCountrySel = document.getElementById("dirCountrySel");
  var dirLevelSel = document.getElementById("dirLevelSel"), dirFieldSel = document.getElementById("dirFieldSel");
  var dirLevels = {}, dirFields = [];  // from app/schools.json: degree levels and subjects of US universities
  function setOptions(el, options, value) {
    el.innerHTML = "";
    options.forEach(function (o) {
      var opt = document.createElement("option");
      opt.value = o[0]; opt.textContent = o[1];
      el.appendChild(opt);
    });
    el.value = options.some(function (o) { return o[0] === value; }) ? value : options[0][0];
    el.classList.toggle("on", el.value !== options[0][0]);
    fitSelect(el);
    return el.value;
  }
  function buildDirSeg() {
    var present = {};
    dirSorted.forEach(function (x) { present[x.continent] = true; });
    dirState.region = setOptions(dirRegionSel, [["All", "All regions"]].concat(DIR_REGIONS.slice(1)
      .filter(function (r) { return present[r]; }).map(function (r) { return [r, r]; })), dirState.region);
    var countries = {};
    dirSorted.forEach(function (x) { if (dirState.region === "All" || x.continent === dirState.region) countries[x.country] = true; });
    dirState.country = setOptions(dirCountrySel, [["", "All countries"]].concat(Object.keys(countries).sort()
      .map(function (c) { return [c, c]; })), dirState.country);
    dirState.level = setOptions(dirLevelSel, [["", "All levels"]].concat(["b", "m", "d"]
      .filter(function (k) { return dirLevels[k]; }).map(function (k) { return [k, dirLevels[k]]; })), dirState.level);
    dirState.field = setOptions(dirFieldSel, [["", "All subjects"]].concat(dirFields
      .map(function (f, i) { return [String(i), f]; })), dirState.field);
  }
  [[dirRegionSel, "region"], [dirCountrySel, "country"], [dirLevelSel, "level"], [dirFieldSel, "field"]].forEach(function (x) {
    x[0].addEventListener("change", function () {
      dirState[x[1]] = x[0].value;
      if (x[1] === "region") dirState.country = "";
      buildDirSeg(); loadFullDir(); renderDir();
    });
    x[0].addEventListener("focus", loadFullDir);
  });
  function loadFullDir() {
    if (dirFull || dirLoading || !window.fetch || Date.now() < dirRetryAt) return;
    dirLoading = true;
    fetch(ROOT + "app/schools.json")
      .then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); })
      .then(function (data) {
        var list = ((data && data.schools) || []).filter(function (s) { return s && s.name && s.country && s.url; });
        if (!list.length) return;
        dirLevels = data.levels || {};
        dirFields = data.fields || [];
        dirSorted = sortDir(list.map(dirEntry));
        dirFull = true;
        buildDirSeg();
      })
      .catch(function () { dirRetryAt = Date.now() + 15000; })  // keep the curated list; try again later
      .then(function () { dirLoading = false; renderDir(); });
  }
  (function buildDirControls() {
    buildDirSeg();
    var q = document.getElementById("dirQ");
    q.addEventListener("input", function (e) { dirState.q = e.target.value; loadFullDir(); renderDir(); });
    q.addEventListener("focus", loadFullDir);
    if ("IntersectionObserver" in window) {
      var near = new IntersectionObserver(function (entries) {
        if (entries.some(function (x) { return x.isIntersecting; })) { near.disconnect(); loadFullDir(); }
      }, { rootMargin: "600px 0px" });
      near.observe(document.getElementById("directory"));
    } else loadFullDir();
  })();
  function dirRowHTML(s, i) {  // the row opens the university's page on DegreeStep; its website is linked from there
    var chip = s.route ? '<a class="dchip" href="' + esc(ROOT) + 'routes/' + esc(s.route) + '/" title="Open this school\u2019s funded route">Funded</a>' : "";
    var href = s.page ? esc(ROOT) + "school/?s=" + encodeURIComponent(s.page) : esc(safeUrl(s.link));
    return '<div class="dir-row" style="--d:' + (i % 14) * 25 + 'ms">' +
      '<a class="dname" href="' + href + '">' + esc(s.flag) + " " + esc(s.name) + "</a>" +
      '<span class="dloc">' + (s.city ? esc(s.city) + " \u00B7 " : "") + esc(s.country) +
        (s.offers ? " \u00B7 " + ["b", "m", "d"].filter(function (k) { return s.offers[k]; })
          .map(function (k) { return dirLevels[k]; }).join(", ") : "") + "</span>" +
      '<span class="dact">' + chip + '<span class="dgo" aria-hidden="true">\u2192</span></span></div>';
  }
  function renderDir() {
    var needle = dirState.q.trim().toLowerCase();
    var terms = searchTerms(needle);
    // generic words alone ("free application fee") name no university: ask for a name, city or country instead
    var genericOnly = terms.all.length > 0 && !terms.hard.length;
    var out = genericOnly ? [] : dirSorted.filter(function (s) {
      if (dirState.region !== "All" && s.continent !== dirState.region) return false;
      if (dirState.country && s.country !== dirState.country) return false;
      if (dirState.level || dirState.field) {
        if (!s.offers) return false;
        var f = dirState.field === "" ? -1 : Number(dirState.field);
        var lvls = dirState.level ? [dirState.level] : ["b", "m", "d"];
        if (!lvls.some(function (k) { return s.offers[k] && (f < 0 || s.offers[k].indexOf(f) !== -1); })) return false;
      }
      return terms.hard.every(function (w) { return termHits(s.hay, w); });
    });
    var dirKey = [dirState.region, dirState.country, dirState.level, dirState.field, needle].join("|");
    document.getElementById("dirNote").hidden = !(dirState.level || dirState.field);
    if (dirKey !== lastDirKey) { dirState.page = 1; lastDirKey = dirKey; }
    var pg = paginate(out.length, dirState.page, PER_PAGE_DIR);
    dirState.page = pg.page;
    var list = document.getElementById("dirList");
    list.innerHTML = out.length
      ? out.slice(pg.start, pg.end).map(dirRowHTML).join("")
      : '<div class="dir-empty">' + (genericOnly ? "Type a university, city or country to search the directory, like “Japan” or “Harvard”."
        : dirLoading && !dirFull ? "Loading every university…"
        : "No universities match. Try a country name like “Japan”.") + "</div>";
    var range = rangeText(pg);
    document.getElementById("dirCount").textContent = !out.length ? (genericOnly || (dirLoading && !dirFull) ? "" : "No matching universities")
      : (needle || dirState.region !== "All" || dirState.country || dirState.level || dirState.field) ? range + " of " + out.length.toLocaleString("en-US") + " matching"
      : range + " of " + dirSorted.length.toLocaleString("en-US") + " universities";
    renderPager(document.getElementById("dirPager"), pg, function (p) {
      dirState.page = p;
      renderDir();
      afterPageTurn("dirPager", document.querySelector("#directory .dir-head"));
    });
  }

  /* ============ premium: license ============ */
  var prem = { licensed: false };
  function premiumOn() { return !PREMIUM_ENABLED || prem.licensed; }

  function toast(msg) {
    var t = document.getElementById("toast");
    t.textContent = msg;
    t.classList.add("show");
    clearTimeout(toast._h);
    toast._h = setTimeout(function () { t.classList.remove("show"); }, 2600);
  }

  /* ----- modal plumbing ----- */
  var modalBack = document.getElementById("modalBack");
  var modalBox = document.getElementById("modalBox");
  function openModal(html) {
    modalBox.innerHTML = html;
    modalBack.classList.add("open");
    modalBack.removeAttribute("hidden");
    var c = modalBox.querySelector(".mclose");
    if (c) c.addEventListener("click", closeModal);
  }
  function closeModal() { modalBack.classList.remove("open"); }
  modalBack.addEventListener("click", function (e) { if (e.target === modalBack) closeModal(); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") closeModal(); });
  function mhead(title) {
    return '<div class="mhead"><div class="mtitle">' + title + '</div><button class="mclose" aria-label="Close">' + I.x + "</button></div>";
  }

  /* ----- license verification (Gumroad) ----- */
  function applyPremiumUI() {
    document.body.classList.toggle("premium", premiumOn());
    var cmp = document.getElementById("btnCompare");
    var cal = document.getElementById("btnCalendar");
    var lockHtml = premiumOn() ? "" : I.lock + " ";
    cmp.innerHTML = lockHtml + I.cols + ' <span class="btxt">Compare</span>';
    cal.innerHTML = lockHtml + I.calplus + ' <span class="btxt">Calendar</span>';
  }
  function unlockModal(prefillMsg) {
    openModal(
      mhead("DegreeStep Premium") +
      '<p class="msub">One license, three power tools for serious applicants:</p>' +
      '<div class="featlist">' +
      '<div>' + I.calplus + '<span><b>Calendar sync</b>: every saved deadline as a calendar file with 30 / 14 / 7 / 1-day reminder alarms built in. One tap into Google Calendar or your phone.</span></div>' +
      '<div>' + I.cols + '<span><b>Compare mode</b>: your saved routes side by side: funding, levels, status and days left in one table.</span></div>' +
      '<div>' + I.zap + '<span><b>Application timelines</b>: a week-by-week plan generated backwards from any deadline, exportable to your calendar as scheduled tasks.</span></div>' +
      "</div>" +
      '<div class="licrow"><input id="licInput" type="text" placeholder="Paste your license key" autocomplete="off" maxlength="80" /><button class="btn-brass" id="licGo">Unlock</button></div>' +
      '<div class="licstatus" id="licStatus">' + esc(prefillMsg || "") + "</div>" +
      '<p class="getkey">No key yet? <a href="' + esc(safeUrl(PREMIUM.purchaseUrl)) + '" target="_blank" rel="noopener noreferrer">Get DegreeStep Premium \u2192</a></p>'
    );
    var input = modalBox.querySelector("#licInput");
    var status = modalBox.querySelector("#licStatus");
    function setStatus(msg, cls) { status.textContent = msg; status.className = "licstatus " + (cls || ""); }
    modalBox.querySelector("#licGo").addEventListener("click", function () {
      var key = input.value.trim();
      if (!key) return setStatus("Enter a key first.", "err");
      setStatus("Checking with Gumroad\u2026");
      verifyLicense(key, function (ok, why) {
        if (ok) {
          prem.licensed = true;
          try { localStorage.setItem(LIC_KEY, key); } catch (e) {}
          applyPremiumUI(); setStatus("Unlocked.", "ok");
          setTimeout(closeModal, 800);
        } else setStatus(why || "That key didn\u2019t verify.", "err");
      });
    });
  }
  function verifyLicense(key, cb) {
    fetch("https://api.gumroad.com/v2/licenses/verify", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: "product_id=" + encodeURIComponent(PREMIUM.gumroadProductId) +
            "&license_key=" + encodeURIComponent(key) + "&increment_uses_count=false"
    }).then(function (r) { return r.json(); }).then(function (j) {
      if (j && j.success && j.purchase && !j.purchase.refunded && !j.purchase.chargebacked) cb(true);
      else cb(false, "Key not valid for this product (or refunded).");
    }).catch(function () { cb(false, "Couldn\u2019t reach Gumroad. Check your connection and try again."); });
  }
  function requirePremium(fn) {
    return function () { premiumOn() ? fn() : unlockModal(); };
  }

  /* ----- restore state on load ----- */
  (function restorePremium() {
    if (!PREMIUM_ENABLED) return;
    try {
      var lic = localStorage.getItem(LIC_KEY);
      if (!lic) return;
      prem.licensed = true; // grace while we re-verify silently
      verifyLicense(lic, function (ok) {
        if (!ok) { prem.licensed = false; try { localStorage.removeItem(LIC_KEY); } catch (e) {} applyPremiumUI(); }
      });
    } catch (e) {}
  })();

  /* ============ premium feature: ICS calendar export ============ */
  function pad2(n) { return String(n).padStart(2, "0"); }
  function icsEsc(s) { return String(s).replace(/\\/g, "\\\\").replace(/;/g, "\\;").replace(/,/g, "\\,").replace(/\n/g, "\\n"); }
  function icsDate(d) { return d.getFullYear() + pad2(d.getMonth() + 1) + pad2(d.getDate()); }
  function buildICS(events) {
    var stamp = new Date();
    var dtstamp = stamp.getUTCFullYear() + pad2(stamp.getUTCMonth() + 1) + pad2(stamp.getUTCDate()) +
      "T" + pad2(stamp.getUTCHours()) + pad2(stamp.getUTCMinutes()) + pad2(stamp.getUTCSeconds()) + "Z";
    var lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//DegreeStep//EN", "CALSCALE:GREGORIAN"];
    events.forEach(function (ev, i) {
      lines.push("BEGIN:VEVENT",
        "UID:sd-" + Date.now() + "-" + i + "@degreestep.com",
        "DTSTAMP:" + dtstamp,
        "DTSTART;VALUE=DATE:" + icsDate(ev.date),
        "SUMMARY:" + icsEsc(ev.title),
        "DESCRIPTION:" + icsEsc(ev.desc || ""));
      if (ev.url && safeUrl(ev.url) !== "#") lines.push("URL:" + ev.url);
      (ev.alarms || []).forEach(function (days) {
        lines.push("BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:" + icsEsc(ev.title), "TRIGGER:-P" + days + "D", "END:VALARM");
      });
      lines.push("END:VEVENT");
    });
    lines.push("END:VCALENDAR");
    return lines.join("\r\n");
  }
  function downloadICS(events, filename) {
    var blob = new Blob([buildICS(events)], { type: "text/calendar;charset=utf-8" });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 4000);
  }
  // every round still ahead becomes its own event, named for who or which round it is for
  function exportSavedICS() {
    var events = [];
    enriched.filter(function (s) { return state.saved.has(s.name) && s.nextDate; }).forEach(function (s) {
      var rounds = (s.rounds && s.rounds.length ? s.rounds : s.deadlines) || [];
      rounds.forEach(function (dl) {
        var d = new Date(dl.y, dl.m - 1, dl.d);
        if (d < t0) return;
        events.push({ date: d, title: "Deadline: " + s.name + (dl["for"] ? " (" + dl["for"] + ")" : ""),
                      desc: s.funding + " Deadline: " + s.deadline + (s.depends ? " Which date applies depends on " + s.depends + "." : ""),
                      url: s.link, alarms: [30, 14, 7, 1] });
      });
    });
    if (!events.length) return toast("Bookmark some routes first, then export them.");
    downloadICS(events, "degreestep-deadlines.ics");
    toast(events.length + " deadline" + (events.length === 1 ? "" : "s") + " exported with reminders.");
  }

  /* ============ premium feature: compare saved ============ */
  function compareModal() {
    var picked = enriched.filter(function (s) { return state.saved.has(s.name); });
    if (picked.length < 2) return toast("Bookmark at least two routes to compare.");
    picked.sort(function (a, b) { return a.daysUntil - b.daysUntil; });
    var rows = picked.map(function (s) {
      return "<tr><td><b>" + esc(s.name) + "</b><br><span style=\"color:var(--faint);font-size:11px\">" + esc(s.flag) + " " + esc(s.country) + " \u00B7 " + (s.kind === "program" ? "Programme" : "University") + "</span></td>" +
        '<td class="cmp-days">' + (s.nextDate ? s.daysUntil + "d" : s.status === "rolling" ? "Rolling" : s.varies ? "Varies" : "TBC") +
        (s.depends && s.nextDate ? '<br><span style="color:var(--faint);font-size:11px">depends on ' + esc(s.depends) + "</span>" : "") + "</td>" +
        "<td>" + esc(s.deadline) + "</td>" +
        "<td>" + esc((s.types || []).join(", ")) + "</td>" +
        "<td>" + esc((s.levels || []).join(", ")) + "</td>" +
        '<td><a class="btn-ghost" style="padding:5px 10px;font-size:12px" href="' + esc(safeUrl(s.link)) + '" target="_blank" rel="noopener noreferrer">Official page</a></td></tr>';
    }).join("");
    openModal(
      mhead("Compare saved routes") +
      '<p class="msub">Sorted by urgency: soonest deadline first.</p>' +
      '<div class="cmp-wrap"><table class="cmp-table"><tr><th>Route</th><th>Days</th><th>Deadline</th><th>Funding</th><th>Levels</th><th></th></tr>' + rows + "</table></div>"
    );
  }

  /* ============ premium feature: application timeline ============ */
  var PLAN_STEPS = [
    { w: 12, t: "Research the programme in depth: confirm eligibility, costs and documents" },
    { w: 10, t: "Contact recommenders (for PhDs: email potential supervisors with a short pitch)" },
    { w: 8,  t: "Write the first draft of your SOP / motivation letter" },
    { w: 6,  t: "Order transcripts \u00B7 book or complete language tests" },
    { w: 4,  t: "Second draft: get feedback from someone who reads critically" },
    { w: 2,  t: "Finalize every document and fill the application form" },
    { w: 1,  t: "Submit, but never on the last day" },
    { w: 0,  t: "Official deadline" }
  ];
  function planModal(name) {
    var s = enriched.find(function (x) { return x.name === name; });
    if (!s) return;
    if (!s.nextDate) return toast(s.rolling
      ? "Rolling deadline: positions post year-round. Apply when one fits; nothing to count down."
      : s.varies
      ? "Each programme or country sets its own deadline; find yours on the official page, then count back from it."
      : "The next call hasn't been announced yet; check the official page for dates.");
    var today = new Date(); today.setHours(0, 0, 0, 0);
    var items = PLAN_STEPS.map(function (st) {
      var d = new Date(s.nextDate); d.setDate(d.getDate() - st.w * 7);
      return { date: d, t: st.t, final: st.w === 0, due: st.w !== 0 && d <= today };
    });
    var html = items.map(function (it) {
      return '<div class="plan-item' + (it.final ? " final" : it.due ? " due" : "") + '">' +
        '<span class="plan-date">' + fmtDate(it.date, true) + (it.due ? " \u00B7 NOW" : "") + "</span>" +
        '<span class="plan-dot"></span><span class="plan-text">' + it.t + "</span></div>";
    }).join("");
    openModal(
      mhead("Plan: " + esc(s.name)) +
      '<p class="msub">' + (s.approx ? "\u2248 " : "") + "Built backwards from " + fmtDate(s.nextDate, true) +
      ", " + s.daysUntil + " days out. Steps marked NOW are already due if you\u2019re starting today.</p>" +
      '<div class="plan-list">' + html + "</div>" +
      '<div class="mfoot"><button class="btn-brass" id="planIcs">' + I.calplus + " Add this plan to my calendar</button>" +
      '<a class="btn-ghost" href="' + esc(safeUrl(s.link)) + '" target="_blank" rel="noopener noreferrer">Official page ' + I.ext + "</a></div>"
    );
    modalBox.querySelector("#planIcs").addEventListener("click", function () {
      downloadICS(items.map(function (it) {
        return { date: it.date, title: (it.final ? "DEADLINE: " : "") + s.name + ": " + it.t.replace(/\\u00B7/g, "-"),
                 desc: "Application plan step for " + s.name, url: s.link, alarms: it.final ? [7, 1] : [1] };
      }), "plan-" + s.name.toLowerCase().replace(/[^a-z0-9]+/g, "-").slice(0, 40) + ".ics");
      toast("Plan exported: " + items.length + " calendar entries with reminders.");
    });
  }

  /* ----- wire it up ----- */
  document.getElementById("btnCompare").addEventListener("click", requirePremium(compareModal));
  document.getElementById("btnCalendar").addEventListener("click", requirePremium(exportSavedICS));
  document.getElementById("grid").addEventListener("click", function (e) {
    var sv = e.target.closest("[data-save]");
    if (sv) {
      var saveName = sv.getAttribute("data-save");
      if (state.saved.has(saveName)) state.saved.delete(saveName); else state.saved.add(saveName);
      lastToggled = saveName;
      persistSaved(); render();
      return;
    }
    var b = e.target.closest("[data-plan]");
    if (!b) return;
    var name = b.getAttribute("data-plan");
    premiumOn() ? planModal(name) : unlockModal();
  });
  applyPremiumUI();

  /* ----- filters asked for in the link, e.g. ?level=Master's from the home page ----- */
  (function filtersFromLink() {
    var p;
    try { p = new URLSearchParams(window.location.search); } catch (e) { return; }
    var level = p.get("level"), type = p.get("type"), kind = p.get("kind"), region = p.get("region");
    var field = p.get("field"), nat = COUNTRIES.indexOf(p.get("nat") || "");
    if (field && FIELDS.indexOf(field) !== -1) { state.field.add(field); document.getElementById("fieldGroup").open = true; }
    if (nat !== -1) { state.nat = nat; natSel.value = String(nat); persistNat(); }
    if (level && LEVELS.indexOf(level) !== -1) state.level.add(level);
    if (type && TYPES.indexOf(type) !== -1) state.type.add(type);
    if (kind && KINDS[kind]) state.kind.add(KINDS[kind]);
    if (region && REGIONS.indexOf(region) !== -1) state.region.add(region);
    /* a search from the home page looks through the routes and all the universities */
    var q = (p.get("q") || "").trim().slice(0, 80);
    if (q) {
      state.q = q; document.getElementById("q").value = q;
      dirState.q = q; document.getElementById("dirQ").value = q;
      loadFullDir();
    }
  })();

  render();
  renderDir();
})();
