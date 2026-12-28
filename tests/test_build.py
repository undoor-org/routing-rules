import ipaddress
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build
import dat
import formats

net = ipaddress.ip_network


def site(code, *rules):
    return dat.domain_entry(code, rules)


class DatTests(unittest.TestCase):
    def test_round_trip(self):
        rules = [("keyword", "k"), ("regexp", r"^a\.B$"), ("domain", "example.com"), ("full", "a" * 200 + ".com")]
        nets = [net("10.0.0.0/8"), net("0.0.0.0/0"), net("2001:db8::/32")]
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "x.dat"
            dat.write(path, {"x": site("x", *rules), "n": dat.network_entry("n", nets)})
            read = dat.read(path)
        self.assertEqual(dat.domains(read["x"]), set(rules))
        self.assertEqual(dat.networks(read["n"]), nets)

    def test_truncated_file_is_refused(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "x.dat"
            dat.write(path, {"x": site("x", ("domain", "example.com"))})
            path.write_bytes(path.read_bytes()[:-3])
            with self.assertRaises(ValueError):
                dat.read(path)


class MergeTests(unittest.TestCase):
    def test_domains_are_merged_once_and_keep_attributes(self):
        tagged = dat._bytes(1, b"X") + dat._bytes(2, b"\x08\x02" + dat._bytes(2, b"a.com") + dat._bytes(3, dat._bytes(1, b"cn")))
        plain = site("x", ("domain", "a.com"), ("full", "a.com"), ("domain", "b.com"))
        for order in ([tagged, plain], [plain, tagged]):
            merged = dat.merge_domains("x", order)
            self.assertEqual(dat.domains(merged), {("domain", "a.com"), ("full", "a.com"), ("domain", "b.com")})
            self.assertEqual(sum(number == 2 for number, _ in dat._fields(merged)), 3)
            self.assertIn(b"cn", merged)

    def test_networks_are_merged_without_overlap(self):
        merged = dat.merge_networks("x", [dat.network_entry("x", [net("10.0.0.0/9"), net("2001:db8::/32")]),
                                          dat.network_entry("x", [net("10.128.0.0/9"), net("10.1.0.0/16")])])
        self.assertEqual(dat.networks(merged), [net("10.0.0.0/8"), net("2001:db8::/32")])

    def test_sources_are_combined_without_the_skipped_categories(self):
        sources = {"a": {"geosite": {"x": site("x", ("domain", "a.com")), "big": site("big", ("domain", "z.com"))}},
                   "b": {"geosite": {"x": site("x", ("domain", "b.com")), "y": site("y", ("domain", "y.com"))}},
                   "c": {"geoip": {}}}
        merged = formats.merge_sources(sources, "geosite", dat.merge_domains, ["big"])
        self.assertEqual(sorted(merged), ["x", "y"])
        self.assertEqual(dat.domains(merged["x"]), {("domain", "a.com"), ("domain", "b.com")})


class CountryTests(unittest.TestCase):
    def country(self, geosite, spec, custom=None):
        with tempfile.TemporaryDirectory() as work:
            for name, text in (custom or {}).items():
                (Path(work) / name).write_text(text)
            return build.country_domains({"s": {"geosite": geosite}}, spec, Path(work))

    def test_covered_names_are_pruned(self):
        rules, _ = self.country({"a": site("a", ("domain", "ru"), ("domain", "x.ru"), ("full", "ru"),
                                           ("domain", "aru"), ("full", "y.com"))}, {"domains": ["s:a"]})
        self.assertEqual(rules, [("domain", "aru"), ("domain", "ru"), ("full", "y.com")])

    def test_blocked_names_leave_the_list_or_become_exceptions(self):
        rules, exceptions = self.country(
            {"a": site("a", ("domain", "ru"), ("domain", "blocked.com"), ("domain", "bank.com")),
             "inside": site("inside", ("domain", "ru"), ("domain", "bank.com"), ("domain", "bank.ru")),
             "b": site("b", ("domain", "blocked.com"), ("domain", "news.ru"), ("domain", "bank.ru"),
                       ("domain", "bank.com"), ("domain", "abroad.org"))},
            {"domains": ["s:a", "s:inside"], "blocked": ["s:b"], "blocked_keep": ["s:inside"]})
        self.assertEqual(rules, [("domain", "bank.com"), ("domain", "ru")])
        self.assertEqual(exceptions, [("domain", "news.ru")])

    def test_custom_files(self):
        rules, exceptions = self.country(
            {"a": site("a", ("domain", "ir"), ("domain", "bad.com"))}, {"domains": ["s:a"]},
            {"direct.txt": "# note\nShop.com # why\nfull:one.org\n", "exclude.txt": "bad.com\nbad.ir\n"})
        self.assertEqual(rules, [("domain", "ir"), ("domain", "shop.com"), ("full", "one.org")])
        self.assertEqual(exceptions, [("domain", "bad.ir")])

    def test_unknown_category_is_refused(self):
        with self.assertRaisesRegex(ValueError, "s:missing"):
            self.country({}, {"domains": ["s:missing"]})


class CheckTests(unittest.TestCase):
    CONFIG = {"never_direct": ["telegram.org"], "never_direct_ips": ["8.8.8.8"], "max_drop_percent": 20}
    SPEC = {"min": {"domains": 1, "ipv4": 1, "ipv6": 1}, "direct": ["shop.ir"], "direct_ips": ["5.0.0.1"]}

    def check(self, previous=None, **changes):
        result = {"domains": [("domain", "ir")], "ipv4": [net("5.0.0.0/8")], "ipv6": [net("2001:db8::/32")], **changes}
        return build.check("ir", self.SPEC, self.CONFIG, result, previous or {})

    def test_good_list_passes(self):
        self.assertEqual(self.check({"domains": 1, "ipv4": 1, "ipv6": 1}), [])

    def test_each_problem_is_caught(self):
        for changes, expected in (
            ({"domains": [("domain", "ir"), ("domain", "org")]}, "telegram.org would go direct"),
            ({"domains": [("domain", "com")]}, "shop.ir is missing"),
            ({"ipv4": [net("5.0.0.0/8"), net("8.8.8.0/24")]}, "8.8.8.8 would go direct"),
            ({"ipv4": [net("6.0.0.0/8")]}, "5.0.0.1 is missing"),
            ({"ipv6": []}, "0 ipv6 rules"),
            ({"previous": {"ipv4": 2}}, "ipv4 fell from 2 to 1"),
        ):
            with self.subTest(expected):
                self.assertTrue(any(expected in problem for problem in self.check(**changes)))


class FormatTests(unittest.TestCase):
    def test_rule_lines(self):
        rules = [("domain", "ir"), ("full", "a.com"), ("regexp", "x")]
        self.assertEqual(list(formats.classical(rules, [net("5.0.0.0/8"), net("2001:db8::/32")], ",no-resolve")), [
            "DOMAIN-SUFFIX,ir", "DOMAIN,a.com", "IP-CIDR,5.0.0.0/8,no-resolve", "IP-CIDR6,2001:db8::/32,no-resolve"])
        self.assertEqual(formats.sing_box_source(rules)["rules"],
                         [{"domain_suffix": ["ir"], "domain": ["a.com"], "domain_regex": ["x"]}])


class DirectFileTests(unittest.TestCase):
    def test_every_country_has_an_exceptions_category(self):
        config = {"countries": {"ir": {"category": "category-ir"}, "ru": {"category": "category-ru"}}, "skip_categories": []}
        empty = {"domains": [("domain", "ir")], "exceptions": [], "ipv4": [net("5.0.0.0/8")], "ipv6": []}
        results = {"ir": empty, "ru": {**empty, "exceptions": [("domain", "blocked.ru")]}}
        with tempfile.TemporaryDirectory() as work:
            formats.write_all(Path(work), config, {}, results, None, None)
            written = dat.read(Path(work) / "geosite-direct.dat")
        self.assertEqual(sorted(written), ["category-ir", "category-ir-exceptions", "category-ru", "category-ru-exceptions"])
        self.assertEqual(dat.domains(written["category-ir-exceptions"]), {("full", "none.invalid")})
        self.assertEqual(dat.domains(written["category-ru-exceptions"]), {("domain", "blocked.ru")})


class ArchiveTests(unittest.TestCase):
    def test_archive_holds_the_apps_files_and_repeats_exactly(self):
        with tempfile.TemporaryDirectory() as work:
            dist = Path(work)
            (dist / "geosite-direct.dat").write_bytes(b"sites")
            for name in ("ir-ipv4", "ir-ipv6"):
                build.write_lines(dist / "text" / f"{name}.txt", [name])
            for name in ("a.zip", "b.zip"):
                build.write_archive(dist / name, dist, "202612280105", ["ir"])
            self.assertEqual((dist / "a.zip").read_bytes(), (dist / "b.zip").read_bytes())
            with zipfile.ZipFile(dist / "a.zip") as archive:
                self.assertEqual({name: archive.read(name) for name in archive.namelist()}, {
                    "VERSION": b"202612280105\n", "geosite.dat": b"sites",
                    "ir-ipv4.txt": b"ir-ipv4\n", "ir-ipv6.txt": b"ir-ipv6\n"})


class ConfigTests(unittest.TestCase):
    def test_every_reference_names_a_source_and_custom_files_parse(self):
        config = json.loads((ROOT / "countries.json").read_text())
        references = []
        for code, spec in config["countries"].items():
            for key in ("domains", "blocked", "blocked_keep", "ips"):
                references += spec.get(key, [])
            for name in ("direct.txt", "exclude.txt"):
                build.read_custom(ROOT / "custom" / code / name)
        for reference in references:
            self.assertIn(reference.split(":")[0], config["sources"])


if __name__ == "__main__":
    unittest.main()
