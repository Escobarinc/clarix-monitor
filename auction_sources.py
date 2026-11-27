"""
Zdroje dražeb pro CLARIX MONITOR (ověřeno 2026-11-27).

Každá funkce vrací (yield) sjednocené slovníky (viz auctions.py). Pořadí v SOURCES
je zároveň priorita při slučování duplicit podle spisové značky.

Vynecháno záměrně:
  - insolvence.portaldrazeb.cz – robots.txt Disallow: /
  - dražby Finanční správy – proprietární SPA, nelze bez prohlížeče
  - drazby.cz – duplikuje exdrazby.cz
Ke všem portálům přistupujeme šetrně (~1 požadavek/s).
"""
import html, json, math, re, time, urllib.parse, urllib.request
from http.cookiejar import CookieJar

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
PAUSE = 1.0


def _open(url, data=None, headers=None, opener=None, timeout=40):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})})
    r = (opener or urllib.request.build_opener()).open(req, timeout=timeout)
    return r.read().decode("utf-8", errors="replace")


def _json(url, data=None, headers=None):
    return json.loads(_open(url, data, headers))


def _txt(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def _int(v):
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).replace("\xa0", "").replace(" ", "")
    s = s.split(",")[0] if re.search(r",\d{1,2}$", s) else s.replace(",", "")
    s = re.sub(r"[^\d]", "", s.split(".")[0])
    return int(s) if s else None


def _cat(path_or_title, title=""):
    from auctions import guess_category
    p = (path_or_title or "").lower()
    if re.search(r"auto|vozid|dopravní|cars|motorcycl|motocykl", p):
        return "vozidlo"
    if re.search(r"vybaven|nábyt|zařízen|(^|[/\s])movit", p):
        return "movita"
    if re.search(r"(^|[/\s])byt(y|u)?($|[/\s,])", p):
        return "byt"
    direct = [("rodinn", "dum"), ("dům", "dum"), ("domy", "dum"), ("pozem", "pozemek"),
              ("garáž", "garaz"), ("rekrea", "rekreace"), ("chat", "rekreace"), ("komer", "komercni"),
              ("podíl", "podil"), ("auto", "vozidlo"), ("vozid", "vozidlo"), ("dopravní", "vozidlo"),
              ("cars", "vozidlo"), ("motorcycles", "vozidlo"), ("land", "pozemek"), ("flat", "byt"), ("house", "dum")]
    for k, v in direct:
        if k in p:
            return v
    g = guess_category(title, path_or_title)
    if g != "jine":
        return g
    if "nemovit" in p or "immovable" in p:
        return "nemovitost"
    if "movit" in p or "movable" in p:
        return "movita"
    return "jine"


def _kraj(name):
    from auctions import KRAJE, fold
    if not name:
        return ""
    f = fold(name).replace("kraj", "").replace("hlavni mesto", "").strip(" -")
    for k in KRAJE:
        if f and f in fold(k):
            return k
    return ""


# ---------------------------------------------------------------- 1. Portál dražeb
def portaldrazeb():
    for route in ("pripravovane", "probihajici"):
        off = 0
        while True:
            flt = urllib.parse.quote(json.dumps({"limit": 100, "offset": off}))
            d = _json(f"https://www.portaldrazeb.cz/drazby/{route}.json?filter={flt}", headers={"X-Requested-With": "XMLHttpRequest"})
            keys = sorted((k for k in d if k.isdigit()), key=int)
            for k in keys:
                a = d[k]
                it = a.get("item") or {}
                cat = (it.get("category") or {}).get("full_path", "")
                tags = " ".join(t.get("full_path", "") for t in it.get("tags") or [])
                ld = it.get("location_district") or {}
                ru = a.get("ruian") or it.get("ruian") or {}
                co = it.get("location_coords") or {}
                imgs = sorted((a.get("images") or {}).values(), key=lambda x: x.get("priority", 99)) if isinstance(a.get("images"), dict) else []
                obec = (ld.get("city") or {}).get("city_name") or ru.get("city_name") or ""
                okres = ld.get("district_name") or ru.get("district_name") or ""
                kraj = _kraj((ld.get("county") or {}).get("county_name"))
                street = " ".join(str(x) for x in [ru.get("street_name"), ru.get("house_number")] if x)
                yield {
                    "ext_id": a.get("hash") or a.get("slug"), "number": a.get("number"),
                    "title": it.get("title") or a.get("number"),
                    "category": _cat(tags if cat.strip("/") == "Nemovitosti" and tags else cat, it.get("title")),
                    "atype": "dobrovolna" if a.get("voluntary") else "exekucni",
                    "start_at": a.get("start_at"), "end_at": a.get("end_at"),
                    "price_min": _int(a.get("item_price")), "estimate": _int(a.get("estimated_price")),
                    "obec": obec, "okres": okres, "kraj": kraj,
                    "address": ", ".join(x for x in [street, obec] if x),
                    "lat": co.get("latitude"), "lon": co.get("longitude"),
                    "organizer": (a.get("auctioneer_office") or {}).get("title"),
                    "url": a.get("link") or f"https://www.portaldrazeb.cz/drazba/{a.get('slug')}",
                    "image": "https://www.portaldrazeb.cz/media/cache/thumb_large" + imgs[0]["pathname"] if imgs and imgs[0].get("pathname") else None,
                    "status": a.get("status"),
                }
            off += 100
            if not keys or off >= int(d.get("@count", 0)):
                break
            time.sleep(PAUSE)


