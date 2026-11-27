"""
CLARIX MONITOR – dražby.

Stahuje veřejné dražby z dražebních portálů do SQLite, umí je filtrovat a
hlídá uložené filtry uživatelů (nová dražba odpovídající filtru → upozornění).

Každý zdroj je funkce v SOURCES, která vrací (yield) slovníky se sjednocenými poli:
  ext_id, title, category, atype, start_at, end_at, price_min, estimate,
  obec, okres, kraj, address, lat, lon, organizer, url, image, status
Zdroje jsou v souboru auction_sources.py.
"""
import json, re, threading, time, traceback, unicodedata, datetime as dt

CATEGORIES = {
    "byt": "Byt", "dum": "Rodinný dům", "pozemek": "Pozemek", "komercni": "Komerční objekt",
    "rekreace": "Rekreační objekt", "garaz": "Garáž", "podil": "Spoluvlastnický podíl",
    "nemovitost": "Ostatní nemovitosti", "vozidlo": "Vozidlo", "movita": "Movitá věc", "jine": "Ostatní",
}
TYPES = {"exekucni": "Exekuční", "dobrovolna": "Dobrovolná", "insolvencni": "Insolvenční",
         "danova": "Daňová / celní", "verejna": "Prodej majetku státu a obcí", "jina": "Ostatní"}
KRAJE = ["Hlavní město Praha", "Středočeský kraj", "Jihočeský kraj", "Plzeňský kraj", "Karlovarský kraj",
         "Ústecký kraj", "Liberecký kraj", "Královéhradecký kraj", "Pardubický kraj", "Kraj Vysočina",
         "Jihomoravský kraj", "Olomoucký kraj", "Zlínský kraj", "Moravskoslezský kraj"]


_OKRESY = {
    "Hlavní město Praha": "Praha",
    "Středočeský kraj": "Benešov,Beroun,Kladno,Kolín,Kutná Hora,Mělník,Mladá Boleslav,Nymburk,Praha-východ,Praha-západ,Příbram,Rakovník,Brandýs nad Labem,Černošice",
    "Jihočeský kraj": "České Budějovice,Český Krumlov,Jindřichův Hradec,Písek,Prachatice,Strakonice,Tábor",
    "Plzeňský kraj": "Domažlice,Klatovy,Plzeň-jih,Plzeň-město,Plzeň-sever,Rokycany,Tachov,Plzeň",
    "Karlovarský kraj": "Cheb,Karlovy Vary,Sokolov",
    "Ústecký kraj": "Děčín,Chomutov,Litoměřice,Louny,Most,Teplice,Ústí nad Labem",
    "Liberecký kraj": "Česká Lípa,Jablonec nad Nisou,Liberec,Semily",
    "Královéhradecký kraj": "Hradec Králové,Jičín,Náchod,Rychnov nad Kněžnou,Trutnov",
    "Pardubický kraj": "Chrudim,Pardubice,Svitavy,Ústí nad Orlicí",
    "Kraj Vysočina": "Havlíčkův Brod,Jihlava,Pelhřimov,Třebíč,Žďár nad Sázavou",
    "Jihomoravský kraj": "Blansko,Brno-město,Brno-venkov,Břeclav,Hodonín,Vyškov,Znojmo,Brno",
    "Olomoucký kraj": "Jeseník,Olomouc,Prostějov,Přerov,Šumperk",
    "Zlínský kraj": "Kroměříž,Uherské Hradiště,Vsetín,Zlín",
    "Moravskoslezský kraj": "Bruntál,Frýdek-Místek,Karviná,Nový Jičín,Opava,Ostrava-město,Ostrava",
}
OKRES_KRAJ = {}  # složený klíč bez diakritiky → kraj (naplněno níže)


def fold(s):
    """Malá písmena bez diakritiky – pro porovnávání."""
    return "".join(c for c in unicodedata.normalize("NFD", str(s or "").lower()) if unicodedata.category(c) != "Mn")


