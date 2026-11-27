"""
CLARIX MONITOR – Novinky: denní přehledy ze státních zdrojů (zdarma, bez registrace).

Feedy (klíč → popis):
  nove_firmy        nově zapsané firmy ve veřejném rejstříku (ARES notifikační dávky „vr“, INS)
  zaniklé_firmy     vymazané firmy (ARES dávky „vr“, DEL)
  nove_zivnosti     nové subjekty v živnostenském rejstříku (ARES dávky „rzp“, INS)
  nove_insolvence   nově zahájená insolvenční řízení (ISIR veřejná služba událostí)
  ov                Obchodní věstník: likvidace, valné hromady, úpis akcií, konkurzy, fúze
  dluhopisy         ČNB: schválené prospekty a konečné podmínky emisí (+ název emise z CDCP)
  zakazky           Věstník veřejných zakázek (API NIPEZ)
  cnb_subjekty      ČNB JERRS: nové banky, směnárny, nebankovní poskytovatelé, zprostředkovatelé
  mpsv              MPSV: insolventní zaměstnavatelé
  desky             úřední desky (OFN, Národní katalog otevřených dat) – soudy, úřady, obce

Každý feed je funkce fn(ctx), která vrací (yield) položky:
  dict(key, title, subtitle, ico, date, url, data={...}, icos=[...])
Hlídané firmy (subjects.ico) a názvy se automaticky porovnávají s novými položkami.
"""
import csv, datetime as dt, html, io, json, re, time, traceback, unicodedata, urllib.parse, urllib.request
from xml.etree import ElementTree as ET

UA = "Mozilla/5.0 (compatible; ClarixMonitor/1.0)"
ARES = "https://ares.gov.cz/ekonomicke-subjekty-v-be/rest"
PAUSE = 0.7

FEEDS = {
    "nove_firmy": "Nové firmy", "zanikle_firmy": "Vymazané firmy", "nove_zivnosti": "Nové živnosti",
    "nove_insolvence": "Nové insolvence", "ov": "Obchodní věstník", "dluhopisy": "Dluhopisy a emise",
    "zakazky": "Veřejné zakázky", "cnb_subjekty": "Nové subjekty ČNB", "mpsv": "Insolventní zaměstnavatelé",
    "desky": "Úřední desky",
}
PRAVNI_FORMA = {"100": "Podnikající FO", "101": "FO podnikající dle živnost. zákona", "105": "FO podnikající dle jiných zákonů",
                "107": "Zemědělský podnikatel FO", "111": "Veřejná obchodní společnost", "112": "Společnost s ručením omezeným",
                "113": "Komanditní společnost", "121": "Akciová společnost", "205": "Družstvo", "301": "Státní podnik",
                "325": "Organizační složka státu", "331": "Příspěvková organizace", "421": "Odštěpný závod zahr. osoby",
                "641": "Školská právnická osoba", "706": "Spolek", "736": "Pobočný spolek", "117": "Nadace", "118": "Nadační fond",
                "141": "Obecně prospěšná společnost", "145": "Společenství vlastníků jednotek", "161": "Ústav",
                "932": "Evropská společnost", "933": "Evropské hospodářské zájmové sdružení"}


def fold(s):
    return "".join(c for c in unicodedata.normalize("NFD", str(s or "").lower()) if unicodedata.category(c) != "Mn")


def http(url, data=None, headers=None, timeout=40, raw=False):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        b = r.read()
        return (b, r.headers) if raw else b.decode("utf-8", errors="replace")


def jget(url, data=None, headers=None):
    return json.loads(http(url, data, headers))


