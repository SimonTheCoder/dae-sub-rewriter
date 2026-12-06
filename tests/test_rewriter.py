"""Tests for dae-sub-rewriter (stdlib unittest, no network)."""

import base64
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import rewriter  # noqa: E402

EXIT_URI = "trojan://user@1.2.3.4:8888?security=tls&type=tcp"
EXIT_NAME = "myexit"


class TestDecode(unittest.TestCase):
    def test_base64_subscription(self):
        raw = base64.b64encode(b"ss://abc@h1:8388#NodeA").decode()
        self.assertEqual(rewriter.decode_subscription(raw.encode()), "ss://abc@h1:8388#NodeA")

    def test_plain_text_fallback(self):
        self.assertEqual(
            rewriter.decode_subscription(b"ss://abc@h1:8388#NodeA"),
            "ss://abc@h1:8388#NodeA",
        )

    def test_non_utf8_bytes(self):
        self.assertIn("abc", rewriter.decode_subscription(b"\xff\xfe ss://abc@h:1#N"))

    def test_base64_with_trailing_newline_and_padding(self):
        raw = base64.b64encode(b"ss://abc@h1:8388#NodeA").decode() + "\n\n"
        self.assertEqual(rewriter.decode_subscription(raw.encode()), "ss://abc@h1:8388#NodeA")

    def test_double_base64(self):
        inner = base64.b64encode(b"ss://abc@h1:8388#NodeA")
        outer = base64.b64encode(inner)
        self.assertEqual(rewriter.decode_subscription(outer), "ss://abc@h1:8388#NodeA")


class TestNames(unittest.TestCase):
    def test_fragment_name(self):
        self.assertEqual(
            rewriter.channel_name("ss://abc@h1:8388#United%20States%2001"),
            "United States 01",
        )

    def test_vmess_ps_name(self):
        raw = "vmess://" + base64.b64encode(
            b'{"ps":"Japan-01","add":"jp.example.com","port":"443"}'
        ).decode()
        self.assertEqual(rewriter.channel_name(raw), "Japan-01")

    def test_no_name(self):
        self.assertEqual(rewriter.channel_name("ss://abc@h1:8388"), "unknown")

    def test_host_port(self):
        self.assertEqual(
            rewriter.host_port("ss://abc@h1.example.com:8388#N"), "h1.example.com:8388"
        )

    def test_host_port_vmess(self):
        raw = "vmess://" + base64.b64encode(
            b'{"ps":"x","add":"jp.example.com","port":"443"}'
        ).decode()
        self.assertEqual(rewriter.host_port(raw), "jp.example.com:443")


class TestSanitize(unittest.TestCase):
    def test_emoji_and_spaces_dropped(self):
        self.assertEqual(rewriter.sanitize("🇺🇸 United States 01"), "United-States-01")

    def test_all_invalid_chars(self):
        self.assertEqual(rewriter.sanitize("🇺🇸 🇯🇵"), "node")


