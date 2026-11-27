# Zadání: modul „Monitor“ – stahování veřejných dat z ČR do CRM

Naprogramuj do našeho CRM modul, který **automaticky a zdarma stahuje veřejná data z českých státních rejstříků
a veřejných zdrojů**, ukládá je do databáze, zobrazuje je v přehledných kategoriích a **hlídá vybrané firmy
a osoby** (upozornění v CRM a e‑mailem). Všechny zdroje níže jsou **bez registrace, bez API klíčů a tokenů**,
ověřené v listopadu 2026. Stahování musí běžet na pozadí nonstop (plánovač), ne jen při návštěvě stránky.

Obecná pravidla:
- Buď šetrný: max. ~1 požadavek za sekundu na jeden zdroj, normální User-Agent (např. `Mozilla/5.0 (compatible; MujCRM/1.0)`).
- **Respektuj robots.txt** – zdroje, které stahování zakazují, nepoužívej (seznam níže).
- Každý zdroj zpracuj samostatně a odolně: chyba jednoho zdroje nesmí zastavit ostatní. Ukládej si stav běhu
  (začátek, konec, staženo, nových, chyba) a zobraz ho v administraci.
- Ukládej **jen nové položky** (deduplikace podle klíče), u každé položky čas prvního zachycení (`first_seen`).
- Rodná čísla nikdy nezobrazuj celá (jen `850101/****`). Data obsahují jména fyzických osob → GDPR.
- Časové pásmo Europe/Prague. Některé zdroje vrací UTC (uvedeno u zdroje).

---

## A. Prověrka firmy podle IČO (na vyžádání, souběžně ze všech zdrojů)

1. **ARES – základní údaje**
   `GET https://ares.gov.cz/ekonomicke-subjekty-v-be/rest/ekonomicke-subjekty/{ICO}` → JSON: `obchodniJmeno`,
   `sidlo.textovaAdresa`, `dic`, `pravniForma`, `datumVzniku`, `datumZaniku`, `datumAktualizace`. 404 = neexistuje.
   Hledání podle názvu: `POST .../ekonomicke-subjekty/vyhledat` body `{"obchodniJmeno":"text","pocet":10,"start":0}`.
   Hromadně podle IČO: stejný endpoint s `{"ico":[...max 100...],"pocet":100}`.
2. **Obchodní rejstřík (ARES VR)** – `GET .../ekonomicke-subjekty-vr/{ICO}` → `zaznamy[]` (vezmi `primarniZaznam`):
   `statutarniOrgany[].clenoveOrganu[]` (bez `datumVymazu` = aktuální; `fyzickaOsoba{jmeno,prijmeni,titulPredJmenem}`,
   `clenstvi.funkce.nazev`), `spolecnici`, `zakladniKapital[].vklad.hodnota` (formát `"113277000;00"` = koruny;haléře,
   `typObnos` KORUNY/EURA), `spisovaZnacka[]{oddil,vlozka,soud}`, `stavSubjektu`.
3. **Insolvenční rejstřík (ISIR) – vyhledání** – SOAP `POST https://isir.justice.cz:8443/isir_cuzk_ws/IsirWsCuzkService`,
   `Content-Type: text/xml`, namespace `http://isirws.cca.cz/types/`, element `getIsirWsCuzkDataRequest` s poli
   `ic` | `nazevOsoby` + `jmeno` + `datumNarozeni` (YYYY-MM-DD) | `druhVec`=INS + `bcVec` + `rocnik` (podle spisové značky),
   `maxPocetVysledku`, `vyhledatPresnouShoduJmen`=T. Odpověď `data[]`: `bcVec`, `rocnik` (spis = „INS {bcVec}/{rocnik}“),
   `nazevOrganizace` (soud), `jmeno`, `nazevOsoby`, `ic`, `rc`, `datumNarozeni`, adresa, `druhStavKonkursu`, `urlDetailRizeni`.
   Kód chyby `WS2` = nic nenalezeno. Aktivní stavy: NEVYRIZENA, MORATORIUM, UPADEK, KONKURS, ODDLUZENI, REORGANIZ, OBZIVLA;
   ukončené mj. VYRIZENA, PRAVOMOCNA, ODSKRTNUTA, ZRUSENO VS.
