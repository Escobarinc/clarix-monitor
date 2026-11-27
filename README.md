# CLARIX MONITOR

Web a aplikace pro monitorování firem, osob, dražeb a novinek ze státních rejstříků – zdarma.

## Spuštění

```bash
python3 server.py
```

Otevřete http://localhost:5391 (web) a http://localhost:5391/app.html (aplikace).
Nepotřebuje žádné knihovny – stačí Python 3.9+. Data se ukládají do `data/monitor.db` (SQLite).

## Co umí

**Prověrka firmy** (bez registrace) – ARES, obchodní rejstřík (statutáři, společníci, kapitál), insolvenční
rejstřík, registr plátců DPH (nespolehlivost, účty), registr smluv, dotace (Hlídač státu), datová schránka,
odkaz na sbírku listin.

**Prověrka osoby** v ISIR. Rodná čísla se zobrazují zkráceně.

**Hlídání subjektů** – denně v `CHECK_HOUR` (6:00) porovnání s ISIR, u firem i zánik v ARES a nespolehlivost DPH;
navíc každou hodinu všechny nové události ISIR ve známých spisech a výskyt hlídané firmy v Novinkách
(Obchodní věstník, zakázky, úřední desky …). Upozornění v aplikaci a e‑mailem. Import/export XLSX a CSV.

**Dražby** (`auction_sources.py`, každých `AUCTION_EVERY_H` = 6 h) – Portál dražeb (Exekutorská komora),
exdrazby.cz, OK dražby, drazby-exekutori.cz, nabídka majetku státu (ÚZSVM). Duplicity se slučují podle spisové
značky. Filtry (kraj, druh, typ, cena), hlídač nových dražeb.

**Novinky** (`feeds.py`, plánovač v `SCHEDULE`):

| Feed | Zdroj | Interval |
|---|---|---|
| Nové firmy, nové a.s. | ARES notifikační dávky (VR) | 3 h |
| Vymazané firmy | ARES dávky (VR, DEL) | 3 h |
| Nové živnosti | ARES dávky (RŽP) | 6 h |
| Nové insolvence | ISIR veřejná služba událostí + ISIR CUZK | 1 h |
| Obchodní věstník (likvidace, VH, úpis akcií, konkurz, fúze) | ov.gov.cz | 6 h |
| Dluhopisy a emise | ČNB registr prospektů + konečné podmínky, CDCP | 12 h |
| Veřejné zakázky | API Věstníku veřejných zakázek | 6 h |
| Nové subjekty ČNB | ČNB JERRS open data | 24 h |
| Insolventní zaměstnavatelé | MPSV open data | 24 h |
| Úřední desky | OFN úřední desky z Národního katalogu otevřených dat | 24 h |

## E‑mailová upozornění

```bash
SMTP_HOST=smtp.example.cz SMTP_PORT=587 SMTP_USER=... SMTP_PASS=... SMTP_FROM=monitor@vase-domena.cz python3 server.py
```

## Záměrně nestahujeme

- Sbírka listin (or.justice.cz – robots.txt zakazuje `/ias/`) → jen odkaz.
- IS ReD (dotace), Sreality, insolvence.portaldrazeb.cz – robots.txt zakazuje.
- Dražby Finanční správy – proprietární aplikace, nelze bez prohlížeče.
- Placené: katastr nemovitostí, Centrální evidence exekucí. Evidence skutečných majitelů není od 12/2025 veřejná.

## Před ostrým provozem

- HTTPS (např. za reverzní proxy), zálohy `data/`, zásady ochrany osobních údajů (hlídáte i fyzické osoby,
  Novinky obsahují jména dlužníků a živnostníků z veřejných rejstříků – GDPR).
- Obnova zapomenutého hesla zatím není.
- Podmínky užití jednotlivých zdrojů (Hlídač státu, justice.cz, ov.gov.cz…) si před komerčním provozem ověřte.
