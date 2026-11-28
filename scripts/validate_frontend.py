from html.parser import HTMLParser
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
class DocumentCheck(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()
        self.duplicates = []
        self.assets = []
        self.rtl = False
    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "html" and values.get("dir") == "rtl":
            self.rtl = True
        if "id" in values:
            if values["id"] in self.ids:
                self.duplicates.append(values["id"])
            self.ids.add(values["id"])
        if tag in {"script", "link"}:
            key = "src" if tag == "script" else "href"
            value = values.get(key, "")
            if value.startswith("./assets/"):
                self.assets.append(value[2:])

html = (ROOT / "index.html").read_text(encoding="utf-8")
parser = DocumentCheck()
parser.feed(html)
errors = []
if not parser.rtl:
    errors.append("Document must declare RTL direction.")
if parser.duplicates:
    errors.append("Duplicate HTML IDs: " + ", ".join(parser.duplicates))
for asset in parser.assets:
    if not (ROOT / asset).is_file():
        errors.append("Missing referenced asset: " + asset)
for required in ["assets/css/app.css", "assets/js/app.js"]:
    if not (ROOT / required).is_file():
        errors.append("Missing required file: " + required)
if errors:
    print("\n".join(errors))
    sys.exit(1)
print(f"Frontend validation passed: {len(parser.ids)} unique IDs, {len(parser.assets)} local assets.")