def guess_category(*texts):
    t = fold(" ".join(str(x or "") for x in texts))
    rules = [
        ("movita", r"vybaveni|nabytek|vesak|stolek|zidl|skrin|regal|zrcadl|kancelarsk\w* potreb"),
        ("podil", r"\bpodil|spoluvlastnick"), ("byt", r"\bbyt(u|y|em)?\b|bytov\w* jednotk|\bjednotk\w* c\.|\d\+(kk|1)\b"),
        ("garaz", r"garaz|parkovac"), ("rekreace", r"chat[ay]?\b|chalup|rekreac|zahradni domek"),
        ("dum", r"rodinn\w* dum|\bdum\b|domu\b|vila|rd\b"),
        ("komercni", r"komercni|kancelar|vyrobni|sklad|hala|obchodni|restaurac|hotel|penzion|admin"),
        ("pozemek", r"pozem|parcel|zahrad|orna|louk|les\b|lesni|trvaly travni|stavebni misto"),
        ("vozidlo", r"automobil|vozidl|osobni auto|nakladn|motocykl|traktor|skoda |prives|dodavk|\bvw\b|ford|renault"),
        ("movita", r"movit|vybaveni|stroj|zbozi|sperk|obraz|nabytek|elektronik|zarizeni"),
        ("nemovitost", r"nemovit|budov|objekt|stavb"),
    ]
    for key, rx in rules:
        if re.search(rx, t):
            return key
    return "jine"


for _k, _ok in _OKRESY.items():
    for _o in _ok.split(","):
        OKRES_KRAJ[fold(_o)] = _k


def guess_kraj(*texts):
    t = fold(" ".join(str(x or "") for x in texts))
    # nejdřív okres (delší názvy první, aby „Plzeň-sever“ vyhrálo nad „Plzeň“)
    for o in sorted(OKRES_KRAJ, key=len, reverse=True):
        if re.search(r"(^|[^a-z])" + re.escape(o) + r"($|[^a-z])", t):
            return OKRES_KRAJ[o]
    for k in KRAJE:
        core = fold(k).replace(" kraj", "").replace("kraj ", "").replace("hlavni mesto ", "")
        if core and core in t:
            return k
    if "praha" in t:
        return "Hlavní město Praha"
    return ""


def to_int(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return int(v)
    s = re.sub(r"[^\d,.-]", "", str(v)).replace(",", ".")
    try:
        return int(float(s)) if s else None
    except ValueError:
        return None


def iso(v):
    """Převede různé formáty data na 'YYYY-MM-DD HH:MM' (místní čas)."""
    if not v:
        return None
    s = str(v).strip()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})", s)
    if m:
        d = dt.datetime(*map(int, m.groups()))
        if s.endswith("Z") or re.search(r"\+00:?00$", s):
            d = d.replace(tzinfo=dt.timezone.utc).astimezone().replace(tzinfo=None)
        return d.strftime("%Y-%m-%d %H:%M")
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})$", s)
    if m:
        return f"{s} 00:00"
    m = re.match(r"(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})(?:\D+(\d{1,2}):(\d{2}))?", s)
    if m:
        return f"{m[3]}-{int(m[2]):02d}-{int(m[1]):02d} {int(m[4] or 0):02d}:{m[5] or '00'}"
    return None


