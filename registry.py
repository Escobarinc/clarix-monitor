"""
CLARIX MONITOR – doplňkové veřejné zdroje k prověrce firmy.

  - Registr smluv (smlouvy.gov.cz)          – smlouvy, kde je firma smluvní stranou
  - Dotace (Hlídač státu, veřejné hledání) – přijaté dotace (CEDR/DotInfo už neexistují)
  - Datová schránka (datovka.gov.cz)        – ID a typ schránky
  - Sbírka listin (or.justice.cz)          – jen odkaz: robots.txt justice.cz automatické
                                             stahování /ias/ zakazuje, proto ho respektujeme
"""
import html, re, urllib.parse, urllib.request

UA = "Mozilla/5.0 (compatible; ClarixMonitor/1.0)"


def get(url, headers=None, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


def text(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def num(s):
    d = re.sub(r"[^\d]", "", s or "")
    return int(d) if d else None


# ------------------------------------------------------------- sbírka listin
def sbirka_listin_url(ico):
    return f"https://or.justice.cz/ias/ui/rejstrik-$firma?ico={ico}"


# ------------------------------------------------------------- registr smluv
def smlouvy(ico, pages=2):
    base = "https://smlouvy.gov.cz/vyhledavani"
    params = {"party_idnum": ico, "search_type": "0", "search": "Vyhledat", "do": "detailedSearchForm-submit"}
    page = get(base + "?" + urllib.parse.urlencode(params), {"Cookie": "_nss=1"})
    m = re.search(r"Počet nalez\S*\s+z\S+\s+(\d[\d\s]*)", page)
    total = num(m[1]) if m else 0
    items = []
    for p in range(pages):
        if p:
            if len(items) >= total:
                break
            page = get(base + "?" + urllib.parse.urlencode({"searchResultList-offset": p * 10,
                       "do": "searchResultList-setOffset", "party_idnum": ico, "search_type": "0"}), {"Cookie": "_nss=1"})
        body = re.search(r'<tbody class="list">(.*?)</tbody>', page, re.S)
        if not body:
            break
        for row in re.findall(r"<tr.*?</tr>", body[1], re.S):
            cells = {k: text(v) for k, v in re.findall(r'<td class="(\d)">\s*(.*?)\s*</td>', row, re.S)}
            link = re.search(r'href="(/smlouva/\d+)', row)
            if not cells:
                continue
            items.append({"publisher": cells.get("1"), "subject": cells.get("2"), "published": cells.get("4"),
                          "value": cells.get("5"), "parties": cells.get("6"),
                          "url": "https://smlouvy.gov.cz" + link[1] if link else ""})
    return {"total": total, "items": items,
            "searchUrl": "https://smlouvy.gov.cz/vyhledavani?" + urllib.parse.urlencode(params)}


# ------------------------------------------------------------- dotace
def dotace(ico):
    url = f"https://www.hlidacstatu.cz/dotace/hledat?Q=ico:{ico}"
    page = get(url)
    m = re.search(r"Nalezené dotace\s*<small>\s*(\d[\d\s]*)", page)
    total = num(m[1]) if m else 0
    m2 = re.search(r'V celkové hodnotě\s*<span title="([^"]+)"', page)
    items = []
    for row in re.findall(r"<tr[^>]*>.*?</tr>", page, re.S):
        if "/Dotace/Detail/" not in row:
            continue
        det = re.search(r'href="(/Dotace/Detail/[^"]+)"', row)
        prov = re.search(r'data-label="Poskytovatel"[^>]*>(.*?)</td>', row, re.S)
        title = re.search(r'class="hs-full hs-title"[^>]*>(.*?)</td>', row, re.S)
        year = re.search(r'data-label="Rok podpisu"[^>]*>\s*(\d{4})', row)
        amount = re.search(r'data-label="Výše dotace"[^>]*>\s*<span title="([^"]+)"', row)
        items.append({"provider": text(prov[1]) if prov else "", "title": text(title[1]) if title else "",
                      "year": year[1] if year else "", "amount": num(amount[1]) if amount else None,
                      "url": "https://www.hlidacstatu.cz" + html.unescape(det[1]) if det else ""})
    # název projektu bývá v následujícím řádku tabulky
    titles = [text(t) for t in re.findall(r'<td[^>]*class="hs-full hs-title"[^>]*>(.*?)</td>', page, re.S)]
    for i, t in enumerate(titles[:len(items)]):
        if not items[i]["title"]:
            items[i]["title"] = t
    return {"total": total, "sum": num(m2[1]) if m2 else None, "items": items[:30], "searchUrl": url,
            "source": "Hlídač státu (data z IS ReD / CEDR)"}


# ------------------------------------------------------------- datová schránka
def datova_schranka(ico):
    url = ("https://www.datovka.gov.cz/sds/searchList?extendedSearch=yes&searchCriterion=ovm_ico_of_subject&searchValue="
           + urllib.parse.quote(ico))
    page = get(url)
    out = []
    for block in re.split(r'recipient-list__row', page)[1:]:
        dbid = re.search(r"detail\?dbid=(\w{7})", block)
        name = re.search(r'class="overme" title="([^"]+)"', block)
        typ = re.search(r'background: #CBCBCB;[^>]*>([^<]+)</span>', block)
        if dbid:
            out.append({"id": dbid[1], "name": html.unescape(name[1]) if name else "",
                        "type": typ[1].strip() if typ else "", "pdz": "cash_yellow.svg" in block,
                        "url": f"https://www.datovka.gov.cz/sds/detail?dbid={dbid[1]}"})
    return out
