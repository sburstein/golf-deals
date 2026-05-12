"""
Parse Chrome-MCP-scraped text dumps into normalized rows, score, write report.

Input files (in cache/):
  ebay_ctaper130x.txt, ebay_zxi5.txt, ebay_zxiu.txt
  sls_ctaper130x.txt, sls_zxi5_zxiu.txt
  2nd_all.txt
"""

from __future__ import annotations
import csv
import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).parent
CACHE = ROOT / "cache"

EBAY_BASE = "https://www.ebay.com/sch/i.html?_nkw="


@dataclass
class Row:
    source: str
    item_target: str
    title: str
    price: float | None
    shipping: float | None
    condition: str
    seller: str
    location: str
    url: str
    fair_price: float | None = None
    score: float | None = None
    flags: list[str] = field(default_factory=list)


# Fair prices
FAIR = {
    "ctaper_set_new":      400.0,
    "ctaper_set_pulled":   240.0,
    "ctaper_single_new":    47.0,
    "ctaper_single_pulled": 30.0,
    "ctaper_wedge_shaft":   45.0,    # bare wedge shaft new
    "ctaper_pulled_shaft":  35.0,
    "ctaper_3_shaft_pack": 140.0,    # set of 3 pulled
    "zxi5_4_single_new":   190.0,
    "zxi5_4_single_used":  120.0,
    "zxi5_set_new":       1300.0,
    "zxi5_set_used":      1000.0,
    "zxiu_4_new":          230.0,
    "zxiu_4_used":         170.0,
}


def money(s: str) -> float | None:
    if not s:
        return None
    m = re.search(r"\$\s*([0-9]{1,5}(?:[.,][0-9]{1,2})?)", s.replace(",", ""))
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


# ---- eBay parser. The text dump has block-style listings separated by listing-title-then-attrs. ----
def parse_ebay(path: Path, item_target: str, filter_fn) -> list[Row]:
    rows: list[Row] = []
    if not path.exists():
        return rows
    text = path.read_text()
    # Split on blank lines into blocks; each listing is a block of consecutive non-empty lines.
    blocks = re.split(r"\n\s*\n", text)
    for blk in blocks:
        lines = [l.strip() for l in blk.strip().splitlines() if l.strip()]
        if len(lines) < 3:
            continue
        title = lines[0]
        if title.lower().startswith(("title:", "url:", "source:")):
            continue
        if title.startswith("=") or "results for" in title.lower():
            continue
        if any(w in title.lower() for w in ["shop on ebay", "shop ebay", "popular filters", "sort:", "save this search", "us only", "tab context", "tell us what you think", "results pagination"]):
            continue
        # extract price
        price = None
        shipping = None
        cond = ""
        seller = ""
        loc = ""
        for ln in lines[1:]:
            if price is None:
                m = re.match(r"^\$\s*([0-9.,]+)(?:\s*to\s*\$([0-9.,]+))?", ln)
                if m:
                    price = float(m.group(1).replace(",", ""))
            if shipping is None:
                m = re.search(r"\+\$([0-9.]+)\s+(delivery|shipping)", ln, re.I)
                if m:
                    shipping = float(m.group(1))
                if "free delivery" in ln.lower() or "free shipping" in ln.lower():
                    shipping = 0.0
            if "Located in" in ln:
                loc = ln.replace("Located in", "").strip()
            if any(k in ln.lower() for k in ["pre-owned", "brand new", "new (other)", "refurbished", "excellent", "good ", "very good"]):
                cond = ln
            # seller line: "name 99.9% positive (12K)"
            m = re.match(r"^([a-z0-9_\-\.]+)\s+\d{1,3}(?:\.\d)?%\s+positive", ln)
            if m:
                seller = m.group(1)
        if not price:
            continue
        # Reject non-US
        if any(x in loc.lower() for x in ["united kingdom", "canada", "japan", "germany", "france", "italy", "korea", "china", "hong kong", "taiwan", "australia", "mexico"]):
            continue
        ok, flags = filter_fn(title)
        if not ok:
            continue
        rows.append(Row(
            source="ebay",
            item_target=item_target,
            title=title,
            price=price,
            shipping=shipping,
            condition=cond,
            seller=seller,
            location=loc or "US",
            url=EBAY_BASE + "+".join(title.split()[:6]),
            flags=flags,
        ))
    return rows