4. **Registr plátců DPH** – SOAP `POST https://adisrws.mfcr.cz/dpr/axis2/services/rozhraniCRPDPH.rozhraniCRPDPHSOAP`,
   ns `http://adis.mfcr.cz/rozhraniCRPDPH/`, `StatusNespolehlivyPlatceRequest` s `dic` (bez „CZ“) →
   `statusPlatceDPH@nespolehlivyPlatce` (ANO/NE), `@cisloFu`, `zverejneneUcty/ucet/standardniUcet@predcisli,@cislo,@kodBanky`.
5. **Registr smluv** – HTML `GET https://smlouvy.gov.cz/vyhledavani?party_idnum={ICO}&search_type=0&search=Vyhledat&do=detailedSearchForm-submit`
   s hlavičkou `Cookie: _nss=1`. Počet: text „Počet nalezných záznámů N“. Řádky v `<tbody class="list">`, buňky
   `<td class="1..6">` = publikující strana, předmět, verze, datum, hodnota, smluvní strany; odkaz `href="/smlouva/{id}"`.
   Stránkování po 10: `?searchResultList-offset=10&do=searchResultList-setOffset&party_idnum={ICO}&search_type=0`.
   Strukturovaná data smlouvy: `https://smlouvy.gov.cz/smlouva/{id}/xml/registr_smluv_smlouva_{id}.xml`.
6. **Dotace** – CEDR i DotInfo už neexistují; oficiální IS ReD zakazuje roboty. Použij veřejné vyhledávání Hlídače státu
   (cesta je povolená): `GET https://www.hlidacstatu.cz/dotace/hledat?Q=ico:{ICO}` → počet za „Nalezené dotace <small>N“,
   součet `V celkové hodnotě <span title="…Kč">`; řádky: `href="/Dotace/Detail/…"`, `data-label="Poskytovatel"`,
   `class="hs-full hs-title"` (název projektu), `data-label="Rok podpisu"`, `data-label="Výše dotace"><span title="…">`.
   Uveď zdroj „Hlídač státu“ a před komerčním použitím ověř jejich licenci.
7. **Datová schránka** – `GET https://www.datovka.gov.cz/sds/searchList?extendedSearch=yes&searchCriterion=ovm_ico_of_subject&searchValue={ICO}`
   → bloky `recipient-list__row`: `detail?dbid=(\w{7})` (ID schránky), `class="overme" title="…"` (název),
   typ v `<span … background: #CBCBCB;…>Právnická osoba|OVM…</span>`, `cash_yellow.svg` = přijímá PDZ.
8. **Sbírka listin** – **nestahovat** (or.justice.cz má v robots.txt `Disallow: /ias/`). Jen odkaz:
   `https://or.justice.cz/ias/ui/rejstrik-$firma?ico={ICO}`.

**Prověrka osoby:** ISIR podle příjmení + jména + data narození (bod A3).

---

## B. Hlídání subjektů (firmy podle IČO, osoby podle jména a data narození)

- Uživatel si přidá subjekt ručně, z prověrky, nebo **hromadným importem XLSX/CSV** (sloupce `ico` nebo
  `prijmeni`, `jmeno`, `datum_narozeni`, `poznamka`); export do XLSX/CSV. Poznámky, týmové účty, více příjemců e‑mailů.
- **Denně (např. 6:00)** pro každý subjekt: ISIR (A3) → porovnej se snímkem minulé kontroly (spis → stav).
  Události: nové řízení, změna stavu řízení. U firem navíc: zánik v ARES (`datumZaniku`), zápis mezi nespolehlivé plátce DPH.
  Při prvním přidání ulož snímek a upozorňuj jen na běžící řízení, ne na historická.
