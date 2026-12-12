"""Build the documentation site's source from docs/: ``python tools/docs_site.py OUT``.

GitHub Pages renders the Markdown (branch gh-pages, Jekyll).  Each page gets a front matter, a README.md
becomes its folder's index, and links that leave docs/ point to the repository.  ``docs.yml`` runs it.
"""
from __future__ import annotations

import os
import posixpath
import re
import shutil
import sys

REPO = "https://github.com/caoyuan96421/easyEBL"
BRANCH = "main"
DOCS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs")

CONFIG = """title: easyEBL
description: Electron-beam lithography, SEM imaging and EDS for a converted SEM
theme: jekyll-theme-primer
plugins:
  - jekyll-relative-links
relative_links:
  enabled: true
"""

HOME = f"""# easyEBL

easyEBL turns a conventional scanning electron microscope into an electron-beam lithography system: one
program for lithography, SEM imaging, X-ray analysis (EDS) and microscope control.
[Source code]({REPO}) · [What is new]({REPO}/blob/{BRANCH}/CHANGELOG.md)

## Start here

- [**Tutorial**](tutorial/README.md): electron-beam lithography from the beginning, with three worked examples
  on a simulated instrument. No microscope needed.
- [**Standard operating procedure**](tutorial/SOP.md): the checklist for the real instrument.
- [**Troubleshooting and glossary**](tutorial/troubleshooting.md)

## Reference

- [User manual]({REPO}/blob/{BRANCH}/README.md): every window and setting (the repository's README)
- [Details for AI agents](DETAILS.md): a dense implementation reference
- [Architecture](architecture.md)
- DP5: [acquisition guide](dp5/acquisition_guide.md), [driver](dp5/driver_architecture.md)
- S-3000: [the stage controller's serial link](s3000/stage_controller_link.md)
"""

LINK = re.compile(r"(\]\()([^)\s]+)(\))")


def page(text: str, rel: str, missing: list) -> str:
    """*text* of docs/*rel* (posix path) as a page of the site."""
    here = posixpath.dirname(rel)

    def fix(m):
        url = m.group(2)
        if re.match(r"[a-z]+:|#|//", url):
            return m.group(0)
        path, _, anchor = url.partition("#")
        target = posixpath.normpath(posixpath.join(here, path))
        tail = "#" + anchor if anchor else ""
        if target.startswith("../"):
            return f"{m.group(1)}{REPO}/blob/{BRANCH}/{target[3:]}{tail}{m.group(3)}"
        if target != "index.md" and not os.path.exists(os.path.join(DOCS, target)):
            missing.append(f"{rel}: {url}")
        if posixpath.basename(path) == "README.md":
            path = path[:-len("README.md")] + "index.md"
        return m.group(1) + path + tail + m.group(3)

    title = next((ln[2:].strip() for ln in text.splitlines() if ln.startswith("# ")), "easyEBL")
    title = title.replace("`", "").replace('"', "'")
    return f'---\ntitle: "{title}"\n---\n\n' + LINK.sub(fix, text)


def build(out: str) -> list:
    """Write the site's source into the new folder *out*; returns links to files that do not exist."""
    missing: list = []
    shutil.copytree(DOCS, out)
    for root, _, files in os.walk(out):
        for name in files:
            if not name.endswith(".md"):
                continue
            p = os.path.join(root, name)
            with open(p, encoding="utf-8") as f:
                text = f.read()
            os.remove(p)
            rel = os.path.relpath(p, out).replace(os.sep, "/")
            with open(os.path.join(root, "index.md" if name == "README.md" else name), "w", encoding="utf-8",
                      newline="\n") as f:
                f.write(page(text, rel, missing))
    for name, text in (("index.md", page(HOME, "index.md", missing)), ("_config.yml", CONFIG)):
        with open(os.path.join(out, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    return missing


if __name__ == "__main__":
    bad = build(sys.argv[1])
    if bad:
        sys.exit("links to missing files:\n  " + "\n  ".join(bad))