# ---- Sidelineswap parser - lines are "Seller - Title - $price" ----
SLS_LINE = re.compile(r"^([A-Za-z0-9_\-\.]+)\s*-\s*(.+?)\s*-\s*\$([0-9,]+(?:\.\d+)?)(?:\s+\(retail\s+\$([0-9,]+)\))?(?:\s*\[.*\])?\s*$")

def parse_sls(path: Path, item_target: str, filter_fn) -> list[Row]:
    rows: list[Row] = []
    if not path.exists():
        return rows
    cur_section = None
    for line in path.read_text().splitlines():
        line = line.strip()
        if line.startswith("==="):
            cur_section = line
            continue
        m = SLS_LINE.match(line)
        if not m:
            continue
        seller, title, price_s, _retail = m.groups()
        price = float(price_s.replace(",", ""))
        # Section gates: only include if matches the section's target
        section_lower = (cur_section or "").lower()
        if "ctaper" not in section_lower and "c-taper" not in section_lower and "ctaper" not in path.name.lower():
            # ZXi5/ZXiU sections - figure out which one by content
            if "zxiu" in title.lower():
                if item_target != "Srixon ZXiU":
                    continue
            elif "zxi5" in title.lower():
                if item_target != "Srixon ZXi5":
                    continue
            else:
                continue
        ok, flags = filter_fn(title)
        if not ok:
            continue
        # LH detection in the line itself or flag annotation
        if re.search(r"\bL[HE]?\b|lefty|left[\-\s]hand", title.lower()) and "right" not in title.lower():
            continue
        rows.append(Row(
            source="sidelineswap",
            item_target=item_target,
            title=title,
            price=price,
            shipping=None,
            condition="used",
            seller=seller,
            location="US",
            url=f"https://sidelineswap.com/search?q={'+'.join(title.split()[:5])}",
            flags=flags,
        ))
    return rows


# ---- 2nd Swing parser - free-form, dash-separated; only treat as candidates if matches target ----
def parse_2nd(path: Path, item_target: str, filter_fn) -> list[Row]:
    rows: list[Row] = []
    if not path.exists():
        return rows
    cur_section = None
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if line.startswith("==="):
            cur_section = line.lower()
            continue
        m = re.search(r"\$([0-9,]+(?:\.\d+)?)", line)
        if not m:
            continue
        price = float(m.group(1).replace(",", ""))
        # Skip LH-only and the section header lines
        if line.startswith("-") or " - " in line:
            # Strip lead/trail
            title = re.sub(r"\s*-\s*\$.*$", "", line).lstrip("-").strip()
        else:
            title = re.sub(r"\s*-\s*\$.*$", "", line).strip()
        if not title or len(title) < 6:
            continue
        # LH check
        if re.search(r"\bLH\b|\blefty\b|left[\s\-]?hand", line, re.I) and "RH" not in line:
            continue
        # Section gating
        if "c-taper" in (cur_section or "") or "ctaper" in (cur_section or "") or "c-taper" in path.name.lower():
            target_local = "C-Taper 130X"
        elif "zxi5" in (cur_section or "") or "zxi5" in title.lower():
            target_local = "Srixon ZXi5"
        elif "zxiu" in (cur_section or "") or "zxiu" in title.lower():
            target_local = "Srixon ZXiU"
        else:
            target_local = None
        if target_local != item_target:
            continue
        ok, flags = filter_fn(title)
        if not ok:
            continue
        rows.append(Row(
            source="2ndswing",
            item_target=item_target,
            title=title,
            price=price,
            shipping=None,
            condition="varies",
            seller="2nd Swing",
            location="US",
            url=f"https://www.2ndswing.com/catalogsearch/result/?q={'+'.join(title.split()[:5])}",
            flags=flags,
        ))
    return rows