def text(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def cz_date(s):
    m = re.search(r"(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})", s or "")
    return f"{m[3]}-{int(m[2]):02d}-{int(m[1]):02d}" if m else None


def today(delta=0):
    return (dt.date.today() + dt.timedelta(days=delta))


class FeedStore:
    def __init__(self, q, now, add_event, notify):
        self.q, self.now, self.add_event, self.notify = q, now, add_event, notify
        q("""CREATE TABLE IF NOT EXISTS feed_items(id TEXT PRIMARY KEY, feed TEXT, title TEXT, subtitle TEXT, ico TEXT,
             item_date TEXT, url TEXT, data TEXT, icos TEXT, search TEXT, first_seen TEXT)""")
        q("CREATE INDEX IF NOT EXISTS ix_feed ON feed_items(feed, first_seen)")
        q("CREATE INDEX IF NOT EXISTS ix_feed_ico ON feed_items(ico)")
        q("CREATE TABLE IF NOT EXISTS feed_state(key TEXT PRIMARY KEY, value TEXT)")
        q("""CREATE TABLE IF NOT EXISTS feed_runs(feed TEXT PRIMARY KEY, started TEXT, finished TEXT, fetched INTEGER,
             new INTEGER, error TEXT)""")
        self.busy = set()

    # ---- stav
    def get(self, key, default=None):
        r = self.q("SELECT value FROM feed_state WHERE key=?", (key,), one=True)
        return json.loads(r["value"]) if r else default

    def set(self, key, value):
        self.q("INSERT OR REPLACE INTO feed_state VALUES(?,?)", (key, json.dumps(value)))

    def has(self, feed, key):
        return bool(self.q("SELECT 1 FROM feed_items WHERE id=?", (f"{feed}:{key}",), one=True))

    # ---- běh
    def run(self, feed, fn):
        if feed in self.busy:
            return None
        self.busy.add(feed)
        fetched, new_items, err = 0, [], None
        baseline = not self.q("SELECT 1 FROM feed_items WHERE feed=? LIMIT 1", (feed,), one=True) and feed in ("mpsv", "cnb_subjekty")
        self.q("INSERT OR REPLACE INTO feed_runs VALUES(?,?,?,?,?,?)", (feed, self.now(), None, 0, 0, None))
        try:
            for it in fn(self):
                if not it or not it.get("key"):
                    continue
                fetched += 1
                fid = f"{feed}:{it['key']}"
                if self.q("SELECT 1 FROM feed_items WHERE id=?", (fid,), one=True):
                    continue
                icos = sorted({str(x).zfill(8) for x in ([it.get("ico")] + list(it.get("icos") or [])) if x and str(x).strip().isdigit()})
                first = (it.get("date") or "1970-01-01") if baseline else self.now()
                search = fold(" ".join(str(x or "") for x in (it.get("title"), it.get("subtitle"), " ".join(icos))))
                self.q("INSERT INTO feed_items VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (fid, feed, (it.get("title") or "")[:400], (it.get("subtitle") or "")[:600],
                        str(it.get("ico")).zfill(8) if it.get("ico") else None, it.get("date"), it.get("url"),
                        json.dumps(it.get("data") or {}, ensure_ascii=False), ",".join(icos), search, first))
                if not baseline:
                    new_items.append({**it, "icos": icos, "feed": feed})
        except Exception as e:
            traceback.print_exc()
            err = f"{type(e).__name__}: {e}"[:300]
        finally:
            self.busy.discard(feed)
        self.q("UPDATE feed_runs SET finished=?, fetched=?, new=?, error=? WHERE feed=?",
               (self.now(), fetched, len(new_items), err, feed))
        if new_items:
            self.match(new_items)
        return {"fetched": fetched, "new": len(new_items), "error": err}

    # ---- hlídání: IČO a názvy hlídaných subjektů
    def match(self, items):
        subs = self.q("SELECT id, user_id, ico, name, kind, first FROM subjects")
        by_ico, names = {}, []
        for s in subs:
            if s["ico"]:
                by_ico.setdefault(s["ico"], []).append(s)
            nm = fold(s["name"] if s["kind"] == "po" else f"{s['first'] or ''} {s['name']}".strip())
            nm = re.sub(r"[,\.]?\s*(s\.?\s*r\.?\s*o\.?|a\.?\s*s\.?|spol\..*|v\.?\s*o\.?\s*s\.?|k\.?\s*s\.?)$", "", nm).strip()
            if len(nm) >= 6:
                names.append((nm, s))
        per_user = {}
        for it in items:
            hits = {}
            for ico in it["icos"]:
                for s in by_ico.get(ico, []):
                    hits[s["id"]] = s
            if it["feed"] == "desky" and names:
                t = fold(it.get("title"))
                for nm, s in names:
                    if nm in t:
                        hits[s["id"]] = s
            for s in hits.values():
                title = f"{s['name']}: {FEEDS.get(it['feed'], it['feed'])} – {it.get('title', '')[:120]}"
                self.add_event(s["user_id"], s["id"], "feed", title, it.get("subtitle", "")[:300], it.get("url") or "")
                per_user.setdefault(s["user_id"], []).append(("feed", title, it.get("subtitle", ""), it.get("url") or ""))
        for uid, evs in per_user.items():
            self.notify(uid, evs)

    # ---- dotazy
    def search(self, f, limit=50, offset=0):
        w, a = [], []
        if f.get("feed"):
            fs = [x for x in f["feed"].split(",") if x]
            w.append(f"feed IN ({','.join('?' * len(fs))})")
            a += fs
        if f.get("q"):
            for word in fold(f["q"]).split():
                w.append("search LIKE ?")
                a.append(f"%{word}%")
        if f.get("days"):
            w.append("COALESCE(item_date, first_seen) >= ?")
            a.append(str(today(-int(f["days"]))))
        if f.get("as") == "1":
            w.append("feed='nove_firmy' AND json_extract(data,'$.pf')='121'")
        if f.get("cz") == "1":
            w.append("(json_extract(data,'$.isin') LIKE 'CZ%' OR (json_extract(data,'$.isin') IS NULL AND "
                     "(title LIKE '%a.s.%' OR title LIKE '%a. s.%' OR title LIKE '%s.r.o.%' OR title LIKE '%s. r. o.%' "
                     "OR title LIKE '%akciová společnost%' OR title LIKE '%Česká republika%')))")
        where = (" WHERE " + " AND ".join(w)) if w else ""
        total = self.q(f"SELECT COUNT(*) c FROM feed_items{where}", a, one=True)["c"]
        rows = self.q(f"SELECT * FROM feed_items{where} ORDER BY COALESCE(item_date, substr(first_seen,1,10)) DESC, first_seen DESC LIMIT ? OFFSET ?",
                      (*a, limit, offset))
        out = []
        for r in rows:
            d = dict(r)
            d.pop("search", None)
            d["data"] = json.loads(d["data"] or "{}")
            d["feedLabel"] = FEEDS.get(d["feed"], d["feed"])
            out.append(d)
        return {"total": total, "items": out}

    def stats(self):
        t = str(today())
        wk = str(today(-7))
        by = {r["feed"]: {"total": r["c"], "week": r["w"], "today": r["t"]} for r in self.q(
            "SELECT feed, COUNT(*) c, SUM(COALESCE(item_date, first_seen) >= ?) w, SUM(first_seen >= ?) t FROM feed_items GROUP BY feed", (wk, t))}
        new_as = self.q("SELECT COUNT(*) c FROM feed_items WHERE feed='nove_firmy' AND json_extract(data,'$.pf')='121' AND COALESCE(item_date, first_seen) >= ?", (wk,), one=True)["c"]
        cz = self.search({"feed": "dluhopisy", "cz": "1", "days": "7"}, limit=0)["total"]
        return {"feeds": FEEDS, "by": by, "newAsWeek": new_as, "czBondsWeek": cz,
                "runs": [dict(r) for r in self.q("SELECT * FROM feed_runs")], "busy": sorted(self.busy)}


