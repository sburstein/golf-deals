"""
Golf deal scout. One-shot: scrape per-source, normalize, score, write report.

Targets:
  1) KBS C-Taper 130X iron shafts (.355 taper, RH, sets or singles)
  2) Srixon ZXi5 4-iron head OR ZXiU 4-iron utility (RH, std loft)
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
import traceback
import urllib.parse
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Iterable

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).parent
CACHE = ROOT / "cache"
CACHE.mkdir(exist_ok=True)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
    "Cache-Control": "no-cache",
    "DNT": "1",
}

import urllib3 as _u3
_u3.disable_warnings()

SESSION = requests.Session()
SESSION.headers.update(HEADERS)
SESSION.verify = True  # but per-call we'll override for 3balls

LAST_HIT: dict[str, float] = {}
DOMAIN_DELAY = 1.5


def polite_get(url: str, cache_key: str | None = None, timeout: int = 25) -> tuple[int, str]:
    domain = urllib.parse.urlparse(url).netloc
    if cache_key is None:
        cache_key = hashlib.sha1(url.encode()).hexdigest()
    cache_path = CACHE / f"{cache_key}.html"
    if cache_path.exists() and (time.time() - cache_path.stat().st_mtime) < 3600 * 6:
        return 200, cache_path.read_text(errors="ignore")
    now = time.time()
    wait = DOMAIN_DELAY - (now - LAST_HIT.get(domain, 0))
    if wait > 0:
        time.sleep(wait)
    LAST_HIT[domain] = time.time()
    try:
        verify = False if "3balls.com" in domain else True
        r = SESSION.get(url, timeout=timeout, allow_redirects=True, verify=verify)
    except Exception as e:
        return 0, f"__ERROR__ {e}"
    if r.status_code == 200:
        cache_path.write_text(r.text)
    return r.status_code, r.text


# Normalized record schema
@dataclass
class Listing:
    source: str
    item_target: str          # "C-Taper 130X" | "ZXi5/ZXiU"
    title: str
    price: float | None
    shipping: float | None
    condition: str
    url: str
    photo: str | None
    location: str
    seller: str
    listing_date: str | None
    raw_query: str
    fair_price: float | None = None
    score: float | None = None
    flags: list[str] = field(default_factory=list)


def money(text: str) -> float | None:
    if not text:
        return None
    m = re.search(r"\$?\s*([0-9]{1,5}(?:[.,][0-9]{1,2})?)", text.replace(",", ""))
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


# --------------------------------------------------------------------- eBay ---
def ebay_search(query: str, item_target: str, max_items: int = 25) -> list[Listing]:
    out: list[Listing] = []
    q = urllib.parse.quote_plus(query)
    # LH_PrefLoc=1 = US only. LH_BIN=1 limits to Buy It Now; we want both so leave off.
    url = (
        f"https://www.ebay.com/sch/i.html?_nkw={q}"
        f"&_sop=15&LH_PrefLoc=1&_ipg=60"
    )
    status, body = polite_get(url, cache_key=f"ebay_{hashlib.md5(query.encode()).hexdigest()}")
    if status != 200 or "captcha" in body.lower()[:5000]:
        print(f"  ebay blocked or non-200 ({status}) for: {query}", file=sys.stderr)
        return out
    soup = BeautifulSoup(body, "lxml")
    items = soup.select("li.s-item")
    for it in items[:max_items]:
        title_el = it.select_one(".s-item__title")
        price_el = it.select_one(".s-item__price")
        link_el = it.select_one("a.s-item__link")
        cond_el = it.select_one(".SECONDARY_INFO")
        ship_el = it.select_one(".s-item__shipping, .s-item__freeXDays")
        loc_el = it.select_one(".s-item__location, .s-item__itemLocation")
        seller_el = it.select_one(".s-item__seller-info-text")
        img_el = it.select_one(".s-item__image img")
        if not (title_el and link_el and price_el):
            continue
        title = title_el.get_text(strip=True)
        if title.lower().startswith("shop on ebay"):
            continue
        href = link_el.get("href", "")
        if not href:
            continue
        price = money(price_el.get_text(" ", strip=True))
        shipping = 0.0 if ship_el and "free" in ship_el.get_text(" ", strip=True).lower() else money(ship_el.get_text(" ", strip=True) if ship_el else "")
        loc = loc_el.get_text(" ", strip=True) if loc_el else ""
        # Filter non-US
        if loc and any(x in loc.lower() for x in [
            "united kingdom", "canada", "australia", "japan", "from china",
            "germany", "france", "italy", "korea", "from hong kong",
            "from taiwan", "from singapore", "from mexico", "from spain",
        ]):
            continue
        out.append(Listing(
            source="ebay",
            item_target=item_target,
            title=title,
            price=price,
            shipping=shipping,
            condition=(cond_el.get_text(strip=True) if cond_el else ""),
            url=href.split("?")[0],
            photo=(img_el.get("src") if img_el else None),
            location=loc,
            seller=(seller_el.get_text(" ", strip=True) if seller_el else ""),
            listing_date=None,
            raw_query=query,
        ))
    return out


# ------------------------------------------------------------------- Reddit ---
def reddit_search(query: str, item_target: str) -> list[Listing]:
    out: list[Listing] = []
    q = urllib.parse.quote_plus(query)
    url = f"https://www.reddit.com/r/GolfClubsBST/search.json?q={q}&restrict_sr=1&sort=new&t=month"
    headers = dict(HEADERS, **{"User-Agent": "golf-scout/0.1 by scott"})
    try:
        r = requests.get(url, headers=headers, timeout=20)
    except Exception as e:
        print(f"  reddit error: {e}", file=sys.stderr)
        return out
    if r.status_code != 200:
        print(f"  reddit non-200: {r.status_code}", file=sys.stderr)
        return out
    try:
        data = r.json()
    except Exception:
        return out
    for child in data.get("data", {}).get("children", []):
        d = child.get("data", {})
        title = d.get("title", "")
        if not title:
            continue
        text = (d.get("selftext") or "")[:1500]
        # Try to find a price in the title or body.
        price = money(re.search(r"\$\s?\d{1,5}", title + " " + text).group(0)) if re.search(r"\$\s?\d{1,5}", title + " " + text) else None
        loc_match = re.search(r"\b(LOCATION|Location)\s*[:\-]\s*([A-Za-z, ]+)", text)
        location = loc_match.group(2)[:60] if loc_match else "US (assumed)"
        out.append(Listing(
            source="reddit-BST",
            item_target=item_target,
            title=title,
            price=price,
            shipping=None,
            condition="used (BST)",
            url=f"https://reddit.com{d.get('permalink', '')}",
            photo=d.get("thumbnail") if d.get("thumbnail", "").startswith("http") else None,
            location=location,
            seller=d.get("author", ""),
            listing_date=dt.datetime.utcfromtimestamp(d.get("created_utc", 0)).date().isoformat(),
            raw_query=query,
        ))
    return out


# --------------------------------------------------------------- Sidelineswap ---
def sidelineswap_search(query: str, item_target: str) -> list[Listing]:
    out: list[Listing] = []
    q = urllib.parse.quote_plus(query)
    url = f"https://sidelineswap.com/search?q={q}"
    status, body = polite_get(url, cache_key=f"sls_{hashlib.md5(query.encode()).hexdigest()}")
    if status != 200:
        print(f"  sidelineswap non-200 {status}", file=sys.stderr)
        return out
    soup = BeautifulSoup(body, "lxml")
    # Newer SLS markup: cards with data-testid or class containing "ItemCard"
    for card in soup.select("a[href^='/items/']"):
        href = "https://sidelineswap.com" + card.get("href", "")
        title_el = card.select_one("[class*='title'], h3, h4, span")
        price_el = card.find(string=re.compile(r"\$\s?\d"))
        title = title_el.get_text(" ", strip=True) if title_el else card.get_text(" ", strip=True)[:120]
        price = money(price_el) if price_el else None
        img_el = card.select_one("img")
        if not title or not price:
            continue
        out.append(Listing(
            source="sidelineswap",
            item_target=item_target,
            title=title,
            price=price,
            shipping=None,
            condition="",
            url=href,
            photo=(img_el.get("src") if img_el else None),
            location="US",
            seller="",
            listing_date=None,
            raw_query=query,
        ))
    return out[:20]


# ----------------------------------------------------------------- 2nd Swing ---
def secondswing_search(query: str, item_target: str) -> list[Listing]:
    out: list[Listing] = []
    q = urllib.parse.quote_plus(query)
    url = f"https://www.2ndswing.com/catalogsearch/result/?q={q}"
    status, body = polite_get(url, cache_key=f"2nd_{hashlib.md5(query.encode()).hexdigest()}")
    if status != 200:
        print(f"  2ndswing non-200 {status}", file=sys.stderr)
        return out
    soup = BeautifulSoup(body, "lxml")
    for card in soup.select("li.product-item, .product-item-info, [data-product-id]"):
        title_el = card.select_one(".product-item-name a, a.product-item-link, h2 a")
        if not title_el:
            continue
        title = title_el.get_text(" ", strip=True)
        href = title_el.get("href", "")
        if href and not href.startswith("http"):
            href = "https://www.2ndswing.com" + href
        price_el = card.select_one(".price")
        price = money(price_el.get_text(" ", strip=True)) if price_el else None
        if not price:
            continue
        img_el = card.select_one("img")
        out.append(Listing(
            source="2ndswing",
            item_target=item_target,
            title=title,
            price=price,
            shipping=None,
            condition="used",
            url=href,
            photo=(img_el.get("src") if img_el else None),
            location="US",
            seller="2nd Swing",
            listing_date=None,
            raw_query=query,
        ))
    return out[:20]


# ---------------------------------------------------------------- Globalgolf ---
def globalgolf_search(query: str, item_target: str) -> list[Listing]:
    out: list[Listing] = []
    q = urllib.parse.quote_plus(query)
    url = f"https://www.globalgolf.com/search?query={q}"
    status, body = polite_get(url, cache_key=f"gg_{hashlib.md5(query.encode()).hexdigest()}")
    if status != 200:
        print(f"  globalgolf non-200 {status}", file=sys.stderr)
        return out
    soup = BeautifulSoup(body, "lxml")
    for card in soup.select("[class*='product-tile'], [data-pid], li.grid-tile"):
        title_el = card.select_one("a[class*='link'], h3 a, .product-name a")
        price_el = card.select_one(".price, [class*='price']")
        if not title_el or not price_el:
            continue
        title = title_el.get_text(" ", strip=True)
        href = title_el.get("href", "")
        if href and not href.startswith("http"):
            href = "https://www.globalgolf.com" + href
        price = money(price_el.get_text(" ", strip=True))
        if not price:
            continue
        img_el = card.select_one("img")
        out.append(Listing(
            source="globalgolf",
            item_target=item_target,
            title=title,
            price=price,
            shipping=None,
            condition="varies",
            url=href,
            photo=(img_el.get("src") if img_el else None),
            location="US",
            seller="Globalgolf",
            listing_date=None,
            raw_query=query,
        ))
    return out[:20]


# -------------------------------------------------------------------- 3balls ---
def threeballs_search(query: str, item_target: str) -> list[Listing]:
    out: list[Listing] = []
    q = urllib.parse.quote_plus(query)
    url = f"https://www.3balls.com/search?q={q}"
    status, body = polite_get(url, cache_key=f"3balls_{hashlib.md5(query.encode()).hexdigest()}")
    if status != 200:
        print(f"  3balls non-200 {status}", file=sys.stderr)
        return out
    soup = BeautifulSoup(body, "lxml")
    for card in soup.select(".product-item, .product, [data-product-id]"):
        title_el = card.select_one("a.product-item-link, .product-title a, h3 a")
        price_el = card.select_one(".price, [class*='price']")
        if not title_el or not price_el:
            continue
        title = title_el.get_text(" ", strip=True)
        href = title_el.get("href", "")
        if href and not href.startswith("http"):
            href = "https://www.3balls.com" + href
        price = money(price_el.get_text(" ", strip=True))
        if not price:
            continue
        img_el = card.select_one("img")
        out.append(Listing(
            source="3balls",
            item_target=item_target,
            title=title,
            price=price,
            shipping=None,
            condition="used",
            url=href,
            photo=(img_el.get("src") if img_el else None),
            location="US",
            seller="3balls",
            listing_date=None,
            raw_query=query,
        ))
    return out[:20]


# ----------------------------------------------------------------------- TGW ---
def tgw_search(query: str, item_target: str) -> list[Listing]:
    out: list[Listing] = []
    q = urllib.parse.quote_plus(query)
    url = f"https://www.tgw.com/search?q={q}"
    status, body = polite_get(url, cache_key=f"tgw_{hashlib.md5(query.encode()).hexdigest()}")
    if status != 200:
        print(f"  tgw non-200 {status}", file=sys.stderr)
        return out
    soup = BeautifulSoup(body, "lxml")
    for card in soup.select(".product-tile, [data-pid]"):
        title_el = card.select_one("a.product-name-gtm, .product-name a, h3 a, a[class*='name']")
        price_el = card.select_one(".sales .value, .price-sales, [class*='price']")
        if not title_el or not price_el:
            continue
        title = title_el.get_text(" ", strip=True)
        href = title_el.get("href", "")
        if href and not href.startswith("http"):
            href = "https://www.tgw.com" + href
        price = money(price_el.get_text(" ", strip=True))
        if not price:
            continue
        img_el = card.select_one("img")
        out.append(Listing(
            source="tgw",
            item_target=item_target,
            title=title,
            price=price,
            shipping=None,
            condition="varies",
            url=href,
            photo=(img_el.get("src") if img_el else None),
            location="US",
            seller="TGW",
            listing_date=None,
            raw_query=query,
        ))
    return out[:20]


# ----------------------------------------------------------- PGA Superstore Used ---
def pgass_used_search(query: str, item_target: str) -> list[Listing]:
    out: list[Listing] = []
    q = urllib.parse.quote_plus(query)
    url = f"https://www.playitagainsports.com/search?q={q}"  # placeholder if PGASS not reachable
    # Real URL:
    url = f"https://www.pgatoursuperstore.com/search?q={q}"
    status, body = polite_get(url, cache_key=f"pgass_{hashlib.md5(query.encode()).hexdigest()}")
    if status != 200:
        print(f"  pgass non-200 {status}", file=sys.stderr)
        return out
    soup = BeautifulSoup(body, "lxml")
    for card in soup.select(".product-tile, [data-product-id], li.grid-tile"):
        title_el = card.select_one("a.product-name, h3 a, .product-tile-info a")
        price_el = card.select_one(".price-sales, .product-sales-price, [class*='price']")
        if not title_el or not price_el:
            continue
        title = title_el.get_text(" ", strip=True)
        href = title_el.get("href", "")
        if href and not href.startswith("http"):
            href = "https://www.pgatoursuperstore.com" + href
        price = money(price_el.get_text(" ", strip=True))
        if not price:
            continue
        img_el = card.select_one("img")
        out.append(Listing(
            source="pgass",
            item_target=item_target,
            title=title,
            price=price,
            shipping=None,
            condition="varies",
            url=href,
            photo=(img_el.get("src") if img_el else None),
            location="US",
            seller="PGA Superstore",
            listing_date=None,
            raw_query=query,
        ))
    return out[:20]


# ---------------------------------------------------------------- Filtering ---
def is_lh(title: str) -> bool:
    t = title.lower()
    return bool(re.search(r"\b(lh|left[\-\s]?hand(ed)?)\b", t)) and not re.search(r"\brh\b", t)


def looks_like_ctaper_130x(title: str) -> tuple[bool, list[str]]:
    flags: list[str] = []
    t = title.lower().replace("-", " ").replace(".", " ")
    if "c taper" not in t and "ctaper" not in t and "c-taper" not in title.lower():
        return False, flags
    # Exclude C-Taper Lite, C-Taper Tour, $-Taper
    if "c taper lite" in t or "ctaper lite" in t:
        return False, flags
    if "$-taper" in title.lower() or "$ taper" in title.lower():
        return False, flags
    # Flex must be X or 130 weight
    if "130" not in t and not re.search(r"\bx\s?flex\b|\bx\b", t):
        return False, flags
    if "130" in t and "x" not in t:
        flags.append("flex-not-stated")
    # Reject .370 parallel if mentioned
    if "370" in t and "355" not in t:
        flags.append("possibly-.370-parallel")
    return True, flags


def looks_like_zxi5_4iron(title: str) -> bool:
    t = title.lower().replace("-", " ").replace("#", " ")
    return ("zxi5" in t.replace(" ", "") or "zx i5" in t) and re.search(r"\b4\s*(iron|i)\b", t) is not None


def looks_like_zxiu_4iron(title: str) -> bool:
    t = title.lower().replace("-", " ").replace("#", " ")
    return ("zxiu" in t.replace(" ", "") or "zx iu" in t) and re.search(r"\b(4|#4)\b", t) is not None


# --------------------------------------------------------------- Fair pricing ---
FAIR = {
    "ctaper_set_new":     400.0,
    "ctaper_set_pulled":  240.0,
    "ctaper_single_new":   47.0,
    "ctaper_single_pulled": 30.0,
    "zxi5_4_new":         190.0,
    "zxi5_4_used":        105.0,
    "zxiu_4_new":         230.0,
    "zxiu_4_used":        140.0,
}


def classify_ctaper(title: str) -> str:
    t = title.lower()
    # detect quantity
    qty = 0
    m = re.search(r"\b(set of\s*)?(\d{1,2})\s*(shafts|pcs|pieces|irons|x)\b", t)
    if m:
        try:
            qty = int(m.group(2))
        except ValueError:
            qty = 0
    if "set" in t or qty >= 4:
        new = any(w in t for w in ["new", "nos", "uncut", "sealed"]) and "not new" not in t
        return "ctaper_set_new" if new else "ctaper_set_pulled"
    # single
    new = any(w in t for w in ["new", "nos", "uncut", "sealed"])
    return "ctaper_single_new" if new else "ctaper_single_pulled"


def classify_zxi5(title: str) -> str:
    t = title.lower()
    return "zxi5_4_new" if any(w in t for w in ["new", "demo", "8/10", "9/10", "10/10"]) else "zxi5_4_used"


def classify_zxiu(title: str) -> str:
    t = title.lower()
    return "zxiu_4_new" if any(w in t for w in ["new", "demo", "9/10", "10/10"]) else "zxiu_4_used"


def score_listing(l: Listing) -> None:
    title = l.title
    if l.item_target == "C-Taper 130X":
        bucket = classify_ctaper(title)
    elif "ZXi5" in l.item_target:
        bucket = classify_zxi5(title)
    elif "ZXiU" in l.item_target:
        bucket = classify_zxiu(title)
    else:
        bucket = None
    fair = FAIR.get(bucket) if bucket else None
    l.fair_price = fair
    if fair is None or l.price is None:
        l.score = None
        return
    ship = l.shipping or 0
    raw_score = (fair - l.price - ship) / fair
    # condition adj
    t = title.lower()
    if any(w in t for w in ["new", "nos", "sealed", "uncut"]):
        raw_score += 0.10
    elif any(w in t for w in ["fair", "rough", "worn", "rusted", "bent"]):
        raw_score -= 0.25
    # seller adj
    s = (l.seller or "").lower()
    if "top rated" in s or "top-rated" in s:
        raw_score += 0.05
    elif not s:
        raw_score -= 0.05
    l.score = round(raw_score, 3)
    # red-flag suspicious
    if l.price < 0.5 * fair:
        l.flags.append("suspicious-low-price-verify-photos")
    if any(w in t for w in ["bent", "dented", "heavy rust", "broken"]):
        l.flags.append("damage-rejected")


# ------------------------------------------------------------------ Pipeline ---
CTAPER_QUERIES = [
    "KBS C-Taper 130 X iron shafts",
    "C-Taper 130X .355",
    "KBS CTaper 130 X",
    "C Taper 130 X pulled",
]
ZXI5_QUERIES = [
    "Srixon ZXi5 4 iron",
    "Srixon ZX i5 4 iron head",
    "Srixon ZXi5 #4",
]
ZXIU_QUERIES = [
    "Srixon ZXiU 4 iron",
    "Srixon ZX iU utility",
    "Srixon ZXiU 4i",
]

COLLECTORS = [
    ("ebay", ebay_search),
    ("reddit-BST", reddit_search),
    ("sidelineswap", sidelineswap_search),
    ("2ndswing", secondswing_search),
    ("globalgolf", globalgolf_search),
    ("3balls", threeballs_search),
    ("tgw", tgw_search),
    ("pgass", pgass_used_search),
]


def run() -> dict:
    all_listings: list[Listing] = []
    blocked: list[str] = []
    counts: dict[str, int] = {}

    def harvest(queries: list[str], target: str, filter_fn):
        for src_name, fn in COLLECTORS:
            try:
                for q in queries:
                    try:
                        rows = fn(q, target)
                    except Exception as e:
                        print(f"  {src_name} error on '{q}': {e}", file=sys.stderr)
                        rows = []
                    kept = []
                    for r in rows:
                        if is_lh(r.title):
                            continue
                        if target == "C-Taper 130X":
                            ok, fl = filter_fn(r.title)
                            if not ok:
                                continue
                            r.flags.extend(fl)
                        else:
                            if not filter_fn(r.title):
                                continue
                        kept.append(r)
                    all_listings.extend(kept)
                    counts[src_name] = counts.get(src_name, 0) + len(kept)
            except Exception as e:
                blocked.append(f"{src_name}: {e}")

    harvest(CTAPER_QUERIES, "C-Taper 130X", looks_like_ctaper_130x)
    harvest(ZXI5_QUERIES,   "Srixon ZXi5",  looks_like_zxi5_4iron)
    harvest(ZXIU_QUERIES,   "Srixon ZXiU",  looks_like_zxiu_4iron)

    # Score
    for l in all_listings:
        score_listing(l)

    # Dedupe by URL
    seen = set()
    dedup = []
    for l in sorted(all_listings, key=lambda x: (x.score is None, -(x.score or -99))):
        if l.url in seen:
            continue
        seen.add(l.url)
        dedup.append(l)

    return {"listings": dedup, "counts": counts, "blocked": blocked}


def write_outputs(results: dict) -> tuple[Path, Path]:
    today = dt.date.today().strftime("%Y%m%d")
    md_path = ROOT / f"deals_report_{today}.md"
    csv_path = ROOT / f"deals_report_{today}.csv"

    listings: list[Listing] = results["listings"]

    # CSV
    with csv_path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "score", "item_target", "source", "title", "price", "shipping",
            "fair_price", "condition", "seller", "location", "listing_date",
            "url", "flags",
        ])
        for l in listings:
            w.writerow([
                l.score, l.item_target, l.source, l.title, l.price, l.shipping,
                l.fair_price, l.condition, l.seller, l.location, l.listing_date,
                l.url, "; ".join(l.flags),
            ])

    # Markdown
    by_target = {
        "C-Taper 130X (sets)": [l for l in listings if l.item_target == "C-Taper 130X" and "set" in l.title.lower()],
        "C-Taper 130X (singles / small qty)": [l for l in listings if l.item_target == "C-Taper 130X" and "set" not in l.title.lower()],
        "Srixon ZXi5 4-iron": [l for l in listings if "ZXi5" in l.item_target],
        "Srixon ZXiU 4-iron utility": [l for l in listings if "ZXiU" in l.item_target],
    }

    lines = [f"# Golf deals report, {today}", ""]
    if listings:
        best = max((l for l in listings if l.score is not None), key=lambda x: x.score, default=None)
        if best:
            lines += [
                f"**Best overall:** [{best.title}]({best.url}) — ${best.price} on {best.source}, score {best.score}",
                "",
            ]
    lines += [
        "## Source counts",
        "",
        *(f"- {k}: {v}" for k, v in sorted(results["counts"].items(), key=lambda x: -x[1])),
        "",
        "## Blocked / errored sources",
        "",
    ]
    lines += [f"- {b}" for b in results["blocked"]] or ["- none"]
    lines += [""]

    for section, items in by_target.items():
        lines += [f"## {section}", ""]
        if not items:
            lines += ["_no results matching filters_", ""]
            continue
        top = sorted([i for i in items if i.score is not None], key=lambda x: -x.score)[:5]
        if not top:
            lines += ["_results lacked prices for scoring_", ""]
            continue
        lines += ["| Score | Price | Fair | Source | Condition | Title | Flags |", "|---|---|---|---|---|---|---|"]
        for l in top:
            price_s = f"${l.price:.0f}" + (f"+${l.shipping:.0f}ship" if (l.shipping or 0) > 0 else "")
            title_s = f"[{l.title[:80]}]({l.url})"
            lines.append(
                f"| {l.score} | {price_s} | ${l.fair_price:.0f} | {l.source} | {l.condition[:24]} | {title_s} | {', '.join(l.flags)} |"
            )
        lines += [""]

    lines += [
        "## Manual-check sources (login or anti-bot wall)",
        "",
        "- GolfWRX BST forum (Scott has account; needs browser): https://forums.golfwrx.com/forum/79-buysell-trade/",
        "  - Search: https://forums.golfwrx.com/search/?q=C-Taper+130X&type=forums_topic&nodes=79",
        "  - Search: https://forums.golfwrx.com/search/?q=Srixon+ZXi5+4+iron&type=forums_topic&nodes=79",
        "  - Search: https://forums.golfwrx.com/search/?q=Srixon+ZXiU&type=forums_topic&nodes=79",
        "- Facebook Marketplace: https://www.facebook.com/marketplace/search/?query=KBS%20C-Taper%20130X",
        "- FB Group: \"Golf Shaft Buy Sell Trade\" - manual check",
        "",
    ]

    md_path.write_text("\n".join(lines))
    return md_path, csv_path


if __name__ == "__main__":
    print("== golf scout starting ==")
    res = run()
    md, csv_p = write_outputs(res)
    n = len(res["listings"])
    print(f"== done. {n} listings. report: {md} ==")