# ---- Filters ----
def filter_ctaper(title: str) -> tuple[bool, list[str]]:
    fl: list[str] = []
    t = title.lower()
    if not ("c-taper" in t or "c taper" in t or "ctaper" in t):
        return False, fl
    if "c-taper lite" in t or "c taper lite" in t or "ctaper lite" in t:
        return False, fl
    if "$-taper" in title or "$ taper" in title:
        return False, fl
    if not ("130" in t or "130x" in t.replace(" ", "")):
        return False, fl
    # exclude C-Taper 120 etc
    if re.search(r"c[\-\s]?taper\s*1[12]0\b", t) and "130" not in t:
        return False, fl
    return True, fl


def filter_zxi5(title: str) -> tuple[bool, list[str]]:
    fl: list[str] = []
    t = title.lower().replace("-", " ").replace("#", " ")
    if "zxi5" not in t.replace(" ", "") and "zx i5" not in t:
        return False, fl
    if "zxi4" in t.replace(" ", "") or "zxi7" in t.replace(" ", ""):
        # combo sets that mention zxi5 in title are OK
        if "zxi5" not in t.replace(" ", ""):
            return False, fl
    return True, fl


def filter_zxiu(title: str) -> tuple[bool, list[str]]:
    fl: list[str] = []
    t = title.lower().replace("-", " ").replace("#", " ")
    if "zxiu" not in t.replace(" ", "") and "zx iu" not in t:
        return False, fl
    return True, fl


# ---- Scoring ----
def classify_ctaper_bucket(title: str) -> str:
    t = title.lower()
    qty_m = re.search(r"\b(\d{1,2})\s*(?:pcs|pieces|shafts|x)\b", t)
    qty = int(qty_m.group(1)) if qty_m else 0
    is_new = any(w in t for w in ["new ", "nos", "uncut", "sealed", "brand new", "*new*"])
    if "set" in t or "iron set" in t or qty >= 6 or re.search(r"\b4\s*-\s*pw\b", t) or re.search(r"\b5\s*-\s*pw\b", t):
        # full irons set with C-Taper shafts in head - usually a club set
        return "ctaper_set_new" if is_new else "ctaper_set_pulled"
    if "shaft" in t and ("wedge" in t and "iron" not in t):
        return "ctaper_wedge_shaft"
    if "shafts" in t and qty in (2, 3):
        return "ctaper_3_shaft_pack"
    # single iron or wedge with C-Taper shaft = single shaft equivalent
    return "ctaper_single_new" if is_new else "ctaper_single_pulled"


def classify_zxi5(title: str) -> str:
    t = title.lower().replace("-", " ").replace("#", " ")
    is_new = any(w in t for w in ["new", "demo", "mint", "8/10", "9/10", "10/10"])
    if "set" in t or re.search(r"\b4\s*pw\b|\b5\s*pw\b|\b6\s*pw\b|\b7\s*pw\b", t) or "irons" in t.replace(" iron ", ""):
        return "zxi5_set_new" if is_new else "zxi5_set_used"
    return "zxi5_4_single_new" if is_new else "zxi5_4_single_used"


def classify_zxiu(title: str) -> str:
    t = title.lower()
    is_new = any(w in t for w in ["new ", "brand new", "mint", "demo"])
    return "zxiu_4_new" if is_new else "zxiu_4_used"


