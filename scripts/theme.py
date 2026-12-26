"""Shared page shell for every Butterfly view."""
from __future__ import annotations

VERSION = "1.1.2"

_SHORT_WORDS = {"INC", "CO", "THE", "OF", "AND", "NEW", "AIR", "GAS", "OIL"}


def display_name(value: object) -> str:
    """Soften all-capitals listing names for display; short acronyms are kept."""
    name = str(value or "")
    if not (name.isupper() and " " in name):
        return name
    return " ".join(w.capitalize() if len(w) > 3 or w in _SHORT_WORDS else w for w in name.split())


_NAV = (
    ("research", "Research", "", '<path d="M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14Zm9 16-4-4"/>'),
    ("leadership", "Leadership", "leadership/", '<path d="M5 20v-6M12 20V4M19 20v-10"/>'),
    ("leads", "Signal Leads", "leads/", '<path d="M13 3 5 14h6l-1 7 9-12h-6l0-6Z"/>'),
)


def _links(page: str, root: str) -> str:
    out = []
    for key, label, path, icon in _NAV:
        current = ' aria-current="page"' if key == page else ""
        out.append(f'<a href="{root}{path}"{current}><svg viewBox="0 0 24 24" aria-hidden="true">{icon}</svg><span>{label}</span></a>')
    return "".join(out)


def shell(*, page: str, title: str, heading: str, body: str, root: str, stamp: str = "",
          scripts: tuple[str, ...] = ()) -> str:
    extra = "".join(f'<script src="{root}assets/{name}?v={VERSION}" defer></script>' for name in scripts)
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
        '<meta name="theme-color" content="#0b1f33"><meta name="mobile-web-app-capable" content="yes">'
        '<meta name="apple-mobile-web-app-capable" content="yes">'
        '<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">'
        '<meta name="apple-mobile-web-app-title" content="BTH">'
        f'<title>{title}</title>'
        f'<link rel="manifest" href="{root}manifest.webmanifest"><link rel="apple-touch-icon" href="{root}apple-touch-icon.png">'
        f'<link rel="icon" href="{root}favicon.ico" sizes="any">'
        f'<link rel="preload" href="{root}assets/fonts/inter.woff2" as="font" type="font/woff2" crossorigin>'
        f'<link rel="preload" href="{root}assets/fonts/source-serif.woff2" as="font" type="font/woff2" crossorigin>'
        '<style>html{background:#f4f5f7}html.dark{background:#0a0d13}body{margin:0}</style>'
        "<script>try{var t=localStorage.getItem('butterfly-theme');if(t==='dark'||(!t&&matchMedia('(prefers-color-scheme: dark)').matches))document.documentElement.classList.add('dark')}catch(e){}</script>"
        f'<link rel="stylesheet" href="{root}assets/app.css?v={VERSION}">'
        f'</head><body data-page="{page}" data-root="{root}"><div class="safe-top" aria-hidden="true"></div>'
        f'<div class="page"><div class="topbar"><div class="brand"><p class="eyebrow">Butterfly</p><h1>{heading}</h1>'
        f'{f"<p class=stamp>{stamp}</p>" if stamp else ""}</div>'
        f'<nav class="nav" aria-label="Primary">{_links(page, root)}</nav>'
        '<button class="theme" type="button" aria-label="Switch theme"><span></span></button></div>'
        f'<main>{body}</main>'
        f'<footer>Research only, not investment advice. Version {VERSION}</footer></div>'
        f'<script src="{root}assets/app.js?v={VERSION}" defer></script>{extra}'
        '<script defer src="/_vercel/insights/script.js"></script></body></html>\n'
    )