# ---------------------------------------------------------------- 2. exdrazby.cz
EX_TYPES = {"executor_auction_voluntary": "dobrovolna", "executor_auction_involuntary": "exekucni",
            "auction_voluntary": "dobrovolna", "public_voluntary": "dobrovolna", "auction_public": "verejna",
            "public_involuntary": "exekucni", "public_competition": "verejna", "auction": "jina"}


def exdrazby():
    for status in ("prepared", "ongoing"):
        flt = json.dumps([{"value": status, "operator": "eq", "type": "string", "property": "auctionMapView.status"}])
        gps = {}
        try:
            for m in _json("https://exdrazby.cz/api/web/auction-map?" + urllib.parse.urlencode({"filter": flt})):
                gps[m.get("auction")] = m
        except Exception:
            pass
        time.sleep(PAUSE)
        page, pages = 1, 1
        while page <= pages:
            q = {"page": page, "perPage": 15, "sort": json.dumps({"property": "auction.startDt", "direction": "ASC"}),
                 "filter": json.dumps([{"value": status, "operator": "eq", "type": "string", "property": "auction.status"}])}
            d = _json("https://exdrazby.cz/api/web/auction/?" + urllib.parse.urlencode(q))
            pages = math.ceil((d.get("total") or 0) / 15)
            for a in d.get("data", []):
                cat = a.get("auctionCategory") or {}
                addr = a.get("auctionAddress") or {}
                g = gps.get(a.get("id"), {})
                media = a.get("auctionMedia") or []
                yield {
                    "ext_id": a.get("id"), "number": a.get("number"), "title": a.get("title"),
                    "category": _cat(f"{cat.get('parentTitle') or ''}/{cat.get('title') or ''}", a.get("title")),
                    "atype": EX_TYPES.get(a.get("auctionType"), "jina"),
                    "start_at": a.get("startDt"), "end_at": a.get("endDt"),
                    "price_min": _int(a.get("minimalBid")), "estimate": None,
                    "obec": addr.get("city") or g.get("city") or "", "okres": "",
                    "kraj": _kraj((addr.get("region") or {}).get("name") if isinstance(addr.get("region"), dict) else g.get("region")),
                    "address": addr.get("city") or "", "lat": g.get("latitude"), "lon": g.get("longitude"),
                    "organizer": "exdrazby.cz", "url": f"https://www.exdrazby.cz/drazba/{a.get('id')}",
                    "image": (media[0].get("cropImagePath") or media[0].get("detailImagePath")) if media else g.get("imagePath"),
                    "status": status,
                }
            page += 1
            time.sleep(PAUSE)