- Stav subjektu pro přehled: Sledováno / Před schválením (NEVYRIZENA, MORATORIUM) / V insolvenci / Ukončené řízení.
- **Průběžně (každou hodinu)**: z feedu ISIR událostí (C2) hlásit každou novou událost ve spisech, které u hlídaného
  subjektu známe, a výskyt IČO hlídané firmy v nových položkách všech feedů (C), u úředních desek podle názvu firmy.

---

## C. Novinky – denní přehledy (plánovač, interval v závorce)

1. **Nové firmy, nové a.s., vymazané firmy (3 h)** – ARES notifikační dávky:
   seznam `POST https://ares.gov.cz/ekonomicke-subjekty-v-be/rest/ekonomicke-subjekty-notifikace/vyhledat` body
   `{"datovyZdroj":"vr"}` → `notifikacniDavky[]{cisloDavky,datumUvolneniDavky,pocetZmen}`; dávka
   `GET .../ekonomicke-subjekty-notifikace/datovy-zdroj/vr/cislo-davky/{N}` → `seznamNotifikaci[]{typZmeny:INS|UPD|DEL, icoId}`.
   Pamatuj si poslední zpracovanou dávku (při prvním běhu jen poslední 1–2). INS doplň hromadně přes ARES vyhledat
   (100 IČO najednou) a ber jen `datumVzniku` za posledních ~45 dní (jinak jde o přezápis). `pravniForma` 121 = a.s.,
   112 = s.r.o., 706 = spolek… DEL = vymazané (název už ARES nevrací; z `GET .../ekonomicke-subjekty-ros/{ICO}` vezmi
   `pravniFormaRos.hodnota`, `datumVzniku`, `datumZaniku`). Dávky nechodí o víkendech, občas dvě za den.
2. **Nové živnosti (6 h)** – stejné dávky s `{"datovyZdroj":"rzp"}`, INS, doplnit přes ARES.
3. **Nové insolvence v celé ČR (1 h)** – SOAP `POST https://isir.justice.cz:8443/isir_public_ws/IsirWsPublicService`,
   ns `http://isirpublicws.cca.cz/types/`, prázdný SOAPAction. Poslední ID: `getIsirWsPublicPosledniIdDataRequest` →
   `cisloPosledniId`. Události: `getIsirWsPublicIdDataRequest` s `idPodnetu={lastId}` → až ~1000 `data[]`
   (`id, datumZverejneniUdalosti, spisovaZnacka, popisUdalosti, dokumentUrl, poznamka`). Opakuj, dokud nedojdeš
   k poslednímu ID (ulož si `last_id`; ~15 000 událostí denně). Nové řízení = `popisUdalosti` obsahuje
   „zahájení insolvenčního řízení“. Tyto události **neobsahují jméno dlužníka** → dohledej ho přes A3 podle
   spisové značky (`druhVec=INS, bcVec, rocnik`).
4. **Obchodní věstník (6 h)** – HTML `GET https://ov.gov.cz/vysledky?sections={ID}&publish_date_from=YYYY-MM-DD&publish_date_to=YYYY-MM-DD&page=N`
   (30 řádků/stránka, celkem „Nalezeno celkově N“). Tabulka `#results-table`: Obchodní jméno (odkaz `/zapis/{id}`) |
   Rubrika | IČO | Sídlo | Publikováno. Rubriky: 39 Likvidace, 48 Úpis akcií, 49 Valná hromada, 38 Konkurz,
   40 Nucená správa, 43 Prospekt, 73–78 Fúze a rozdělení (další v `<select name="sections">` na úvodní stránce).