class AuctionStore:
    def __init__(self, q, now, add_event, notify):
        self.q, self.now, self.add_event, self.notify = q, now, add_event, notify
        self.running = threading.Lock()
        self.last_run = {}
        q("""CREATE TABLE IF NOT EXISTS auctions(id TEXT PRIMARY KEY, source TEXT, ext_id TEXT, title TEXT,
             category TEXT, atype TEXT, start_at TEXT, end_at TEXT, price_min INTEGER, estimate INTEGER,
             obec TEXT, okres TEXT, kraj TEXT, address TEXT, lat REAL, lon REAL, organizer TEXT, url TEXT,
             image TEXT, status TEXT, first_seen TEXT, last_seen TEXT, search TEXT)""")
        if "number" not in [r["name"] for r in q("PRAGMA table_info(auctions)")]:
            q("ALTER TABLE auctions ADD COLUMN number TEXT")
        q("CREATE INDEX IF NOT EXISTS ix_auc_number ON auctions(number)")
        q("CREATE INDEX IF NOT EXISTS ix_auc_start ON auctions(start_at)")
        q("CREATE INDEX IF NOT EXISTS ix_auc_first ON auctions(first_seen)")
        q("""CREATE TABLE IF NOT EXISTS auction_watches(id INTEGER PRIMARY KEY, user_id INTEGER, name TEXT,
             filters TEXT, created TEXT)""")
        q("""CREATE TABLE IF NOT EXISTS auction_runs(source TEXT PRIMARY KEY, started TEXT, finished TEXT,
             fetched INTEGER, new INTEGER, error TEXT)""")

    # ---------------------------------------------------------- ukládání
    def upsert(self, source, a):
        aid = f"{source}:{a['ext_id']}"
        a = dict(a)
        a.setdefault("category", guess_category(a.get("title"), a.get("category_text")))
        if a["category"] not in CATEGORIES:
            a["category"] = guess_category(a.get("title"), a.get("category"))
        a.setdefault("kraj", "")
        if not a.get("kraj"):
            a["kraj"] = guess_kraj(a.get("okres"), a.get("obec"), a.get("address")) or guess_kraj(a.get("title"))
        cols = ["title", "category", "atype", "start_at", "end_at", "price_min", "estimate", "obec", "okres",
                "kraj", "address", "lat", "lon", "organizer", "url", "image", "status"]
        vals = [a.get(c) for c in cols]
        search = fold(" ".join(str(a.get(c) or "") for c in ("title", "obec", "okres", "kraj", "address", "organizer")))
        for k in ("start_at", "end_at"):
            a[k] = iso(a.get(k)) or a.get(k)
        number = re.sub(r"\s+", "", str(a.get("number") or "")).upper() or None
        exists = self.q("SELECT 1 FROM auctions WHERE id=?", (aid,), one=True)
        t = self.now()
        if not exists and number:
            # stejná dražba už je z jiného (prioritnějšího) portálu → jen obnovíme „naposledy viděno“
            dup = self.q("SELECT id FROM auctions WHERE number=? AND source!=?", (number, source), one=True)
            if dup:
                self.q("UPDATE auctions SET last_seen=? WHERE id=?", (t, dup["id"]))
                return False
        if exists:
            self.q(f"UPDATE auctions SET {', '.join(c + '=?' for c in cols)}, number=?, search=?, last_seen=? WHERE id=?",
                   (*vals, number, search, t, aid))
            return False
        self.q(f"INSERT INTO auctions(id, source, ext_id, {', '.join(cols)}, number, search, first_seen, last_seen) "
               f"VALUES(?,?,?,{','.join('?' * len(cols))},?,?,?,?)", (aid, source, str(a["ext_id"]), *vals, number, search, t, t))
        return True

    # ---------------------------------------------------------- stahování
    def run(self, sources, only=None):
        if not self.running.acquire(blocking=False):
            return {"busy": True}
        result = {}
        try:
            run_start = self.now()
            for name, (label, fn) in sources.items():
                if only and name not in only:
                    continue
                fetched = new = 0
                err = None
                self.q("INSERT OR REPLACE INTO auction_runs(source, started, finished, fetched, new, error) VALUES(?,?,?,?,?,?)",
                       (name, self.now(), None, 0, 0, None))
                try:
                    for a in fn():
                        if not a or not a.get("ext_id"):
                            continue
                        fetched += 1
                        if self.upsert(name, a):
                            new += 1
                except Exception as e:
                    traceback.print_exc()
                    err = f"{type(e).__name__}: {e}"[:300]
                self.q("UPDATE auction_runs SET finished=?, fetched=?, new=?, error=? WHERE source=?",
                       (self.now(), fetched, new, err, name))
                result[name] = {"fetched": fetched, "new": new, "error": err}
            self.match_watches(run_start)
        finally:
            self.running.release()
        return result

    def runs(self):
        return [dict(r) for r in self.q("SELECT * FROM auction_runs ORDER BY source")]

    # ---------------------------------------------------------- hledání
    def where(self, f):
        w, args = [], []
        if f.get("q"):
            for word in fold(f["q"]).split():
                w.append("search LIKE ?")
                args.append(f"%{word}%")
        for key, col in (("category", "category"), ("atype", "atype"), ("kraj", "kraj"), ("source", "source")):
            v = f.get(key)
            if v:
                vs = v if isinstance(v, list) else [x for x in str(v).split(",") if x]
                w.append(f"{col} IN ({','.join('?' * len(vs))})")
                args += vs
        if f.get("price_max"):
            w.append("(price_min IS NULL OR price_min <= ?)")
            args.append(to_int(f["price_max"]))
        if f.get("price_min"):
            w.append("price_min >= ?")
            args.append(to_int(f["price_min"]))
        if f.get("upcoming", "1") not in ("0", 0, False, "false"):
            w.append("(COALESCE(end_at, start_at) IS NULL OR COALESCE(end_at, start_at) >= ?)")
            args.append(dt.datetime.now().strftime("%Y-%m-%d %H:%M"))
        if f.get("since"):
            w.append("first_seen >= ?")
            args.append(f["since"])
        return (" WHERE " + " AND ".join(w)) if w else "", args

    def search(self, f, limit=60, offset=0):
        where, args = self.where(f)
        order = {"price": "price_min IS NULL, price_min", "price_desc": "price_min DESC",
                 "new": "first_seen DESC", "start": "start_at IS NULL, start_at"}.get(f.get("sort"), "start_at IS NULL, start_at")
        total = self.q(f"SELECT COUNT(*) c FROM auctions{where}", args, one=True)["c"]
        rows = self.q(f"SELECT * FROM auctions{where} ORDER BY {order} LIMIT ? OFFSET ?", (*args, limit, offset))
        return {"total": total, "items": [self.out(r) for r in rows]}

    def out(self, r):
        d = dict(r)
        d.pop("search", None)
        d["categoryLabel"] = CATEGORIES.get(d["category"], d["category"])
        d["atypeLabel"] = TYPES.get(d["atype"], d["atype"] or "")
        return d

    def stats(self):
        now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
        up = "(COALESCE(end_at, start_at) IS NULL OR COALESCE(end_at, start_at) >= ?)"
        total = self.q(f"SELECT COUNT(*) c FROM auctions WHERE {up}", (now,), one=True)["c"]
        today = dt.date.today().isoformat()
        new = self.q("SELECT COUNT(*) c FROM auctions WHERE first_seen >= ?", (today,), one=True)["c"]
        by = lambda col: {r[col]: r["c"] for r in self.q(f"SELECT {col}, COUNT(*) c FROM auctions WHERE {up} GROUP BY {col}", (now,))}
        return {"upcoming": total, "newToday": new, "byCategory": by("category"), "byType": by("atype"),
                "byKraj": by("kraj"), "bySource": by("source"), "categories": CATEGORIES, "types": TYPES, "kraje": KRAJE}

    # ---------------------------------------------------------- hlídací filtry
    def match_watches(self, since):
        for w in self.q("SELECT * FROM auction_watches"):
            f = json.loads(w["filters"] or "{}")
            f["since"] = since
            f["upcoming"] = "1"
            res = self.search(f, limit=50)
            if not res["total"]:
                continue
            items = res["items"]
            title = f"Hlídač dražeb „{w['name']}“: {res['total']} nových dražeb"
            detail = "; ".join(f"{i['title'][:60]} ({i['obec'] or i['kraj'] or ''}, {fmt_kc(i['price_min'])})" for i in items[:5])
            self.add_event(w["user_id"], None, "drazba", title, detail, items[0]["url"] if len(items) == 1 else "")
            self.notify(w["user_id"], [("drazba", title, "\n".join(
                f"• {i['title']} – {i['obec'] or i['kraj'] or ''}, {fmt_kc(i['price_min'])}, {i['start_at'] or ''}\n  {i['url']}"
                for i in items[:30]), "")])


def fmt_kc(v):
    return f"{v:,} Kč".replace(",", " ") if v else "cena neuvedena"