# =====================================================================  ARES dávky
def _ares_enrich(icos):
    out = {}
    for i in range(0, len(icos), 100):
        chunk = icos[i:i + 100]
        try:
            d = jget(f"{ARES}/ekonomicke-subjekty/vyhledat", json.dumps({"ico": chunk, "pocet": 100, "start": 0}).encode(),
                     {"Content-Type": "application/json"})
            for s in d.get("ekonomickeSubjekty", []):
                out[s.get("ico")] = s
        except Exception:
            traceback.print_exc()
        time.sleep(PAUSE)
    return out


def _ares_batches(ctx, source, first_take=2):
    d = jget(f"{ARES}/ekonomicke-subjekty-notifikace/vyhledat", json.dumps({"datovyZdroj": source}).encode(),
             {"Content-Type": "application/json"})
    batches = sorted(d.get("notifikacniDavky", []), key=lambda b: b["cisloDavky"])
    last = ctx.get(f"ares_{source}_last")
    todo = [b for b in batches if last is None or b["cisloDavky"] > last]
    if last is None:
        todo = todo[-first_take:]
    for b in todo:
        nd = jget(f"{ARES}/ekonomicke-subjekty-notifikace/datovy-zdroj/{source}/cislo-davky/{b['cisloDavky']}")
        yield b, nd.get("seznamNotifikaci", [])
        ctx.set(f"ares_{source}_last", b["cisloDavky"])
        time.sleep(PAUSE)