5. **Dluhopisy a emise (12 h)** – ČNB, formuláře POST na `https://oam.cnb.cz/sipresextdad/`:
   prospekty `SIPRESWEB.WEB_PROSPECTUS.PROSPECTUS_SEARCH_DO_NEW?p_vse=N` s
   `p_lang=cz&p_SP=SP&p_NP=NP&p_PR_prospekt=PR&p_BP_prospekt=BP&p_datum_sch_od=DD.MM.RRRR&p_datum_sch_do=DD.MM.RRRR`
   → tabulka `td.tableDetail`: Emitent | Název prospektu | Typ CP | Datum schválení | odkaz `PROSPECTUS_DETAIL?p_lang=cz&p_id=N`;
   konečné podmínky emisí `SIPRESWEB.WEB_PROSPECTUS.PROSPECTUS_FT_SEARCH_DO?p_vse=N` s
   `p_lang=cz&p_SP=SP&p_NP=NP&p_datum_ozn_od=…&p_datum_ozn_do=…` → Emitent | ISIN | Datum oznámení | PDF.
   Název emise doplň z CDCP: `GET https://www.cdcp.cz/isbpublicjson/api/VydaneISINy?isin={ISIN}` → `ison`, `ename`.
   Filtr „České emise“ = ISIN začíná CZ (nebo prospekt české a.s./s.r.o.).
6. **Veřejné zakázky (6 h)** – `GET https://api.vvz.nipez.cz/api/submissions/search?formGroup=vz&form=vz&page=N&limit=50&data.datumUverejneniVvz[gte]=YYYY-MM-DD&order[data.datumUverejneniVvz]=DESC`
   → JSON pole, celkem v hlavičce `x-total-count`. Pole v `data`: `nazevZakazky`, `zadavatele[{ico,nazev}]`,
   `dodavatele[{ico,nazev}]`, `evCisloZakazkyVvz`, `druhFormulare`, `uzivatelskyNazevFormulare`, `datumUverejneniVvz`,
   `zakazkaZrusena`. Filtr podle IČO na serveru nefunguje → filtruj u sebe (pro hlídání zadavatelů i dodavatelů).
7. **Nové subjekty ČNB (24 h)** – CSV `GET https://jerrs.cnb.cz/apljerrsdad/JERRS.OPENDATA.STAHUJ?p_seznam=N`
   (1 banky, 2 směnárny, 3 samostatní zprostředkovatelé, 5 zprostředkovatelé vázaného úvěru, 7 nebankovní poskytovatelé);
   sloupce `ičo, název, název_ulice, číslo_domovní, …, název_obce, psč, datum_vzniku`. První běh = výchozí stav
   (neoznačovat jako nové), dál porovnávat.
8. **Insolventní zaměstnavatelé MPSV (24 h)** – JSON `https://data.mpsv.cz/od/soubory/insolvence/insolvence.json`
   → `polozky[]{portalId, zamestnavatel{ico,nazev,adresaText}, rozhodnuti (datum), lhutaUplatneniMzdovychNarokuDo, stav}`.
   Klíč = `portalId`. První běh = výchozí stav.
9. **Úřední desky (24 h)** – seznam desek z Národního katalogu otevřených dat (SPARQL, cache na týden):
   `POST https://data.gov.cz/sparql`, `Accept: text/csv`, query:
   `PREFIX dct:<http://purl.org/dc/terms/> PREFIX dcat:<http://www.w3.org/ns/dcat#> SELECT DISTINCT ?t ?dl WHERE {?d a dcat:Dataset; dct:title ?t; dcat:distribution ?x. ?x dct:conformsTo ?c; dcat:downloadURL ?dl. FILTER(CONTAINS(STR(?c),"desk"))}`
   (~680 desek: soudy, úřady, obce). Každou stáhni (URL obsahují diakritiku → URL‑enkódovat), JSON
   `informace[]{vyvěšení{datum_a_čas}, název{cs}, url, dokument[{url}], spisová_značka, agenda[{název{cs}}], iri}`.
   Ber vyvěšené za poslední 2 dny. Formát se mezi úřady liší (pole může být objekt i seznam) → parsuj odolně.
   Hlídání: shoda názvu hlídané firmy v názvu oznámení.

---

## D. Dražby (každých 6 h), sjednocené do jedné tabulky

Pole: `ext_id, number (spisová značka), title, category, atype, start_at, end_at, price_min, estimate, obec, okres,
kraj, address, lat, lon, organizer, url, image, status`. **Duplicity** (stejná dražba na více portálech) slučuj podle
spisové značky bez mezer (velkými písmeny); priorita zdrojů v pořadí níže.

