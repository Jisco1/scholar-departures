"""Checks that run before every deploy.

    python -m unittest discover -s tests -v

Each test builds the site (or a poisoned copy of it) and inspects the output,
so a regression in the builder, the data or the page scripts fails here
instead of on the live site.
"""
import datetime as dt
import html as html_mod
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urljoin

ROOT = Path(__file__).resolve().parent.parent
COPY = ["build.py", "site.json", "src", "content", "data", "updater"]
# the deadlines widget lives inside other websites' pages: no menu, and no analytics of ours in their visitors' browsers
WIDGET = "embed/deadlines/index.html"


def make_copy():
    tmp = Path(tempfile.mkdtemp(prefix="sd-test-"))
    for name in COPY:
        src = ROOT / name
        (shutil.copytree if src.is_dir() else shutil.copy2)(src, tmp / name)
    return tmp


def source_routes(where):
    """Every route the builder publishes: data.json, plus the new routes a merged
    proposal adds as data/incoming/<slug>.json - loaded the same way build.py does."""
    routes = json.loads((where / "data" / "data.json").read_text(encoding="utf-8"))
    return routes + [json.loads(p.read_text(encoding="utf-8"))
                     for p in sorted((where / "data" / "incoming").glob("*.json"))]


def open_position_ids(where):
    """The positions the builder lists today: deadline not passed and listed no more than POSITION_DAYS ago.
    Listings expire with time, so a test must not need any to be open: an empty board shows its own message,
    and on 5-6 and 16-20 Dec 2026 a test that wanted some open stopped every daily deploy."""
    days = int(re.search(r"^POSITION_DAYS = (\d+)", (where / "build.py").read_text(encoding="utf-8"), re.M).group(1))
    today = dt.date.today()
    return {x["id"] for x in json.loads((where / "content" / "positions.json").read_text(encoding="utf-8"))
            if dt.date.fromisoformat(x["deadline"]) >= today and (today - dt.date.fromisoformat(x["posted"])).days <= days}


def build(where, *args):
    return subprocess.run([sys.executable, str(where / "build.py"), *args], capture_output=True, text=True,
                          encoding="utf-8", cwd=where)


