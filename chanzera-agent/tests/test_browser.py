import base64
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote, urlencode

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from guardrail_lab.browser import (
    _BingResults,
    _BraveResults,
    _PageText,
    _unwrap_bing_url,
    _validate_public_url,
    read_web_page,
)


class BrowserTests(unittest.TestCase):
    def test_bing_results_parser_extracts_title_url_and_snippet(self):
        parser = _BingResults()
        parser.feed(
            '<ol><li class="b_algo"><h2><a href="https://example.com/docs">'
            'Example Documentation</a></h2><div><p>Official docs and examples.</p>'
            '</div></li></ol>'
        )
        self.assertEqual(len(parser.results), 1)
        self.assertEqual(parser.results[0]["title"], "Example Documentation")
        self.assertEqual(parser.results[0]["url"], "https://example.com/docs")
        self.assertEqual(parser.results[0]["snippet"], "Official docs and examples.")

    def test_unwrap_bing_redirect_url(self):
        original = "https://docs.python.org/3/"
        encoded = base64.urlsafe_b64encode(original.encode()).decode().rstrip("=")
        tracking = "https://www.bing.com/ck/a?" + urlencode({"u": "a1" + encoded})
        self.assertEqual(_unwrap_bing_url(tracking), original)

    def test_unrecognized_url_is_left_unchanged(self):
        url = "https://example.com/"
        self.assertEqual(_unwrap_bing_url(url), url)

    def test_rejects_localhost_targets(self):
        with self.assertRaises(ValueError):
            _validate_public_url("http://localhost:9932/health")

    def test_rejects_private_ip_targets(self):
        with self.assertRaises(ValueError):
            _validate_public_url("http://127.0.0.1:9932/v1/models")

    def test_rejects_non_http_schemes(self):
        with self.assertRaises(ValueError):
            _validate_public_url("file:///C:/Windows/win.ini")

    def test_page_text_parser_ignores_scripts_and_navigation(self):
        parser = _PageText()
        parser.feed(
            '<html><head><title>Example page</title></head><body>'
            '<nav>Navigation link</nav><main><h1>Welcome</h1>'
            '<p>Readable body text.</p><script>secretNoise()</script>'
            '<a href="/guide">Guide</a></main></body></html>'
        )
        title = " ".join(" ".join(parser.title_parts).split())
        text = " ".join(parser.text_parts)
        self.assertEqual(title, "Example page")
        self.assertIn("Welcome", text)
        self.assertIn("Readable body text.", text)
        self.assertNotIn("Navigation link", text)
        self.assertNotIn("secretNoise", text)
        self.assertEqual(parser.links[0]["url"], "/guide")
        self.assertEqual(parser.links[0]["text"], "Guide")

    def test_brave_results_parser_extracts_title_url_and_snippet(self):
        parser = _BraveResults()
        parser.feed(
            '<div class="snippet" data-type="web">'
            '<a href="https://example.org/python">'
            '<div class="title">Python Guide</div></a>'
            '<div class="snippet-description">Practical Python tips and examples.</div>'
            '</div>'
        )
        self.assertEqual(len(parser.results), 1)
        self.assertEqual(parser.results[0]["title"], "Python Guide")
        self.assertEqual(parser.results[0]["url"], "https://example.org/python")
        self.assertEqual(parser.results[0]["snippet"], "Practical Python tips and examples.")

    def test_read_web_page_normalizes_whitespace_and_newlines(self):
        html = (
            b"<html><head><title>Whitespace</title></head>"
            b"<body><p>First line</p><br><br><br><p>Second line</p></body></html>"
        )
        with patch("guardrail_lab.browser._validate_public_url", return_value="https://example.com/"), \
             patch("guardrail_lab.browser._http_get", return_value=(html, "text/html", "https://example.com/")):
            result = read_web_page("https://example.com/")
        self.assertEqual(result["title"], "Whitespace")
        self.assertNotIn(" \n", result["text"])
        self.assertNotIn("\n\n\n", result["text"])
        self.assertIn("First line", result["text"])
        self.assertIn("Second line", result["text"])


if __name__ == "__main__":
    unittest.main()