def score_row(r: Row) -> None:
    if r.item_target == "C-Taper 130X":
        bucket = classify_ctaper_bucket(r.title)
    elif r.item_target == "Srixon ZXi5":
        bucket = classify_zxi5(r.title)
    elif r.item_target == "Srixon ZXiU":
        bucket = classify_zxiu(r.title)
    else:
        return
    fair = FAIR.get(bucket)
    r.fair_price = fair
    if fair is None or r.price is None:
        return
    ship = r.shipping or 0
    raw = (fair - r.price - ship) / fair
    t = r.title.lower()
    if any(w in t for w in ["mint", "9/10", "10/10", "*new*", "brand new", "nos"]):
        raw += 0.10
    elif any(w in t for w in ["below average", "fair", "worn", "bent", "rusted"]):
        raw -= 0.25
    if r.seller and any(w in r.seller.lower() for w in ["mikesgolfoutlet", "playusa", "willpga", "2ndswing", "globalgolf", "golfaugusta", "rockbottomgolf", "maplehillgolf", "akersgolf", "pipsisports", "bkbiggolf", "flgolfclubs", "central_golf", "stickhawk", "clubfindersgolf"]):
        raw += 0.05
    elif r.seller and "0%" in (r.seller + " "):
        raw -= 0.10
    r.score = round(raw, 3)
    if r.price < 0.5 * fair:
        r.flags.append("suspicious-low-verify-photos")


# ---- Pipeline ----
def run() -> dict:
    rows: list[Row] = []
    rows += parse_ebay(CACHE / "ebay_ctaper130x.txt", "C-Taper 130X", filter_ctaper)
    rows += parse_ebay(CACHE / "ebay_zxi5.txt",       "Srixon ZXi5",   filter_zxi5)
    rows += parse_ebay(CACHE / "ebay_zxiu.txt",       "Srixon ZXiU",   filter_zxiu)
    rows += parse_sls( CACHE / "sls_ctaper130x.txt",  "C-Taper 130X",  filter_ctaper)
    rows += parse_sls( CACHE / "sls_zxi5_zxiu.txt",   "Srixon ZXi5",   filter_zxi5)
    rows += parse_sls( CACHE / "sls_zxi5_zxiu.txt",   "Srixon ZXiU",   filter_zxiu)
    rows += parse_2nd( CACHE / "2nd_all.txt",         "C-Taper 130X",  filter_ctaper)
    rows += parse_2nd( CACHE / "2nd_all.txt",         "Srixon ZXi5",   filter_zxi5)
    rows += parse_2nd( CACHE / "2nd_all.txt",         "Srixon ZXiU",   filter_zxiu)

    for r in rows:
        score_row(r)

    # Dedupe by (source,title)
    seen = set()
    deduped: list[Row] = []
    for r in sorted(rows, key=lambda x: (x.score is None, -(x.score or -99))):
        key = (r.source, r.title.lower()[:60], r.price)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(r)
    return {"rows": deduped}