class BuiltSite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = make_copy()
        cls.result = build(cls.dir)
        cls.site = cls.dir / "_site"
        cls.pages = {p: p.read_text(encoding="utf-8") for p in cls.site.rglob("*.html")}
        # addresses that have moved hold a line that sends readers on, not a page
        cls.moved = {p: cls.pages.pop(p) for p in list(cls.pages) if 'http-equiv="refresh"' in cls.pages[p]}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_build_passes(self):
        self.assertEqual(self.result.returncode, 0, self.result.stderr)

    def test_every_route_has_a_page(self):
        for r in source_routes(self.dir):
            self.assertTrue((self.site / "routes" / r["slug"] / "index.html").exists(), r["slug"])

    def test_no_backdoors_in_output(self):
        for path in list(self.site.rglob("*.html")) + list(self.site.rglob("*.js")):
            text = path.read_text(encoding="utf-8")
            for secret in ("change-me-now", "DEMO-PREMIUM", "adminKey", "ADM_KEY", "?key="):
                self.assertNotIn(secret, text, f"{secret} found in {path.name}")

    def test_visitor_counter_follows_the_setting(self):
        # 1 Nov 2026: the owner wants to see real visitor numbers. With no ID there is no tag, and with one it is on
        # every page, carries the nonce, and sets the consent defaults for Europe before the ad tag loads
        cfg = json.loads((self.dir / "site.json").read_text(encoding="utf-8"))
        mid = cfg["analytics"]["id"]
        privacy = (self.site / "privacy" / "index.html").read_text(encoding="utf-8")
        if not mid:
            self.assertFalse([p for p, h in self.pages.items() if "googletagmanager.com" in h])
            self.assertIn("no analytics of our own", privacy)
            return
        for path, page in self.pages.items():
            if "<head>" in page and 'http-equiv="refresh"' not in page and not path.as_posix().endswith(WIDGET):
                self.assertIn(f"gtag/js?id={mid}", page, path)
                self.assertLess(page.index("gtag('consent','default'"), page.index("gtag('config'"), path)
        self.assertIn("Google Analytics", privacy)

    def test_strict_csp_and_nonced_scripts(self):
        for path, html in self.pages.items():
            m = re.search(r'Content-Security-Policy" content="([^"]+)"', html)
            self.assertIsNotNone(m, f"no CSP on {path}")
            self.assertIn("'strict-dynamic'", m.group(1))
            self.assertIn("object-src 'none'", m.group(1))
            nonce = re.search(r"'nonce-([^']+)'", m.group(1)).group(1)
            for tag in re.findall(r"<script\b[^>]*>", html):
                if 'type="application/json"' in tag or 'type="application/ld+json"' in tag:
                    continue
                self.assertIn(f'nonce="{nonce}"', tag, f"script without nonce on {path}: {tag}")

    def test_no_inline_handlers_or_javascript_urls(self):
        for path, html in self.pages.items():
            self.assertNotRegex(html, r'href="\s*javascript:', path)
            self.assertNotRegex(html, r"<[a-z]+[^>]*\son[a-z]+=", f"inline event handler on {path}")

    def test_page_basics(self):
        for path, html in self.pages.items():
            self.assertEqual(len(re.findall(r"<h1[\s>]", html)), 1, f"h1 count on {path}")
            self.assertRegex(html, r"<title>[^<]{10,}</title>", path)
            self.assertRegex(html, r'<meta name="description" content="[^"]{40,}"', path)
            self.assertIn('id="main"', html, path)

    def test_structured_data_parses(self):
        for path, html in self.pages.items():
            for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S):
                json.loads(block)

    def test_board_data_keeps_status_fields(self):
        # regression: the board once lost "tbc" and showed "Closed · next —"
        js = (self.site / "data" / "data.js").read_text(encoding="utf-8")
        data = json.loads(js[len("window.SCHOLAR_DATA = "):].rstrip().rstrip(";"))
        source = source_routes(self.dir)
        for key in ("rolling", "varies", "approx", "slug"):
            want = sum(1 for r in source if key in r)
            have = sum(1 for r in data if key in r)
            self.assertEqual(want, have, f"data.js dropped '{key}'")
        # tbc is kept, and a route whose confirmed dates have all passed joins it
        src_tbc = {r["slug"] for r in source if r.get("tbc")}
        have_tbc = {r["slug"] for r in data if r.get("tbc")}
        self.assertLessEqual(src_tbc, have_tbc, "data.js dropped 'tbc'")
        today = dt.date.today()
        for r in source:
            if r["slug"] in have_tbc - src_tbc:
                self.assertTrue(all(dt.date(dl["y"], dl["m"], dl["d"]) < today for dl in r.get("deadlines") or []), r["slug"])

    def test_review_13_oct_findings_stay_fixed(self):
        # an outside review on 13 Oct 2026 found these; each stays fixed
        def text(rel):
            return html_mod.unescape(re.sub(r"<[^>]+>", " ", (self.site / rel).read_text(encoding="utf-8")))
        # 1. a date only some applicants can use is listed by round, and never drives the headline countdown
        gates = (self.site / "routes" / "gates-cambridge-scholarship" / "index.html").read_text(encoding="utf-8")
        self.assertIn('class="rounds"', gates)
        self.assertIn("Depends on your residence and your course", html_mod.unescape(gates))
        feed = json.loads((self.site / "app" / "feed-v2.json").read_text(encoding="utf-8"))
        for r in feed["routes"]:
            self.assertFalse(any(dl.get("restricted") for dl in r["deadlines"]), r["slug"])
        # 2-3. the plan's months add up, it does not promise a board planner, and there is no age filter
        plan = text("guides/application-timeline/index.html")
        self.assertIn("October to December 2026 (11 to 9 months before)", plan)
        self.assertNotIn("8–6 months before", plan)
        self.assertNotIn("planner on our", plan)
        self.assertNotRegex(plan.lower(), r"age.{0,40}filter|filter.{0,60}age")
        # 4. a tuition-free university is not described as funding you
        hamburg = text("routes/universitat-hamburg/index.html")
        self.assertIn("Tuition-free study, not a scholarship", hamburg)
        self.assertNotIn("The university itself funds you", hamburg)
        # 6. the editorial policy describes the deadlines the way the site shows them
        policy = text("editorial-policy/index.html")
        self.assertNotIn("typical annual date", policy)
        self.assertIn("Deadline verified", policy)

    def test_us_university_profiles_carry_their_own_facts(self):
        # 13 Oct 2026: profiles were the same advice for every school; US ones now carry IPEDS facts of their own
        doc = json.loads((self.site / "app" / "us-profiles.json").read_text(encoding="utf-8"))
        profiles = doc["profiles"]
        self.assertGreater(len(profiles), 1500)
        mit = profiles["mit"]
        self.assertEqual((mit["city"], mit["state"]), ("Cambridge", "MA"))
        self.assertIn("R1", mit["kind"])
        self.assertTrue(all(u.startswith("https://") for p in profiles.values() for u in (p.get("links") or {}).values()))
        page = (self.site / "school" / "index.html").read_text(encoding="utf-8")
        # the university first: about it, its own funding and pages, then the apply button, then the extras
        order = [page.index(f'id="{x}"') for x in ("schAbout", "schOwn", "schPages", "schApply", "schOfficial", "schFacts",
                                                   "schFunding", "schMore")]
        self.assertEqual(order, sorted(order), "the university's own content must come before the country and other schools")
        self.assertIn("countryFacts", page)
        cfg = json.loads((self.dir / "site.json").read_text(encoding="utf-8"))
        if cfg["adsense"]["client"] and (cfg["adsense"].get("slots") or {}).get("article"):
            self.assertIn('class="ad-bay', page)  # the profile page keeps its ad slot

    def test_world_university_profiles_come_from_wikidata(self):
        # 13 Oct 2026: universities outside the US get founding year, students (with their year), town and type
        doc = json.loads((self.site / "app" / "world-profiles.json").read_text(encoding="utf-8"))
        profiles = doc["profiles"]
        self.assertGreater(len(profiles), 3000)
        self.assertTrue(all(re.fullmatch(r"Q[0-9]+", p["qid"]) for p in profiles.values()))
        self.assertTrue(all(("students" in p) == ("students_year" in p) for p in profiles.values()))
        knust = profiles["kwame-nkrumah-university-of-science-and-technology"]
        self.assertEqual((knust["founded"], knust["city"]), (1952, "Kumasi"))
        js = (self.site / "assets" / "school.js").read_text(encoding="utf-8")
        self.assertNotIn("wikidata.org/wiki/", js)  # keep readers on the page: no link out to Wikidata
        aberdeen = profiles["university-of-aberdeen"]
        self.assertEqual((aberdeen["founded"], aberdeen["city"], aberdeen.get("among_oldest")), (1495, "Aberdeen", True))
        # an award tied to one university is shown on that university's page, not on others in the country
        data = json.loads((self.site / "data" / "data.js").read_text(encoding="utf-8")[len("window.SCHOLAR_DATA = "):].rstrip().rstrip(";"))
        only = {r["slug"]: r.get("only_at") for r in data}
        self.assertEqual((only["gates-cambridge-scholarship"], only["rhodes-scholarship"]), ("cam.ac.uk", "ox.ac.uk"))

    def test_australia_is_covered(self):
        # 13 Oct 2026: the board had no Australian routes, region or country guide
        feed = json.loads((self.site / "app" / "feed-v2.json").read_text(encoding="utf-8"))
        au = {r["slug"]: r for r in feed["routes"] if r["country"] == "Australia"}
        self.assertGreaterEqual(len(au), 6)
        self.assertTrue(all(r["region"] == "Oceania" for r in au.values()))
        ghana = feed["countries"].index("Ghana")
        self.assertIn(ghana, au["australia-awards-scholarships"]["open"]["o"])
        self.assertTrue((self.site / "countries" / "australia" / "index.html").exists())
        self.assertIn('"Oceania", "Global"', (self.site / "assets" / "app.js").read_text(encoding="utf-8"))

    def test_deadlines_are_confirmed_dates_only(self):
        # 12 Oct 2026: a route counted down to last year's date ("due in 64 days") for a round nobody had
        # announced. Every deadline carries the year the official page gave, and nothing rolls forward.
        today = dt.date.today()
        for r in source_routes(self.dir):
            for dl in r.get("deadlines") or []:
                self.assertIn("y", dl, f"{r['slug']}: a deadline without its year")
            self.assertEqual(sum(bool(r.get(k)) for k in ("rolling", "tbc", "varies")) <= 1, True, r["slug"])
        feed = json.loads((self.site / "app" / "feed-v2.json").read_text(encoding="utf-8"))
        for r in feed["routes"]:
            for dl in r["deadlines"]:
                self.assertGreaterEqual(dt.date(dl["y"], dl["m"], dl["d"]), today, r["slug"])
            if r["rolling"] or r["tbc"] or r["varies"]:
                self.assertEqual(r["deadlines"], [], r["slug"])
            else:
                self.assertTrue(r["deadlines"], f"{r['slug']}: no confirmed date, so it must say why")
        for name in ("site.js", "app.js"):
            js = (self.site / "assets" / name).read_text(encoding="utf-8")
            self.assertNotIn("getFullYear() + 1", js, f"{name} moves a passed deadline to next year")
        cal = (self.site / "deadlines" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Next call not yet announced:", cal)
        self.assertIn("No single deadline", cal)
        # a route without one date shares its own deadline line, never a guessed date
        ashesi = (self.site / "routes" / "ashesi-university-scholarships" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Deadline: Four undergraduate rounds a year", html_mod.unescape(ashesi))
        self.assertNotIn("Next deadline: around", html_mod.unescape(ashesi))
        for stale in ("usual annual", "typical deadline", "Typical deadline"):
            self.assertNotIn(stale, cal)

    def test_no_ads_without_publisher_id(self):
        cfg = json.loads((self.dir / "site.json").read_text(encoding="utf-8"))
        if cfg["adsense"]["client"]:
            self.skipTest("AdSense configured")
        for path, html in self.pages.items():
            self.assertNotIn("adsbygoogle", html, path)
        self.assertFalse((self.site / "ads.txt").exists())

    def test_board_prerenders_first_page_only(self):
        # the static page must match what the script shows first, or the page jumps on load
        html = (self.site / "scholarships" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.count('<article class="item">'), 6)
        grid = html.split('id="grid"')[1].split('id="gridPager"')[0]
        self.assertIn('<div class="mg-head"><h2>', grid)  # the first page sits under its deadline month
        self.assertIn('aria-pressed="true"><span>All months</span>', html)
        self.assertEqual(html.count('class="dir-row in"'), 10)
        self.assertIn('id="gridPager"', html)
        self.assertIn('id="dirPager"', html)
        self.assertIn('href="../routes/"', html)  # without JavaScript, every route is still one click away
        self.assertIn('href="../routes/', html.split('id="grid"')[1].split('id="gridPager"')[0])  # card links climb to the root

    def test_phone_layout(self):
        html = (self.site / "scholarships" / "index.html").read_text(encoding="utf-8")
        # 7 Dec 2026: the scholarships have their filters in a side pane (the owner picked design B2), folded under one
        # button on a phone; the schools directory keeps its row of dropdowns
        for hook in ('id="pane"', 'id="paneToggle"', 'id="paneBody"', 'id="paneDone"', 'id="fLevel"', 'id="fType"',
                     'id="fRegion"', 'id="fKind"', 'id="fField"', 'id="months"', 'class="filterrow"', 'id="dirRegionSel"',
                     'id="dirCountrySel"', 'id="dirLevelSel"', 'id="dirFieldSel"', 'class="dgo"'):
            self.assertIn(hook, html, f"layout hook missing: {hook}")
        css = (ROOT / "src" / "assets" / "app.css").read_text(encoding="utf-8")
        js = (ROOT / "src" / "assets" / "app.js").read_text(encoding="utf-8")
        # the script and the stylesheet must agree on what counts as a phone
        js_bp = re.search(r'PHONE_MQ = window\.matchMedia\("\(max-width: (\d+)px\)"\)', js)
        self.assertIsNotNone(js_bp, "phone breakpoint missing from app.js")
        marker = f"@media (max-width: {js_bp.group(1)}px) {{\n  /* phone"
        self.assertIn(marker, css, "app.js and app.css disagree on the phone breakpoint")
        phone = css[css.index(marker):]
        # on a phone the pane folds away, and the months and the directory's dropdowns scroll sideways instead of wrapping
        self.assertIn(".sb-pane:not(.open) .pane-body { display: none; }", phone)
        self.assertIn(".months { flex-wrap: nowrap; overflow-x: auto;", phone)
        self.assertIn(".filterrow { flex-wrap: nowrap; overflow-x: auto;", phone)
        # 16px text in fields on touch screens, or iPhones zoom the page when you tap them
        coarse = css[css.index("@media (pointer: coarse) {"):]
        coarse = coarse[:coarse.index("\n}\n")]
        self.assertRegex(coarse, r"\.searchbox input, select \{ font-size: 16px; \}")
        self.assertIn("min-height: 44px", coarse)

    def test_one_menu_on_every_page(self):
        for path, html in self.pages.items():
            name = path.relative_to(self.site).as_posix()
            if name == WIDGET:
                continue
            self.assertEqual(html.count('<details class="menu">'), 1, f"{name}: needs exactly one Menu button")
            self.assertNotIn('class="nav"', html, f"{name}: the old link bar is back")
            menu = html[html.index('<details class="menu">'):html.index("</header>")]
            for target in ("scholarships/", "routes/", "deadlines/", "positions/", "news/", "countries/", "guides/", "about/",
                           "updates/", "scholarships/#directory"):
                self.assertRegex(menu, r'href="(?:(?:\.\./)*|https://[^"]+/)' + re.escape(target) + '"', f"{name}: menu lacks {target}")
            self.assertEqual(menu.count('<details class="menu-sub"'), 3, f"{name}: Countries, Guides and About drop-downs")
            self.assertNotIn("menu-theme", menu, f"{name}: the theme switch belongs beside the menu, not in it")
            # light is the first theme (no script needed); the one button beside Menu switches to dark and back
            self.assertRegex(html, r'<html lang="[a-z]{2}" data-theme="light">', f"{name}: light is not the default")
            self.assertIn('<meta name="theme-color" content="#F3F5F9">', html, name)
            top = html[html.index('<header class="topbar">'):html.index('<details class="menu">')]
            self.assertIn('<button type="button" class="theme-toggle"', top, f"{name}: no theme button beside the menu")
        board = (self.site / "scholarships" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("startguides", board)  # the board stays clean: no guide tiles or country strip
        self.assertNotIn("country-strip", board)

    def test_home_is_a_landing_page_and_the_board_moved(self):
        home = (self.site / "index.html").read_text(encoding="utf-8")
        board = (self.site / "scholarships" / "index.html").read_text(encoding="utf-8")
        self.assertIn('href="scholarships/"', home, "no way from the home page to the board")
        self.assertNotIn('id="grid"', home, "the board is still on the home page")
        self.assertIn('id="grid"', board)
        self.assertRegex(board, r'src="\.\./data/data\.js\?v=')
        self.assertIn('"root": "../"', board)
        # the board's script builds every route link from the site root, so links work from /scholarships/
        js = (ROOT / "src" / "assets" / "app.js").read_text(encoding="utf-8")
        self.assertNotRegex(js, r'href="routes/|(?<!ROOT \+ )"routes/" \+')
        self.assertEqual(js.count('ROOT + "routes/"') + js.count("esc(ROOT) + 'routes/"), 2)
        for name in ("level", "type", "kind", "region"):  # the home page's paths open a filtered board
            self.assertIn(f'p.get("{name}")', js)

    def test_home_hero_has_one_button_and_verification_sits_at_the_bottom(self):
        home = (self.site / "index.html").read_text(encoding="utf-8")
        hero = re.search(r'<section class="lp-hero">.*?</section>', home, re.S).group(0)
        band = re.search(r'<section class="lp-band">.*?</section>', home, re.S).group(0)
        self.assertEqual(re.findall(r'class="btn [^"]*"', hero), ['class="btn btn-primary btn-lg"'])
        self.assertNotIn("No account needed", home)
        self.assertNotIn("Nothing is updated silently", home)
        # section headings stand alone: no one-line notes under them (the owner asked for these gone)
        self.assertNotIn('class="lp-sub', home)
        self.assertNotIn("Scholarship lists are easy to find", home)
        self.assertNotIn("editorial-policy/", hero)
        # News sits in the hero's top corner, above the photo's trees (the owner moved it there, 11 Oct 2026)
        self.assertIn('<div class="wrap lp-hero-top"><a class="lp-newsbtn" href="news/"><span class="lp-newsbtn-dot" aria-hidden="true"></span>News<span', hero)
        self.assertNotIn("Research news", hero)
        self.assertIn('href="editorial-policy/">How we verify</a>', band)

    def test_home_page_has_a_search_bar(self):
        # 1 Nov 2026: the owner asked for search on the home page; it opens the board with the results showing
        home = (self.site / "index.html").read_text(encoding="utf-8")
        hero = re.search(r'<section class="lp-hero">.*?</section>', home, re.S).group(0)
        self.assertRegex(hero, r'<form class="lp-search" action="scholarships/" method="get" role="search">')
        self.assertRegex(hero, r'<input type="search" name="q"[^>]*aria-label=')
        script = (self.site / "assets" / "app.js").read_text(encoding="utf-8")
        self.assertIn('p.get("q")', script)
        self.assertIn('dirState.q = q', script)

    def test_home_hero_sits_on_the_golden_hour_photo(self):
        # the owner approved the app's graduation photo behind the hero (10 Oct 2026); phones get the smaller file,
        # and the public-domain photo carries no credit line
        home = (self.site / "index.html").read_text(encoding="utf-8")
        hero = re.search(r'<section class="lp-hero">.*?</section>', home, re.S).group(0)
        self.assertRegex(hero, r'<img class="lp-hero-photo" src="assets/hero-graduation-1920\.jpg\?v=\w+" '
                               r'srcset="assets/hero-graduation-960\.jpg\?v=\w+ 960w, assets/hero-graduation-1920\.jpg\?v=\w+ 1920w"')
        self.assertNotIn("lp-hero-credit", hero)  # public domain, and the owner wants no credit line over the photo (11 Oct 2026)
        for name in ("hero-graduation-1920.jpg", "hero-graduation-960.jpg"):
            self.assertLess((self.site / "assets" / name).stat().st_size, 300_000, name)

    def test_app_download_links_reach_the_app_store(self):
        # 31 Oct 2026: the app went live, so the home page and the app page offer the download, and Safari offers it too
        url = "https://apps.apple.com/app/id6821526583"
        home, app = self.pages[self.site / "index.html"], self.pages[self.site / "app" / "index.html"]
        for text in (home, app):
            self.assertIn(f'href="{url}"', text)
            self.assertIn('alt="Download on the App Store"', text)
            self.assertIn('<meta name="apple-itunes-app" content="app-id=6821526583">', text)
        self.assertIn("/app/</loc>", (self.site / "sitemap.xml").read_text(encoding="utf-8"))
        # 1 Nov 2026: the owner chose the design with the download button and phones in the hero, under the boarding pass,
        # with no line of text beside the button, and the panel lower down the page went
        hero = re.search(r'<section class="lp-hero">.*?</section>', home, re.S).group(0)
        side = hero[hero.index('class="lp-hero-side"'):]
        self.assertLess(side.index('class="pass"'), side.index('class="lp-hero-get"'))
        self.assertLess(side.index('class="lp-hero-get"'), side.index('class="lp-hero-phones"'))
        self.assertRegex(hero, r'<div class="lp-hero-get"><a class="appstore-badge"[^>]*><img [^>]*></a></div>')
        self.assertNotIn("DegreeStep for iPhone", hero)
        self.assertEqual(len(re.findall(r'class="lp-phone lp-phone-', hero)), 3)
        self.assertNotIn('<section class="lp-app"', home)
        self.assertIn('<section class="lp-app"', app)
        # 8 Nov 2026: No. 1 free Education app in Ghana. Shown with its date, so it stays true when the chart moves; in the
        # hero it sits on its own row above the button (the button still has no text beside it)
        rank = '<p class="app-rank"><strong>No. 1</strong> free Education app on the App Store in Ghana <span>· Nov 8, 2026</span></p>'
        self.assertIn(rank, hero)
        self.assertLess(side.index('class="app-rank"'), side.index('class="lp-hero-get"'))
        panel = re.search(r'<section class="lp-app".*?</section>', app, re.S).group(0)
        self.assertIn(rank, panel)

    def test_a_deadline_says_which_round_it_closes(self):
        # 1 Nov 2026: the owner saw Harvard "closing" on its early date; the board, the pass and the route rows now name
        # the round and the next one, and the board no longer cuts names short ("UNITED STATE")
        code = ("import build; a = dict(y=2026, m=11, d=1); a['for'] = 'Restrictive Early Action'; b = dict(y=2027, m=1, d=1); b['for'] = 'Regular Decision'; "
                "print(build.round_note(dict(deadlines=[a, b]))); print(build.round_note(dict(deadlines=[b]))); print(repr(build.round_note(dict(deadlines=[dict(y=2027, m=1, d=1)]))))")
        out = subprocess.run([sys.executable, "-X", "utf8", "-c", code], cwd=self.dir, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(out.stdout.splitlines()[-3:], ["Restrictive Early Action · then Regular Decision Jan 1", "Regular Decision", "''"], out.stderr)
        app = (self.site / "assets" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("toUpperCase().slice(", app)
        self.assertIn('\'<span class="round">\'', app)

    def test_european_tuition_waivers_can_be_found(self):
        # 1 Nov 2026: the owner could not find European fee waivers: the only "Fee Waiver" routes were American, because
        # that label means the application fee. Tuition waivers now have their own filter and a guide, Italy included
        routes = source_routes(self.dir)
        waivers = [r for r in routes if "Tuition Waiver" in r["types"]]
        self.assertGreaterEqual(len(waivers), 16)
        for country in ("Italy", "Sweden", "Finland", "Netherlands"):
            self.assertTrue(any(r["country"] == country for r in waivers), country)
        self.assertGreaterEqual(sum(r["country"] == "Italy" for r in waivers), 4)
        tagged = {r["slug"] for r in waivers}
        self.assertLessEqual({"university-of-helsinki-scholarships", "politecnico-di-milano-merit-scholarships", "kth-scholarship"}, tagged)
        self.assertFalse(tagged & {"university-of-bologna", "charles-university", "swiss-government-excellence-scholarships"})
        guide = (self.site / "guides" / "tuition-fee-waivers-europe" / "index.html").read_text(encoding="utf-8")
        for r in waivers:
            if r["region"] == "Europe":
                self.assertIn(f'routes/{r["slug"]}/', guide, r["slug"])
        self.assertIn("guides/tuition-fee-waivers-europe/", (self.site / "countries" / "italy" / "index.html").read_text(encoding="utf-8"))
        # the board stores each route's labels as positions in this list, so the builder and the page script must agree
        script = (self.site / "assets" / "app.js").read_text(encoding="utf-8")
        colours = re.search(r"var TYPE_COLORS = \{(.*?)\}", script, re.S).group(1)
        builder = (self.dir / "build.py").read_text(encoding="utf-8")
        types = json.loads(re.search(r"^TYPES = (\[.*?\])", builder, re.M).group(1))
        self.assertEqual(re.findall(r'"([^"]+)":', colours), types)

    def test_axel_adler_keeps_the_dates_gothenburg_published(self):
        route = next(r for r in source_routes(self.dir) if r["slug"] == "axel-adler-scholarship")
        self.assertEqual([(d["y"], d["m"], d["d"]) for d in route["deadlines"]], [(2027, 1, 15), (2027, 2, 1), (2027, 3, 8)])
        page = (self.site / "routes" / "axel-adler-scholarship" / "index.html").read_text(encoding="utf-8")
        self.assertIn("gu.se/en/study-in-gothenburg/apply/scholarships-for-fee-paying-students/axel-adler-scholarship", page)

    def test_app_feed_and_app_ads_txt(self):
        # the DegreeStep iPhone app reads app/feed.json, so its content updates without a new App Store version,
        # and AdMob checks app-ads.txt on the developer's site before it serves ads in the app
        feed = json.loads((self.site / "app" / "feed-v2.json").read_text(encoding="utf-8"))
        self.assertEqual(feed["version"], 1)
        self.assertEqual(len(feed["routes"]), len(source_routes(self.dir)))
        # 8 Nov 2026: app 1.0 (build 18) crashed on iOS 27.2 when its Explore list passed 88 routes. It reads
        # app/feed.json, which keeps only the routes it had before 7 Nov; 1.0.1 and later read feed-v2.json
        v1 = json.loads((self.site / "app" / "feed.json").read_text(encoding="utf-8"))
        allowed = set(json.loads((self.dir / "data" / "app_feed_v1.json").read_text(encoding="utf-8"))["slugs"])
        self.assertLessEqual(len(v1["routes"]), 88)
        self.assertTrue(all(r["slug"] in allowed for r in v1["routes"]))
        self.assertTrue(all(x in allowed for r in v1["routes"] for x in r["related"]))
        self.assertGreater(len(feed["routes"]), len(v1["routes"]))
        self.assertEqual({k: v for k, v in v1.items() if k != "routes"}, {k: v for k, v in feed.items() if k != "routes"})
        for r in feed["routes"]:
            for k in ("slug", "name", "country", "deadlines", "url", "official", "open", "summary"):
                self.assertIn(k, r, f"{r.get('slug')}: no {k}")
            self.assertTrue(r["url"].startswith("https://degreestep.com/routes/"), r["slug"])
        self.assertEqual(len(feed["subjects"]), 8)
        self.assertTrue(feed["news"] and feed["guides"])
        self.assertEqual({x["id"] for x in feed["positions"]}, open_position_ids(self.dir))  # may be none
        # the app shows guides, stories, subject pages and listings itself (11 Oct 2026: the owner did not want taps
        # to open the website), so each one travels whole, with no HTML left for the app to stumble over
        for r in feed["routes"]:
            self.assertTrue(r["how_to_apply"] and r["eligibility"], f"{r['slug']}: no how-to-apply or eligibility")
            # 11 Oct 2026: "USA" and "United States" split the US schools in the app's search
            self.assertNotIn(r["country"], {"USA", "US", "UK", "Czech Republic", "Turkey", "Holland"}, r["slug"])
        for s in feed["subjects"]:
            self.assertGreaterEqual(len(s["picks"]), 5, s["slug"])
            self.assertTrue(s["faq"], s["slug"])
        for doc in feed["guides"] + feed["subjects"]:
            self.assertGreater(len(doc["blocks"]), 8 if doc in feed["guides"] else 2, f"{doc['slug']}: too few blocks")
            for b in doc["blocks"]:
                self.assertIn(b["t"], {"h", "h3", "p", "li", "ol", "q", "table", "ad"}, doc["slug"])
                for text in [b.get("x", "")] + [c for row in b.get("rows", []) + [b.get("head", [])] for c in row]:
                    self.assertNotRegex(text, r"<[a-z/]|\{\{", f"{doc['slug']}: markup left in {text[:60]!r}")
        for n in feed["news"]:
            self.assertTrue(n["body"], n["id"])
            self.assertFalse(any("{{root}}" in p for p in n["body"]), n["id"])
        for p in feed["positions"]:
            self.assertTrue(p["official"].startswith("http") and p["details"], p["id"])
        self.assertTrue(feed["contact"]["email"] and "Position title" in feed["contact"]["position_body"])
        # 11 Oct 2026: the owner wanted students to find any university in the app, Africa and Asia included
        schools = json.loads((self.site / "app" / "schools.json").read_text(encoding="utf-8"))["schools"]
        self.assertGreater(len(schools), 5000)
        by_continent = {}
        for s in schools:
            by_continent[s["continent"]] = by_continent.get(s["continent"], 0) + 1
            self.assertTrue(s["url"].startswith("http"), s["name"])
        self.assertGreater(by_continent.get("Africa", 0), 300)
        self.assertGreater(by_continent.get("Asia", 0), 1000)
        self.assertTrue((self.dir / "data" / "world_universities.LICENSE.txt").exists(), "the MIT licence must travel with the list")
        # US universities say which degree levels and subjects they award (IPEDS); nowhere else has open data for it
        doc = json.loads((self.site / "app" / "schools.json").read_text(encoding="utf-8"))
        offering = [s for s in doc["schools"] if s.get("offers")]
        self.assertGreater(len(offering), 1000)
        self.assertEqual({s["country"] for s in offering}, {"United States"})
        self.assertEqual(doc["levels"], {"b": "Bachelor's", "m": "Master's", "d": "PhD"})
        self.assertTrue(all(0 <= f < len(doc["fields"]) for s in offering for fs in s["offers"].values() for f in fs))
        # 12 Oct 2026: every route has its own photo in the app (the university, or the host country for a national
        # programme), free-licensed and credited, so the lists look the same everywhere
        feed_routes = json.loads((self.site / "app" / "feed-v2.json").read_text(encoding="utf-8"))["routes"]
        for r in feed_routes:
            self.assertTrue(r.get("image", "").startswith("https://degreestep.com/assets/route-"), r["slug"])
            self.assertTrue(r.get("credit") and r.get("image_source", "").startswith("https://commons.wikimedia.org/"), r["slug"])
            self.assertTrue((self.site / "assets" / r["image"].rsplit("/", 1)[1]).exists(), r["slug"])
        # 11 Oct 2026: every university gets a page on DegreeStep before its website (school/?s=<slug>)
        slugs = [s["slug"] for s in doc["schools"]]
        self.assertEqual(len(slugs), len(set(slugs)), "each university needs its own page address")
        school = (self.site / "school" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<meta name="robots" content="noindex">', school)  # one template, ten thousand schools: kept out of search
        self.assertIn('id="schoolConfig"', school)
        self.assertNotIn("school/", (self.site / "sitemap.xml").read_text(encoding="utf-8"))
        board = (self.site / "scholarships" / "index.html").read_text(encoding="utf-8")
        rows = board.split('id="dirList"')[1].split('id="dirPager"')[0]
        self.assertIn('href="../school/?s=', rows)
        self.assertNotIn("Visit site", rows)  # the directory opens our page; the official link sits at its end
        ads = (self.site / "app-ads.txt").read_text(encoding="utf-8")
        self.assertTrue(ads.startswith((self.site / "ads.txt").read_text(encoding="utf-8")))
        self.assertIn("pub-6851724780839114, DIRECT", ads)
        # 7 Nov 2026: OpenX onboarded the app via Open Bidding and deletes the inventory unless app-ads.txt names it;
        # the website's ads.txt stays Google-only, because OpenX does not sell the website's ads
        self.assertIn("openx.com, 648611518, DIRECT, 6a698e2ec38604c6\n", ads)
        self.assertNotIn("openx", (self.site / "ads.txt").read_text(encoding="utf-8"))

    def test_every_field_has_a_subject_page(self):
        # the owner asked for browse-by-subject pages (10 Oct 2026); each needs real guidance, not just a list
        index = self.pages[self.site / "subjects" / "index.html"]
        fields = ["Engineering & Tech", "Computer Science", "Natural Sciences", "Medicine & Health",
                  "Business & Economics", "Social Sciences & Law", "Arts & Humanities", "Agriculture & Environment"]
        for f in fields:
            self.assertIn(f"<h2>{html_mod.escape(f, quote=False)}</h2>", index, f)
        pages = sorted(p for p in (self.site / "subjects").glob("*/index.html"))
        self.assertEqual(len(pages), 8)
        for p in pages:
            text = p.read_text(encoding="utf-8")
            name = p.parent.name
            prose = re.search(r'<article class="prose">(.*?)</article>', text, re.S).group(1)
            self.assertGreater(len(re.sub(r"<[^>]+>", " ", prose).split()), 150, f"{name}: the guidance is too thin")
            self.assertGreaterEqual(text.count('<p class="pick-why">'), 5, f"{name}: too few best fits")
            self.assertIn('"@type": "FAQPage"', text, name)
            self.assertIn('href="../../scholarships/?field=', text, f"{name}: no link to the board's field filter")
            self.assertGreaterEqual(prose.count("<h2>"), 2, f"{name}: no sections of its own")
            self.assertEqual(prose.count("<table"), prose.count('<div class="table-wrap'), f"{name}: a table outside its box is wider than a phone")
            fits = re.search(r'<table class="data fits">(.*?)</table>', text, re.S).group(1)
            self.assertGreaterEqual(fits.count("<tr><td>"), 8, f"{name}: too few programmes compared")
            self.assertNotIn("<td></td>", fits, name)
        self.assertIn('id="fieldGuide"', self.pages[self.site / "scholarships" / "index.html"])
        self.assertIn('href="subjects/">Funding by subject</a>', self.pages[self.site / "index.html"])

    def test_writeup_sections_are_shown_in_full(self):
        # 31 Dec 2026: AdSense called the site low value, so the most visited routes say how applicants are scored
        shown = 0
        for path in sorted((ROOT / "content" / "routes").glob("*.json")):
            sections = json.loads(path.read_text(encoding="utf-8")).get("sections")
            page = self.site / "routes" / path.stem / "index.html"
            if not sections or not page.exists():
                continue
            shown += 1
            text = page.read_text(encoding="utf-8")
            for s in sections:
                self.assertIn(f"<h2>{html_mod.escape(s['h'], quote=False)}</h2>", text.replace("&#x27;", "'").replace("&quot;", '"'), path.stem)
            self.assertNotIn("**", re.search(r'<article class="prose">(.*?)</article>', text, re.S).group(1), path.stem)
            self.assertLess(text.index("How to apply</h2>"), text.index(html_mod.escape(sections[0]["h"], quote=False).split("'")[0]), path.stem)
        self.assertGreaterEqual(shown, 15)

    def test_board_knows_which_nationalities_can_apply(self):
        # the owner asked for a "who can apply" filter (10 Oct 2026); the lists copy each scheme's official page
        doc = json.loads((self.dir / "data" / "eligibility.json").read_text(encoding="utf-8"))
        # the update robot can add a route before anyone writes its rule; until then it reads as check-your-country
        self.assertGreaterEqual(len(set(doc["routes"]) & {r["slug"] for r in source_routes(self.dir)}), 54)
        js = (self.site / "data" / "data.js").read_text(encoding="utf-8")
        routes = json.loads(js[len("window.SCHOLAR_DATA = "):].rstrip().rstrip(";"))
        cjs = (self.site / "data" / "countries.js").read_text(encoding="utf-8")
        countries = json.loads(cjs[len("window.SCHOLAR_COUNTRIES = "):].rstrip().rstrip(";"))
        by = {r["slug"]: r["open"] for r in routes}

        def can(slug, country):
            o, i = by[slug], countries.index(country)
            return "check" if "c" in o else (i not in o["x"]) if "x" in o else (i in o["o"])

        self.assertTrue(can("commonwealth-masters-scholarships", "Ghana"))
        self.assertFalse(can("commonwealth-masters-scholarships", "Germany"))
        self.assertFalse(can("swedish-institute-scholarships", "Ghana"))
        self.assertTrue(can("swedish-institute-scholarships", "Nigeria"))
        self.assertTrue(can("mastercard-foundation-scholars-asu", "Kenya"))
        self.assertFalse(can("mastercard-foundation-scholars-asu", "India"))
        self.assertFalse(can("danish-government-scholarships", "Germany"))
        self.assertFalse(can("gates-cambridge-scholarship", "United Kingdom"))
        self.assertTrue(can("mit", "North Korea"))
        self.assertEqual(can("daad-scholarships", "Ghana"), "check")
        board = (self.site / "scholarships" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<select id="natSel">', board)
        page = (self.site / "routes" / "commonwealth-masters-scholarships" / "index.html").read_text(encoding="utf-8")
        self.assertIn("<summary>See all 43</summary>", page)
        self.assertIn('<a href="https://cscuk.fcdo.gov.uk/scholarships/commonwealth-masters-scholarships/" target="_blank" rel="noopener">Official list</a>', page)
        mit = (self.site / "routes" / "mit" / "index.html").read_text(encoding="utf-8")
        self.assertIn("<p>Every nationality can apply.</p>", mit)

    def test_no_page_repeats_the_checked_claims(self):
        # the owner asked for these gone (5 Oct 2026): verification is explained once, on How we verify,
        # and no page tells readers how the research is done
        banned = re.compile(r"checked against (its|the) official page|checked against official sources|checked on official pages|each (one |route )?(is |was )?checked|source-checked|"
                            r"every figure was checked|no account needed|nothing is updated silently|"
                            r"help of AI|including AI models|automated and AI|automated (check|search)|drafts are done", re.I)
        research = re.compile(r"help of AI|including AI models|automated and AI|automated (check|search)|drafts are done", re.I)
        home = self.pages[self.site / "index.html"]
        for line in ("How often is it updated", "re-checked every month", "no account to create", "Is DegreeStep free",
                     "How do you check the information"):
            self.assertNotIn(line, home, "the home page FAQ explains the site to itself")
        for path, text in self.pages.items():
            if path.parent.name == "editorial-policy":
                m = research.search(text)
                self.assertIsNone(m, f"editorial-policy: {m.group(0) if m else ''}")
                continue
            m = banned.search(text)
            self.assertIsNone(m, f"{path.relative_to(self.site)}: {m.group(0) if m else ''}")

    def test_home_page_carries_the_bing_verification_tag(self):
        # Bing Webmaster Tools checks this tag on the home page (9 Oct 2026); without it the site falls out of Bing's tools
        home = self.pages[self.site / "index.html"]
        self.assertTrue('<meta name="msvalidate.01" content="3AB2C31D0CAC546EF960DE446F493EF4">' in home)
        self.assertEqual([p for p, t in self.pages.items() if "msvalidate.01" in t], [self.site / "index.html"])

    def test_every_page_fits_a_search_result(self):
        # Bing Webmaster Tools (10 Oct 2026) flagged 88 titles over 70 characters and 111 descriptions outside 25-160
        # as errors; short search text lives in meta_title / meta_description, and the visible headings stay long
        for path, text in self.pages.items():
            if 'name="robots" content="noindex"' in text:
                continue
            where = path.relative_to(self.site)
            title = html_mod.unescape(re.search(r"<title>(.*?)</title>", text, re.S).group(1))
            desc = html_mod.unescape(re.search(r'<meta name="description" content="(.*?)"', text, re.S).group(1))
            self.assertLessEqual(len(title), 70, f"{where}: {title}")
            self.assertTrue(25 <= len(desc) <= 160, f"{where}: {len(desc)} characters: {desc}")
        nl = self.pages[self.site / "countries" / "netherlands" / "index.html"]
        self.assertIn("<title>Netherlands university fees and costs for international students</title>", nl)
        self.assertIn("<h1>The Netherlands: tuition, application fees and the scholarships that cover them</h1>", nl)

    def test_home_programme_list_folds_away(self):
        # 9 Nov 2026: "listed programs also make the site bulky": the best-known programmes show, the rest fold behind
        # one "Show all" so the links stay on the page; the board's search can suggest guides and lists
        home = self.pages[self.site / "index.html"]
        section = re.search(r'<h2 class="lp-h2">Programmes on DegreeStep</h2>(.*?)</section>', home, re.S).group(1)
        visible, folded = section.split('<details class="lp-progs-more">')
        self.assertLessEqual(visible.count("<li>"), 12)
        programmes = [r for r in source_routes(self.dir) if r["kind"] == "program"]
        self.assertIn(f"Show all {len(programmes)} programmes", folded)
        for r in programmes:
            self.assertIn(f'href="routes/{r["slug"]}/"', section, r["slug"])
        board = self.pages[self.site / "scholarships" / "index.html"]
        self.assertIn('id="pageHits"', board)
        self.assertIn('"u": "no-application-fee/"', board)

    def test_no_application_fee_list_has_its_own_page(self):
        # 9 Nov 2026, the owner: "where did you put the free application, can you list it independently". One data file
        # feeds both the page and the guide's table, every university opens our own page first, and the menu links it
        doc = json.loads((ROOT / "data" / "no_application_fee.json").read_text(encoding="utf-8"))
        entries = doc["entries"]
        self.assertGreaterEqual(len(entries), 21)
        page = self.pages[self.site / "no-application-fee" / "index.html"]
        guide = self.pages[self.site / "guides" / "universities-with-no-application-fee" / "index.html"]
        self.assertNotIn("{{NO_FEE_TABLE}}", guide)
        self.assertIn('href="../../no-application-fee/"', guide)
        self.assertEqual(page.count('class="tile"'), len(entries))
        for x in entries:
            name = html_mod.escape(x["name"], quote=False)
            own = f'routes/{x["route"]}/' if x.get("route") else f'school/?s={x["school"]}'
            self.assertIn(f'href="../{own}"', page, x["name"])
            self.assertIn(f'href="../../{own}">{name}</a>', guide, x["name"])
            self.assertIn(f'href="{x["source"]}"', page, x["name"])
        self.assertIn('href="no-application-fee/"', self.pages[self.site / "index.html"])
        self.assertIn("no-application-fee/</loc>", (self.site / "sitemap.xml").read_text(encoding="utf-8"))

    def test_advertise_page_sets_the_rules_for_sponsored_spots(self):
        # 9 Nov 2026: sponsored spots, open to any university or programme that pays ("just let it be open"). The page
        # that sells them is short, How we verify points to it, every footer links it, and with no spot booked nothing
        # labelled Sponsored appears anywhere
        page = self.pages[self.site / "advertise" / "index.html"]
        for text in ("Sponsored", "mailto:hello@degreestep.com?subject=Sponsored%20spot%20on%20DegreeStep"):
            self.assertIn(text, page)
        self.assertIn('href="../advertise/"', self.pages[self.site / "editorial-policy" / "index.html"])
        self.assertIn('href="advertise/">Advertise</a>', self.pages[self.site / "index.html"])
        # and a button beside Menu on every page, so it is seen on arrival
        for p, text in self.pages.items():
            if '<header class="topbar">' in text:
                self.assertRegex(text, r'</details><a class="adv-btn" href="(https://degreestep\.com/|(\.\./)*)advertise/">Advertise</a></div>', p)
        # 31 Dec 2026: a page of 64 words for advertisers is not one to offer in search
        self.assertNotIn("advertise/</loc>", (self.site / "sitemap.xml").read_text(encoding="utf-8"))
        self.assertIn('<meta name="robots" content="noindex">', page)
        if not json.loads((ROOT / "data" / "sponsored.json").read_text(encoding="utf-8"))["entries"]:
            for p, text in self.pages.items():
                if p.parent.name != "advertise":
                    self.assertNotIn('class="sponsored"', text, p)

    def test_ezoic_scripts_load_first_on_ad_pages_only(self):
        # 9 Nov 2026, Ezoic Incubator: its consent scripts must load first and not be delayed, then the header script.
        # Each carries the build's nonce or the CSP blocks it. Pages without ads (privacy, 404) carry none of it, and
        # local builds never fetch Ezoic's ads.txt, so ads.txt stays the AdSense line alone
        home = self.pages[self.site / "index.html"]
        nonce = re.search(r"'nonce-([^']+)'", home).group(1)
        order = [home.index(f'<script data-cfasync="false" nonce="{nonce}" src="https://cmp.gatekeeperconsent.com/min.js">'),
                 home.index(f'<script data-cfasync="false" nonce="{nonce}" src="https://the.gatekeeperconsent.com/cmp.min.js">'),
                 home.index(f'<script async nonce="{nonce}" src="https://www.ezojs.com/ezoic/sa.min.js">'),
                 home.index("<title>")]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("gatekeeperconsent", self.pages[self.site / "privacy" / "index.html"])
        self.assertNotIn("gatekeeperconsent", self.pages[self.site / "404.html"])
        self.assertEqual((self.site / "ads.txt").read_text(encoding="utf-8"),
                         "google.com, pub-6851724780839114, DIRECT, f08c47fec0942fa0\n")

    def test_us_uk_guide_cites_official_sources(self):
        # 9 Nov 2026: "study in Europe for free" for American and British readers, the higher-paying audience. Every
        # claim that differs for them rests on an official page, and the page keeps its ad spaces and FAQ
        page = self.pages[self.site / "guides" / "study-in-europe-free-us-uk-students" / "index.html"]
        for src in ("https://www.daad.de/", "https://www.germany.info/", "https://uk.diplo.de/", "https://fsapartners.ed.gov/",
                    "https://www.universiteitleiden.nl/", "https://www.tcd.ie/", "https://www.gov.uk/student-finance/"):
            self.assertIn(f'href="{src}', page, src)
        self.assertIn('href="../../routes/erasmus-mundus-joint-masters/"', page)
        self.assertIn('"@type": "FAQPage"', page)
        self.assertIn("pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=", page)

    def country_part(self, country, lang=""):
        """A country's own part of the page it shares with its neighbours."""
        doc = json.loads((self.dir / "data" / "nationality_pages.json").read_text(encoding="utf-8"))
        p = next(x for x in doc["pages"] if x["country"] == country)
        slug = re.sub(r"[^a-z]+", "-", country.lower().replace("ü", "u"))
        page = self.pages[self.site / lang / "for" / "index.html" if lang else self.site / "for" / p["group"] / "index.html"]
        return page.split(f'<section class="nat-part" id="{slug}">', 1)[1].split("</section>", 1)[0], page, slug, p

    def test_nationality_pages_answer_who_can_apply(self):
        # every yes and no comes from eligibility.json's official lists, so a page never offers a scholarship its
        # readers cannot get
        elig = json.loads((self.dir / "data" / "eligibility.json").read_text(encoding="utf-8"))
        doc = json.loads((self.dir / "data" / "nationality_pages.json").read_text(encoding="utf-8"))
        by_list = {s: elig["lists"][x["list"]]["countries"] for s, x in elig["routes"].items() if "list" in x}
        live = {p.parent.name for p in self.site.glob("routes/*/index.html")}
        sitemap = (self.site / "sitemap.xml").read_text(encoding="utf-8")
        index = self.pages[self.site / "for" / "index.html"]
        self.assertEqual(len(doc["groups"]), 7)
        for g in doc["groups"]:
            page = self.pages[self.site / "for" / g["slug"] / "index.html"]
            here = [p["country"] for p in doc["pages"] if p["group"] == g["slug"]]
            self.assertGreaterEqual(len(here), 3, g["slug"])
            self.assertIn(f"https://degreestep.com/for/{g['slug']}/</loc>", sitemap)
            self.assertIn(f'<h2><a href="{g["slug"]}/">', index)
            self.assertIn("pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=", page)
            listed = page.split("Limited to some countries</h2>", 1)[1].split('<h2 class="section-title">')[0].split('<div class="prose">')[0]
            for slug, names in by_list.items():
                can = [c for c in here if c in names]
                if slug not in live:
                    continue
                row = re.search(rf'<a class="row" href="[./]*routes/{slug}/">.*?</a>', listed, re.S)
                self.assertEqual(bool(row), bool(can), (g["slug"], slug))
                if row:
                    who = html_mod.unescape(re.search(r'<div class="row-meta row-who">(.*?)</div>', row.group(0)).group(1))
                    if len(can) == len(here):
                        self.assertEqual(who, "Every country on this page", slug)
                    else:
                        for c in here:
                            self.assertEqual(bool(re.search(rf"\b{re.escape(c)}\b", who)), c in can, (slug, c))
        india, page, _, _ = self.country_part("India")
        self.assertIn("<h2>Indian students</h2>", india)
        self.assertIn('href="../../scholarships/?nat=India"', india)
        self.assertIn('<a href="#india">India</a>', page)
        us = self.country_part("United States")[1]
        # a college whose aid excludes US citizens is named with the citizens it leaves out
        self.assertRegex(us, r'routes/bowdoin-college/">[^<]*</a>: not for citizens of the United States')
        self.assertIn('<a href="../for/">By nationality</a>', self.pages[self.site / "guides" / "index.html"])

    def test_old_country_addresses_lead_to_the_countrys_part(self):
        # 31 Dec 2026: 53 pages that were mostly the same lists became seven. AdSense had turned the site down for low
        # value content a third time, and its help says to put pages that repeat each other into one
        doc = json.loads((self.dir / "data" / "nationality_pages.json").read_text(encoding="utf-8"))
        langs = json.loads((self.dir / "data" / "nationality_i18n.json").read_text(encoding="utf-8"))["languages"]
        sitemap = (self.site / "sitemap.xml").read_text(encoding="utf-8")
        want = {}
        for p in doc["pages"]:
            part, page, slug, _ = self.country_part(p["country"])
            want[self.site / "for" / slug / "index.html"] = f"https://degreestep.com/for/{p['group']}/#{slug}"
            for lang, x in langs.items():
                if p["country"] in x["countries"] and len(x["countries"]) > 1:
                    self.country_part(p["country"], lang)
                    want[self.site / lang / "for" / slug / "index.html"] = f"https://degreestep.com/{lang}/for/#{slug}"
        self.assertEqual(set(self.moved), set(want))
        self.assertEqual(len(want), 53 + 12)
        for p, url in want.items():
            self.assertIn(f'<meta http-equiv="refresh" content="0; url={url}">', self.moved[p])
            self.assertIn(f'<link rel="canonical" href="{url.split("#")[0]}">', self.moved[p])
            self.assertNotIn("noindex", self.moved[p])  # Google has to read the page to follow it
            self.assertNotIn(f"https://degreestep.com/{p.parent.relative_to(self.site).as_posix()}/</loc>", sitemap)
        # and nothing on the site still points at an old address
        old = {p.parent.relative_to(self.site).as_posix() + "/" for p in want}
        for p, page in self.pages.items():
            here = "https://degreestep.com/" + p.relative_to(self.site).as_posix()
            for href in set(re.findall(r'href="([^"#?]*)["#?]', page)):
                self.assertNotIn(urljoin(here, href).replace("https://degreestep.com/", ""), old, p)

    def test_nationality_pages_in_the_readers_language(self):
        # each translation says what the English page says, in the same yes and no. A language read in one country has
        # a page for that country; one read in several has one page for them all
        vi = self.pages[self.site / "vi" / "for" / "vietnam" / "index.html"]
        en, page, _, _ = self.country_part("Vietnam")
        self.assertIn('<html lang="vi"', vi)
        self.assertIn("<h1>Học bổng toàn phần cho sinh viên Việt Nam</h1>", vi)
        self.assertIn('href="../../vi/for/vietnam/" hreflang="vi" lang="vi">Tiếng Việt</a>', en)
        self.assertIn('href="../../../for/east-southeast-asia/#vietnam" hreflang="en" lang="en">English</a>', vi)
        self.assertNotIn("Next call not yet announced", vi)
        for lang, first in (("es", "mexico"), ("fr", "senegal"), ("pt", "brazil")):
            both = self.pages[self.site / lang / "for" / "index.html"]
            self.assertIn(f'<html lang="{lang}"', both)
            self.assertIn(f'<section class="nat-part" id="{first}">', both)
            self.assertNotIn("Next call not yet announced", both)
            self.assertIn("pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=", both)
        for path in ("id/for/indonesia", "de/for/germany", "ja/for/japan", "ko/for/south-korea", "tr/for/turkiye"):
            one = self.pages[self.site / path / "index.html"]
            self.assertIn(f'<html lang="{path[:2]}"', one)
            self.assertIn("pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=", one)
        sitemap = (self.site / "sitemap.xml").read_text(encoding="utf-8")
        self.assertIn("https://degreestep.com/ja/for/japan/", sitemap)
        self.assertIn("https://degreestep.com/es/for/</loc>", sitemap)

    def test_nationality_pages_say_something_of_their_own(self):
        # 22 Dec 2026: every country's part holds facts true of that country only, and no two tell the same story
        notes = json.loads((self.dir / "data" / "nationality_notes.json").read_text(encoding="utf-8"))["countries"]
        pages = json.loads((self.dir / "data" / "nationality_pages.json").read_text(encoding="utf-8"))["pages"]
        phrases, seen = {}, {}
        for p in pages:
            n = notes[p["country"]]
            text = re.sub(r"\]\([^)]*\)", "", " ".join([n["intro"]] + [x for s in n["sections"] for x in s])).lower().split()
            self.assertGreaterEqual(len(text), 100, p["country"])
            phrases[p["country"]] = {tuple(text[i:i + 8]) for i in range(len(text) - 7)}
            for x in [n["intro"]] + [s[0] for s in n["sections"] if len(s[0].split()) > 5]:
                self.assertNotIn(x, seen, (p["country"], seen.get(x)))
                seen[x] = p["country"]
        names = sorted(phrases)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                self.assertLess(len(phrases[a] & phrases[b]) / min(len(phrases[a]), len(phrases[b])), .05, (a, b))
        thailand, page, _, _ = self.country_part("Thailand")
        self.assertIn(html_mod.escape(notes["Thailand"]["intro"], quote=True), thailand)
        self.assertNotIn("](r:", page)

        def answer(country, rule):
            """What the paperwork table says for a country, from data/nationality_rules.json."""
            table = self.country_part(country)[1].split("<h2>Visas and paperwork</h2>", 1)[1].split("</table>", 1)[0]
            block = next((x for x in table.split('<tr><th scope="rowgroup"')[1:] if rule in x), "")
            for who, text in re.findall(r"<td>([^<]*)</td><td>([^<]*)</td>", block):
                if who == "All of them" or re.search(rf"\b{re.escape(country)}\b", html_mod.unescape(who)):
                    return html_mod.unescape(text)
            return None
        self.assertEqual(answer("Thailand", "Stamping documents"), "Embassy legalisation for now; apostille from Feb 28, 2027"
                         if dt.date.today() < dt.date(2027, 2, 28) else "Apostille")
        self.assertEqual(answer("Japan", "Germany: student visa"), "Not needed: apply for the residence permit once you're there")
        self.assertIsNone(answer("Ireland", "TB test for a UK student visa"))
        self.assertIn("Needed with", answer("India", "Germany: APS certificate"))
        self.assertIsNone(answer("Nepal", "Germany: APS certificate"))

    def test_nobody_is_sent_to_a_deadline_that_has_passed(self):
        # 31 Dec 2026: 31 rounds had closed since their pages were written, and the pages still said "apply by". The
        # build now brings the wording up to date each day, on the site and in the app
        sys.path.insert(0, str(ROOT))
        import build as rules
        checked = 0
        for path, page in self.pages.items():
            if page[:300].count('<html lang="en"') != 1 or "routes" not in path.parts:
                continue
            main = re.search(r"<main.*?</main>", page, re.S).group(0)
            for bit in re.split(r"<[^>]+>", re.sub(r"<(script|style|svg)\b.*?</\1>", " ", main, flags=re.S)):
                self.assertEqual(rules.stale_sentences(html_mod.unescape(bit)), [], path)
            checked += 1
        self.assertGreater(checked, 200)
        feed = json.loads((self.site / "app" / "feed-v2.json").read_text(encoding="utf-8"))
        self.assertGreater(len(feed["routes"]), 200)
        for x in feed["routes"]:
            for bit in [x["summary"], x["deadline"], *x["how_to_apply"], *x["eligibility"], *x["watch_out"]]:
                self.assertEqual(rules.stale_sentences(bit), [], x["slug"])

    def test_the_wording_of_a_closed_round(self):
        sys.path.insert(0, str(ROOT))
        import build as rules
        day = dt.date(2027, 3, 1)
        self.assertEqual(rules.settle_text("Submit it by 1 December 2026, 23:59 CET.", day), "Submit it by the deadline.")
        self.assertEqual(rules.settle_text("Submit it by 1 April 2027.", day), "Submit it by 1 April 2027.")
        self.assertEqual(rules.mark_closed("Apply by 8 January 2027, 13:00 CET, for a place.", day),
                         "Apply by 8 January 2027, 13:00 CET (now closed), for a place.")
        for fine in ("Tests must be dated on or after 1 December 2024.", "Decisions for this round are due on 14 February 2027.",
                     "Vietnam joined on 11 September 2026, for every application.", "Apply by 1 February 2027 or 1 April 2027."):
            self.assertEqual(rules.mark_closed(fine, day), fine)
        route = {"slug": "x", "funding": "Pays the fees.", "deadline": "Dec 1, 2026", "deadlines": [{"y": 2026, "m": 12, "d": 1}]}
        rules.settle_deadlines(route, today=day)
        self.assertEqual((route["deadline"], route["closed_on"], route["tbc"]), ("Last round closed Dec 1, 2026", dt.date(2026, 12, 1), True))
        n = rules.settle_writeup({"summary": "It pays the fees. Apply by 1 December 2026.", "how_to_apply": ["Apply by 1 December 2026."],
                                  "faq": [{"q": "When?", "a": "The deadline is 1 December 2026."}]}, route, day)
        self.assertEqual(n["summary"], "It pays the fees. The last round closed on 1 December 2026.")
        self.assertEqual(n["how_to_apply"], ["Apply by the deadline."])
        self.assertEqual(n["faq"][0]["a"], "The last round closed on 1 December 2026, and the next has not been announced.")

    def test_facts_box_is_true_for_each_programme(self):
        # until 22 Dec 2026 every programme said "you win the scholarship and take it to a university that admits you", which
        # is wrong for nearly all of them, and one-subject master's said "Any discipline may apply"
        routes = {r["slug"]: r for r in source_routes(self.dir)}
        fact = lambda page, dt_: html_mod.unescape(re.sub(r"<[^>]+>", " ", re.search(rf"<dt>{dt_}</dt><dd>(.*?)</dd>", page, re.S).group(1)))
        payers = {}
        for slug, r in routes.items():
            page = self.pages[self.site / "routes" / slug / "index.html"]
            payer, fields = fact(page, "Who pays"), fact(page, "Fields")
            self.assertNotIn("take it to a university that admits you", payer, slug)
            single = "-erasmus-mundus" in slug
            if single:
                self.assertIn("The European Union", payer, slug)
            elif r["kind"] == "program":
                self.assertNotIn(payer, payers, (slug, payers.get(payer)))  # each is written for its own scheme
                payers[payer] = slug
            if single or len(r["fields"]) == 1:
                self.assertNotIn("Any discipline", fields, slug)
                self.assertIn(r["fields"][0], fields, slug)
        self.assertGreater(len(payers), 35)
        # the home page's boarding pass says who may board
        home = self.pages[self.site / "index.html"]
        boarding = re.search(r'<a class="pass" href="routes/([^/]+)/">.*?<small>From</small>([^<]+)<', home, re.S)
        if boarding:
            rule = json.loads((self.dir / "data" / "eligibility.json").read_text(encoding="utf-8"))["routes"][boarding.group(1)]
            self.assertEqual(boarding.group(2), "Any country" if rule.get("all") else "Eligible countries")

    def test_no_nearly_empty_page_is_offered_to_search(self):
        # AdSense turned the site down for low value content in Oct 2026; /partners/ was a single card in the index
        sitemap = (self.site / "sitemap.xml").read_text(encoding="utf-8")
        for url in re.findall(r"<loc>https://degreestep\.com/([^<]*)</loc>", sitemap):
            page = self.pages[self.site / url / "index.html"]
            main = re.sub(r"<(script|style|svg|template)\b.*?</\1>", " ", re.search(r"<main.*?</main>", page, re.S).group(0), flags=re.S)
            text = re.sub(r"\s+", " ", html_mod.unescape(re.sub(r"<[^>]+>", " ", main)))
            self.assertGreater(len(text), 350, url or "home")  # characters, as Chinese, Japanese and Thai have no spaces

    def test_updated_news_says_so(self):
        # a rewritten story shows its new date to readers, to Google and in the sitemap, and keeps its first one
        stories = json.loads((self.dir / "content" / "news.json").read_text(encoding="utf-8"))
        changed = [n for n in stories if n.get("updated")]
        self.assertTrue(changed)
        sitemap = (self.site / "sitemap.xml").read_text(encoding="utf-8")
        for n in stories:
            page = self.pages[self.site / "news" / n["id"] / "index.html"]
            last = n.get("updated") or n["date"]
            self.assertEqual(f'Updated <time datetime="{last}">' in page, "updated" in n, n["id"])
            self.assertIn(f'"datePublished": "{n["date"]}"', page)
            self.assertIn(f'"dateModified": "{last}"', page)
            self.assertRegex(sitemap, rf'/news/{re.escape(n["id"])}/</loc>\s*<lastmod>{last}</lastmod>')

    def test_shared_pages_speak_to_every_nationality(self):
        # 22 Dec 2026, the owner: "the website is international, dont make it about me and my country and continet".
        # A question on a page everyone reads never assumes one nationality; the /for/ pages are where that belongs
        pages = json.loads((self.dir / "data" / "nationality_pages.json").read_text(encoding="utf-8"))["pages"]
        demonyms = "|".join(sorted(p["demonym"] for p in pages if p["demonym"] not in ("American", "British", "Australian", "German",
                                   "French", "Dutch", "Irish", "Italian", "Japanese", "Chinese", "Korean", "Polish", "Spanish")))
        countries = "|".join(sorted(p["country"] for p in pages))
        one = re.compile(rf"\b(?:Can|Do|Are) (?:{demonyms})s?\b|\bIs (?:{countries}) (?:eligible|on)\b|\bapply from (?:{countries})\b")
        asked = 0
        for folder in ("routes", "countries"):
            for f in (self.dir / "content" / folder).glob("*.json"):
                for x in json.loads(f.read_text(encoding="utf-8")).get("faq") or []:
                    asked += 1
                    self.assertNotRegex(x["q"], one, f.name)
        self.assertGreater(asked, 300)
        self.assertNotIn("“Ghana”", (self.dir / "src" / "assets" / "app.js").read_text(encoding="utf-8"))

    def test_guides_in_the_readers_language(self):
        # 10 Nov 2026: the motivation-letter guide in nine languages. Each translation names the English edition it
        # translates, the English guide and its translations point at each other, and the translated nationality page
        # links the guides in its language
        en = self.pages[self.site / "guides" / "motivation-letter" / "index.html"]
        vi = self.pages[self.site / "vi" / "guides" / "motivation-letter" / "index.html"]
        self.assertIn('<html lang="vi"', vi)
        self.assertIn("<h1>Cách viết thư động lực giành được học bổng</h1>", vi)
        for lang in ("vi", "id", "es", "pt", "fr", "de", "ja", "ko", "tr"):
            alt = f'<link rel="alternate" hreflang="{lang}" href="https://degreestep.com/{lang}/guides/motivation-letter/">'
            self.assertIn(alt, en)
            self.assertIn(alt, vi)
            page = self.pages[self.site / lang / "guides" / "motivation-letter" / "index.html"]
            self.assertIn("pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=", page)
            article = lambda h: re.search(r'<article class="prose">(.*?)</article>', h, re.S).group(1)
            self.assertEqual(article(page).count("<h2"), article(en).count("<h2"), lang)
        self.assertIn('href="../../vi/guides/motivation-letter/" hreflang="vi" lang="vi">Tiếng Việt</a>', en)
        self.assertIn('href="../../../vi/guides/motivation-letter/"', self.pages[self.site / "vi" / "for" / "vietnam" / "index.html"])
        ja = self.pages[self.site / "ja" / "guides" / "motivation-letter" / "index.html"]
        self.assertNotIn("1分で読めます", ja)

    def test_language_button_on_every_page(self):
        # 10 Nov 2026: "where is the button for that ... to select the language". A globe beside the theme button lists
        # every language; it opens the page's own translation when there is one, otherwise that language's page
        langs = json.loads((self.dir / "data" / "nationality_i18n.json").read_text(encoding="utf-8"))["languages"]
        for path, html in self.pages.items():
            if path.as_posix().endswith(WIDGET):
                continue
            self.assertEqual(html.count('<details class="lang-menu">'), 1, path)
            panel = html[html.index('<details class="lang-menu">'):html.index('</details>', html.index('<details class="lang-menu">'))]
            self.assertEqual(panel.count("<li>"), len(langs) + 1, path)
        en = self.pages[self.site / "for" / "east-southeast-asia" / "index.html"]
        self.assertIn('<a href="../../vi/for/vietnam/" hreflang="vi" lang="vi">Tiếng Việt</a>', en)
        self.assertIn('<a href="../../id/" hreflang="id" lang="id">Bahasa Indonesia</a>',
                      self.pages[self.site / "for" / "south-asia" / "index.html"])
        vi = self.pages[self.site / "vi" / "for" / "vietnam" / "index.html"]
        self.assertIn('<a href="../../../for/east-southeast-asia/#vietnam" hreflang="en" lang="en">English</a>', vi)
        self.assertIn('lang="vi" aria-current="true">Tiếng Việt</a>', vi)
        index = self.pages[self.site / "vi" / "index.html"]
        self.assertIn('<meta name="robots" content="noindex">', index)
        self.assertIn('href="for/vietnam/"', index)
        self.assertIn('href="guides/motivation-letter/"', index)
        self.assertNotIn("https://degreestep.com/vi/<", (self.site / "sitemap.xml").read_text(encoding="utf-8"))

    def test_scholarship_passport_index(self):
        # 29 Dec 2026: every passport ranked by how many listed programmes its holders may apply for. The numbers are
        # recounted here from eligibility.json on their own, so the page can never rank a country wrongly
        elig = json.loads((self.dir / "data" / "eligibility.json").read_text(encoding="utf-8"))
        passports = json.loads((self.dir / "data" / "passports.json").read_text(encoding="utf-8"))
        routes = {r["slug"]: r for r in source_routes(self.dir)}
        page = self.pages[self.site / "scholarship-passport-index" / "index.html"]
        settled = {s: elig["routes"][s] for s in routes if "check" not in elig["routes"].get(s, {"check": ""})}

        def open_to(rule, country):
            named = set(rule.get("except", []))
            for g in rule.get("except_groups", []) + rule.get("groups", []):
                named |= set(elig["groups"][g]["countries"])
            if "list" in rule:
                named |= set(elig["lists"][rule["list"]]["countries"])
            return (country not in named) if "all" in rule else (country in named)
        want = {c: sum(open_to(rule, c) for rule in settled.values()) for c in passports["passports"]}
        data = json.loads(re.search(r'<script type="application/json" id="spi-data">(.*?)</script>', page, re.S).group(1))
        self.assertEqual({r[1]: r[5] for r in data["rows"]}, want)
        self.assertEqual(data["total"], len(settled))
        for r in data["rows"]:
            self.assertEqual(r[3], 1 + sum(n > r[5] for n in want.values()), r[1])
            self.assertEqual(r[4], int(sum(n == r[5] for n in want.values()) > 1), r[1])
        # everything is in the page without the script: one row and one tile each, and the CSV says the same
        self.assertEqual(len(re.findall(r'<tr id="p-', page)), len(want))
        codes = {v[0].lower() for v in passports["passports"].values()}
        self.assertEqual(len(codes), len(want))
        # the map is every country's own flag, with its number under it (the owner asked for country colours, 29 Dec 2026)
        tiles = re.findall(r'<a class="spi-tile"[^>]*aria-label="([^"]*), (?:joint )?\d+\w\w, (\d+) of \d+"><svg class="flag flag-([a-z]{2})"[^>]*><use href="\.\./assets/flags\.svg\?v=[^"#]+#([a-z]{2})"/></svg><span>(\d+)</span></a>', page)
        self.assertEqual({html_mod.unescape(t[0]): (int(t[1]), t[2], t[3], int(t[4])) for t in tiles},
                         {c: (want[c], v[0].lower(), v[0].lower(), want[c]) for c, v in passports["passports"].items()})
        flags = (self.site / "assets" / "flags.svg").read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r'<symbol id="([a-z]{2})"', flags)), codes)
        csv_text = (self.site / "data" / "scholarship-passport-index.csv").read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual({x.split(",")[1]: int(x.split(",")[4]) for x in csv_text[1:]}, want)
        dataset = next(d for d in map(json.loads, re.findall(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', page, re.S))
                       if d["@type"] == "Dataset")
        # Search Console, 30 Dec 2026: 'Missing field "license"'. It names our own terms page, which must exist
        self.assertEqual(dataset["license"]["url"], "https://degreestep.com/terms/")
        self.assertIn(self.site / "terms" / "index.html", self.pages)
        self.assertIn("assets/share-passport-index.jpg", page)
        self.assertIn("https://degreestep.com/scholarship-passport-index/", (self.site / "sitemap.xml").read_text(encoding="utf-8"))
        # each country page carries its own place, and the home page has the way in
        place = {r[1]: ("joint " if r[4] else "") + str(r[3]) for r in data["rows"]}
        for country, folder in (("Ghana", "ghana"), ("India", "india"), ("United States", "united-states")):
            line = re.search(r'<p class="spi-line">.*?</p>', self.country_part(country)[0]).group(0)
            self.assertIn(f'scholarship-passport-index/?country={folder}"', line)
            self.assertIn(place[country], line.lower())
        self.assertIn('<form class="spi-ask" action="scholarship-passport-index/" method="get">', self.pages[self.site / "index.html"])

    def test_deadlines_widget_for_other_websites(self):
        # 9 Nov 2026: a free widget schools, universities and blogs put on their own sites. It stays out of search and
        # carries no ads or trackers; it links back with utm tags; the page that hands out the code is in the footer
        widget = self.pages[self.site / "embed" / "deadlines" / "index.html"]
        self.assertIn('<meta name="robots" content="noindex">', widget)
        for absent in ("googlesyndication", "googletagmanager", "ezojs", "gatekeeperconsent"):
            self.assertNotIn(absent, widget)
        self.assertIn("utm_source=widget", widget)
        self.assertRegex(widget, r'<script nonce="[^"]+">window\.DS_C=\[')
        self.assertIn('href="https://apps.apple.com/app/id', widget)
        sitemap = (self.site / "sitemap.xml").read_text(encoding="utf-8")
        self.assertNotIn("embed/deadlines/", sitemap)
        self.assertIn("https://degreestep.com/embed/<", sitemap)
        tool = self.pages[self.site / "embed" / "index.html"]
        self.assertIn('<option value="India">India</option>', tool)
        self.assertIn('src="../embed/deadlines/"', tool)
        self.assertIn('<a href="../embed/">Add to your website</a>', self.pages[self.site / "guides" / "index.html"])

    def test_fintiba_partner_links_are_labelled(self):
        # 10 Nov 2026: Fintiba accepted us as a partner. Every link to it is marked sponsored and carries a short
        # rel="sponsored" (he asked, 10 Nov, for no visible label beside the links), and the privacy and editorial
        # policies name the partnership
        found = 0
        for path, html in self.pages.items():
            for m in re.finditer(r'<a [^>]*href="https://partner\.fintiba\.com/degreestep"[^>]*>', html):
                found += 1
                self.assertIn('rel="sponsored noopener"', m.group(0), path)
        self.assertGreaterEqual(found, 3)
        self.assertIn("https://www.fintiba.com/data-protection", self.pages[self.site / "privacy" / "index.html"])
        self.assertIn('Fintiba is a DegreeStep <a href="../partners/">partner</a>', self.pages[self.site / "editorial-policy" / "index.html"])
        # the offer has its own page and Share button; a share shows the offer, never the word partner
        offer = self.pages[self.site / "blocked-account-germany" / "index.html"]
        self.assertEqual(offer.count('<details class="share"'), 1)
        self.assertIn('data-url="https://degreestep.com/blocked-account-germany/"', offer)
        self.assertIn('<meta property="og:image" content="https://degreestep.com/assets/share-fintiba.jpg">', offer)
        for tag in re.findall(r'<meta property="og:[a-z]+" content="([^"]*)"', offer) + re.findall(r'<title>(.*?)</title>', offer):
            self.assertNotIn("partner", tag.lower())
        self.assertIn('href="../blocked-account-germany/"', self.pages[self.site / "partners" / "index.html"])
        home = self.pages[self.site / "index.html"]
        strip = home.index('<p class="partner-strip-h" id="partners-h"><a href="partners/">Partners</a></p>')
        self.assertLess(home.index("What’s new"), strip)  # the card sits under What's new, below a small Partners heading
        self.assertLess(strip, home.index('<a class="partner-card" href="blocked-account-germany/">'))
        # every link a reader can follow into Fintiba carries our code, except its privacy policy on our privacy page
        for path, html in self.pages.items():
            for href in re.findall(r'href="(https://[a-z.]*fintiba\.com[^"]*)"', html):
                self.assertTrue(href == "https://partner.fintiba.com/degreestep" or path.parent.name == "privacy", (path, href))
        for path, html in self.pages.items():  # he asked that no page talks about partners paying us
            self.assertNotRegex(html, r"\b[Pp]ays? us\b", path)

    def test_pages_allow_large_image_previews(self):
        # Google Discover shows a story with a big picture only when the page allows large previews and offers an
        # image at least 1200 px wide; noindex pages keep their noindex
        story = next(t for p, t in self.pages.items() if '"@type": "NewsArticle"' in t and "share-" in t)
        self.assertIn('<meta name="robots" content="max-image-preview:large">', story)
        img = re.search(r'"image": \["([^"]+)"', story).group(1)
        self.assertRegex(img, r"/assets/share-[^/]+\.jpg$")
        school = self.pages[self.site / "school" / "index.html"]
        self.assertNotIn("max-image-preview", school)

    def test_country_guides_answer_application_fees(self):
        # Search Console (9 Oct 2026) showed people finding us for "netherlands universities without application fee"
        # and leaving: every country guide now answers what applying costs, and points to the cross-country guide
        guide = "guides/universities-with-no-application-fee/"
        self.assertIn(self.site / guide / "index.html", self.pages)
        countries = [p for p in self.pages if p.parent.parent.name == "countries"]
        self.assertGreaterEqual(len(countries), 10)
        for path in countries:
            text = self.pages[path]
            where = path.parent.name
            self.assertTrue("<dt>Application fee</dt>" in text, f"{where}: no application fee in At a glance")
            self.assertRegex(text, r'"@type": "Question", "name": "[^"]*application fee', f"{where}: no application-fee question")
            self.assertTrue(guide in text, f"{where}: no link to the application-fee guide")

    def test_no_em_dashes_anywhere(self):
        # the owner reads em dashes as a sign of AI writing (5 Oct 2026); none may reach a page, a script or a style
        for path in self.site.rglob("*"):
            if path.suffix in (".html", ".js", ".css", ".json", ".xml", ".txt"):
                text = path.read_text(encoding="utf-8")
                # the character itself, or written as an escape or an HTML entity
                m = re.search(r"\u2014|\\u2014|&mdash;|&#8212;|&#x2014;", text, re.I)
                self.assertIsNone(m, f"{path.relative_to(self.site)}: ...{text[max(0, m.start() - 40):m.start() + 40] if m else ''}...")

    def test_guides_name_their_author(self):
        # the owner asked to be named as the author (5 Oct 2026); bylines lead to his page, which says how pages are written
        def ld(text):
            return [json.loads(x) for x in re.findall(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', text, re.S)]
        author = {"@type": "Person", "name": "Eric Arko", "url": "https://degreestep.com/about/eric-arko/"}
        guides = sorted(self.site.glob("guides/*/index.html")) + sorted(self.site.glob("countries/*/index.html"))
        self.assertGreaterEqual(len(guides), 20)
        for path in guides:
            text = self.pages[path]
            name = path.parent.relative_to(self.site).as_posix()
            head = text[text.index('<div class="byline">'):]
            self.assertIn('By <b><a href="../../about/eric-arko/">Eric Arko</a></b>', head[:head.index("</div>")], name)
            articles = [x for x in ld(text) if x.get("@type") == "Article"]
            self.assertEqual(len(articles), 1, name)
            self.assertEqual(articles[0]["author"], author, name)
        for path, text in self.pages.items():
            self.assertNotIn("DegreeStep editors", text, path.relative_to(self.site))
        profile = self.pages[self.site / "about" / "eric-arko" / "index.html"]
        person = next(x for x in ld(profile) if x.get("@type") == "ProfilePage")["mainEntity"]
        self.assertEqual((person["@type"], person["name"], person["url"]), ("Person", author["name"], author["url"]))
        for path in guides:
            self.assertIn(f'href="../../{path.parent.relative_to(self.site).as_posix()}/"', profile, "the author page lists his guides")
        self.assertIn('about/eric-arko/"', self.pages[self.site / "about" / "index.html"], "About should name who runs the site")
        home = next(x for x in ld(self.pages[self.site / "index.html"]) if x.get("@type") == "Organization")
        self.assertEqual(home.get("founder"), author)

    def test_choose_your_path_counts_match_the_board(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("site_build", self.dir / "build.py")
        home = (self.site / "index.html").read_text(encoding="utf-8")
        routes = source_routes(self.dir)
        rules = {"masters": lambda r: "Master's" in r["levels"], "phd": lambda r: "PhD" in r["levels"],
                 "bachelors": lambda r: "Bachelor's" in r["levels"],
                 "tuition-free": lambda r: r["kind"] != "program" and "Tuition-Free" in r["types"],
                 "programmes": lambda r: r["kind"] == "program"}
        self.assertEqual(home.count('role="tab"'), len(rules))
        for pid, rule in rules.items():
            n = sum(1 for r in routes if rule(r))
            panel = home[home.index(f'id="path-{pid}"'):]
            panel = panel[:panel.index("</section>")]
            self.assertIn(f"See all {n} on the board", panel, pid)
            self.assertIn('href="scholarships/?', panel, pid)
            self.assertGreater(panel.count('class="row"'), 0, pid)

    def test_boarding_pass_shows_the_next_deadline(self):
        import datetime as dt
        home = (self.site / "index.html").read_text(encoding="utf-8")
        due = re.search(r'data-due="(\d{4}-\d{2}-\d{2})"', home)
        self.assertIsNotNone(due, "no next deadline on the home page")
        self.assertGreaterEqual(dt.date.fromisoformat(due.group(1)), dt.date.today())
        soon = home[home.index("Closing soon"):]
        first = re.search(r'<div class="row-name">([^<]+)</div>', soon).group(1)
        name = re.search(r'<span class="pass-name">([^<]+)</span>', home).group(1)
        self.assertEqual(name, first, "the boarding pass and the closing-soon list disagree")

    def test_updates_page_lists_changes_newest_first(self):
        page = (self.site / "updates" / "index.html").read_text(encoding="utf-8")
        dates = re.findall(r'<time datetime="(\d{4}-\d{2}-\d{2})"', page)
        items = json.loads((self.dir / "content" / "updates.json").read_text(encoding="utf-8"))
        self.assertEqual(len(dates), len(items))
        self.assertEqual(dates, sorted(dates, reverse=True))
        home = (self.site / "index.html").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r'<li class="lp-upd">', home)), min(5, len(items)))

    def test_country_guides_answer_the_practical_questions(self):
        for path in sorted((self.dir / "content" / "countries").glob("*.json")):
            c = json.loads(path.read_text(encoding="utf-8"))
            html = (self.site / "countries" / path.stem / "index.html").read_text(encoding="utf-8")
            labels = [k for k, _ in c["glance"]]
            self.assertEqual(len(labels), 5, path.stem)
            self.assertIn("Application fee", labels, path.stem)
            self.assertTrue(any("Proof of funds" in k for k in labels), f"{path.stem}: no proof of funds")
            self.assertIn("Work while studying", labels, path.stem)
            self.assertIn("After you graduate", labels, path.stem)
            self.assertEqual(html.count("<div><dt>"), 5, path.stem)
            self.assertGreaterEqual(len(c["faq"]), 3, path.stem)
            ld = [json.loads(b) for b in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)]
            faq = [b for b in ld if b.get("@type") == "FAQPage"]
            self.assertEqual(len(faq), 1, f"{path.stem}: FAQ structured data")
            self.assertEqual([q["name"] for q in faq[0]["mainEntity"]], [q["q"] for q in c["faq"]], path.stem)
            for s in c["sources"]:
                self.assertTrue(s["url"].startswith("https://"), path.stem)

    def test_positions_list_only_open_checked_listings(self):
        import datetime as dt
        today = dt.date.today()
        items = json.loads((self.dir / "content" / "positions.json").read_text(encoding="utf-8"))
        live = sorted((p for p in items if dt.date.fromisoformat(p["deadline"]) >= today
                       and (today - dt.date.fromisoformat(p["posted"])).days <= 60), key=lambda p: (p["deadline"], p["title"]))
        page = (self.site / "positions" / "index.html").read_text(encoding="utf-8")
        ids = re.findall(r'<article class="pos" id="pos-([a-z0-9-]+)"', page)
        self.assertEqual(ids, [p["id"] for p in live], "open listings, soonest deadline first")
        for p in live:
            # the card opens our own page; the official posting is linked from there, after the write-up
            link = f'href="{html_mod.escape(p["link"], quote=True)}"'
            self.assertIn(f'href="{p["id"]}/"', page, p["id"])
            self.assertNotIn(link, page, f'{p["id"]}: the list sends readers straight to the official posting')
            own = (self.site / "positions" / p["id"] / "index.html").read_text(encoding="utf-8")
            for heading in ("About the position", "Who can apply", "What is offered", "How to apply"):
                self.assertIn(f">{heading}</h2>", own, f'{p["id"]}: no "{heading}" section')
            self.assertGreater(own.index(link), own.index(">How to apply</h2>"), f'{p["id"]}: the apply link comes before the write-up')
            self.assertTrue(p["link"].startswith("https://"), p["id"])
        built = sorted(d.name for d in (self.site / "positions").iterdir() if d.is_dir())
        self.assertEqual(built, sorted(p["id"] for p in live), "a page for each open position, and none for closed ones")
        cfg = json.loads((self.dir / "site.json").read_text(encoding="utf-8"))
        self.assertIn(f'href="mailto:{cfg["contact_email"]}?subject=', page, "no way to post a position")
        home = (self.site / "index.html").read_text(encoding="utf-8")
        if live:
            self.assertIn('href="positions/"', home)
            self.assertIn(f'href="positions/{live[0]["id"]}/"', home, "the home page should lead with the soonest deadline")

    def test_research_news_opens_our_own_stories(self):
        items = json.loads((self.dir / "content" / "news.json").read_text(encoding="utf-8"))
        newest_first = [n["id"] for n in sorted(items, key=lambda n: n["date"], reverse=True)]  # same-day items keep their order
        page = (self.site / "news" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'<a class="lp-news-card" href="([a-z0-9-]+)/">', page), newest_first, "every story, newest first")
        for n in items:
            source = f'href="{html_mod.escape(n["source_url"], quote=True)}"'
            self.assertTrue(n["source_url"].startswith("https://"), n["id"])
            self.assertNotIn(source, page, f'{n["id"]}: the list sends readers straight to the source')
            story = (self.site / "news" / n["id"] / "index.html").read_text(encoding="utf-8")
            article = story[story.index('<article class="prose">'):story.index("</article>")]
            self.assertGreaterEqual(article.count("<p>"), 2, f'{n["id"]}: the story is not written out')
            self.assertNotRegex(article, r'href="https?://', f'{n["id"]}: the story links away from the site')
            self.assertGreater(story.index(source), story.index("</article>"), f'{n["id"]}: the source is credited before the story ends')
        home = (self.site / "index.html").read_text(encoding="utf-8")
        self.assertIn(f'href="news/{newest_first[0]}/"', home, "the home page should show the latest news")

    def test_news_pictures_carry_their_credits(self):
        items = json.loads((self.dir / "content" / "news.json").read_text(encoding="utf-8"))
        for n in items:  # the pictures and their credits sit at the top of each story's page
            story = (self.site / "news" / n["id"] / "index.html").read_text(encoding="utf-8")
            card = story[story.index('class="news-story-media"'):story.index('<article class="prose">')]
            imgs = n.get("images") or []
            if not imgs:
                self.assertIn('class="news-art"', card, f'{n["id"]}: neither a photo nor a drawing')
                continue
            self.assertIn("via Wikimedia Commons", card, n["id"])
            for im in imgs:
                self.assertTrue((self.site / "assets" / im["file"]).exists(), im["file"])
                self.assertIn(f'href="{html_mod.escape(im["source_url"], quote=True)}"', card, f'{n["id"]}: {im["file"]} not credited')
                self.assertIn(html_mod.escape(im["license"]), card, f'{n["id"]}: {im["file"]} licence not shown')
                self.assertNotRegex(im["license"], r"NC|ND", f'{im["file"]}: licence does not allow use on this site')

    def test_light_theme_covers_every_colour(self):
        css = (ROOT / "src" / "assets" / "site.css").read_text(encoding="utf-8")
        dark = css[css.index(":root {"):css.index("}", css.index(":root {"))]
        light = css[css.index(':root[data-theme="light"] {'):]
        light = light[:light.index("}")]
        # the second dark theme, charcoal and lime (7 Dec 2026), also sets every colour
        lime = css[css.index(':root[data-theme="lime"] {'):]
        lime = lime[:lime.index("}")]
        colours = {n for n, v in re.findall(r"(--[\w-]+):\s*([^;]+);", dark) if n not in ("--serif", "--sans", "--mono")}
        for name, block in (("light", light), ("lime", lime)):
            missing = colours - set(re.findall(r"(--[\w-]+):", block))
            self.assertFalse(missing, f"{name} theme lacks {sorted(missing)}")
        # outside the token blocks, colours come from tokens, so a new rule cannot stay dark in the light theme
        rest = css.replace(dark, "").replace(light, "").replace(lime, "") + "".join(
            (ROOT / "src" / "assets" / name).read_text(encoding="utf-8") for name in ("app.css", "landing.css"))
        rest = re.sub(r'url\("data:[^"]*"\)', "", rest)
        stray = set(re.findall(r"#[0-9A-Fa-f]{6}\b|rgba\((?!215,169,76)[^)]*\)", rest)) - {"#000"}
        self.assertFalse(stray, f"hard-coded colours outside the theme tokens: {sorted(stray)}")
        # the saved theme, or else the device's dark mode (12 Oct 2026), is applied before first paint by a nonced script
        home = (self.site / "index.html").read_text(encoding="utf-8")
        self.assertRegex(home, r'<script nonce="[^"]+">try\{var t=localStorage\.getItem\(.sd-theme.\);if\(t===.dark.\|\|')
        self.assertIn("prefers-color-scheme: dark", home)
        self.assertIn("else if(t==='lime'){document.documentElement.setAttribute('data-theme','lime');", home)
        # the button beside Menu goes light, dark, lime and back to light
        js = (ROOT / "src" / "assets" / "site.js").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'(\w+): \{ next: "(\w+)"', js), [("light", "dark"), ("dark", "lime"), ("lime", "light")])
        for icon in ("ico-moon", "ico-alt", "ico-sun"):
            self.assertIn(f'class="{icon}"', home)
        self.assertIn('osDark.addEventListener("change", followDevice)', (ROOT / "src" / "assets" / "site.js").read_text(encoding="utf-8"))

    def test_share_on_every_route_guide_and_story(self):
        from urllib.parse import parse_qs, urlsplit
        retired = {f.stem for f in (self.dir / "content" / "retired").glob("*.json")}  # closed schemes: no Share
        shared = [p for p in self.pages if p.parent.parent.name in ("routes", "guides", "news", "positions")
                  and not (p.parent.parent.name == "routes" and p.parent.name in retired)]
        # positions drop off the site as their deadlines pass (none open from 16 Dec 2026), so the loop below checks
        # every open one rather than relying on a count
        self.assertEqual({p.parent.name for p in shared if p.parent.parent.name == "positions"}, open_position_ids(self.dir),
                         "every open funded position has a page that can be shared")
        self.assertGreaterEqual(len([p for p in shared if p.parent.parent.name == "news"]), 9, "every news story can be shared")
        self.assertGreaterEqual(len(shared), 70)
        for path in shared:
            html = self.pages[path]
            name = path.relative_to(self.site).as_posix()
            self.assertEqual(html.count('<details class="share"'), 1, f"{name}: needs one Share button")
            canonical = re.search(r'<link rel="canonical" href="([^"]+)"', html).group(1)
            box = html[html.index('<details class="share"'):]
            box = box[:box.index("</details>")]
            self.assertIn(f'data-url="{canonical}"', box, f"{name}: shares a different address than the page")
            hrefs = [x.replace("&amp;", "&") for x in re.findall(r'href="([^"]+)"', box)]
            self.assertEqual(len(hrefs), 6, name)
            for h in hrefs:
                self.assertRegex(h, r"^(https://|mailto:\?)", f"{name}: odd share link {h}")
            wa = parse_qs(urlsplit(hrefs[0]).query)["text"][0]
            self.assertTrue(wa.endswith(canonical), f"{name}: WhatsApp message lacks the link")
            h1 = re.search(r"<h1>(.*?)</h1>", html).group(1)
            self.assertIn(html_mod.unescape(h1).split(":")[0], wa, f"{name}: WhatsApp message lacks the title")

    def test_official_page_button_comes_after_the_write_up(self):
        # the owner asked (6 Oct 2026) for the official link at the end, so visitors read the page before leaving
        retired = {f.stem for f in (self.dir / "content" / "retired").glob("*.json")}  # closed: nothing to apply to
        routes = sorted(p for p in self.site.glob("routes/*/index.html") if p.parent.name not in retired)
        self.assertGreaterEqual(len(routes), 50)
        for path in routes:
            html = self.pages[path]
            name = path.parent.name
            self.assertEqual(html.count('class="btn btn-primary route-official-btn"'), 1, f"{name}: one official-page button")
            glance = html[html.index('<section class="glance"'):html.index("</section>", html.index('<section class="glance"'))]
            self.assertNotIn("Official page on", glance, f"{name}: the official link is back at the top")
            self.assertIn('<details class="share"', glance, f"{name}: Share stays at the top")
            button = html.index("route-official-btn")
            self.assertGreater(button, html.index("<h2>How to apply</h2>"), f"{name}: official link before How to apply")
            for later in ("<h2>Common questions</h2>", "<h2>A working timeline</h2>"):
                if later in html:
                    self.assertGreater(button, html.index(later), f"{name}: official link before {later}")

    def test_sitemap_dates_are_each_pages_real_date(self):
        # a sitemap that stamps every page with the build date is ignored by Google; each page carries its own date
        sm = dict(re.findall(r"<loc>https://degreestep\.com/([^<]*)</loc><lastmod>([^<]+)</lastmod>",
                             (self.site / "sitemap.xml").read_text(encoding="utf-8")))
        self.assertGreaterEqual(len(sm), 100)
        front = lambda f: json.loads(re.match(r"\s*<!--\s*(\{.*?\})\s*-->", f.read_text(encoding="utf-8"), re.S).group(1))
        for f in (self.dir / "content" / "guides").glob("*.html"):
            self.assertEqual(sm[f"guides/{f.stem}/"], front(f)["updated"], f.stem)
        for f in (self.dir / "content" / "pages").glob("*.html"):
            if not front(f).get("noindex"):
                self.assertEqual(sm[f"{f.stem}/"], front(f)["updated"], f.stem)
        for f in (self.dir / "content" / "countries").glob("*.json"):
            self.assertEqual(sm[f"countries/{f.stem}/"], json.loads(f.read_text(encoding="utf-8"))["reviewed"], f.stem)
        for n in json.loads((self.dir / "content" / "news.json").read_text(encoding="utf-8")):
            self.assertEqual(sm[f"news/{n['id']}/"], n.get("updated") or n["date"], n["id"])
        import datetime
        today = datetime.date.today().isoformat()
        self.assertTrue(all(d <= today for d in sm.values()), "a page dated in the future")
        self.assertGreater(len(set(sm.values())), 3, "every page carries the same date")

    def test_every_story_and_position_is_linked_from_its_neighbours(self):
        # the More boxes rotate, so no story or position hangs off a single link from its list page
        for folder, least in (("news", 3), ("positions", 2)):
            pages = {p.parent.name: self.pages[p] for p in self.site.glob(f"{folder}/*/index.html")}
            if folder == "news":
                self.assertGreater(len(pages), 3)
            else:  # open positions come and go, and with n of them each can be linked from n - 1 at most
                self.assertEqual(set(pages), open_position_ids(self.dir))
                least = min(least, len(pages) - 1)
            for name in pages:
                links = sum(1 for other, html in pages.items() if other != name and f'href="../{name}/"' in html)
                self.assertGreaterEqual(links, least, f"{folder}/{name}: linked from only {links} other {folder} pages")

    def test_shared_stories_show_their_own_photo(self):
        # a link shared on WhatsApp or Facebook should preview the story's photo, not the site-wide card.
        # 3 Nov 2026: every story has a real photo, so none falls back to a drawing or the DegreeStep card
        items = json.loads((self.dir / "content" / "news.json").read_text(encoding="utf-8"))
        for n in items:
            self.assertTrue(n.get("images"), f"{n['id']} needs a photo")
            html = self.pages[self.site / "news" / n["id"] / "index.html"]
            img = re.search(r'<meta property="og:image" content="([^"]+)">', html).group(1)
            self.assertEqual(img, f"https://degreestep.com/assets/share-{n['id']}.jpg", n["id"])
            self.assertTrue((self.site / "assets" / img.rsplit("/", 1)[1]).exists(), img)
        # pages with no picture of their own share the home page's graduation photo, not a drawn card
        home = self.pages[self.site / "index.html"]
        self.assertIn('<meta property="og:image" content="https://degreestep.com/assets/og.jpg">', home)
        self.assertTrue((self.site / "assets" / "og.jpg").exists())

    def test_closed_scheme_keeps_its_address(self):
        # Search Console (19 Oct 2026) still showed the removed Research Ireland route 107 times a month; a closed scheme
        # keeps its address and says what replaced it, instead of a 404
        page = self.pages[self.site / "routes" / "research-ireland-postgraduate-scholarships" / "index.html"]
        self.assertIn("has closed", page)
        self.assertNotIn('content="noindex"', page)
        self.assertIn('href="../../countries/ireland/"', page)
        self.assertIn("routes/research-ireland-postgraduate-scholarships/", (self.site / "sitemap.xml").read_text(encoding="utf-8"))

    def test_shared_pages_show_their_own_photo(self):
        # 3 Nov 2026: scholarships, guides, country guides and positions each preview a real photograph when shared
        # (the owner asked for actual pictures, not drawn cards), and the page credits the photographer
        checked = 0
        for folder, kind in (("routes", "route"), ("guides", "guide"), ("countries", "country"), ("positions", "position")):
            for path in self.site.glob(f"{folder}/*/index.html"):
                html = self.pages[path]
                img = re.search(r'<meta property="og:image" content="([^"]+)">', html).group(1)
                card = f"share-{kind}-{path.parent.name}.jpg"
                if not (self.site / "assets" / card).exists():
                    # added since tools/share_cards.py last ran (the update robot can't run it): the site-wide photo
                    self.assertEqual(img, "https://degreestep.com/assets/og.jpg", f"{folder}/{path.parent.name}")
                    continue
                self.assertEqual(img, "https://degreestep.com/assets/" + card, f"{folder}/{path.parent.name}")
                credit = re.search(r'<p class="photo-credit wrap">Photo shown when this page is shared: <a href="(https://commons\.wikimedia\.org/[^"]+)"', html)
                self.assertTrue(credit, f"{folder}/{path.parent.name} must credit its share photo")
                checked += 1
        self.assertGreaterEqual(checked, 100, "almost every page should have its own photo")

    def test_shared_positions_say_where_and_when(self):
        # a shared position reads like the shared scholarships: title, then where and what level, then when it closes
        from urllib.parse import parse_qs, urlsplit
        for p in json.loads((self.dir / "content" / "positions.json").read_text(encoding="utf-8")):
            path = self.site / "positions" / p["id"] / "index.html"
            if not path.exists():
                continue  # closed, so no page
            html = self.pages[path]
            box = html[html.index('<details class="share"'):]
            wa = [x.replace("&amp;", "&") for x in re.findall(r'href="(https://wa\.me/[^"]+)"', box)][0]
            text = parse_qs(urlsplit(wa).query)["text"][0]
            self.assertIn(p["title"], text, p["id"])
            self.assertIn(p["institution"], text, p["id"])
            self.assertIn("Closes", text, p["id"])
            self.assertIn('<p class="share-h">Share this position</p>', box, p["id"])

    def test_route_extras_render(self):
        html = (self.site / "routes" / "brown-university" / "index.html").read_text(encoding="utf-8")
        self.assertIn("<h2>What you will still pay</h2>", html)
        self.assertRegex(html, r'<table><tr><th>Cost</th><th>Who pays</th></tr>(<tr><td>.+?</td><td>.+?</td></tr>){3,}</table>')
        self.assertIn('<ul class="checklist">', html)
        faq = html[html.index('<div class="faq">'):]
        faq = faq[:faq.index("</div>")]
        self.assertGreaterEqual(faq.count("<details>"), 3)
        self.assertNotIn("<details open", faq, "questions must start closed so the page stays short")
        # any-discipline routes no longer repeat the eight-field list
        self.assertNotIn("Strongest in", html)

    def test_sitemap_lists_routes(self):
        sitemap = (self.site / "sitemap.xml").read_text(encoding="utf-8")
        self.assertIn("/routes/chevening-scholarships/", sitemap)
        self.assertIn("/guides/scholarship-scams/", sitemap)
        self.assertNotIn("404", sitemap)


class AdsWired(unittest.TestCase):
    """With a publisher ID and ad units in site.json, every ad bay, the tag and ads.txt appear."""
    CLIENT, SLOTS = "ca-pub-1234567890123456", {"between": "1111111111", "article": "2222222222", "rail": "3333333333"}

    @classmethod
    def setUpClass(cls):
        cls.dir = make_copy()
        cfg_path = cls.dir / "site.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["adsense"]["client"], cfg["adsense"]["slots"] = cls.CLIENT, dict(cls.SLOTS)
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        cls.result = build(cls.dir)
        cls.site = cls.dir / "_site"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def html(self, rel):
        return (self.site / rel / "index.html").read_text(encoding="utf-8")

    def slots(self, html):
        return sorted(re.findall(r'<ins class="ad-fill" data-sd-ad[^>]*data-ad-slot="(\d+)"', html))

    def test_build_passes(self):
        self.assertEqual(self.result.returncode, 0, self.result.stderr + self.result.stdout)

    def test_tag_and_verification_meta(self):
        home = self.html(".")
        self.assertIn(f'<meta name="google-adsense-account" content="{self.CLIENT}">', home)
        self.assertRegex(home, r'<script async nonce="[^"]+" crossorigin="anonymous" src="https://pagead2\.googlesyndication\.com/'
                               r'pagead/js/adsbygoogle\.js\?client=' + self.CLIENT + '"></script>')
        self.assertIn("data-privacy-choices", home)

    def test_each_page_type_gets_its_bays(self):
        between, article, rail = self.SLOTS["between"], self.SLOTS["article"], self.SLOTS["rail"]
        self.assertEqual(self.slots(self.html(".")), [between])
        self.assertEqual(self.slots(self.html("scholarships")), [between])
        self.assertEqual(self.slots(self.html("routes/chevening-scholarships")), sorted([article, rail]))
        self.assertEqual(self.slots(self.html("routes")), [between])
        self.assertEqual(self.slots(self.html("guides/scholarship-scams")), sorted([article, rail]))
        self.assertIn(between, self.slots(self.html("deadlines")))
        self.assertEqual(self.slots(self.html("privacy")), [], "legal pages carry no ads")

    def test_ads_txt(self):
        self.assertEqual((self.site / "ads.txt").read_text(encoding="utf-8"),
                         "google.com, pub-1234567890123456, DIRECT, f08c47fec0942fa0\n")

    def test_lazy_loader_ships(self):
        js = (self.site / "assets" / "site.js").read_text(encoding="utf-8")
        self.assertIn('querySelectorAll("ins[data-sd-ad]")', js)
        # a bay becomes visible to Google only at its own turn, the moment before its push
        self.assertRegex(js, r'ins\.classList\.add\("adsbygoogle"\);\s*try \{ \(window\.adsbygoogle = window\.adsbygoogle \|\| \[\]\)\.push\(\{\}\)')
        # an ad blocker must not leave labelled empty boxes behind
        self.assertIn("window.adsbygoogle.loaded", js)
        self.assertIn('root.classList.add("ads-off")', js)
        css = (self.site / "assets" / "site.css").read_text(encoding="utf-8")
        self.assertIn(".ads-off .ad-bay, .ads-off .rail { display: none !important; }", css)
        for path in self.site.rglob("*.html"):
            self.assertNotRegex(path.read_text(encoding="utf-8"), r'<ins[^>]*class="[^"]*\badsbygoogle\b',
                                f"{path.name}: a bay built as ins.adsbygoogle can be filled by another bay's request")


class MonthlyRefresh(unittest.TestCase):
    """The monthly robot, run end to end with a fake Claude and fake web pages (no network, no cost)."""

    def setUp(self):
        self.dir = make_copy()
        sys.path.insert(0, str(self.dir / "updater"))
        for name in ("drafts", "stale", "sync_decisions"):
            sys.modules.pop(name, None)
        import drafts, stale, sync_decisions  # noqa: E401  (the copies, not the originals)
        self.drafts, self.stale, self.sync = drafts, stale, sync_decisions

    def tearDown(self):
        sys.path.remove(str(self.dir / "updater"))
        for name in ("drafts", "stale", "sync_decisions"):
            sys.modules.pop(name, None)
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_stale_dates_are_classified(self):
        import datetime as dt
        classify = self.stale.past_dates
        today = dt.date(2026, 10, 1)
        w = {"summary": "Apply by 27 September 2026.",
             "covers": ["TOEFL tests taken from 21 January 2026 use the new scale.",
                        "The 2026 call closed on 12 March 2026.", "Files were due by 8 January 2026."],
             "eligibility": ["Next deadline 1 December 2026."]}
        kinds = {raw: kind for raw, _, kind in classify(w, today)}
        self.assertEqual(kinds, {"27 September 2026": "outdated", "12 March 2026": "last_cycle", "8 January 2026": "last_cycle"})

    def test_validator_accepts_current_pages_and_rejects_bad_ones(self):
        v = self.drafts.validate_writeup
        for path in sorted((self.dir / "content" / "routes").glob("*.json")):
            w = json.loads(path.read_text(encoding="utf-8"))
            if all(k in w for k in ("costs", "documents", "faq")):  # the full format the monthly drafts write
                self.assertEqual(v(w), [], path.stem)
        good = json.loads((self.dir / "content" / "routes" / "brown-university.json").read_text(encoding="utf-8"))
        self.assertTrue(v({**good, "summary": "<script>x</script>"}))
        self.assertTrue(v({**good, "faq": []}))
        self.assertTrue(v({**good, "sources": [{"title": "x", "url": "http://example.com"}]}))
        self.assertTrue(v({**good, "covers": ["see [this](javascript:alert(1))", "two"]}))

    def fake_page(self, url):
        return ("Brown University admission. To apply you must submit an $85 non-refundable application fee, "
                "or a fee waiver. Early Decision closes November 1. " + url)

    def test_page_update_is_proposed_with_verified_quotes(self):
        d = self.drafts
        current = json.loads((self.dir / "content" / "routes" / "brown-university.json").read_text(encoding="utf-8"))
        revised = {k: v for k, v in current.items() if k not in ("related", "reviewed")}
        revised["costs"] = [["Application fee ($85)", "You, unless a fee waiver is accepted"]] + current["costs"][1:]
        reply = {"writeup": revised, "changes": [
            {"change": "The application fee rose from $80 to $85.", "evidence": "submit an $85 non-refundable application fee",
             "url": "https://admission.brown.edu/"},
            {"change": "An invented claim.", "evidence": "this sentence is not on the page", "url": "https://admission.brown.edu/"}]}
        d.fetch = self.fake_page
        d.call_model = lambda prompt, max_tokens=6000: json.dumps(reply)
        self.assertEqual(d.main(["--only", "brown-university", "--max-new", "0"]), 1)
        meta = json.loads((self.dir / "drafts" / "page-update-brown-university" / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["branch"], "bot/page-update/brown-university")
        self.assertIn("✓ quote found", meta["body"])
        self.assertIn("⚠ quote NOT found", meta["body"])
        written = json.loads(meta["files"]["content/routes/brown-university.json"])
        self.assertEqual(written["related"], current["related"])  # bookkeeping kept
        # merging the proposal must leave a site that builds
        for rel, content in meta["files"].items():
            (self.dir / rel).write_text(content, encoding="utf-8")
        result = build(self.dir)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("Application fee ($85)", (self.dir / "_site" / "routes" / "brown-university" / "index.html").read_text(encoding="utf-8"))

    def test_a_draft_without_any_verified_quote_is_dropped(self):
        d = self.drafts
        current = json.loads((self.dir / "content" / "routes" / "brown-university.json").read_text(encoding="utf-8"))
        reply = {"writeup": {k: v for k, v in current.items() if k not in ("related", "reviewed")},
                 "changes": [{"change": "Made up.", "evidence": "nothing like this appears", "url": "https://x.org/"}]}
        d.fetch = self.fake_page
        d.call_model = lambda prompt, max_tokens=6000: json.dumps(reply)
        self.assertEqual(d.main(["--only", "brown-university", "--max-new", "0"]), 0)

    def test_new_route_becomes_a_page_after_merge_and_fold(self):
        d = self.drafts
        # Start from no pending new routes, so the fold below is about this one only.
        # A pending route is two files: its data and its page.
        gone = set()
        for p in (self.dir / "data" / "incoming").glob("*.json"):
            p.unlink()
            (self.dir / "content" / "routes" / p.name).unlink(missing_ok=True)
            gone.add(p.stem)
        upd = self.dir / "content" / "updates.json"  # and the What's new entries about them
        upd.write_text(json.dumps([u for u in json.loads(upd.read_text(encoding="utf-8")) if u.get("slug") not in gone]),
                       encoding="utf-8")
        cand_path = self.dir / "data" / "candidates.json"
        cand = {"name": "Example Tech University Scholarship", "flag": "🇳🇱", "country": "Netherlands", "kind": "school",
                "scope": "all", "fields": ["Engineering & Tech"], "region": "Europe", "types": ["Full Scholarship"],
                "levels": ["Master's"], "funding": "Full tuition and a living allowance for non-EU master's students.",
                "deadline": "Feb 1, 2027", "deadlines": [{"y": 2027, "m": 2, "d": 1}], "approx": False,
                "link": "https://www.example.edu/scholarship", "last_verified": "2026-09-26",
                "content_hash": None, "needs_review": False, "status": "pending", "theme": "test", "confidence": 0.9}
        cand_path.write_text(json.dumps([cand]), encoding="utf-8")
        page = "Example Tech University pays full tuition and a living allowance of EUR 1,200 per month. Apply by 1 February."
        writeup = {"summary": "A full scholarship for non-EU master's students.",
                   "covers": ["Full tuition.", "A living allowance of €1,200 a month."],
                   "eligibility": ["Non-EU applicants.", "Admission to a master's programme."],
                   "how_to_apply": ["Apply for the master's.", "Apply for the scholarship by 1 February."],
                   "watch_out": ["Places are limited.", "Check the programme list."],
                   "costs": [["Tuition", "The scholarship"], ["Living costs", "€1,200 a month from the scholarship"]],
                   "documents": ["Transcripts.", "A CV."],
                   "faq": [{"q": "When?", "a": "By 1 February."}, {"q": "Who?", "a": "Non-EU students."}, {"q": "How much?", "a": "€1,200 a month."}],
                   "sources": [{"title": "Example Tech — Scholarship", "url": "https://www.example.edu/scholarship"}]}
        d.fetch = lambda url: page
        d.call_model = lambda prompt, max_tokens=6000: json.dumps({"writeup": writeup, "changes": [
            {"change": "Living allowance", "evidence": "living allowance of EUR 1,200 per month", "url": "https://www.example.edu/scholarship"}]})
        self.assertEqual(d.main(["--max-updates", "0", "--max-new", "1"]), 1)
        slug = "example-tech-university-scholarship"
        meta = json.loads((self.dir / "drafts" / f"new-route-{slug}" / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(set(meta["files"]), {f"data/incoming/{slug}.json", f"content/routes/{slug}.json"})
        # the owner merges: the files land on main and the site builds with the new page
        for rel, content in meta["files"].items():
            target = self.dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        result = build(self.dir)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertTrue((self.dir / "_site" / "routes" / slug / "index.html").exists())
        # next month: the decision is recorded and the file folds into data.json
        cands = json.loads(cand_path.read_text(encoding="utf-8"))
        notes = self.sync.apply_decisions([{"headRefName": f"bot/new-route/{slug}", "state": "MERGED", "mergedAt": "2026-10-02"}],
                                          cands, [], {}, "2026-11-01")
        self.assertEqual(cands[0]["status"], "approved", notes)
        data = json.loads((self.dir / "data" / "data.json").read_text(encoding="utf-8"))
        self.assertEqual(self.sync.fold_incoming(data, self.dir / "data" / "incoming"), [slug])
        self.assertEqual(data[-1]["slug"], slug)
        self.assertEqual(list((self.dir / "data" / "incoming").glob("*.json")), [])

    def test_model_replies_with_citations_are_still_read(self):
        sys.modules.pop("jsonpick", None)
        import jsonpick
        pick = jsonpick.extract_json
        noisy = ('I searched [1] and found sources [2]. The best match [see 3] is below.\n'
                 '[{"name": "A", "types": ["Full Scholarship"]}, {"name": "B", "types": ["Merit"]}]')
        self.assertEqual([x["name"] for x in pick(noisy, "[", "]")], ["A", "B"])
        fenced = 'Notes {not json} here.\n```json\n{"accept": true, "confidence": 0.9}\n```\nDone.'
        self.assertEqual(pick(fenced, "{", "}"), {"accept": True, "confidence": 0.9})
        with self.assertRaises(ValueError):
            pick("The search found nothing useful [1].", "{", "}")

    def test_model_replies_lose_their_em_dashes(self):
        # nothing the monthly robot writes may bring an em dash back to the site
        sys.modules.pop("jsonpick", None)
        import jsonpick
        reply = ('```json\n{"deadline_text": "Varies \u2014 each university sets its own", "watch_out": ["Apply early\u2014places fill"], "n": 3}\n```')
        got = jsonpick.extract_json(reply)
        self.assertNotIn("\u2014", json.dumps(got, ensure_ascii=False))
        self.assertEqual(got, {"deadline_text": "Varies, each university sets its own", "watch_out": ["Apply early, places fill"], "n": 3})

    def test_closed_proposals_are_remembered(self):
        cands = [{"name": "Some Award", "slug": "some-award", "status": "in-review", "link": "https://a.org/"}]
        rejected, state = [], {"brown-university": {"status": "open", "page_hash": "abc"}}
        self.sync.apply_decisions([
            {"headRefName": "bot/new-route/some-award", "state": "CLOSED", "mergedAt": None, "url": "u1"},
            {"headRefName": "bot/page-update/brown-university", "state": "CLOSED", "mergedAt": None, "url": "u2"},
        ], cands, rejected, state, "2026-11-01")
        self.assertEqual(cands[0]["status"], "rejected")
        self.assertEqual(rejected[0]["name"], "Some Award")
        self.assertEqual(state["brown-university"]["status"], "rejected")


class PoisonedData(unittest.TestCase):
    """A bad value written by the weekly bot must stop the build."""

    def poisoned_build(self, mutate):
        tmp = make_copy()
        try:
            path = tmp / "data" / "data.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            mutate(data)
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            return build(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def assertRejected(self, mutate, needle):
        result = self.poisoned_build(mutate)
        self.assertNotEqual(result.returncode, 0, "poisoned data was accepted")
        self.assertIn(needle, result.stderr)

    def test_sponsored_spot_with_a_bad_target_rejected(self):
        # a spot must point somewhere real: a live route, a directory school, or a plain https:// advert
        for entry, needle in (({"route": "no-such-route"}, "is not a live route"),
                              ({"url": "javascript:alert(1)", "name": "X"}, "plain https://"),
                              ({"url": "https://example.com/", "name": "<b>X</b>"}, "plain-text 'name'")):
            tmp = make_copy()
            try:
                (tmp / "data" / "sponsored.json").write_text(json.dumps({"entries": [
                    dict(entry, start="2026-12-01", end="2026-12-30")]}), encoding="utf-8")
                result = build(tmp)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
            self.assertNotEqual(result.returncode, 0, f"{entry} was accepted")
            self.assertIn(needle, result.stderr)

    def test_stale_guide_translation_rejected(self):
        # a translation must be brought up to date when its English guide changes
        tmp = make_copy()
        try:
            path = tmp / "content" / "guides" / "motivation-letter.html"
            path.write_text(path.read_text(encoding="utf-8").replace('"updated": "2026-09-24"', '"updated": "2026-12-01"'),
                            encoding="utf-8")
            result = build(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("update the translation and its source_updated", result.stderr)

    def test_translation_missing_a_destination_rejected(self):
        tmp = make_copy()
        try:
            path = tmp / "data" / "nationality_i18n.json"
            doc = json.loads(path.read_text(encoding="utf-8"))
            del doc["languages"]["vi"]["dest"]["Germany"]
            path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            result = build(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("has no translation for destination Germany", result.stderr)

    def test_nationality_page_for_an_unknown_country_rejected(self):
        tmp = make_copy()
        try:
            (tmp / "data" / "nationality_pages.json").write_text(json.dumps({"groups": [
                {"slug": "asia", "name": "Asian students", "description": "Scholarships for students from Asia, by country."}], "pages": [
                {"group": "asia", "country": "Atlantis", "demonym": "Atlantean"}]}), encoding="utf-8")
            result = build(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is not in eligibility.json's countries", result.stderr)

    def rejected_json(self, name, mutate, needle):
        tmp = make_copy()
        try:
            path = tmp / "data" / name
            doc = json.loads(path.read_text(encoding="utf-8"))
            mutate(doc)
            path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            result = build(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertNotEqual(result.returncode, 0, needle)
        self.assertIn(needle, result.stderr)

    def test_country_text_that_an_official_list_contradicts_rejected(self):
        # Bangladesh's page says the Swedish Institute takes Bangladeshis; the day the list drops them, the text must change
        self.rejected_json("eligibility.json", lambda d: d["lists"]["si"]["countries"].remove("Bangladesh"),
                           "Bangladesh says the country is on the si list")
        self.rejected_json("eligibility.json", lambda d: d["lists"]["chevening"]["countries"].append("Cameroon"),
                           "Cameroon says the country is not on the chevening list")

    def test_country_page_without_enough_of_its_own_rejected(self):
        self.rejected_json("nationality_notes.json", lambda d: d["countries"].pop("Nepal"), "needs a section of its own")
        self.rejected_json("nationality_notes.json", lambda d: d["countries"]["Kenya"].update(sections=[["Hungary", "Apply."]]),
                           "has under 100 words of its own")
        self.rejected_json("nationality_notes.json", lambda d: d["countries"]["Kenya"]["sections"][0].append("[X](r:no-such-route)"),
                           "links a route that does not exist: no-such-route")

    def test_passport_index_missing_a_country_rejected(self):
        self.rejected_json("passports.json", lambda d: d["passports"].pop("Ghana"), "'Ghana' is missing")

    def test_news_updated_in_the_future_rejected(self):
        tmp = make_copy()
        try:
            path = tmp / "content" / "news.json"
            doc = json.loads(path.read_text(encoding="utf-8"))
            doc[0]["updated"] = (dt.date.today() + dt.timedelta(days=3)).isoformat()
            path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            result = build(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("'updated' must be after 'date' and not in the future", result.stderr)

    def test_stale_country_translation_rejected(self):
        self.rejected_json("nationality_notes.json", lambda d: d["countries"]["Vietnam"].update(intro="Vietnam has a new rule."),
                           "vi Vietnam translates an older English text")

    def test_javascript_link_rejected(self):
        self.assertRejected(lambda d: d[0].__setitem__("link", "javascript:alert(1)"), "plain https:// URL")

    def test_http_link_rejected(self):
        self.assertRejected(lambda d: d[0].__setitem__("link", "http://example.com"), "plain https:// URL")

    def test_markup_in_text_rejected(self):
        self.assertRejected(lambda d: d[0].__setitem__("name", "X <img src=x onerror=alert(1)>"), "markup")

    def test_update_for_a_missing_route_rejected(self):
        tmp = make_copy()
        try:
            path = tmp / "content" / "updates.json"
            items = json.loads(path.read_text(encoding="utf-8"))
            items[0]["slug"] = "no-such-route"
            path.write_text(json.dumps(items), encoding="utf-8")
            result = build(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertNotEqual(result.returncode, 0, "an update about a missing route was accepted")
        self.assertIn("matches no route", result.stderr)

    def test_markup_in_a_country_glance_rejected(self):
        tmp = make_copy()
        try:
            path = tmp / "content" / "countries" / "germany.json"
            c = json.loads(path.read_text(encoding="utf-8"))
            c["glance"][0][1] = "<script>alert(1)</script>"
            path.write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")
            result = build(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertNotEqual(result.returncode, 0, "markup in a country glance was accepted")
        self.assertIn("plain text", result.stderr)

    def test_crooked_section_table_rejected(self):
        tmp = make_copy()
        try:
            path = tmp / "content" / "routes" / "curtis-institute-of-music.json"
            d = json.loads(path.read_text(encoding="utf-8"))
            d["sections"][1]["table"]["rows"][0].append("one cell too many")
            path.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
            result = build(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertNotEqual(result.returncode, 0, "a table with uneven rows was accepted")
        self.assertIn("one cell of text for each heading", result.stderr)

    def test_subject_pick_outside_its_field_rejected(self):
        tmp = make_copy()
        try:
            path = tmp / "content" / "subjects" / "medicine-health.html"
            raw = path.read_text(encoding="utf-8")
            path.write_text(raw.replace('"slug": "charles-university"', '"slug": "rwth-aachen-university"', 1), encoding="utf-8")
            result = build(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertNotEqual(result.returncode, 0, "a pick outside the subject was accepted")
        self.assertIn("rwth-aachen-university does not list Medicine & Health", result.stderr)

    def test_unknown_country_in_eligibility_rejected(self):
        tmp = make_copy()
        try:
            path = tmp / "data" / "eligibility.json"
            doc = json.loads(path.read_text(encoding="utf-8"))
            doc["lists"]["csc_masters"]["countries"].append("Atlantis")
            path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            result = build(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertNotEqual(result.returncode, 0, "a made-up country was accepted")
        self.assertIn("'Atlantis', which is not in 'countries'", result.stderr)

    def positions_build(self, mutate):
        tmp = make_copy()
        try:
            path = tmp / "content" / "positions.json"
            items = json.loads(path.read_text(encoding="utf-8"))
            mutate(items)
            path.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
            result = build(tmp)
            page = (tmp / "_site" / "positions" / "index.html")
            return result, (page.read_text(encoding="utf-8") if page.exists() else "")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_closed_position_is_not_listed(self):
        def close_first(items):
            items[0]["deadline"] = "2020-01-01"
            items[0]["title"] = "A position that closed long ago"
        result, page = self.positions_build(close_first)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("A position that closed long ago", page)

    def test_position_without_its_own_write_up_rejected(self):
        result, _ = self.positions_build(lambda items: items[0].pop("details"))
        self.assertNotEqual(result.returncode, 0, "a position with no write-up for its own page was accepted")
        self.assertIn("'details' must hold", result.stderr)

    def test_markup_in_a_position_write_up_rejected(self):
        result, _ = self.positions_build(lambda items: items[0]["details"]["requirements"].append("<script>alert(1)</script>"))
        self.assertNotEqual(result.returncode, 0, "markup in a position's write-up was accepted")
        self.assertIn("plain-text entries", result.stderr)

    def test_markup_in_a_position_rejected(self):
        result, _ = self.positions_build(lambda items: items[0].__setitem__("summary", "<img src=x onerror=alert(1)>"))
        self.assertNotEqual(result.returncode, 0, "markup in a position was accepted")
        self.assertIn("plain text", result.stderr)

    def test_position_with_an_unsafe_link_rejected(self):
        result, _ = self.positions_build(lambda items: items[0].__setitem__("link", "javascript:alert(1)"))
        self.assertNotEqual(result.returncode, 0, "a javascript: link was accepted")
        self.assertIn("plain https:// URL", result.stderr)

    def news_build(self, mutate):
        tmp = make_copy()
        try:
            path = tmp / "content" / "news.json"
            items = json.loads(path.read_text(encoding="utf-8"))
            mutate(items)
            path.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
            return build(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_news_without_its_story_rejected(self):
        result = self.news_build(lambda items: items[0].pop("body"))
        self.assertNotEqual(result.returncode, 0, "a story with nothing written was accepted")
        self.assertIn("'body' must be", result.stderr)

    def test_news_story_linking_out_rejected(self):
        def link_out(items):
            items[0]["body"][0] += " Read [the original](https://example.com/news/)."
        result = self.news_build(link_out)
        self.assertNotEqual(result.returncode, 0, "a story linking to another site was accepted")
        self.assertIn("must be a page on this site", result.stderr)

    def test_story_link_to_a_closed_position_keeps_its_words(self):
        tmp = make_copy()
        try:
            news = json.loads((tmp / "content" / "news.json").read_text(encoding="utf-8"))
            found = [(n["id"], m.group(1), m.group(2)) for n in news for x in n["body"]
                     for m in re.finditer(r"\[([^\]]+)\]\(\{\{root\}\}positions/([a-z0-9-]+)/\)", x)]
            if not found:
                self.skipTest("no story links to a position")
            story_id, label, position_id = found[0]
            path = tmp / "content" / "positions.json"
            items = json.loads(path.read_text(encoding="utf-8"))
            next(p for p in items if p["id"] == position_id)["deadline"] = "2020-01-01"
            path.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
            result = build(tmp)
            story = (tmp / "_site" / "news" / story_id / "index.html").read_text(encoding="utf-8")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(result.returncode, 0, result.stderr)  # no broken link once the position's page is gone
        self.assertIn(html_mod.escape(label, quote=False), story)
        self.assertNotIn(f"positions/{position_id}/", story)

    def test_news_with_markup_rejected(self):
        result = self.news_build(lambda items: items[0].__setitem__("summary", "<script>alert(1)</script>"))
        self.assertNotEqual(result.returncode, 0, "markup in news was accepted")
        self.assertIn("plain text", result.stderr)

    def test_news_image_with_a_noncommercial_licence_rejected(self):
        def nc(items):
            item = next(i for i in items if i.get("images"))
            item["images"][0]["license"] = "CC BY-NC 4.0"
        result = self.news_build(nc)
        self.assertNotEqual(result.returncode, 0, "a non-commercial image was accepted")
        self.assertIn("is not one we may use", result.stderr)

    def test_news_image_that_does_not_exist_rejected(self):
        def missing(items):
            item = next(i for i in items if i.get("images"))
            item["images"][0]["file"] = "news-no-such-picture.jpg"
        result = self.news_build(missing)
        self.assertNotEqual(result.returncode, 0, "a missing image was accepted")
        self.assertIn("must be an existing", result.stderr)

    def test_news_with_an_unknown_category_rejected(self):
        result = self.news_build(lambda items: items[0].__setitem__("category", "Gossip"))
        self.assertNotEqual(result.returncode, 0, "an unknown news category was accepted")
        self.assertIn("'category' must be one of", result.stderr)

    def test_impossible_deadline_rejected(self):
        self.assertRejected(lambda d: d[0].__setitem__("deadlines", [{"y": 2027, "m": 2, "d": 31}]), "impossible deadline")

    def built_route(self, mutate):
        """Build with the first route changed; return its page, its feed entry and the build's stderr."""
        tmp = make_copy()
        try:
            path = tmp / "data" / "data.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            for k in ("tbc", "varies", "rolling", "opens"):
                data[0].pop(k, None)
            mutate(data[0])
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            result = build(tmp)
            self.assertEqual(result.returncode, 0, result.stderr)
            slug = data[0]["slug"]
            html = (tmp / "_site" / "routes" / slug / "index.html").read_text(encoding="utf-8")
            feed = json.loads((tmp / "_site" / "app" / "feed-v2.json").read_text(encoding="utf-8"))
            return html, next(r for r in feed["routes"] if r["slug"] == slug), result.stderr
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_passed_deadline_waits_for_the_next_announcement(self):
        html, entry, _ = self.built_route(lambda r: r.__setitem__("deadlines", [{"y": 2020, "m": 3, "d": 1}]))
        self.assertIn("Next call not yet announced", html)
        self.assertTrue(entry["tbc"])
        self.assertEqual(entry["deadlines"], [])

    def test_deadline_without_its_year_is_never_counted_down(self):
        html, entry, err = self.built_route(lambda r: r.__setitem__("deadlines", [{"m": 12, "d": 1}]))
        self.assertIn("has no year", err)
        glance = html.split('<section class="glance"', 1)[1].split("</section>", 1)[0]
        self.assertIn("Next call not yet announced", glance)
        self.assertNotIn("Due in", glance)
        self.assertTrue(entry["tbc"])

    def test_window_not_yet_open_says_when_it_opens(self):
        ahead = dt.date.today() + dt.timedelta(days=20)
        due = dt.date.today() + dt.timedelta(days=50)
        html, entry, _ = self.built_route(lambda r: r.update(
            deadlines=[{"y": due.year, "m": due.month, "d": due.day}], opens={"y": ahead.year, "m": ahead.month, "d": ahead.day}))
        self.assertIn(f"Opens {ahead.strftime('%b')} {ahead.day}", html)
        self.assertEqual(entry["opens"], {"y": ahead.year, "m": ahead.month, "d": ahead.day})

    def test_unknown_funding_type_rejected(self):
        self.assertRejected(lambda d: d[0].__setitem__("types", ["Free Money"]), "'types'")


class SponsoredSpots(unittest.TestCase):
    """A running spot, for a listed route or any other advertiser, shows labelled on the home page, the board and its
    own country's page, and nowhere else; a spot whose dates have passed is gone at the next daily build."""

    @classmethod
    def setUpClass(cls):
        cls.dir = make_copy()
        routes = source_routes(cls.dir)
        cls.live = next(r for r in routes if r["country"] == "Germany")
        cls.gone = next(r for r in routes if r["country"] != "Germany")
        today = dt.date.today()
        (cls.dir / "data" / "sponsored.json").write_text(json.dumps({"entries": [
            {"route": cls.live["slug"], "start": (today - dt.timedelta(days=1)).isoformat(),
             "end": (today + dt.timedelta(days=20)).isoformat()},
            {"route": cls.gone["slug"], "start": (today - dt.timedelta(days=30)).isoformat(),
             "end": (today - dt.timedelta(days=1)).isoformat()},
            {"url": "https://example.edu/apply", "name": "Example Institute", "text": "Master's in Berlin", "country": "Germany",
             "start": today.isoformat(), "end": (today + dt.timedelta(days=30)).isoformat()}]}), encoding="utf-8")
        cls.result = build(cls.dir)
        cls.site = cls.dir / "_site"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def box(self, *path):
        text = self.site.joinpath(*path, "index.html").read_text(encoding="utf-8")
        found = re.findall(r'<aside class="sponsored".*?</aside>', text, re.S)
        return found[0] if found else ""

    def test_build_passes(self):
        self.assertEqual(self.result.returncode, 0, self.result.stderr)

    def test_running_spot_shows_labelled_where_booked(self):
        for path in ((), ("scholarships",), ("countries", "germany")):
            box = self.box(*path)
            self.assertIn('<p class="sponsored-label">Sponsored</p>', box, path)
            self.assertIn(f'routes/{self.live["slug"]}/', box, path)
            self.assertNotIn(f'routes/{self.gone["slug"]}/', box, path)
            # any advertiser, not only a listed route: an outside link, marked as paid for search engines
            self.assertIn('href="https://example.edu/apply" target="_blank" rel="sponsored noopener"', box, path)
            self.assertIn("Example Institute", box, path)

    def test_spot_stays_off_other_countries_and_route_pages(self):
        other = re.sub(r"[^a-z0-9]+", "-", self.gone["country"].lower()).strip("-")
        if (self.site / "countries" / other / "index.html").exists():
            self.assertEqual(self.box("countries", other), "")
        self.assertEqual(self.box("routes", self.live["slug"]), "")


class PageScript(unittest.TestCase):
    """The board's link filter, run in Node against the real app.js."""

    def test_safe_url(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        src = (ROOT / "src" / "assets" / "app.js").read_text(encoding="utf-8")
        fn = re.search(r"function safeUrl\(u\) \{.*?\n  \}", src, re.S)
        self.assertIsNotNone(fn, "safeUrl missing from app.js")
        script = fn.group(0) + """
const cases = {"https://ok.example/a": true, "javascript:alert(1)": false, "JAVASCRIPT:alert(1)": false,
  "http://plain.example": false, "data:text/html,x": false, "https://x.example/\\"onmouseover=1": false, "": false};
for (const [u, ok] of Object.entries(cases)) {
  if ((safeUrl(u) !== "#") !== ok) { console.error("wrong for " + u); process.exit(1); }
}"""
        r = subprocess.run([node, "-e", script], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_search_matches_words_not_whole_phrases(self):
        # 9 Nov 2026: the owner searched "Free application fee" and got "No matching routes": the board looked for the
        # whole phrase. Words now count one by one, generic words only rank, names map to the data ("uk", "masters"),
        # a nationality filters like the menu, and guides that cover the words show above the routes
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        src = (ROOT / "src" / "assets" / "app.js").read_text(encoding="utf-8")
        block = src[src.index("  var SEARCH_STOP"):src.index("  /* search-end */")]
        pages = re.search(r"  var SEARCH_PAGES = .*?\n  \}\);\n  function pageHitList\(terms\) \{.*?\n  \}", src, re.S)
        self.assertIsNotNone(pages, "pageHitList missing from app.js")
        script = block + "\nvar CONFIG = " + json.dumps({"pages": [
            {"t": "Deadline calendar", "u": "deadlines/", "d": "Every deadline in date order.", "k": "deadline"},
            {"t": "Studying in Germany for free: application fees", "u": "countries/germany/", "d": "Tuition and fees.", "k": "Germany"},
            {"t": "Universities with no application fee", "u": "no-application-fee/", "d": "Apply without a fee.",
             "k": "free application apply for free no fee application fee waiver"},
            {"t": "How to write a motivation letter", "u": "guides/motivation-letter/", "d": "What wins funding.", "k": ""}]}) + ";\n" + \
            pages.group(0) + r"""
const eq = (a, b, what) => { if (JSON.stringify(a) !== JSON.stringify(b)) { console.error(what, JSON.stringify(a), "!=", JSON.stringify(b)); process.exit(1); } };
const t = searchTerms("Free application fee");
eq([t.hard, t.soft], [[], ["free", "application", "fee"]], "generic words only");
eq(searchTerms("scholarships for Ghanaians").nat, "Ghana", "nationality");
eq(searchTerms("phd for nigerian students").hard, ["phd"], "nationality word leaves the search");
const uk = searchNorm("Chevening Scholarships United Kingdom Europe Full Scholarship Master's programme scholarship award");
const de = searchNorm("DAAD Scholarships Germany Europe Full Scholarship Master's PhD");
const ok = (hay, q) => routeScore(hay, searchTerms(q), "") >= 0;
eq([ok(uk, "fully funded masters in uk"), ok(de, "fully funded masters in uk")], [true, false], "uk masters");
eq([ok(de, "phd germany"), ok(uk, "phd germany")], [true, false], "phd germany");
eq(ok(searchNorm("Kyiv Ukraine"), "uk"), false, "a short word matches whole words only");
eq(ok(searchNorm("Maastricht University"), "ma"), false, "ma is a degree, not a prefix");
eq(ok(uk, "free application fee"), false, "needs two of the generic words");
eq(ok(searchNorm("Berea College tuition free fee waiver"), "free application fee"), true, "two generic words match");
eq(pageHitList(searchTerms("Free application fee")).map(h => h.p.u)[0], "no-application-fee/", "the no-fee list comes first");
eq(pageHitList(searchTerms("motivation letter")).map(h => h.p.u), ["guides/motivation-letter/"], "a guide by its words");
eq(pageHitList(searchTerms("scholarships for ghanaians")), [], "no guides for a nationality search");
"""
        r = subprocess.run([node, "-e", script], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_pagination(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        src = (ROOT / "src" / "assets" / "app.js").read_text(encoding="utf-8")
        per = {k: int(v) for k, v in re.findall(r"var (PER_PAGE_\w+) = (\d+);", src)}
        self.assertEqual(per, {"PER_PAGE_ALL": 6, "PER_PAGE_FILTERED": 3, "PER_PAGE_DIR": 10})
        build_src = (ROOT / "build.py").read_text(encoding="utf-8")
        self.assertIn("PER_PAGE_ALL = 6", build_src)
        self.assertIn("PER_PAGE_DIR = 10", build_src)
        fns = [re.search(r"function %s\(.*?\n  \}" % name, src, re.S) for name in ("paginate", "pageList", "rangeText")]
        self.assertTrue(all(fns), "paginate/pageList/rangeText missing from app.js")
        script = "\n".join(f.group(0) for f in fns) + r"""
const eq = (a, b, what) => { if (JSON.stringify(a) !== JSON.stringify(b)) { console.error(what, JSON.stringify(a), "!=", JSON.stringify(b)); process.exit(1); } };
// 52 routes, 6 per page: 9 pages, the last one holds 4
eq(paginate(52, 1, 6), {page: 1, pages: 9, start: 0, end: 6}, "first page");
eq(paginate(52, 9, 6), {page: 9, pages: 9, start: 48, end: 52}, "last page");
// out-of-range pages are pulled back in (e.g. after unsaving the last card on a page)
eq(paginate(52, 40, 6).page, 9, "too high");
eq(paginate(52, 0, 6).page, 1, "too low");
eq(paginate(3, 2, 3), {page: 1, pages: 1, start: 0, end: 3}, "clamp after shrink");
eq(paginate(0, 1, 3), {page: 1, pages: 1, start: 0, end: 0}, "empty");
// every item appears exactly once across the pages
for (const [total, per] of [[52, 6], [52, 3], [126, 10], [4, 3], [10, 10], [11, 10]]) {
  const seen = [];
  const pages = paginate(total, 1, per).pages;
  for (let p = 1; p <= pages; p++) { const g = paginate(total, p, per); for (let i = g.start; i < g.end; i++) seen.push(i); }
  eq(seen, Array.from({length: total}, (_, i) => i), "coverage " + total + "/" + per);
}
// page buttons: first, last, neighbours; a single skipped page is shown, longer runs become a gap
eq(pageList(1, 9), [1, 2, "gap", 9], "start");
eq(pageList(5, 9), [1, "gap", 4, 5, 6, "gap", 9], "middle");
eq(pageList(3, 9), [1, 2, 3, 4, "gap", 9], "near start");
eq(pageList(9, 9), [1, "gap", 8, 9], "end");
eq(pageList(1, 1), [1], "single");
eq(pageList(2, 3), [1, 2, 3], "short");
// the count line: a range, a single number for a one-item page, 0 when nothing matches
eq(rangeText(paginate(52, 2, 6)), "7–12", "range");
eq(rangeText(paginate(4, 2, 3)), "4", "single item");
eq(rangeText(paginate(0, 1, 3)), "0", "none");
"""
        r = subprocess.run([node, "-e", script], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
