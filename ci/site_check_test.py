"""Run: python3 ci/site_check_test.py"""
import unittest

from site_check import find


class FindTest(unittest.TestCase):
    def test_flags_an_address_at_1276(self):
        self.assertEqual(find("host: 10.0.61.20:5432"), ["10.0.61.20"])

    def test_flags_plain_and_1276_names(self):
        for name in ("argocd.kian.sh", "dns.1276.kian.sh", "ca.core.internal.kian.sh"):
            with self.subTest(name):
                self.assertEqual(find(f"url: https://{name}/path"), [name])
                self.assertEqual(find(f"host: {name}"), [name])

    def test_allows_1501s_own_addresses_and_names(self):
        self.assertEqual(find("a: 10.10.60.18\nb: wiki.1501.kian.sh\nc: 1501.kian.sh"), [])

    def test_allows_what_cannot_be_called(self):
        for text in (
            "dns.kian.sh/provider: internal",  # label key
            '- "*.kian.sh"',  # certificate or CORS wildcard
            "- https://*.prod.kian.sh",
            "cidr: 10.0.0.0/8",
            "For example `10.0.0.5:8080`",  # text inside a CRD
        ):
            with self.subTest(text):
                self.assertEqual(find(text), [])

    def test_allows_the_known_exception(self):
        self.assertEqual(find("endpoint: 10.0.60.162:4317"), [])

    def test_lookalikes_do_not_match(self):
        self.assertEqual(find("a: 110.0.60.16\nb: 10.0.60.1620\nc: x.kian.shop\nd: 1.10.0.60.16"), [])

    def test_a_lookalike_does_not_hide_behind_1501(self):
        self.assertEqual(find("host: x1501.kian.sh"), ["x1501.kian.sh"])


if __name__ == "__main__":
    unittest.main()