1. **Portál dražeb (Exekutorská komora)** – veřejný JSON: `GET https://www.portaldrazeb.cz/drazby/pripravovane.json?filter={"limit":100,"offset":0}`
   (filter URL‑enkódovaný; také `/drazby/probihajici.json`), hlavička `X-Requested-With: XMLHttpRequest`.
   Odpověď = objekt s klíči "0","1",… + `@count`. Pole: `hash` (id), `number`, `item.title`, `item.category.full_path`
   (+ přesnější `item.tags[].full_path`), `voluntary` (dobrovolná/exekuční), `start_at`, `end_at` (**UTC**),
   `item_price` (nejnižší podání), `estimated_price` (odhad), `item.location_district{district_name, county.county_name,
   city.city_name}`, `item.location_coords{latitude,longitude}`, `ruian{…}`, `auctioneer_office.title`, `link`,
   obrázek `https://www.portaldrazeb.cz/media/cache/thumb_large` + `images{}.pathname`. (insolvence.portaldrazeb.cz NEPOUŽÍVAT – robots zakazuje.)
2. **exdrazby.cz** – `GET https://exdrazby.cz/api/web/auction/?page=N&perPage=15&sort={"property":"auction.startDt","direction":"ASC"}&filter=[{"value":"prepared","operator":"eq","type":"string","property":"auction.status"}]`
   (`sort` je povinný, max 15/stránka, `{total,data[]}`; statusy prepared, ongoing). Pole: `id, title, number, auctionType`
   (executor_auction_voluntary/involuntary, auction_public, …), `startDt, endDt`, `minimalBid`, `auctionCategory{title,parentTitle}`,
   `auctionAddress{city, region.name}`, `auctionMedia[].cropImagePath`. GPS: `GET https://exdrazby.cz/api/web/auction-map?filter=[…auctionMapView.status…]`
   (spáruj podle id). Detail `https://www.exdrazby.cz/drazba/{id}`.
3. **OK dražby** – HTML `GET https://okdrazby.cz/drazby?statuses=prepared&page=N` (také `ongoing`; 15/stránka). Data jsou
   v `self.__next_f.push([1,"…"])` – spoj řetězce, JSON‑dekóduj, z textu vytáhni objekty `"auction":{…}`
   (`id, name, number, region, county, start, finish, lowestSubmission, initialPrice`), stránky `"pages":N,"total":N`.
   Obrázek `https://d1ws838f4e5d65.cloudfront.net/api/v1/portal/auctions/{id}/images/main/preview`. Nesahat na `/drazby/testovaci-drazby`.
4. **drazby-exekutori.cz** – ASP.NET: GET `/` (session cookie), vezmi skrytá pole `__VIEWSTATE, __VIEWSTATEGENERATOR,
   __EVENTVALIDATION…` a POST zpět s `__EVENTTARGET=ctl00$ContentPlaceHolder$ucPagerDolni2$lbPocetPolozek3` (100/stránka).
   Bloky `<table id="…_tblDrazbaMala">`: `href="/(DR\d+)/"`, `<h3>`, „spisová značka …“, `id="zacatekDrazby">dd.mm.rrrr hh:mm`,
   „nejnižší podání <strong>… Kč“, obrázek `_Data/…`.
5. **Majetek státu – ÚZSVM** – `POST https://www.nabidkamajetku.gov.cz/api/Property/AuctionList` JSON
   `{"PageSize":100,"Page":N,"ListType":"all"}` → `{PageCount, Auctions[]}`: `Id, Name, CategoryName, Price` („70 000,00“),
   `StartDate, EndDate, Organization.u04Name, DistrictName, ImageId` (obrázek `/api/Property/Attachment/{ImageId}`),
   detail `https://www.nabidkamajetku.gov.cz/Home/AuctionDetail/{Id}`.

