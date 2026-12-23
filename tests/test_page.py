"""The page is one big hand-written script inside app/board_template.html. A typo there only shows up in a browser,
so syntax-check it here (needs Node; skipped when Node is not installed)."""
import json, os, re, shutil, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))
import fpl_news as fn, fpl_report as fr   # noqa: E402


class HostileText(unittest.TestCase):
    """News titles are written by strangers and end up inside a <script> element."""
    def build(self, title):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "p.html")
            fr.write_html({"news": {"items": [{"title": title}]}}, f)
            html = open(f, encoding="utf-8").read()
        return len(re.findall(r"<script", html, re.I)), json.loads(re.search(r'<script id="data"[^>]*>(.*?)</script>', html, re.S).group(1))

    def test_a_title_cannot_open_a_script_block(self):
        clean, _ = self.build("Saka doubt")
        bad = "</script><script>alert(1)</script> \u2028 & 'quotes'"
        n, data = self.build(bad)
        self.assertEqual(n, clean)
        self.assertEqual(data["news"]["items"][0]["title"], bad)

    def test_double_escaped_tags_are_stripped_from_titles(self):
        raw = ('<rss><channel><item><title>&amp;lt;script&amp;gt;x&amp;lt;/script&amp;gt; Saka &amp;amp; Rice doubt</title>'
               '<link>https://example.com/a</link></item></channel></rss>').encode()
        self.assertEqual(fn._parse("x", raw)[0]["title"], "x Saka & Rice doubt")


class PageScript(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_template_script_parses(self):
        html = open(os.path.join(ROOT, "app", "board_template.html"), encoding="utf-8").read()
        scripts = [s for s in re.findall(r"<script[^>]*>(.*?)</script>", html, re.S) if "function viewModel" in s]
        self.assertEqual(len(scripts), 1, "expected exactly one page script")
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "page.js")
            open(f, "w", encoding="utf-8").write(scripts[0])
            r = subprocess.run(["node", "--check", f], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr[:500])

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_planner_keeps_the_free_transfers_through_a_chip_week(self):
        html = open(os.path.join(ROOT, "app", "board_template.html"), encoding="utf-8").read()
        js = ("const squadValue = () => 0, PL = {};\n" + re.search(r"^function simulate\(.*?^}", html, re.S | re.M).group(0)
              + "\nconsole.log(simulate({bank: 0}, [], {}, {6: 'wildcard', 8: 'freehit'}, 2, [5, 6, 7, 8, 9]).rows.map(r => r.ft).join())")
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "2,3,3,4,4", r.stderr[:500])

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_current_lineup_counts_one_captain_twice(self):
        html = open(os.path.join(ROOT, "app", "board_template.html"), encoding="utf-8").read()
        js = ("const PL = {1: {id: 1, xp: 6}, 2: {id: 2, xp: 4}, 3: {id: 3, xp: 9}}, GW = [17], S = {h: 1}, xpG = p => p.xp, bestXI = () => null, D = {};\n"
              + re.search(r"^function myCtx\(.*?^}", html, re.S | re.M).group(0) + """
              const pick = (id, pos, cap, mult) => ({id, pos, cap, mult});
              for (const picks of [[pick(1, 1, true, 3), pick(2, 2, false, 1)],
                                   [pick(1, 1, false, 2), pick(2, 2, false, 1), pick(3, 13, true, 0)]]) {
                D.mine = {free_transfers: 1, picks}; console.log(myCtx().curTotal);
              }""")
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
        self.assertEqual(r.stdout.split(), ["16", "16"], r.stderr[:500])      # after a Triple Captain; after the vice took over from a benched captain

    def test_template_has_the_data_placeholder_once(self):
        html = open(os.path.join(ROOT, "app", "board_template.html"), encoding="utf-8").read()
        self.assertEqual(html.count("__DATA__"), 1)


if __name__ == "__main__":
    unittest.main()
