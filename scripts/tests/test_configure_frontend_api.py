import tempfile
import unittest
from pathlib import Path

from configure_frontend_api import configure, render_config


class FrontendApiConfigTests(unittest.TestCase):
    def test_requires_gateway_url(self):
        with self.assertRaisesRegex(ValueError, "APPAM_API_BASE"):
            render_config("")

    def test_requires_public_https_gateway_and_api_suffix(self):
        invalid_values = (
            "http://api.example.com/api",
            "https://api.example.com/",
            "https://user:secret@api.example.com/api",
            "https://api.example.com/api?token=secret",
            "https://api.example.com/api#fragment",
        )
        for value in invalid_values:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    render_config(value)

    def test_renders_gateway_url_as_a_javascript_string(self):
        rendered = render_config("https://api.example.com/api/")
        self.assertIn('apiBase: "https://api.example.com/api"', rendered)

    def test_configure_writes_generated_asset(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "deployment-config.js"
            configure("https://api.example.com/api", destination)
            self.assertEqual(destination.read_text(encoding="utf-8"), render_config("https://api.example.com/api"))


if __name__ == "__main__":
    unittest.main()
