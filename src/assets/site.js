/* DegreeStep - shared behaviour for every page.
   1. Live deadline chips and timelines: pages are built with today's status
      baked in; this recomputes it against the visitor's own date.
   2. Ads: each labelled bay asks AdSense for its ad only when the reader
      scrolls near it, so ads never slow the first paint.
   3. "Privacy choices" reopens Google's consent message where it applies. */
(function () {
  "use strict";
  var HORIZON_DAYS = 120;
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var today = new Date(); today.setHours(0, 0, 0, 0);

  function fmt(d) { return MONTHS[d.getMonth()] + " " + d.getDate() + ", " + d.getFullYear(); }
  function fmtShort(d) { return MONTHS[d.getMonth()] + " " + d.getDate(); }
  // only confirmed dates count: each carries its year, and a date that has passed is never moved to next year
  function nextDate(deadlines) {
    var best = null;
    (deadlines || []).forEach(function (dl) {
      if (!dl.y) return;
      var d = new Date(dl.y, dl.m - 1, dl.d);
      if (d < today) return;
      if (!best || d < best) best = d;
    });
    return best;
  }
  function isoDate(s) { var p = (s || "").split("-"); return p.length === 3 ? new Date(+p[0], +p[1] - 1, +p[2]) : null; }
  function parse(json) { try { return JSON.parse(json); } catch (e) { return null; } }

  /* ---- 1. live deadline chips ---- */
  document.querySelectorAll("[data-dl]").forEach(function (chip) {
    if (chip.hasAttribute("data-rolling")) return;
    var nd = nextDate(parse(chip.getAttribute("data-dl")));
    var glance = chip.closest(".glance");
    var next = glance && glance.querySelector("[data-next]");
    if (!nd) {  // every confirmed date has passed since the page was built
      chip.className = "chip closed";
      chip.textContent = "Next call not yet announced";
      if (next) next.textContent = "Not yet announced";
      return;
    }
    var days = Math.round((nd - today) / 86400000);
    var approx = chip.hasAttribute("data-approx") ? "≈ " : "";
    var opens = isoDate(chip.getAttribute("data-opens"));
    if (opens && opens <= today) opens = null;
    var status = days <= HORIZON_DAYS ? "approaching" : "closed";
    chip.className = "chip " + status;
    chip.textContent = opens
      ? "Opens " + fmtShort(opens) + " · due " + fmt(nd)
      : status === "approaching"
      ? "Due " + approx + "in " + days + " day" + (days === 1 ? "" : "s")
      : "Next deadline " + approx + fmt(nd);
    if (next) next.textContent = approx + fmt(nd) + (opens ? " (applications open " + fmt(opens) + ")" : "");
  });

  document.querySelectorAll("[data-plan]").forEach(function (list) {
    var nd = nextDate(parse(list.getAttribute("data-plan")));
    if (!nd) return;
    var weeks = [12, 10, 8, 6, 4, 2, 1, 0];
    list.querySelectorAll(".plan-item").forEach(function (item, i) {
      var d = new Date(nd); d.setDate(d.getDate() - weeks[i] * 7);
      var isFinal = weeks[i] === 0, due = !isFinal && d <= today;
      item.className = "plan-item" + (isFinal ? " final" : due ? " due" : "");
      item.querySelector(".plan-date").textContent = fmt(d) + (due ? " · NOW" : "");
    });
  });

  var month = today.getMonth() + 1;
  document.querySelectorAll(".month[data-month]").forEach(function (m) {
    m.classList.toggle("now", +m.getAttribute("data-month") === month);
  });

  /* ---- 2. ads: request each bay's ad when it comes near the viewport ----
     Each push() fills the first ins.adsbygoogle that Google has not seen, whichever bay asked.
     So bays are built without that class and receive it only at their own turn; otherwise the
     rail's request would fill the in-article bay far below it and leave the rail empty. */
  var slots = Array.prototype.slice.call(document.querySelectorAll("ins[data-sd-ad]"));
  if (slots.length) {
    var pushAd = function (ins) {
      if (ins.classList.contains("adsbygoogle")) return;
      ins.classList.add("adsbygoogle");
      try { (window.adsbygoogle = window.adsbygoogle || []).push({}); } catch (e) {}
    };
    if ("IntersectionObserver" in window) {
      var io = new IntersectionObserver(function (entries) {
        entries.forEach(function (en) {
          if (en.isIntersecting) { pushAd(en.target); io.unobserve(en.target); }
        });
      }, { rootMargin: "600px 0px" });
      slots.forEach(function (ins) {
        // a bay hidden by the layout (the desktop rail on a phone) never requests an ad
        if (ins.offsetParent !== null) io.observe(ins);
      });
    } else {
      slots.forEach(pushAd);
    }
    // With an ad blocker, adsbygoogle.js never runs and the bays would stay as labelled blanks.
    // Fold them away after 8 s; unfold if the script turns up late on a slow connection.
    var root = document.documentElement, waited = 0;
    var watch = setInterval(function () {
      waited += 500;
      if (window.adsbygoogle && window.adsbygoogle.loaded) {
        root.classList.remove("ads-off");
        clearInterval(watch);
        return;
      }
      if (waited >= 8000) root.classList.add("ads-off");
      if (waited >= 30000) clearInterval(watch);
    }, 500);
  }

  /* ---- menu: close on a tap outside it, on Escape, or once a link is chosen ---- */
  var menu = document.querySelector("details.menu");
  if (menu) {
    var summary = menu.querySelector("summary");
    document.addEventListener("click", function (e) { if (menu.open && !menu.contains(e.target)) menu.open = false; });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && menu.open) { menu.open = false; summary.focus(); }
    });
    menu.addEventListener("click", function (e) { if (e.target.closest(".menu-panel a")) menu.open = false; });
  }

  /* ---- language button: close on a tap outside it or on Escape ---- */
  var langMenu = document.querySelector("details.lang-menu");
  if (langMenu) {
    document.addEventListener("click", function (e) { if (langMenu.open && !langMenu.contains(e.target)) langMenu.open = false; });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && langMenu.open) { langMenu.open = false; langMenu.querySelector("summary").focus(); }
    });
  }

  /* ---- theme: follows the phone or computer's light or dark mode until the visitor picks light, dark or lime with
     the button beside Menu, which is remembered on this device (the head script applies it before first paint) ---- */
  var toggle = document.querySelector(".theme-toggle");
  if (toggle) {
    var themeMeta = document.querySelector('meta[name="theme-color"]');
    // light, then dark (black and blue), then lime (charcoal and lime), then light again
    var THEMES = {
      light: { next: "dark", bar: "#F3F5F9", label: "Switch to dark theme" },
      dark: { next: "lime", bar: "#080808", label: "Switch to charcoal and lime theme" },
      lime: { next: "light", bar: "#0F1012", label: "Switch to light theme" }
    };
    var paintTheme = function (theme) {
      if (theme === "dark") document.documentElement.removeAttribute("data-theme");
      else document.documentElement.setAttribute("data-theme", theme);
      if (themeMeta) themeMeta.setAttribute("content", THEMES[theme].bar);
      toggle.setAttribute("aria-label", THEMES[theme].label);
      toggle.setAttribute("title", THEMES[theme].label);
    };
    var current = function () {
      var t = document.documentElement.getAttribute("data-theme");
      return t === "light" || t === "lime" ? t : "dark";
    };
    paintTheme(current());
    toggle.hidden = false;
    toggle.addEventListener("click", function () {
      var theme = THEMES[current()].next;
      paintTheme(theme);
      try { localStorage.setItem("sd-theme", theme); } catch (err) {}
      try { document.dispatchEvent(new CustomEvent("sd-theme", { detail: theme })); } catch (err) {}
    });
    // no saved choice: switch along with the device when its light or dark mode changes
    var osDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)");
    var followDevice = function () {
      var saved = null;
      try { saved = localStorage.getItem("sd-theme"); } catch (err) {}
      if (saved) return;
      var theme = osDark.matches ? "dark" : "light";
      paintTheme(theme);
      try { document.dispatchEvent(new CustomEvent("sd-theme", { detail: theme })); } catch (err) {}
    };
    if (osDark && osDark.addEventListener) osDark.addEventListener("change", followDevice);
    else if (osDark && osDark.addListener) osDark.addListener(followDevice);
  }

  /* ---- share: the phone's own share sheet where there is one, otherwise the short list ---- */
  var touch = window.matchMedia && window.matchMedia("(pointer: coarse)").matches;
  document.querySelectorAll("details[data-share]").forEach(function (box) {
    var summary = box.querySelector("summary");
    function url() { return box.getAttribute("data-url"); }  // read when used: a page may set it after loading
    if (touch && navigator.share) {
      summary.addEventListener("click", function (e) {
        e.preventDefault();
        navigator.share({ title: box.getAttribute("data-title"), text: box.getAttribute("data-text"), url: url() })
          .catch(function (err) { if (!err || err.name !== "AbortError") box.open = true; });  // no sheet: show the list
      });
    }
    var copy = box.querySelector("[data-share-copy]");
    if (copy && navigator.clipboard && window.isSecureContext) {
      copy.hidden = false;
      copy.addEventListener("click", function () {
        navigator.clipboard.writeText(url()).then(function () {
          copy.textContent = "Link copied";
          setTimeout(function () { copy.textContent = "Copy link"; box.open = false; }, 1400);
        }, function () { copy.textContent = "Copy failed"; });
      });
    }
    document.addEventListener("click", function (e) { if (box.open && !box.contains(e.target)) box.open = false; });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && box.open) { box.open = false; summary.focus(); }
    });
    box.addEventListener("click", function (e) { if (e.target.closest(".share-panel a")) box.open = false; });
  });

  /* ---- 3. privacy choices (Google's consent message, EEA/UK/CH visitors) ---- */
  var choices = document.querySelector("[data-privacy-choices]");
  if (choices) {
    window.googlefc = window.googlefc || {};
    window.googlefc.callbackQueue = window.googlefc.callbackQueue || [];
    window.googlefc.callbackQueue.push({
      CONSENT_API_READY: function () {
        choices.hidden = false;
        choices.addEventListener("click", function () {
          if (window.googlefc && window.googlefc.showRevocationMessage) window.googlefc.showRevocationMessage();
        });
      }
    });
  }
})();