class TestRewrite(unittest.TestCase):
    SUB = (
        "ss://abc@h1.example.com:8388#United%20States%2001\n"
        "ss://abc@h1.example.com:8388#United%20States%2001\n"  # dup by host:port
        "ss://abc@h2.example.com:8388#Japan-02\n"
        "ss://abc@h3.example.com:8388#\u5269\u4f59\u6d41\u91cf\n"  # CJK status line
        "trojan://pw@h4.example.com:443?security=tls#KR-01\n"
    )

    def test_rewrite_chains_every_node(self):
        out = rewriter.rewrite(self.SUB.encode(), EXIT_URI, EXIT_NAME).decode()
        lines = [l for l in out.splitlines() if l]
        self.assertEqual(len(lines), 3)  # dup + CJK line dropped
        self.assertTrue(lines[0].startswith(EXIT_URI + "#myexit-via-United-States-01 -> "))
        self.assertIn("-> ss://abc@h2.example.com:8388#Japan-02", out)
        self.assertIn("trojan://pw@h4.example.com:443?security=tls#KR-01", out)

    def test_empty_input(self):
        self.assertEqual(rewriter.rewrite(b"", EXIT_URI, EXIT_NAME), b"\n")

    def test_cache_is_private(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "css.txt")
            rewriter.write_cache(path, b"trojan://secret\n")
            self.assertEqual(open(path, "rb").read(), b"trojan://secret\n")
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertFalse(os.path.exists(path + ".tmp"))

    def test_exit_uri_fragment_is_replaced(self):
        out = rewriter.rewrite(
            self.SUB.encode(), EXIT_URI + "#vps61-trojan", EXIT_NAME
        ).decode()
        first = out.splitlines()[0]
        self.assertEqual(first.count("#"), 2)  # our fragment + the channel's
        self.assertTrue(first.startswith(EXIT_URI + "#myexit-via-United-States-01 -> "))

    def test_cjk_named_nodes_are_kept(self):
        sub = (
            "ss://abc@hk1.example.com:8388#%E9%A6%99%E6%B8%AF%2001\n"
            "ss://abc@jp1.example.com:8388#%E6%97%A5%E6%9C%AC-%E4%B8%9C%E4%BA%AC\n"
        )
        lines = [
            l
            for l in rewriter.rewrite(sub.encode(), EXIT_URI, EXIT_NAME).decode().splitlines()
            if l
        ]
        self.assertEqual(len(lines), 2)  # not mistaken for status lines
        self.assertIn("#myexit-via-hk1.example.com-8388 -> ", lines[0])
        self.assertIn("#myexit-via-jp1.example.com-8388 -> ", lines[1])

    def test_status_lines_are_dropped(self):
        sub = (
            "ss://abc@h1.example.com:8388#%E5%89%A9%E4%BD%99%E6%B5%81%E9%87%8F%EF%BC%9A100GB\n"
            "ss://abc@h2.example.com:8388#%E5%A5%97%E9%A4%90%E5%88%B0%E6%9C%9F%EF%BC%9A2026-01-01\n"
            "ss://abc@h3.example.com:8388#%E5%AE%98%E7%BD%91%20example.com\n"
            "ss://abc@h4.example.com:8388#Tokyo-01\n"
        )
        lines = [
            l
            for l in rewriter.rewrite(sub.encode(), EXIT_URI, EXIT_NAME).decode().splitlines()
            if l
        ]
        self.assertEqual(len(lines), 1)
        self.assertIn("Tokyo-01", lines[0])

    def test_duplicate_labels_are_disambiguated(self):
        sub = "ss://abc@a.example.com:1#Node\nss://abc@b.example.com:2#Node\n"
        out = rewriter.rewrite(sub.encode(), EXIT_URI, EXIT_NAME).decode()
        labels = [l.split("#myexit-via-")[1].split(" -> ")[0] for l in out.splitlines() if l]
        self.assertEqual(labels, ["Node", "Node-2"])


class TestConfig(unittest.TestCase):
    def test_load_config(self):
        env = {
            "UPSTREAMS": '{"css": "https://a.example.com/sub"}',
            "EXIT_URI": EXIT_URI,
            "EXIT_NAME": "vps",
            "PORT": "9999",
            "CACHE_DIR": "/tmp/cache",
            "BIND": "0.0.0.0",
        }
        cfg = rewriter.load_config(env)
        self.assertEqual(cfg["exit_name"], "vps")
        self.assertEqual(cfg["port"], 9999)
        self.assertEqual(list(cfg["upstreams"]), ["css"])

    def test_missing_exit_uri(self):
        with self.assertRaises(ValueError):
            rewriter.load_config({"UPSTREAMS": "{}"})

    def test_bad_upstreams_json(self):
        with self.assertRaises(ValueError):
            rewriter.load_config(
                {"UPSTREAMS": "not-json", "EXIT_URI": EXIT_URI}
            )

    def test_empty_upstreams(self):
        with self.assertRaises(ValueError):
            rewriter.load_config({"UPSTREAMS": "{}", "EXIT_URI": EXIT_URI})


if __name__ == "__main__":
    unittest.main()
