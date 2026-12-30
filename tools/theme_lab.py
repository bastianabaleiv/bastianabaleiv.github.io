"""Preview the blog in every built-in Quarto theme and layout, with dropdowns.

    python tools/theme_lab.py                 # build all themes and serve
    python tools/theme_lab.py flatly litera   # only the current theme and these
    python tools/theme_lab.py --serve-only    # serve the last build

Each theme is a full render into _theme-lab/<theme>/ (git-ignored). Renders run
in temporary copies of the project, so _quarto.yml and _site are not touched.

Layouts are extra pages in each render: index-grid.html, about-jolla.html, etc.
The About templates are built around a picture and links, so when about.qmd has
none, those variants get a placeholder picture and a GitHub link.
"""

import argparse
import functools
import http.server
import json
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "_theme-lab"
CURRENT = "current"  # the theme configured in _quarto.yml
LISTINGS = ["default", "grid", "table"]
ABOUTS = ["jolla", "trestles", "solana", "marquee", "broadside"]

PLACEHOLDER = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 400">
<rect width="400" height="400" fill="#9aa5b1"/><circle cx="200" cy="150" r="70" fill="#e4e7eb"/>
<path d="M60 400a140 140 0 0 1 280 0z" fill="#e4e7eb"/></svg>
"""

SWITCHER = """
<style>#theme-lab :is(button, select) { background: #fff; color: #000; }</style>
<div id="theme-lab" style="position:fixed;right:16px;bottom:16px;z-index:9999;display:flex;gap:6px;
  align-items:center;padding:8px;border-radius:8px;background:#222;color:#fff;
  font:14px system-ui,sans-serif;box-shadow:0 2px 10px #0006">
  <button type="button" data-step="-1" aria-label="Previous theme">&larr;</button>
  <select id="theme-lab-theme" aria-label="Theme" style="font:inherit;padding:2px"></select>
  <button type="button" data-step="1" aria-label="Next theme">&rarr;</button>
  <select id="theme-lab-layout" aria-label="Layout" style="font:inherit;padding:2px"></select>
