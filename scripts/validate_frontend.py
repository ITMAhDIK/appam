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

errors = []
for page in ["index.html", "studio.html", "billing.html", "admin.html"]:
    parser = DocumentCheck()
    parser.feed((ROOT / page).read_text(encoding="utf-8"))
    if not parser.rtl:
        errors.append(f"{page}: document must declare RTL direction.")
    if parser.duplicates:
        errors.append(f"{page}: duplicate IDs: " + ", ".join(parser.duplicates))
    for asset in parser.assets:
        if not (ROOT / asset).is_file():
            errors.append(f"{page}: missing referenced asset: {asset}")
if errors:
    print("\\n".join(errors))
    sys.exit(1)
print("Frontend validation passed for landing page, Studio, Billing and Admin.")