def feed_nove_firmy(ctx):
    since = str(today(-45))
    for b, notes in _ares_batches(ctx, "vr"):
        ins = [n["icoId"] for n in notes if n.get("typZmeny") == "INS"]
        dels = [n["icoId"] for n in notes if n.get("typZmeny") == "DEL"]
        info = _ares_enrich(ins)
        for ico in ins:
            s = info.get(ico)
            if not s or (s.get("datumVzniku") or "") < since:
                continue  # přezápis/obnova starého subjektu – nebereme jako novou firmu
            pf = s.get("pravniForma")
            yield {"key": ico, "title": s.get("obchodniJmeno"), "ico": ico, "date": s.get("datumVzniku"),
                   "subtitle": f"{PRAVNI_FORMA.get(pf, 'Právní forma ' + str(pf))} · {(s.get('sidlo') or {}).get('textovaAdresa', '')}",
                   "url": f"https://ares.gov.cz/ekonomicke-subjekty?ico={ico}",
                   "data": {"pf": pf, "batch": b["cisloDavky"], "address": (s.get('sidlo') or {}).get('textovaAdresa')}}
        # výmazy patří do vlastního feedu – zapíšeme přímo
        for ico in dels:
            # vymazané subjekty už v ARES nemají název; z Registru osob vezmeme formu a data
            z = {}
            try:
                z = (jget(f"{ARES}/ekonomicke-subjekty-ros/{ico}").get("zaznamy") or [{}])[0]
            except Exception:
                pass
            time.sleep(0.3)
            pf = (z.get("pravniFormaRos") or {}).get("hodnota")
            known = ctx.q("SELECT title FROM feed_items WHERE ico=? AND feed='nove_firmy'", (ico,), one=True)
            ctx_item = {"key": f"{ico}-{b['cisloDavky']}", "title": known["title"] if known else f"Vymazaný subjekt IČO {ico}",
                        "ico": ico, "date": (z.get("datumZaniku") or b.get("datumUvolneniDavky")),
                        "subtitle": " · ".join(x for x in ["Výmaz z veřejného rejstříku", PRAVNI_FORMA.get(pf, ""),
                                                           f"vznik {z['datumVzniku']}" if z.get("datumVzniku") else ""] if x),
                        "url": f"https://ares.gov.cz/ekonomicke-subjekty?ico={ico}", "data": {"batch": b["cisloDavky"], "pf": pf}}
            ctx.pending.setdefault("zanikle_firmy", []).append(ctx_item)


def feed_zanikle_firmy(ctx):
    for it in ctx.pending.pop("zanikle_firmy", []):
        yield it


def feed_nove_zivnosti(ctx):
    since = str(today(-45))
    for b, notes in _ares_batches(ctx, "rzp", first_take=1):
        ins = [n["icoId"] for n in notes if n.get("typZmeny") == "INS"]
        info = _ares_enrich(ins)
        for ico in ins:
            s = info.get(ico)
            if not s or (s.get("datumVzniku") or "") < since:
                continue
            yield {"key": ico, "title": s.get("obchodniJmeno"), "ico": ico, "date": s.get("datumVzniku"),
                   "subtitle": f"{PRAVNI_FORMA.get(s.get('pravniForma'), 'Živnostník')} · {(s.get('sidlo') or {}).get('textovaAdresa', '')}",
                   "url": f"https://ares.gov.cz/ekonomicke-subjekty?ico={ico}", "data": {"pf": s.get("pravniForma")}}


# =====================================================================  ISIR události
ISIR_PUB = "https://isir.justice.cz:8443/isir_public_ws/IsirWsPublicService"


def _isir_call(body):
    env = ('<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" '
           'xmlns:typ="http://isirpublicws.cca.cz/types/"><soapenv:Body>' + body + '</soapenv:Body></soapenv:Envelope>')
    x = http(ISIR_PUB, env.encode(), {"Content-Type": "text/xml; charset=utf-8", "SOAPAction": ""}, timeout=90)
    root = ET.fromstring(x)
    for el in root.iter():
        if "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


ISIR_CUZK = "https://isir.justice.cz:8443/isir_cuzk_ws/IsirWsCuzkService"


def _isir_debtor(spis):
    """Dlužník podle spisové značky („INS 13040/2026“) přes službu ISIR CUZK. RČ se nevrací."""
    m = re.search(r"INS\s*(\d+)\s*/\s*(\d{4})", spis or "")
    if not m:
        return None
    env = ('<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:typ="http://isirws.cca.cz/types/">'
           f'<soapenv:Body><typ:getIsirWsCuzkDataRequest><druhVec>INS</druhVec><bcVec>{m[1]}</bcVec><rocnik>{m[2]}</rocnik>'
           '<maxPocetVysledku>5</maxPocetVysledku></typ:getIsirWsCuzkDataRequest></soapenv:Body></soapenv:Envelope>')
    try:
        root = ET.fromstring(http(ISIR_CUZK, env.encode(), {"Content-Type": "text/xml; charset=utf-8"}, timeout=40))
    except Exception:
        return None
    finally:
        time.sleep(0.4)
    for el in root.iter():
        if "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    d = root.find(".//data")
    if d is None:
        return None
    g = lambda k: (d.findtext(k) or "").strip()
    return {"name": " ".join(x for x in [g("titulPred"), g("jmeno"), g("nazevOsoby"), g("titulZa")] if x),
            "ico": g("ic") or None, "birth": g("datumNarozeni").rstrip("Z"), "court": g("nazevOrganizace"),
            "address": ", ".join(x for x in [g("mesto"), g("psc")] if x), "url": g("urlDetailRizeni")}