</div>
<script>
(() => {
  const themes = __THEMES__, theme = __THEME__, page = __PAGE__, layouts = __LAYOUTS__;
  const base = "../".repeat(page.split("/").length);
  const go = (t, p) => { location.href = base + t + "/" + p; };
  const box = document.getElementById("theme-lab");

  const themeSelect = document.getElementById("theme-lab-theme");
  for (const t of themes) themeSelect.add(new Option(t, t, t === theme, t === theme));
  themeSelect.addEventListener("change", () => go(themeSelect.value, page));
  for (const b of box.querySelectorAll("button")) {
    b.addEventListener("click", () => {
      const i = themes.indexOf(theme) + Number(b.dataset.step);
      go(themes[(i + themes.length) % themes.length], page);
    });
  }

  // Only the home and About pages have layouts to choose from.
  const layoutSelect = document.getElementById("theme-lab-layout");
  const original = Object.keys(layouts).find((o) => Object.values(layouts[o]).includes(page));
  if (original) {
    for (const [name, p] of Object.entries(layouts[original])) {
      layoutSelect.add(new Option(name, p, p === page, p === page));
    }
    layoutSelect.addEventListener("change", () => go(theme, layoutSelect.value));
    sessionStorage.setItem("theme-lab:" + original, page);
  } else {
    layoutSelect.hidden = true;
  }

  // Keep the chosen layouts while browsing: point links at the chosen variant.
  // Quarto may shorten ".../index.html" links to ".../".
  const full = (url) => url.replace(/\\/$/, "/index.html");
  for (const a of document.querySelectorAll("a[href]")) {
    const [target, hash] = a.href.split("#");
    for (const o of Object.keys(layouts)) {
      if (full(target) !== new URL(base + theme + "/" + o, location.href).href) continue;
      const chosen = sessionStorage.getItem("theme-lab:" + o);
      if (chosen) a.href = base + theme + "/" + chosen + (hash ? "#" + hash : "");
      // Quarto only marks the original page as active in the navbar.
      if (o === original && a.matches(".nav-link")) a.classList.add("active");
    }
  }

  // The browser may restore an old selection when navigating back.
  addEventListener("pageshow", () => {
    themeSelect.value = theme;
    if (original) layoutSelect.value = page;
  });
})();
</script>
"""


def builtin_themes():
    paths = subprocess.run(
        ["quarto", "--paths"], check=True, capture_output=True, text=True
    ).stdout.split()
    for path in paths:
        found = Path(path, "formats/html/bootstrap/themes").glob("*.scss")
        if names := sorted(f.stem for f in found):
            return names
    sys.exit("Could not find Quarto's built-in themes")


def add_layouts(project):
    """Write a copy of the home and About pages per layout.

    Returns {original page: {layout label: page}} for the dropdown.
    """

    def write(name, text):
        # Keep the copies out of the site search.
        text = text.replace("---\n", "---\nsearch: false\n", 1)
        (project / f"{name}.qmd").write_text(text)
        return f"{name}.html"

    home = (project / "index.qmd").read_text()
    listing = re.search(r"^  type: *(\w+) *$", home, re.M)
    if not listing:
        sys.exit("index.qmd needs a listing with a '  type: ...' line")
    homes = {f"{listing[1]} (current)": "index.html"}
    for kind in LISTINGS:
        if kind != listing[1]:
            text = home[: listing.start(1)] + kind + home[listing.end(1) :]
            homes[kind] = write(f"index-{kind}", text)

    about = (project / "about.qmd").read_text()
    template = re.search(r"^  template: *(\w+) *$", about, re.M)
    if not template and re.search(r"^about:", about, re.M):
        sys.exit("about.qmd has an 'about:' without a '  template: ...' line")
    abouts = {f"{template[1] if template else 'plain'} (current)": "about.html"}
    for kind in ABOUTS:
        if template and kind == template[1]:
            continue
        if template:
            text = about[: template.start(1)] + kind + about[template.end(1) :]
        else:
            extra = (
                f"about:\n  template: {kind}\n  links:\n    - icon: github\n"
                "      text: GitHub\n      href: https://github.com/bastianabaleiv\n"
            )
            if not re.search(r"^image:", about, re.M):
                (project / "theme-lab-placeholder.svg").write_text(PLACEHOLDER)
                extra += "image: theme-lab-placeholder.svg\n"
            text = about.replace("---\n", "---\n" + extra, 1)
        abouts[kind] = write(f"about-{kind}", text)

    return {"index.html": homes, "about.html": abouts}


def render(theme, themes):
    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp, "site")
        shutil.copytree(
            ROOT,
            project,
            ignore=shutil.ignore_patterns(
                ".git", ".quarto", ".venv", "_site", "_theme-lab"
            ),
        )
        layouts = add_layouts(project)
        cmd = ["quarto", "render"]
        if theme != CURRENT:
            (project / "_quarto-themelab.yml").write_text(
                f"format:\n  html:\n    theme: {theme}\n"
            )
            cmd += ["--profile", "themelab"]
        result = subprocess.run(cmd, cwd=project, capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(f"{theme} failed to render:\n{result.stderr}")

        site = project / "_site"
        for page in site.rglob("*.html"):
            switcher = (
                SWITCHER.replace("__THEMES__", json.dumps(themes))
                .replace("__LAYOUTS__", json.dumps(layouts))
                .replace("__THEME__", json.dumps(theme))
                .replace("__PAGE__", json.dumps(page.relative_to(site).as_posix()))
            )
            head, end, tail = page.read_text().rpartition("</body>")
            if end:
                page.write_text(head + switcher + end + tail)
        shutil.copytree(site, OUT / theme)
    print(f"  {theme}", flush=True)


def build(selected):
    available = builtin_themes()
    if unknown := set(selected) - set(available):
        sys.exit(f"Unknown: {', '.join(sorted(unknown))}\nThemes: {', '.join(available)}")
    themes = [CURRENT, *(sorted(set(selected)) or available)]

    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir()
    print(f"Rendering {len(themes)} versions of the site...", flush=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda t: render(t, themes), themes))
    (OUT / "index.html").write_text(
        f'<!doctype html><meta http-equiv="refresh" content="0; url={CURRENT}/index.html">'
    )


def serve(port):
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=OUT)
    with http.server.ThreadingHTTPServer(("127.0.0.1", port), handler) as server:
        print(f"Theme lab: http://localhost:{port}/  (Ctrl+C to stop)", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("themes", nargs="*", help="themes to build (default: all)")
    parser.add_argument("--port", type=int, default=4200)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--serve-only", action="store_true")
    mode.add_argument("--build-only", action="store_true")
    args = parser.parse_args()

    if args.serve_only and not (OUT / "index.html").exists():
        sys.exit("Nothing built yet: run without --serve-only first")
    if not args.serve_only:
        build(args.themes)
    if not args.build_only:
        serve(args.port)
