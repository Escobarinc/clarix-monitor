#!/usr/bin/env python3
"""
CLARIX MONITOR – server pro monitorování subjektů.

Bez externích závislostí (jen standardní knihovna Pythonu 3.9+).
Spuštění:  python3 server.py            (port 5391, nebo PORT=xxxx)

Zdroje dat (veřejné, zdarma):
  - ARES (ekonomické subjekty, obchodní rejstřík)      https://ares.gov.cz
  - ISIR – veřejná webová služba insolvenčního rejstříku https://isir.justice.cz
  - Registr plátců DPH (nespolehlivý plátce, účty)     https://adisrws.mfcr.cz

E-mailová upozornění: nastavte proměnné prostředí
  SMTP_HOST, SMTP_PORT (587), SMTP_USER, SMTP_PASS, SMTP_FROM
Bez nich se upozornění ukládají jen do aplikace.

Denní kontrola: CHECK_HOUR (výchozí 6) – každý den v tuto hodinu.
"""
import csv, datetime as dt, hashlib, hmac, html, io, json, os, re, secrets, smtplib, sqlite3
import threading, time, traceback, urllib.error, urllib.parse, urllib.request, zipfile
from email.message import EmailMessage
from http import cookies
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from xml.etree import ElementTree as ET

import auctions as AUC
import registry as REG
import feeds as FEED
from concurrent.futures import ThreadPoolExecutor
try:
    from auction_sources import SOURCES as AUCTION_SOURCES
except ImportError:
    AUCTION_SOURCES = {}

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
os.makedirs(DATA, exist_ok=True)
DB_PATH = os.path.join(DATA, "monitor.db")
PORT = int(os.environ.get("PORT", "5391"))
CHECK_HOUR = int(os.environ.get("CHECK_HOUR", "6"))
AUCTION_EVERY_H = float(os.environ.get("AUCTION_EVERY_H", "6"))
UA = "ClarixMonitor/1.0"

ARES = "https://ares.gov.cz/ekonomicke-subjekty-v-be/rest"
ISIR_URL = "https://isir.justice.cz:8443/isir_cuzk_ws/IsirWsCuzkService"
DPH_URL = "https://adisrws.mfcr.cz/dpr/axis2/services/rozhraniCRPDPH.rozhraniCRPDPHSOAP"

STAV_LABEL = {
    "NEVYRIZENA": "Návrh podán – nevyřízeno", "MORATORIUM": "Moratorium", "UPADEK": "Úpadek",
    "KONKURS": "Konkurs", "ODDLUZENI": "Oddlužení", "REORGANIZ": "Reorganizace",
    "VYRIZENA": "Vyřízeno", "PRAVOMOCNA": "Pravomocně skončeno", "ODSKRTNUTA": "Ukončeno (odškrtnuto)",
    "ZRUSENO VS": "Zrušeno vrchním soudem", "POSTOUPENA": "Postoupeno", "MYLNY ZAP.": "Mylný zápis",
    "OBZIVLA": "Obživlé řízení", "K-PO ZRUS": "Konkurs po zrušení", "ZRUŠENO VS": "Zrušeno vrchním soudem",
}
ACTIVE = {"NEVYRIZENA", "MORATORIUM", "UPADEK", "KONKURS", "ODDLUZENI", "REORGANIZ", "OBZIVLA", "K-PO ZRUS"}

# ---------------------------------------------------------------- databáze
_lock = threading.RLock()
_db = sqlite3.connect(DB_PATH, check_same_thread=False)
_db.row_factory = sqlite3.Row
_db.executescript("""
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, pw TEXT NOT NULL,
  name TEXT, notify TEXT DEFAULT '', created TEXT);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER, created TEXT);
CREATE TABLE IF NOT EXISTS subjects(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, kind TEXT NOT NULL,
  ico TEXT, dic TEXT, name TEXT, first TEXT, birth TEXT, note TEXT DEFAULT '', status TEXT DEFAULT 'SLEDOVANO',
  snapshot TEXT DEFAULT '{}', last_check TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, user_id INTEGER, subject_id INTEGER, kind TEXT,
  title TEXT, detail TEXT, url TEXT, created TEXT, seen INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_sub_user ON subjects(user_id);
CREATE INDEX IF NOT EXISTS ix_ev_user ON events(user_id, created);
""")
_db.commit()

def q(sql, args=(), one=False):
    with _lock:
        cur = _db.execute(sql, args)
        rows = cur.fetchall()
        _db.commit()
        return (rows[0] if rows else None) if one else rows

def now():
    return dt.datetime.now().replace(microsecond=0).isoformat(sep=" ")

# ---------------------------------------------------------------- hesla
def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200_000).hex()
    return f"{salt}${h}"