def feed_nove_insolvence(ctx):
    last_pub = int(_isir_call("<typ:getIsirWsPublicPosledniIdDataRequest/>").findtext(".//cisloPosledniId") or 0)
    last = ctx.get("isir_last_id") or (last_pub - 8000)
    watched = {r["ico"] for r in ctx.q("SELECT DISTINCT ico FROM subjects WHERE ico IS NOT NULL")}
    # spisové značky, které už u hlídaných subjektů známe → hlásíme každou novou událost v nich
    watched_spis = {}
    for r in ctx.q("SELECT id, snapshot FROM subjects"):
        try:
            for spis in (json.loads(r["snapshot"] or "{}").get("isir") or {}):
                watched_spis.setdefault(spis, []).append(r["id"])
        except ValueError:
            pass
    calls = 0
    while last < last_pub and calls < 40:
        root = _isir_call(f"<typ:getIsirWsPublicIdDataRequest><idPodnetu>{last}</idPodnetu></typ:getIsirWsPublicIdDataRequest>")
        rows = root.findall(".//data")
        calls += 1
        if not rows:
            break
        for d in rows:
            g = lambda k: (d.findtext(k) or "").strip()
            last = max(last, int(g("id") or last))
            pozn = g("poznamka")
            osoby = []
            if pozn:
                try:
                    px = ET.fromstring(pozn if pozn.startswith("<") else html.unescape(pozn))
                    for el in px.iter():
                        if "}" in el.tag:
                            el.tag = el.tag.split("}", 1)[1]
                    for o in px.iter("osoba"):
                        osoby.append({k: (o.findtext(k) or "").strip() for k in ("druhRoleVRizeni", "nazevOsoby", "jmeno", "ic", "datumNarozeni", "druhOsoby")})
                except ET.ParseError:
                    pass
            spis = g("spisovaZnacka")
            popis = g("popisUdalosti")
            dluznik = next((o for o in osoby if "DLU" in o.get("druhRoleVRizeni", "").upper()), None)
            # hlídané firmy: jakákoli událost, kde je IČO hlídaného subjektu
            for o in osoby:
                if o.get("ic") and o["ic"].zfill(8) in watched:
                    ctx.pending.setdefault("isir_watch", []).append(("ico", o["ic"].zfill(8), spis, popis, g("dokumentUrl")))
            ms = re.search(r"INS\s*(\d+)\s*/\s*(\d{4})", spis)
            norm_spis = f"INS {ms[1]}/{ms[2]}" if ms else spis
            for sid in watched_spis.get(norm_spis, []):
                ctx.pending.setdefault("isir_watch", []).append(("sid", sid, spis, popis, g("dokumentUrl")))
            if "zahájení insolvenčního řízení" in popis.lower():
                if not dluznik:
                    dluznik = _isir_debtor(spis)
                if not dluznik or ctx.has("nove_insolvence", spis):
                    continue
                name = dluznik.get("name") or " ".join(x for x in [dluznik.get("jmeno"), dluznik.get("nazevOsoby")] if x).strip()
                birth = (dluznik.get("datumNarozeni") or dluznik.get("birth") or "")[:10]
                yield {"key": spis, "title": name or spis, "ico": dluznik.get("ic") or dluznik.get("ico") or None,
                       "date": (g("datumZverejneniUdalosti") or g("datumZalozeniUdalosti"))[:10],
                       "subtitle": " · ".join(x for x in [spis, dluznik.get("court") or "", "fyzická osoba" if birth else "právnická osoba",
                                                          f"nar. {birth}" if birth else "", dluznik.get("address") or ""] if x),
                       "url": dluznik.get("url") or g("dokumentUrl"), "data": {"birth": birth}}
        ctx.set("isir_last_id", last)
        time.sleep(PAUSE)
    # události u hlídaných subjektů (podle IČO nebo podle již známého spisu)
    for kind, val, spis, popis, url in ctx.pending.pop("isir_watch", []):
        sql = "SELECT id, user_id, name FROM subjects WHERE " + ("ico=?" if kind == "ico" else "id=?")
        for s in ctx.q(sql, (val,)):
            key = f"isirw:{s['id']}:{spis}:{popis}"
            if ctx.get(key):
                continue
            ctx.set(key, 1)
            title = f"{s['name']} – nová událost v ISIR ({spis})"
            ctx.add_event(s["user_id"], s["id"], "isir_change", title, popis, url)
            ctx.notify(s["user_id"], [("isir_change", title, popis, url)])


