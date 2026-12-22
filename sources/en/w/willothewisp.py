"""Willo the Wisp (willothewisp.to) — English BL and romance web novels.

Fictioneer theme with the stock markup, so the template does the work. Each
story has a free chapter group (``_publish``) and a premium group
(``_premium``, shown with a lock icon). Premium chapters are skipped and
counted; their links point to ``?post_type=fcn_chapter&p=N`` and are never
fetched.

Measured on 4 novels (locked rows / chapter rows, excluding folding toggles):
Oh, Funky Love 81/136, Rebirthday 14/97, Gladiator Temporis 13/120,
The Night the Runaway Grand Duchess Is Tamed 86/137 — 194 of 490 overall
(about 40%), so the site is not treated as mostly paywalled.
"""

from lncrawl.templates.fictioneer import FictioneerTemplate


class WillotheWispCrawler(FictioneerTemplate):
    base_url = ["https://willothewisp.to/"]
    language = "en"
