"""Check local links and heading fragments across the published Markdown guides."""

import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

root = Path(__file__).resolve().parents[1]
pages = [
    *root.glob("*.md"),
    *root.glob("docs/*.md"),
    *root.glob("verification/*.md"),
    *root.glob("verification/*/*.md"),
]
links = 0
errors = []
for page in pages:
    for url in re.findall(r"\]\(([^)]+)\)", page.read_text()):
        parts = urlsplit(url)
        if parts.scheme or parts.netloc:
            continue
        target = page.parent / unquote(parts.path) if parts.path else page
        links += 1
        if not target.exists():
            errors.append((page.name, url))
        elif parts.fragment and target.suffix == ".md":
            headings = re.findall(r"^#+ (.+)$", target.read_text(), re.MULTILINE)
            anchors = {
                re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings
            }
            if unquote(parts.fragment) not in anchors:
                errors.append((page.name, url))
if errors:
    raise SystemExit(f"Broken documentation links: {errors}")
print(f"Checked {links} local links across {len(pages)} pages")