Kategorie dražeb: Byt, Rodinný dům, Pozemek, Komerční objekt, Rekreační objekt, Garáž, Spoluvlastnický podíl,
Ostatní nemovitosti, Vozidlo, Movitá věc. Pozor: „Bytové vybavení“ ≠ byt; „Nemovitosti“ obsahuje „movit“ – porovnávej
celá slova. Kraj doplň z okresu (převodní tabulka 77 okresů → 14 krajů). Typy: Exekuční, Dobrovolná, Majetek státu a obcí.
**Hlídač dražeb**: uživatel si uloží filtr (text, kraj, druh, typ, max. cena) → po každém stažení upozornění na nové dražby, které filtru odpovídají.

---

## E. Struktura v CRM (menu a přehled) – 5 skupin, 44 kategorií

- **Firmy a lidé (11):** Prověrka firmy, Prověrka osoby, Hlídač insolvencí (hlídané subjekty), Obchodní rejstřík
  a statutáři, Nové firmy, Nové akciové společnosti, Vymazané firmy, Nové živnosti, Obchodní věstník, Datová schránka, Sbírka listin (odkaz).
- **Rizika (4):** Nové insolvence, Nespolehlivý plátce DPH a účty, Insolventní zaměstnavatelé, Úřední desky.
- **Peníze a trhy (6):** Dluhopisy a emise, České emise, Veřejné zakázky, Registr smluv, Dotace, Nové subjekty ČNB.
- **Dražby a majetek (12):** Všechny dražby, Byty, Rodinné domy, Pozemky, Komerční objekty, Chaty a chalupy,
  Spoluvlastnické podíly, Vozidla, Movité věci, Exekuční, Dobrovolné, Majetek státu a obcí.
- **Připravujeme (11, placené/neveřejné):** Hlídač nemovitostí, Dokumenty z katastru, Katastrální data, Insolvence na mapě,
  Cenové mapy, Vlastní vrstvy, Soukromá inzerce, Rozesílka dopisů, Marketing, Kurzy, Rozšíření pro Chrome.

Udělej stránku **Přehled** se všemi skupinami a kategoriemi a živými počty (u feedů za 7 dní, u dražeb nadcházející),
každá kategorie s vlastní položkou v menu a vlastním odkazem. U položek s IČO tlačítka „Prověřit“ a „Hlídat“.

---

## F. Co NEpoužívat (a proč)

- or.justice.cz `/ias/` (sbírka listin), red.fs.gov.cz (IS ReD), sreality.cz a další inzertní weby,
  insolvence.portaldrazeb.cz – **robots.txt zakazuje**.
- Dražby Finanční správy – proprietární aplikace, nelze bez prohlížeče.
- Placené: katastr nemovitostí (API ČÚZK s klíčem), Centrální evidence exekucí.
- Evidence skutečných majitelů – od 17. 12. 2025 není veřejná.

## G. Poznámky k provozu

- Plánovač musí běžet nepřetržitě (na Renderu placená instance; data v trvalé databázi, ne na dočasném disku).
- Zdroje čtené z HTML (Obchodní věstník, ČNB prospekty, registr smluv, Hlídač státu, datové schránky, OK dražby,
  drazby-exekutori) se mohou změnit → hlídej chyby běhů a měj snadno upravitelné parsery.
- E‑maily: SMTP přes proměnné prostředí; upozornění seskupuj (jeden e‑mail za běh na uživatele).

## H. Bezpečnost pro stávající CRM (dodrž přesně)

- Nic stávajícího neměň ani nemaž: žádné úpravy existujících tabulek, modelů, rout ani funkcí. Vše jako nový,
  oddělený modul; nové tabulky s předponou `monitor_`. Migrace jen přidávají, nikdy nemažou.
- Stahování a plánovač spouštěj mimo webový proces (samostatný background worker / cron), s časovými limity
  na každý požadavek (timeout ~30–60 s), aby pomalý zdroj nezablokoval CRM.
- Modul musí jít vypnout jedním přepínačem (proměnná prostředí, např. `MONITOR_ENABLED=false`).
- Retence: položky Novinek a úředních desek starší než 90 dní mazat (nastavitelné), dražby po skončení + 30 dní.
- Postup: nejdřív samostatná větev a testovací prostředí, záloha databáze, teprve po odsouhlasení nasazení do produkce.
  Před každou změnou mi popiš, co přesně měníš.