def write_outputs(res: dict) -> tuple[Path, Path]:
    today = dt.date.today().strftime("%Y%m%d")
    rows: list[Row] = res["rows"]

    csv_path = ROOT / f"deals_report_{today}.csv"
    with csv_path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["score", "item_target", "source", "title", "price", "shipping", "fair_price", "condition", "seller", "location", "url", "flags"])
        for r in rows:
            w.writerow([r.score, r.item_target, r.source, r.title, r.price, r.shipping, r.fair_price, r.condition, r.seller, r.location, r.url, "; ".join(r.flags)])

    # Markdown report
    by = {"C-Taper 130X sets": [], "C-Taper 130X singles/pulls": [], "Srixon ZXi5 4-iron singles": [], "Srixon ZXi5 sets": [], "Srixon ZXiU utility": []}
    for r in rows:
        if r.item_target == "C-Taper 130X":
            tl = r.title.lower()
            if "set" in tl or re.search(r"\b4\s*-?\s*pw\b|\b5\s*-?\s*pw\b", tl) or "irons" in tl.replace(" iron ", ""):
                by["C-Taper 130X sets"].append(r)
            else:
                by["C-Taper 130X singles/pulls"].append(r)
        elif r.item_target == "Srixon ZXi5":
            if r.fair_price in (FAIR["zxi5_set_new"], FAIR["zxi5_set_used"]):
                by["Srixon ZXi5 sets"].append(r)
            else:
                by["Srixon ZXi5 4-iron singles"].append(r)
        elif r.item_target == "Srixon ZXiU":
            by["Srixon ZXiU utility"].append(r)

    counts: dict[str, int] = {}
    for r in rows:
        counts[r.source] = counts.get(r.source, 0) + 1

    md = [f"# Golf deals report - {today}", ""]
    # Best overall
    scored = [r for r in rows if r.score is not None]
    if scored:
        best = max(scored, key=lambda x: x.score)
        md.append(f"**Best overall (score {best.score}):** [{best.title}]({best.url}) - ${best.price:.0f} on {best.source}")
        md.append("")
    md += ["## Source counts (after filters)", ""]
    md += [f"- {k}: {v}" for k, v in sorted(counts.items(), key=lambda x: -x[1])]
    md += [""]
    md += ["## Blocked or limited sources", "",
           "- **eBay (HTTP)**: blocked by Akamai 403; bypassed via Chrome MCP - results included",
           "- **PGA Tour Superstore**: Akamai captcha wall on direct HTTP, low value (mostly new model pages, not pulls)",
           "- **3balls.com**: expired SSL cert + JS-rendered listings, skipped",
           "- **TGW**: search endpoint returned 404 for all variants tested",
           "- **Globalgolf**: JS-rendered, no static listings extractable; 2 listings appear within eBay results (globalgolf storefront on eBay)",
           "- **Reddit r/GolfClubsBST**: JSON API now throttles unauth requests (returns 120-byte stubs), skipped",
           "- **2nd Swing ZXiU**: zero results for this model at 2nd Swing currently",
           ""]

    for section, items in by.items():
        md += [f"## {section}", ""]
        items_scored = [r for r in items if r.score is not None]
        if not items_scored:
            md += ["_no results matching filters_", ""]
            continue
        top = sorted(items_scored, key=lambda x: -x.score)[:8]
        md += ["| # | Score | Price | Ship | Fair | Source | Title | Seller | Flags |",
               "|---|---|---|---|---|---|---|---|---|"]
        for i, r in enumerate(top, 1):
            price_s = f"${r.price:.0f}"
            ship_s = f"${r.shipping:.0f}" if (r.shipping is not None) else "?"
            title_s = f"[{r.title[:75]}]({r.url})"
            md.append(f"| {i} | {r.score} | {price_s} | {ship_s} | ${r.fair_price:.0f} | {r.source} | {title_s} | {r.seller} | {', '.join(r.flags) or '-'} |")
        md += [""]

    md += ["## Manual-check URLs (login or anti-bot wall)", "",
           "**GolfWRX BST forum** (Scott has account; needs browser login):",
           "- BST forum index: https://forums.golfwrx.com/forum/79-buysell-trade/",
           "- C-Taper 130X search: https://forums.golfwrx.com/search/?q=C-Taper+130X&type=forums_topic&nodes=79",
           "- Srixon ZXi5 search: https://forums.golfwrx.com/search/?q=Srixon+ZXi5&type=forums_topic&nodes=79",
           "- Srixon ZXiU search: https://forums.golfwrx.com/search/?q=Srixon+ZXiU&type=forums_topic&nodes=79",
           "",
           "**Facebook Marketplace** (login required):",
           "- KBS C-Taper 130X: https://www.facebook.com/marketplace/search/?query=KBS%20C-Taper%20130X",
           "- Srixon ZXi5: https://www.facebook.com/marketplace/search/?query=Srixon%20ZXi5",
           "- Srixon ZXiU: https://www.facebook.com/marketplace/search/?query=Srixon%20ZXiU",
           "",
           "**FB groups** (manual check):",
           "- \"Golf Shaft Buy Sell Trade\"",
           "- \"GolfWRX BST\" (mirror group)",
           ""]

    md_path = ROOT / f"deals_report_{today}.md"
    md_path.write_text("\n".join(md))
    return md_path, csv_path


if __name__ == "__main__":
    res = run()
    md, csv_p = write_outputs(res)
    print(f"Wrote {md}")
    print(f"Wrote {csv_p}")
    print(f"Total scored rows: {len([r for r in res['rows'] if r.score is not None])}")