# ---------------------------------------------------------------- 3. OK dražby
def okdrazby():
    for status in ("prepared", "ongoing"):
        page, pages = 1, 1
        while page <= pages:
            h = _open(f"https://okdrazby.cz/drazby?statuses={status}&page={page}")
            chunks = re.findall(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', h)
            rsc = "".join(json.loads('"' + c + '"') for c in chunks)
            m = re.search(r'"pages":(\d+),"total":(\d+)', rsc)
            pages = int(m[1]) if m else 0
            hrefs = {}
            for slug, aid in re.findall(r'/drazba/((\d+)-[a-z0-9\-]+)', rsc + h):
                hrefs.setdefault(aid, slug)
            seen = set()
            for js in re.findall(r'"auction":(\{[^{}]*\})', rsc):
                try:
                    a = json.loads(js)
                except ValueError:
                    continue
                aid = str(a.get("id"))
                if aid in seen:
                    continue
                seen.add(aid)
                yield {
                    "ext_id": aid, "number": a.get("number"), "title": a.get("name"),
                    "category": _cat("", a.get("name")),
                    "atype": "exekucni" if "EX" in (a.get("number") or "") else "dobrovolna",
                    "start_at": a.get("start"), "end_at": a.get("finish"),
                    "price_min": _int(a.get("lowestSubmission") or a.get("initialPrice")), "estimate": None,
                    "obec": "", "okres": a.get("county") or "", "kraj": _kraj(a.get("region")),
                    "address": ", ".join(x for x in [a.get("county"), a.get("region")] if x), "lat": None, "lon": None,
                    "organizer": "OK dražby",
                    "url": f"https://okdrazby.cz/drazba/{hrefs.get(aid, aid)}",
                    "image": f"https://d1ws838f4e5d65.cloudfront.net/api/v1/portal/auctions/{aid}/images/main/preview",
                    "status": status,
                }
            page += 1
            time.sleep(PAUSE)


# ---------------------------------------------------------------- 4. drazby-exekutori.cz
def drazby_exekutori():
    base = "https://www.drazby-exekutori.cz/"
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    h = _open(base, opener=opener)
    form = {k: html.unescape(v) for k, v in re.findall(r'<input type="hidden" name="([^"]+)" id="[^"]*" value="([^"]*)"', h)}
    form["__EVENTTARGET"] = "ctl00$ContentPlaceHolder$ucPagerDolni2$lbPocetPolozek3"
    time.sleep(PAUSE)
    try:
        h = _open(base, urllib.parse.urlencode(form).encode(), {"Content-Type": "application/x-www-form-urlencoded"}, opener)
    except Exception:
        pass  # aspoň první stránka
    for block in re.findall(r'<table id="[^"]*_tblDrazbaMala".*?</table>', h, re.S):
        idm = re.search(r'href="/(DR\d+)/[^"]*"', block)
        if not idm:
            continue
        num = re.search(r"spisová značka\s*([^<]+)", block)
        start = re.search(r'id="zacatekDrazby">\s*(\d\d\.\d\d\.\d{4} \d\d:\d\d)', block)
        price = re.search(r"nejnižší podání\s*<strong>([\d\s\xa0]+)\s*Kč", block)
        img = re.search(r'<img src="(_Data/[^"]+)"', block)
        title = _txt((re.search(r"<h3>(.*?)</h3>", block, re.S) or [None, ""])[1])
        number = (num[1].strip() if num else "")
        yield {
            "ext_id": idm[1], "number": number, "title": title, "category": _cat("", title),
            "atype": "dobrovolna" if "DD" in number.upper() else "exekucni",
            "start_at": start[1] if start else None, "end_at": None,
            "price_min": _int(price[1]) if price else None, "estimate": None,
            "obec": "", "okres": "", "kraj": "", "address": "", "lat": None, "lon": None,
            "organizer": (f"Exekutorský úřad {number.split()[0]}" if number[:3].isdigit() else "drazby-exekutori.cz"),
            "url": f"{base}{idm[1]}/", "image": base + img[1] if img else None, "status": "upcoming",
        }


# ---------------------------------------------------------------- 5. ÚZSVM – nabídka majetku státu
def uzsvm():
    page, pages = 1, 1
    while page <= pages:
        body = json.dumps({"PageSize": 100, "Page": page, "ListType": "all"}).encode()
        d = _json("https://www.nabidkamajetku.gov.cz/api/Property/AuctionList", body, {"Content-Type": "application/json; charset=utf-8"})
        pages = d.get("PageCount") or 0
        for a in d.get("Auctions", []):
            org = (a.get("Organization") or {}).get("u04Name") or "ÚZSVM"
            yield {
                "ext_id": a.get("Id"), "number": None, "title": a.get("Name"),
                "category": _cat(a.get("CategoryName"), a.get("Name")), "atype": "verejna",
                "start_at": a.get("StartDate"), "end_at": a.get("EndDate"),
                "price_min": _int(a.get("Price")), "estimate": None,
                "obec": "", "okres": a.get("DistrictName") or "", "kraj": "",
                "address": a.get("DistrictName") or "", "lat": None, "lon": None, "organizer": org,
                "url": f"https://www.nabidkamajetku.gov.cz/Home/AuctionDetail/{a.get('Id')}",
                "image": f"https://www.nabidkamajetku.gov.cz/api/Property/Attachment/{a['ImageId']}" if a.get("ImageId") else None,
                "status": a.get("StatusName"),
            }
        page += 1
        time.sleep(PAUSE)


SOURCES = {
    "portaldrazeb": ("Portál dražeb", portaldrazeb),
    "exdrazby": ("exdrazby.cz", exdrazby),
    "okdrazby": ("OK dražby", okdrazby),
    "drazbyexekutori": ("drazby-exekutori.cz", drazby_exekutori),
    "uzsvm": ("Majetek státu (ÚZSVM)", uzsvm),
}