def check_pw(pw, stored):
    salt, _ = stored.split("$", 1)
    return hmac.compare_digest(hash_pw(pw, salt), stored)

# ---------------------------------------------------------------- HTTP klient
def http(url, data=None, headers=None, timeout=25):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

def strip_ns(root):
    for el in root.iter():
        if "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root

# ---------------------------------------------------------------- ARES
def _addr(s):
    return (s or {}).get("textovaAdresa", "")

def ares_basic(ico):
    try:
        d = json.loads(http(f"{ARES}/ekonomicke-subjekty/{ico}"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    return {
        "ico": d.get("ico"), "name": d.get("obchodniJmeno"), "address": _addr(d.get("sidlo")),
        "dic": d.get("dic"), "legalForm": d.get("pravniForma"), "founded": d.get("datumVzniku"),
        "dissolved": d.get("datumZaniku"), "updated": d.get("datumAktualizace"),
        "registers": d.get("seznamRegistraci", {}),
    }

def ares_search(text, limit=10):
    body = json.dumps({"obchodniJmeno": text, "pocet": limit, "start": 0}).encode()
    d = json.loads(http(f"{ARES}/ekonomicke-subjekty/vyhledat", body, {"Content-Type": "application/json"}))
    return [{"ico": s.get("ico"), "name": s.get("obchodniJmeno"), "address": _addr(s.get("sidlo")),
             "dic": s.get("dic"), "dissolved": s.get("datumZaniku")} for s in d.get("ekonomickeSubjekty", [])]

def ares_vr(ico):
    """Obchodní rejstřík: stav, kapitál, aktuální statutáři a společníci."""
    try:
        d = json.loads(http(f"{ARES}/ekonomicke-subjekty-vr/{ico}"))
    except urllib.error.HTTPError:
        return None
    z = next((x for x in d.get("zaznamy", []) if x.get("primarniZaznam")), (d.get("zaznamy") or [None])[0])
    if not z:
        return None

    def person(m):
        fo, po = m.get("fyzickaOsoba"), m.get("pravnickaOsoba")
        if fo:
            return " ".join(x for x in [fo.get("titulPredJmenem"), fo.get("jmeno", "").title(),
                                         fo.get("prijmeni", "").title()] if x)
        if po:
            return po.get("obchodniJmeno", "")
        return ""

    def active(groups):
        out = []
        for g in groups or []:
            for m in g.get("clenoveOrganu", []) or g.get("spolecnici", []) or []:
                if m.get("datumVymazu"):
                    continue
                role = ((m.get("clenstvi") or {}).get("funkce") or {}).get("nazev") or m.get("nazevAngazma", "")
                nm = person(m) or person(m.get("osoba", {}) or {})
                if nm:
                    out.append({"name": nm, "role": role, "since": m.get("datumZapisu")})
        return out

    cap = next((k for k in z.get("zakladniKapital", []) if not k.get("datumVymazu")), None)
    return {
        "fileNo": next((f"{s.get('oddil')} {s.get('vlozka')}, {s.get('soud')}" for s in z.get("spisovaZnacka", [])
                        if not s.get("datumVymazu")), ""),
        "state": z.get("stavSubjektu"),
        # ARES posílá "113277000;00" (koruny;haléře)
        "capital": (lambda v: float(v.replace(";", ".")) if v else None)(((cap or {}).get("vklad") or {}).get("hodnota")),
        "currency": "EUR" if ((cap or {}).get("vklad") or {}).get("typObnos") == "EURA" else "Kč",
        "statutory": active(z.get("statutarniOrgany")),
        "partners": active(z.get("spolecnici")),
        "registered": z.get("datumZapisu"),
    }

# ---------------------------------------------------------------- DPH
def dph_status(dic):
    dic = re.sub(r"^CZ", "", (dic or "").upper())
    if not dic:
        return None
    env = (f'<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" '
           f'xmlns:roz="http://adis.mfcr.cz/rozhraniCRPDPH/"><soapenv:Body><roz:StatusNespolehlivyPlatceRequest>'
           f'<roz:dic>{html.escape(dic)}</roz:dic></roz:StatusNespolehlivyPlatceRequest></soapenv:Body></soapenv:Envelope>')
    root = strip_ns(ET.fromstring(http(DPH_URL, env.encode(), {"Content-Type": "text/xml; charset=utf-8"})))
    st = root.find(".//statusPlatceDPH")
    if st is None:
        return None
    accounts = []
    for u in st.findall(".//ucet"):
        s = u.find("standardniUcet")
        if s is not None:
            pre = s.get("predcisli")
            accounts.append(f"{pre + '-' if pre else ''}{s.get('cislo')}/{s.get('kodBanky')}")
        n = u.find("nestandardniUcet")
        if n is not None:
            accounts.append(n.get("cislo"))
    return {"dic": "CZ" + dic, "unreliable": st.get("nespolehlivyPlatce"), "since": st.get("datumZverejneniNespolehlivosti"),
            "office": st.get("cisloFu"), "accounts": accounts}

# ---------------------------------------------------------------- ISIR
def mask_rc(rc):
    return (rc[:6] + "/****") if rc and len(rc) >= 6 else ""

def isir(ic=None, name=None, first=None, birth=None, limit=50):
    f = []
    if ic:
        f.append(f"<ic>{html.escape(ic)}</ic>")
    if name:
        f.append(f"<nazevOsoby>{html.escape(name)}</nazevOsoby>")
    if first:
        f.append(f"<jmeno>{html.escape(first)}</jmeno>")
    if birth:
        f.append(f"<datumNarozeni>{html.escape(birth)}</datumNarozeni>")
    if not f:
        return []
    f.append(f"<maxPocetVysledku>{limit}</maxPocetVysledku>")
    if name and not ic:
        f.append("<vyhledatPresnouShoduJmen>T</vyhledatPresnouShoduJmen>")
    env = ('<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:typ="http://isirws.cca.cz/types/">'
           '<soapenv:Body><typ:getIsirWsCuzkDataRequest>' + "".join(f) +
           '</typ:getIsirWsCuzkDataRequest></soapenv:Body></soapenv:Envelope>')
    root = strip_ns(ET.fromstring(http(ISIR_URL, env.encode(), {"Content-Type": "text/xml; charset=utf-8"}, timeout=40)))
    stav = root.find(".//stav")
    if stav is not None and stav.findtext("kodChyby") and stav.findtext("kodChyby") not in ("", "WS2"):
        # WS2 = nic nenalezeno
        raise RuntimeError(f"ISIR: {stav.findtext('textChyby') or stav.findtext('kodChyby')}")
    out = {}
    for d in root.findall(".//data"):
        g = lambda k: (d.findtext(k) or "").strip()
        key = f"INS {g('bcVec')}/{g('rocnik')}"
        st = g("druhStavKonkursu")
        out[key] = {
            "spis": key, "senat": g("cisloSenatu"), "court": g("nazevOrganizace"),
            "name": " ".join(x for x in [g("titulPred"), g("jmeno"), g("nazevOsoby"), g("titulZa")] if x),
            "ico": g("ic"), "rc": mask_rc(g("rc")), "birth": g("datumNarozeni").rstrip("Z"),
            "address": ", ".join(x for x in [g("ulice") + (" " + g("cisloPopisne") if g("cisloPopisne") else ""),
                                              g("mesto"), g("psc")] if x.strip()),
            "state": st, "stateLabel": STAV_LABEL.get(st, st.title() if st else "—"), "active": st in ACTIVE,
            "url": g("urlDetailRizeni"), "start": g("datumPmZahajeniUpadku").rstrip("Z"),
            "end": g("datumPmUkonceniUpadku").rstrip("Z"), "coDebtor": g("dalsiDluznikVRizeni") == "T",
        }
    return sorted(out.values(), key=lambda x: (not x["active"], x["spis"]), reverse=False)

# ---------------------------------------------------------------- hlídání
def overall_status(procs):
    if not procs:
        return "SLEDOVANO"
    if any(p["active"] for p in procs):
        st = next(p["state"] for p in procs if p["active"])
        return "PRED_SCHVALENIM" if st in ("NEVYRIZENA", "MORATORIUM") else "SCHVALENO" if st in ("ODDLUZENI", "KONKURS", "REORGANIZ", "UPADEK") else "V_RIZENI"
    return "UKONCENO"

def check_subject(s, quiet=False):
    """Zkontroluje jeden subjekt, porovná se snímkem a vytvoří události. Vrací počet nových událostí."""
    s = dict(s)
    snap = json.loads(s["snapshot"] or "{}")
    new = {"isir": {}, "dph": None, "dissolved": None}
    events = []
    if s["kind"] == "po":
        procs = isir(ic=s["ico"])
    else:
        procs = isir(name=s["name"], first=s["first"] or None, birth=s["birth"] or None)
    for p in procs:
        new["isir"][p["spis"]] = p["state"]
    old_isir = snap.get("isir", {})
    first_run = not snap
    for p in procs:
        prev = old_isir.get(p["spis"])
        if prev is None:
            events.append(("isir_new", f"{s['name']} – nové insolvenční řízení {p['spis']}",
                           f"{p['court']} · stav: {p['stateLabel']}", p["url"]))
        elif prev != p["state"]:
            events.append(("isir_change", f"{s['name']} – změna stavu řízení {p['spis']}",
                           f"{STAV_LABEL.get(prev, prev)} → {p['stateLabel']}", p["url"]))
    if s["kind"] == "po":
        try:
            b = ares_basic(s["ico"]) or {}
            new["dissolved"] = b.get("dissolved")
            if b.get("dissolved") and not snap.get("dissolved") and not first_run:
                events.append(("ares", f"{s['name']} – subjekt zanikl", f"Datum zániku: {b['dissolved']}", ""))
            dic = s["dic"] or b.get("dic")
            if dic:
                d = dph_status(dic)
                new["dph"] = d and d["unreliable"]
                if d and d["unreliable"] == "ANO" and snap.get("dph") != "ANO":
                    events.append(("dph", f"{s['name']} – nespolehlivý plátce DPH",
                                   f"Zveřejněno: {d.get('since') or 'dnes'}", ""))
                if dic != s["dic"]:
                    q("UPDATE subjects SET dic=? WHERE id=?", (dic, s["id"]))
        except Exception:
            traceback.print_exc()
    status = overall_status(procs)
    q("UPDATE subjects SET snapshot=?, status=?, last_check=? WHERE id=?", (json.dumps(new), status, now(), s["id"]))
    for kind, title, detail, url in events:
        if first_run and kind == "isir_new" and not any(p["active"] for p in procs if p["spis"] in title):
            # při prvním přidání hlásíme jen běžící řízení, historická jen zapíšeme
            kind = "isir_history"
        q("INSERT INTO events(user_id,subject_id,kind,title,detail,url,created) VALUES(?,?,?,?,?,?,?)",
          (s["user_id"], s["id"], kind, title, detail, url, now()))
    real = [e for e in events if e[0] != "isir_history"]
    if real and not quiet:
        notify(s["user_id"], real)
    return len(real)

def check_user(uid):
    total, errors = 0, 0
    for s in q("SELECT * FROM subjects WHERE user_id=?", (uid,)):
        try:
            total += check_subject(s)
        except Exception:
            errors += 1
            traceback.print_exc()
        time.sleep(0.3)  # šetrně k veřejným službám
    return total, errors

def notify(uid, events):
    u = q("SELECT * FROM users WHERE id=?", (uid,), one=True)
    host = os.environ.get("SMTP_HOST")
    if not u or not host:
        return
    to = [x.strip() for x in (u["notify"] or u["email"]).replace(";", ",").split(",") if x.strip()]
    msg = EmailMessage()
    msg["Subject"] = f"CLARIX MONITOR: {len(events)} nová upozornění"
    msg["From"] = os.environ.get("SMTP_FROM", os.environ.get("SMTP_USER", "monitor@localhost"))
    msg["To"] = ", ".join(to)
    msg.set_content("\n\n".join(f"{t}\n{d}\n{u_ or ''}" for _, t, d, u_ in events))
    try:
        with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", "587")), timeout=30) as m:
            m.starttls()
            if os.environ.get("SMTP_USER"):
                m.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASS", ""))
            m.send_message(msg)
    except Exception:
        traceback.print_exc()

def add_event(uid, sid, kind, title, detail, url):
    q("INSERT INTO events(user_id,subject_id,kind,title,detail,url,created) VALUES(?,?,?,?,?,?,?)",
      (uid, sid, kind, title, detail, url, now()))

STORE = AUC.AuctionStore(q, now, add_event, notify)
FEEDS = FEED.FeedStore(q, now, add_event, notify)

def feeds_loop():
    time.sleep(20)
    while True:
        try:
            r = FEED.run_due(FEEDS)
            if r:
                print("Novinky:", r)
        except Exception:
            traceback.print_exc()
        time.sleep(300)

def auction_loop():
    time.sleep(5)
    last = 0
    if q("SELECT COUNT(*) c FROM auctions", one=True)["c"]:
        r = q("SELECT MAX(finished) f FROM auction_runs", one=True)
        try:
            last = dt.datetime.fromisoformat(r["f"]).timestamp() if r and r["f"] else 0
        except ValueError:
            last = 0
    while True:
        if AUCTION_SOURCES and time.time() - last >= AUCTION_EVERY_H * 3600:
            last = time.time()
            print("Stahuji dražby…", STORE.run(AUCTION_SOURCES))
        time.sleep(60)

def scheduler():
    last = None
    while True:
        n = dt.datetime.now()
        if n.hour == CHECK_HOUR and last != n.date():
            last = n.date()
            for u in q("SELECT id FROM users"):
                check_user(u["id"])
        time.sleep(60)

# ---------------------------------------------------------------- import / export
def read_table(name, raw):
    """Vrátí seznam řádků (dict) z CSV nebo XLSX."""
    if name.lower().endswith(".xlsx") or raw[:2] == b"PK":
        z = zipfile.ZipFile(io.BytesIO(raw))
        ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns):
                shared.append("".join(t.text or "" for t in si.iter("{%s}t" % ns["m"])))
        sheet = sorted(n for n in z.namelist() if n.startswith("xl/worksheets/sheet"))[0]
        rows = []
        for r in ET.fromstring(z.read(sheet)).iter("{%s}row" % ns["m"]):
            vals = {}
            for c in r.findall("m:c", ns):
                col = re.sub(r"\d", "", c.get("r", ""))
                v = c.find("m:v", ns)
                t = c.get("t")
                if t == "s" and v is not None:
                    val = shared[int(v.text)]
                elif t == "inlineStr":
                    val = "".join(x.text or "" for x in c.iter("{%s}t" % ns["m"]))
                else:
                    val = v.text if v is not None else ""
                vals[col] = val
            rows.append(vals)
        if not rows:
            return []
        cols = sorted(set().union(*rows), key=lambda c: (len(c), c))
        table = [[r.get(c, "") for c in cols] for r in rows]
    else:
        text = raw.decode("utf-8-sig", errors="replace")
        dialect = csv.Sniffer().sniff(text[:2000], delimiters=",;\t") if text.strip() else csv.excel
        table = list(csv.reader(io.StringIO(text), dialect))
    if not table:
        return []
    head = [re.sub(r"[^a-z]", "", h.lower().replace("č", "c").replace("í", "i").replace("é", "e")
                   .replace("á", "a").replace("ý", "y").replace("ř", "r").replace("š", "s").replace("ž", "z")) for h in table[0]]
    return [dict(zip(head, row)) for row in table[1:] if any(str(x).strip() for x in row)]

def norm_birth(v):
    v = str(v or "").strip()
    if re.fullmatch(r"\d+(\.0)?", v) and 20000 < float(v) < 60000:  # Excel číslo data
        return (dt.date(1899, 12, 30) + dt.timedelta(days=int(float(v)))).isoformat()
    m = re.fullmatch(r"(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})", v)
    if m:
        return f"{m[3]}-{int(m[2]):02d}-{int(m[1]):02d}"
    return v[:10]

def xlsx_bytes(header, rows):
    def cell(v):
        return f'<c t="inlineStr"><is><t xml:space="preserve">{html.escape(str(v if v is not None else ""))}</t></is></c>'
    sheet = ('<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
             + "".join("<row>" + "".join(cell(v) for v in r) + "</row>" for r in [header] + rows)
             + "</sheetData></worksheet>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
        z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml", '<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Subjekty" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()

STATUS_TXT = {"SLEDOVANO": "Sledováno", "PRED_SCHVALENIM": "Před schválením", "SCHVALENO": "Schváleno",
              "V_RIZENI": "V řízení", "UKONCENO": "Ukončené řízení"}

def sub_json(s):
    d = dict(s)
    d["snapshot"] = json.loads(d["snapshot"] or "{}")
    d["statusLabel"] = STATUS_TXT.get(d["status"], d["status"])
    return d

# ---------------------------------------------------------------- HTTP server
class H(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=ROOT, **kw)

    def log_message(self, fmt, *args):
        if "/api/" in (args[0] if args else ""):
            super().log_message(fmt, *args)

    # -- pomocné
    def send_json(self, obj, code=200, extra=None):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(b)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 20_000_000:
            raise ValueError("Soubor je příliš velký (max 20 MB).")
        return self.rfile.read(n) if n else b""

    def jbody(self):
        b = self.body()
        return json.loads(b) if b else {}

    def user(self):
        c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        tok = c.get("cm_session")
        if not tok:
            return None
        return q("SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=?", (tok.value,), one=True)

    def need_user(self):
        u = self.user()
        if not u:
            self.send_json({"error": "Přihlaste se prosím."}, 401)
        return u

    def session_cookie(self, uid):
        tok = secrets.token_urlsafe(32)
        q("INSERT INTO sessions VALUES(?,?,?)", (tok, uid, now()))
        return {"Set-Cookie": f"cm_session={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000"}

    # -- směrování
    def do_GET(self):
        if not self.path.startswith("/api/"):
            if self.path.startswith("/data/") or self.path.endswith((".py", ".db")):
                return self.send_error(404)
            return super().do_GET()
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def do_DELETE(self):
        self.route("DELETE")

    def do_PATCH(self):
        self.route("PATCH")

    def route(self, method):
        u = urllib.parse.urlparse(self.path)
        path, qs = u.path, {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        try:
            # ---------- veřejné (bez přihlášení)
            if method == "GET" and path == "/api/search":
                text = qs.get("q", "").strip()
                if re.fullmatch(r"\d{6,8}", text):
                    b = ares_basic(text.zfill(8))
                    return self.send_json({"results": [b] if b else []})
                if len(text) < 3:
                    return self.send_json({"results": []})
                return self.send_json({"results": ares_search(text)})
            if method == "GET" and path.startswith("/api/company/"):
                ico = path.rsplit("/", 1)[1].zfill(8)
                b = ares_basic(ico)
                if not b:
                    return self.send_json({"error": "Subjekt s tímto IČO v ARES není."}, 404)
                out = {"basic": b, "vr": None, "dph": None, "isir": [], "smlouvy": None, "dotace": None,
                       "datovka": [], "sbirkaListinUrl": REG.sbirka_listin_url(ico), "errors": []}
                jobs = {"vr": lambda: ares_vr(ico), "dph": lambda: dph_status(b.get("dic")),
                        "isir": lambda: isir(ic=ico), "smlouvy": lambda: REG.smlouvy(ico),
                        "dotace": lambda: REG.dotace(ico), "datovka": lambda: REG.datova_schranka(ico)}
                names = {"vr": "obchodní rejstřík", "dph": "registr DPH", "isir": "ISIR", "smlouvy": "registr smluv",
                         "dotace": "dotace", "datovka": "datové schránky"}
                with ThreadPoolExecutor(max_workers=6) as ex:
                    futs = {k: ex.submit(fn) for k, fn in jobs.items()}
                    for k, f in futs.items():
                        try:
                            out[k] = f.result(timeout=45)
                        except Exception as e:
                            out["errors"].append(f"{names[k]}: {e}")
                return self.send_json(out)
            if method == "GET" and path == "/api/auctions":
                f = dict(qs)
                return self.send_json(STORE.search(f, limit=min(int(qs.get("limit", 60)), 500), offset=int(qs.get("offset", 0))))
            if method == "GET" and path == "/api/auctions/stats":
                st = STORE.stats()
                st["runs"] = STORE.runs()
                st["sources"] = {k: v[0] for k, v in AUCTION_SOURCES.items()}
                st["busy"] = STORE.running.locked()
                return self.send_json(st)
            if method == "GET" and path == "/api/feeds":
                return self.send_json(FEEDS.search(qs, limit=min(int(qs.get("limit", 50)), 200), offset=int(qs.get("offset", 0))))
            if method == "GET" and path == "/api/feeds/stats":
                return self.send_json(FEEDS.stats())
            if method == "GET" and path == "/api/person":
                if not qs.get("name"):
                    return self.send_json({"error": "Zadejte příjmení."}, 400)
                return self.send_json({"isir": isir(name=qs["name"], first=qs.get("first") or None,
                                                    birth=qs.get("birth") or None, limit=30)})
            if method == "POST" and path == "/api/register":
                d = self.jbody()
                email, pw = d.get("email", "").strip().lower(), d.get("password", "")
                if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(pw) < 8:
                    return self.send_json({"error": "Zadejte platný e‑mail a heslo alespoň 8 znaků."}, 400)
                if q("SELECT 1 FROM users WHERE email=?", (email,), one=True):
                    return self.send_json({"error": "Tento e‑mail už je registrován."}, 400)
                q("INSERT INTO users(email,pw,name,notify,created) VALUES(?,?,?,?,?)",
                  (email, hash_pw(pw), d.get("name", ""), email, now()))
                uid = q("SELECT id FROM users WHERE email=?", (email,), one=True)["id"]
                return self.send_json({"ok": True}, extra=self.session_cookie(uid))
            if method == "POST" and path == "/api/login":
                d = self.jbody()
                usr = q("SELECT * FROM users WHERE email=?", (d.get("email", "").strip().lower(),), one=True)
                if not usr or not check_pw(d.get("password", ""), usr["pw"]):
                    return self.send_json({"error": "Nesprávný e‑mail nebo heslo."}, 401)
                return self.send_json({"ok": True}, extra=self.session_cookie(usr["id"]))
            if method == "POST" and path == "/api/logout":
                c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
                if c.get("cm_session"):
                    q("DELETE FROM sessions WHERE token=?", (c["cm_session"].value,))
                return self.send_json({"ok": True}, extra={"Set-Cookie": "cm_session=; Path=/; Max-Age=0"})

            # ---------- vyžaduje přihlášení
            usr = self.need_user()
            if not usr:
                return
            uid = usr["id"]
            if method == "GET" and path == "/api/me":
                cnt = q("SELECT COUNT(*) c FROM subjects WHERE user_id=?", (uid,), one=True)["c"]
                unseen = q("SELECT COUNT(*) c FROM events WHERE user_id=? AND seen=0 AND kind!='isir_history'", (uid,), one=True)["c"]
                return self.send_json({"email": usr["email"], "name": usr["name"], "notify": usr["notify"],
                                       "subjects": cnt, "unseen": unseen, "smtp": bool(os.environ.get("SMTP_HOST")),
                                       "checkHour": CHECK_HOUR})
            if method == "PATCH" and path == "/api/me":
                d = self.jbody()
                q("UPDATE users SET notify=?, name=? WHERE id=?", (d.get("notify", usr["notify"]), d.get("name", usr["name"]), uid))
                return self.send_json({"ok": True})
            if method == "GET" and path == "/api/subjects":
                rows = q("SELECT * FROM subjects WHERE user_id=? ORDER BY CASE status WHEN 'PRED_SCHVALENIM' THEN 0 "
                         "WHEN 'SCHVALENO' THEN 1 WHEN 'V_RIZENI' THEN 2 ELSE 3 END, name", (uid,))
                return self.send_json({"subjects": [sub_json(r) for r in rows]})
            if method == "POST" and path == "/api/subjects":
                d = self.jbody()
                sid = self.add_subject(uid, d)
                s = q("SELECT * FROM subjects WHERE id=?", (sid,), one=True)
                try:
                    check_subject(s, quiet=True)
                except Exception as e:
                    print("check failed", e)
                return self.send_json({"subject": sub_json(q("SELECT * FROM subjects WHERE id=?", (sid,), one=True))})
            m = re.fullmatch(r"/api/subjects/(\d+)", path)
            if m:
                sid = int(m[1])
                s = q("SELECT * FROM subjects WHERE id=? AND user_id=?", (sid, uid), one=True)
                if not s:
                    return self.send_json({"error": "Subjekt nenalezen."}, 404)
                if method == "DELETE":
                    q("DELETE FROM subjects WHERE id=?", (sid,))
                    q("DELETE FROM events WHERE subject_id=?", (sid,))
                    return self.send_json({"ok": True})
                if method == "PATCH":
                    q("UPDATE subjects SET note=? WHERE id=?", (self.jbody().get("note", ""), sid))
                    return self.send_json({"ok": True})
                if method == "GET":
                    procs = isir(ic=s["ico"]) if s["kind"] == "po" else isir(name=s["name"], first=s["first"] or None, birth=s["birth"] or None)
                    evs = q("SELECT * FROM events WHERE subject_id=? ORDER BY id DESC LIMIT 50", (sid,))
                    return self.send_json({"subject": sub_json(s), "isir": procs, "events": [dict(e) for e in evs]})
            if method == "POST" and path == "/api/feeds/refresh":
                threading.Thread(target=FEED.run_due, args=(FEEDS,), kwargs={"force": True}, daemon=True).start()
                return self.send_json({"started": True})
            if method == "POST" and path == "/api/auctions/refresh":
                if STORE.running.locked():
                    return self.send_json({"busy": True})
                threading.Thread(target=STORE.run, args=(AUCTION_SOURCES,), daemon=True).start()
                return self.send_json({"started": True})
            if method == "GET" and path == "/api/auction-watches":
                rows = q("SELECT * FROM auction_watches WHERE user_id=? ORDER BY id DESC", (uid,))
                out = []
                for r in rows:
                    f = json.loads(r["filters"] or "{}")
                    out.append({**dict(r), "filters": f, "count": STORE.search({**f, "upcoming": "1"}, limit=0)["total"]})
                return self.send_json({"watches": out})
            if method == "POST" and path == "/api/auction-watches":
                d = self.jbody()
                f = {k: v for k, v in (d.get("filters") or {}).items() if k in ("q", "category", "atype", "kraj", "price_min", "price_max", "source") and v}
                if not f:
                    raise ValueError("Nastavte alespoň jeden filtr (kraj, typ, cena, hledaný text…).")
                q("INSERT INTO auction_watches(user_id,name,filters,created) VALUES(?,?,?,?)",
                  (uid, (d.get("name") or "Můj hlídač").strip()[:80], json.dumps(f, ensure_ascii=False), now()))
                return self.send_json({"ok": True})
            m2 = re.fullmatch(r"/api/auction-watches/(\d+)", path)
            if m2 and method == "DELETE":
                q("DELETE FROM auction_watches WHERE id=? AND user_id=?", (int(m2[1]), uid))
                return self.send_json({"ok": True})
            if method == "POST" and path == "/api/check":
                total, errors = check_user(uid)
                return self.send_json({"new": total, "errors": errors})
            if method == "GET" and path == "/api/events":
                rows = q("SELECT e.*, s.name sname FROM events e LEFT JOIN subjects s ON s.id=e.subject_id "
                         "WHERE e.user_id=? AND e.kind!='isir_history' ORDER BY e.id DESC LIMIT 200", (uid,))
                return self.send_json({"events": [dict(r) for r in rows]})
            if method == "POST" and path == "/api/events/seen":
                q("UPDATE events SET seen=1 WHERE user_id=?", (uid,))
                return self.send_json({"ok": True})
            if method == "POST" and path == "/api/import":
                rows = read_table(qs.get("name", "import.csv"), self.body())
                added, skipped, errs = 0, 0, []
                for i, r in enumerate(rows, start=2):
                    ico = re.sub(r"\D", "", str(r.get("ico") or r.get("ic") or ""))
                    try:
                        if ico:
                            self.add_subject(uid, {"kind": "po", "ico": ico, "note": r.get("poznamka", "")})
                        elif r.get("prijmeni"):
                            self.add_subject(uid, {"kind": "fo", "name": r.get("prijmeni"), "first": r.get("jmeno", ""),
                                                   "birth": norm_birth(r.get("datumnarozeni")), "note": r.get("poznamka", "")})
                        else:
                            skipped += 1
                            continue
                        added += 1
                    except ValueError as e:
                        skipped += 1
                        if len(errs) < 20:
                            errs.append(f"Řádek {i}: {e}")
                threading.Thread(target=check_user, args=(uid,), daemon=True).start()
                return self.send_json({"added": added, "skipped": skipped, "errors": errs})
            if method == "GET" and path == "/api/export":
                rows = q("SELECT * FROM subjects WHERE user_id=? ORDER BY name", (uid,))
                header = ["typ", "ico", "dic", "prijmeni_nebo_nazev", "jmeno", "datum_narozeni", "stav", "posledni_kontrola", "poznamka"]
                data = [["PO" if r["kind"] == "po" else "FO", r["ico"], r["dic"], r["name"], r["first"], r["birth"],
                         STATUS_TXT.get(r["status"], r["status"]), r["last_check"], r["note"]] for r in rows]
                if qs.get("format") == "xlsx":
                    b, ct, fn = xlsx_bytes(header, data), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "subjekty.xlsx"
                else:
                    sio = io.StringIO()
                    w = csv.writer(sio, delimiter=";")
                    w.writerow(header)
                    w.writerows(data)
                    b, ct, fn = ("﻿" + sio.getvalue()).encode("utf-8"), "text/csv; charset=utf-8", "subjekty.csv"
                self.send_response(200)
                self.send_header("Content-Type", ct)
                self.send_header("Content-Disposition", f'attachment; filename="{fn}"')
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
                return
            self.send_json({"error": "Neznámý požadavek."}, 404)
        except ValueError as e:
            self.send_json({"error": str(e)}, 400)
        except (urllib.error.URLError, TimeoutError) as e:
            self.send_json({"error": f"Státní služba právě neodpovídá, zkuste to prosím za chvíli. ({e})"}, 502)
        except Exception as e:
            traceback.print_exc()
            self.send_json({"error": f"Chyba: {e}"}, 500)

    def add_subject(self, uid, d):
        kind = d.get("kind")
        if kind == "po":
            ico = re.sub(r"\D", "", str(d.get("ico", ""))).zfill(8)
            if len(ico) != 8:
                raise ValueError("IČO musí mít 8 číslic.")
            if q("SELECT 1 FROM subjects WHERE user_id=? AND ico=?", (uid, ico), one=True):
                raise ValueError(f"IČO {ico} už hlídáte.")
            name = d.get("name")
            dic = d.get("dic")
            if not name:
                b = ares_basic(ico)
                if not b:
                    raise ValueError(f"IČO {ico} v ARES neexistuje.")
                name, dic = b["name"], b.get("dic")
            q("INSERT INTO subjects(user_id,kind,ico,dic,name,note,created) VALUES(?,?,?,?,?,?,?)",
              (uid, "po", ico, dic, name, d.get("note", ""), now()))
        elif kind == "fo":
            name = (d.get("name") or "").strip()
            if not name:
                raise ValueError("Zadejte příjmení.")
            birth = norm_birth(d.get("birth"))
            q("INSERT INTO subjects(user_id,kind,name,first,birth,note,created) VALUES(?,?,?,?,?,?,?)",
              (uid, "fo", name, (d.get("first") or "").strip(), birth, d.get("note", ""), now()))
        else:
            raise ValueError("Neznámý typ subjektu.")
        return q("SELECT MAX(id) m FROM subjects WHERE user_id=?", (uid,), one=True)["m"]


if __name__ == "__main__":
    threading.Thread(target=scheduler, daemon=True).start()
    threading.Thread(target=auction_loop, daemon=True).start()
    threading.Thread(target=feeds_loop, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), H)
    print(f"CLARIX MONITOR běží na http://localhost:{PORT}  (denní kontrola v {CHECK_HOUR}:00)")
    srv.serve_forever()