# =====================================================================  Obchodní věstník
OV_SECTIONS = {39: "Likvidace", 48: "Úpis akcií", 49: "Valná hromada", 38: "Konkurz", 40: "Nucená správa",
               73: "Fúze a rozdělení", 74: "Fúze a rozdělení", 75: "Fúze a rozdělení", 76: "Fúze a rozdělení",
               77: "Fúze a rozdělení", 78: "Fúze a rozdělení", 43: "Prospekt"}


def feed_ov(ctx):
    d_from, d_to = str(today(-2)), str(today())
    for sec in OV_SECTIONS:
        page = 1
        while page <= 15:
            h = http(f"https://ov.gov.cz/vysledky?sections={sec}&publish_date_from={d_from}&publish_date_to={d_to}&page={page}")
            body = re.search(r'<table id="results-table".*?<tbody>(.*?)</tbody>', h, re.S)
            rows = re.findall(r"<tr>(.*?)</tr>", body[1], re.S) if body else []
            for r in rows:
                link = re.search(r'href="/zapis/(\d+)', r)
                tds = [text(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", r, re.S)]
                if not link or len(tds) < 5:
                    continue
                yield {"key": link[1], "title": tds[0], "ico": tds[2] if tds[2].isdigit() else None,
                       "date": cz_date(tds[4]), "subtitle": f"{tds[1]} · {tds[3]}",
                       "url": f"https://ov.gov.cz/zapis/{link[1]}", "data": {"rubrika": tds[1]}}
            total = re.search(r"Nalezeno celkově (\d+)", h)
            if not rows or not total or page * 30 >= int(total[1]):
                break
            page += 1
            time.sleep(PAUSE)
        time.sleep(PAUSE)


# =====================================================================  ČNB – dluhopisy a prospekty
CNB = "https://oam.cnb.cz/sipresextdad/"


def _cdcp_name(isin):
    try:
        d = jget(f"https://www.cdcp.cz/isbpublicjson/api/VydaneISINy?isin={isin}")
        v = (d.get("vydaneisiny") or [{}])[0]
        return v.get("ison"), v.get("ename")
    except Exception:
        return None, None


def feed_dluhopisy(ctx):
    od, do = (today(-30)).strftime("%d.%m.%Y"), today().strftime("%d.%m.%Y")
    h = http(CNB + "SIPRESWEB.WEB_PROSPECTUS.PROSPECTUS_SEARCH_DO_NEW?p_vse=N",
             urllib.parse.urlencode({"p_lang": "cz", "p_SP": "SP", "p_NP": "NP", "p_PR_prospekt": "PR", "p_BP_prospekt": "BP",
                                     "p_datum_sch_od": od, "p_datum_sch_do": do}).encode(),
             {"Content-Type": "application/x-www-form-urlencoded"})
    for r in re.findall(r"<tr>(.*?)</tr>", h, re.S):
        tds = [text(x) for x in re.findall(r'<td class="tableDetail">(.*?)</td>', r, re.S)]
        pid = re.search(r"p_id=(\d+)", r)
        if len(tds) >= 4 and pid:
            yield {"key": f"P{pid[1]}", "title": tds[0], "date": cz_date(tds[3]),
                   "subtitle": f"Schválen prospekt: {tds[1]} · {tds[2]}",
                   "url": CNB + f"SIPRESWEB.WEB_PROSPECTUS.PROSPECTUS_DETAIL?p_lang=cz&p_id={pid[1]}", "data": {"typ": tds[2]}}
    time.sleep(PAUSE)
    h = http(CNB + "SIPRESWEB.WEB_PROSPECTUS.PROSPECTUS_FT_SEARCH_DO?p_vse=N",
             urllib.parse.urlencode({"p_lang": "cz", "p_SP": "SP", "p_NP": "NP", "p_datum_ozn_od": od, "p_datum_ozn_do": do}).encode(),
             {"Content-Type": "application/x-www-form-urlencoded"})
    for r in re.findall(r"<tr>(.*?)</tr>", h, re.S):
        tds = re.findall(r'<td class="tableDetail">(.*?)</td>', r, re.S)
        if len(tds) < 4:
            continue
        emitent, isin, datum = text(tds[0]), text(tds[1]), text(tds[2])
        doc = re.search(r'href="(SIPRESWEB\.web_prospectus\.dokument_download[^"]+)"', tds[3])
        key = f"K{isin}-{cz_date(datum)}"
        if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{10}", isin) or ctx.has("dluhopisy", key):
            continue
        name, _ = _cdcp_name(isin)
        time.sleep(PAUSE)
        yield {"key": key, "title": emitent, "date": cz_date(datum),
               "subtitle": f"Nová emise {isin}" + (f" · {name}" if name else "") + " · konečné podmínky",
               "url": CNB + html.unescape(doc[1]) if doc else CNB, "data": {"isin": isin, "issue": name}}


# =====================================================================  Veřejné zakázky
def feed_zakazky(ctx):
    since = str(today(-1))
    page = 1
    while page <= 40:
        q = {"formGroup": "vz", "form": "vz", "page": page, "limit": 50, "data.datumUverejneniVvz[gte]": since,
             "order[data.datumUverejneniVvz]": "DESC"}
        body, hdr = http("https://api.vvz.nipez.cz/api/submissions/search?" + urllib.parse.urlencode(q), raw=True)
        items = json.loads(body)
        for s in items:
            d = s.get("data") or {}
            zad = d.get("zadavatele") or []
            dod = d.get("dodavatele") or []
            key = d.get("evCisloZakazkyVvz") or s.get("id")
            if not key:
                continue
            yield {"key": f"{key}-{d.get('druhFormulare') or ''}-{(d.get('datumUverejneniVvz') or '')[:10]}",
                   "title": d.get("nazevZakazky") or "Veřejná zakázka",
                   "ico": (zad[0].get("ico") if zad else None),
                   "icos": [x.get("ico") for x in zad + dod if x.get("ico")],
                   "date": (d.get("datumUverejneniVvz") or "")[:10],
                   "subtitle": " · ".join(x for x in [", ".join(z.get("nazev", "") for z in zad[:2]),
                                                      d.get("uzivatelskyNazevFormulare") or d.get("druhFormulare"),
                                                      ("Dodavatel: " + ", ".join(x.get("nazev", "") for x in dod[:3])) if dod else "",
                                                      "ZRUŠENO" if d.get("zakazkaZrusena") else ""] if x),
                   "url": f"https://vvz.nipez.cz/vyhledat-formular/{key}" if key else "",
                   "data": {"form": d.get("druhFormulare")}}
        total = int(hdr.get("x-total-count") or 0)
        if not items or page * 50 >= total:
            break
        page += 1
        time.sleep(PAUSE)


# =====================================================================  ČNB JERRS
JERRS = {1: "Banka", 2: "Směnárna", 3: "Samostatný zprostředkovatel", 5: "Zprostředkovatel vázaného úvěru",
         7: "Nebankovní poskytovatel úvěru"}


def feed_cnb_subjekty(ctx):
    for n, label in JERRS.items():
        raw = http(f"https://jerrs.cnb.cz/apljerrsdad/JERRS.OPENDATA.STAHUJ?p_seznam={n}")
        rd = csv.DictReader(io.StringIO(raw.lstrip("﻿")), delimiter=";" if raw.count(";") > raw.count(",") else ",")
        for r in rd:
            r = {k.strip('"').strip(): (v or "").strip() for k, v in r.items() if k}
            ico = r.get("ičo") or r.get("ico")
            if not ico:
                continue
            addr = ", ".join(x for x in [r.get("název_ulice", "") + (" " + r.get("číslo_domovní", "") if r.get("číslo_domovní") else ""),
                                          r.get("název_obce")] if x.strip())
            yield {"key": f"{n}-{ico}", "title": r.get("název"), "ico": ico, "date": (r.get("datum_vzniku") or "")[:10] or None,
                   "subtitle": f"{label} · {addr}", "url": f"https://jerrs.cnb.cz/apljerrsdad/JERRS.WEB07.INTRO_PAGE?p_lang=cz",
                   "data": {"seznam": label}}
        time.sleep(PAUSE)


# =====================================================================  MPSV
def feed_mpsv(ctx):
    d = jget("https://data.mpsv.cz/od/soubory/insolvence/insolvence.json")
    for p in d.get("polozky", []):
        z = p.get("zamestnavatel") or {}
        roz = p.get("rozhodnuti") or ""
        datum = (roz.get("datum") if isinstance(roz, dict) else str(roz)) or ""
        yield {"key": str(p.get("portalId") or f"{z.get('ico')}-{datum}"), "title": z.get("nazev"), "ico": z.get("ico"),
               "date": datum[:10] or None, "subtitle": f"Insolventní zaměstnavatel · {z.get('adresaText', '')}"
               + (f" · nároky do {p['lhutaUplatneniMzdovychNarokuDo'][:10]}" if p.get("lhutaUplatneniMzdovychNarokuDo") else ""),
               "url": "https://data.mpsv.cz/web/data/insolvence", "data": {"stav": p.get("stav")}}


# =====================================================================  Úřední desky (OFN)
def _desky_list(ctx):
    cache = ctx.get("desky_list")
    if cache and cache.get("at", "") >= str(today(-7)):
        return cache["urls"]
    query = ('PREFIX dct:<http://purl.org/dc/terms/> PREFIX dcat:<http://www.w3.org/ns/dcat#> '
             'SELECT DISTINCT ?t ?dl WHERE {?d a dcat:Dataset; dct:title ?t; dcat:distribution ?x. '
             '?x dct:conformsTo ?c; dcat:downloadURL ?dl. FILTER(CONTAINS(STR(?c),"desk"))}')
    raw = http("https://data.gov.cz/sparql", urllib.parse.urlencode({"query": query}).encode(),
               {"Accept": "text/csv", "Content-Type": "application/x-www-form-urlencoded"}, timeout=90)
    urls = [[r["t"], r["dl"]] for r in csv.DictReader(io.StringIO(raw)) if r.get("dl")]
    ctx.set("desky_list", {"at": str(today()), "urls": urls})
    return urls


def feed_desky(ctx):
    since = str(today(-2))
    for title, url in _desky_list(ctx):
        try:
            # adresy obsahují diakritiku (…/úřední_deska/…) – urllib ji vyžaduje zakódovanou
            d = json.loads(http(urllib.parse.quote(url, safe=":/?&=#%+@,;~"), timeout=30))
        except Exception:
            continue
        def first(v):
            return v[0] if isinstance(v, list) and v else v

        def cs(v):
            v = first(v)
            return (v.get("cs") or next(iter(v.values()), "")) if isinstance(v, dict) else (v or "")

        info = d.get("informace") if isinstance(d, dict) else None
        for i in (info or [])[:2000]:
            try:
                if not isinstance(i, dict):
                    continue
                v = first(i.get("vyvěšení")) or {}
                vyv = str((v.get("datum_a_čas") or v.get("datum") or "") if isinstance(v, dict) else v)[:10]
                if not vyv or vyv < since:
                    continue
                nazev = cs(i.get("název"))
                doc = first(i.get("dokument"))
                iurl = i.get("url") or (doc.get("url") if isinstance(doc, dict) else "") or ""
                ag = first(i.get("agenda"))
                key = str(i.get("iri") or iurl or f"{url}#{nazev}")[:300]
                yield {"key": key, "title": nazev or "Oznámení", "date": vyv,
                       "subtitle": " · ".join(x for x in [title.replace("Úřední deska", "").strip(" -–:") or title,
                                                          str(i.get("spisová_značka") or ""),
                                                          cs(ag.get("název")) if isinstance(ag, dict) else ""] if x),
                       "url": iurl, "data": {"deska": title}}
            except Exception:
                continue
        time.sleep(0.4)


# =====================================================================  registr feedů a intervaly (hodiny)
SCHEDULE = [
    ("nove_firmy", feed_nove_firmy, 3), ("zanikle_firmy", feed_zanikle_firmy, 3), ("nove_zivnosti", feed_nove_zivnosti, 6),
    ("nove_insolvence", feed_nove_insolvence, 1), ("ov", feed_ov, 6), ("dluhopisy", feed_dluhopisy, 12),
    ("zakazky", feed_zakazky, 6), ("cnb_subjekty", feed_cnb_subjekty, 24), ("mpsv", feed_mpsv, 24), ("desky", feed_desky, 24),
]


def run_due(store, force=False, only=None):
    store.pending = getattr(store, "pending", {})
    res = {}
    for name, fn, hours in SCHEDULE:
        if only and name not in only:
            continue
        last = store.get(f"lastrun:{name}", 0)
        if not force and time.time() - last < hours * 3600:
            continue
        store.set(f"lastrun:{name}", time.time())
        res[name] = store.run(name, fn)
    return res
