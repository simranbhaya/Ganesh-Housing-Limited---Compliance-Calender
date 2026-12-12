#!/usr/bin/env python3
"""
Downloads Ganesh Housing's filings from NSE (announcements + the "More" sections) and BSE and
writes filings.json (date, subject, PDF link) for the compliance dashboard.
Runs automatically on GitHub (.github/workflows/fetch-filings.yml). Manual run: pip install requests ; python fetch_filings.py
"""
import json, sys, time, os
from datetime import date, datetime, timedelta
import requests

SYMBOL, SCRIP = "GANESHHOU", "526367"
FROM = date(2025, 4, 1)              # start of FY 2025-26 (so both years fill)
TO = date.today()
OUT = "filings.json"
HOSTS = ("https://www.nseindia.com", "https://www.nseindia.in")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

# ---------------------------------------------------------------- NSE helpers
SESS = {}

def session(host, fresh=False):
    if fresh or host not in SESS:
        s = requests.Session()
        s.headers.update({"User-Agent": UA, "Accept": "application/json, text/plain, */*",
                          "Accept-Language": "en-US,en;q=0.9", "Referer": host + "/"})
        s.get(host + "/", timeout=20)                                   # picks up the cookies
        s.get(host + "/companies-listing/corporate-filings-announcements", timeout=20)
        time.sleep(1)
        SESS[host] = s
    return SESS[host]

def get_json(host, path, params=None, tries=3):
    """GET that retries with a brand-new session when NSE answers with a block page instead of JSON."""
    last = ""
    for i in range(tries):
        try:
            r = session(host, fresh=(i > 0)).get(host + path, params=params, timeout=30)
            try:
                return r.status_code, r.json(), ""
            except ValueError:
                last = f"HTTP {r.status_code}, not JSON: {r.text[:80]!r}"
        except Exception as e:
            last = str(e)
        time.sleep(3 * (i + 1))
    return None, None, last

def month_ranges():
    d = FROM
    while d <= TO:
        nxt = date(d.year + (d.month == 12), (d.month % 12) + 1, 1)
        yield d, min(nxt - timedelta(days=1), TO)
        d = nxt

FMTS = ["%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y", "%d-%m-%Y %H:%M:%S", "%d-%m-%Y",
        "%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d-%B-%Y"]

def to_date(v):
    v = str(v or "").strip()
    if not v: return None
    if v[:2].isdigit() and v[2:3] == "-":
        v = v[:3] + v[3:6].title() + v[6:]                              # 13-OCT-2026 -> 13-Oct-2026
    for f in FMTS:
        for cut in (len(v), 20, 17, 11, 10):
            try: return datetime.strptime(v[:cut].strip(), f).date()
            except ValueError: pass
    return None

# ---------------------------------------------------------------- NSE announcements
def nse():
    out = []
    for host in HOSTS:
        try:
            out = []
            for a_from, a_to in month_ranges():                         # one month at a time: no result cap
                code, data, err = get_json(host, "/api/corporate-announcements", params={
                    "index": "equities", "symbol": SYMBOL,
                    "from_date": a_from.strftime("%d-%m-%Y"), "to_date": a_to.strftime("%d-%m-%Y")})
                if data is None:
                    print(f"  NSE {a_from:%b %Y}: could not be read ({err[:60]}) - will be retried on the next run")
                    continue
                n_month = 0
                for a in data:
                    d = to_date(a.get("an_dt") or a.get("sort_date"))
                    if not d: continue
                    n_month += 1
                    out.append({"date": d.isoformat(),
                                "subject": ((a.get("desc") or "") + " " + (a.get("attchmntText") or "")).strip(),
                                "pdf": a.get("attchmntFile") or "", "source": "NSE"})
                print(f"  NSE {a_from:%b %Y}: {n_month}")
                time.sleep(0.5)
            print(f"NSE: {len(out)} announcements")
            if out: return out
        except Exception as e:
            print(f"NSE via {host} failed: {e}")
    return out

# ---------------------------------------------------------------- NSE "More" sections
# label used in the subject (the dashboard matches on these words), candidate NSE endpoints
SECTIONS = [
    ("Shareholding Pattern", ["/api/corporate-share-holdings-master?index=equities&symbol={sym}"]),
    ("Integrated Filing - Governance Corporate Governance Report", [
        "/api/integrated-filing-governance?index=equities&symbol={sym}",
        "/api/integrated-filing-governance-results?index=equities&symbol={sym}",
        "/api/integrated-filing-results?index=equities&symbol={sym}&type=Governance",
        "/api/integrated-filing-results?index=equities&symbol={sym}&filingType=Governance",
        "/api/integrated-filing-results?index=equities&symbol={sym}",
        "/api/integrated-filing?index=equities&symbol={sym}",
        "/api/corporates-integrated-filing?index=equities&symbol={sym}",
        "/api/corporate-integrated-filing?index=equities&symbol={sym}",
        "/api/corporate-governance-master?index=equities&symbol={sym}"]),
    ("Annual Secretarial Compliance Report", [
        "/api/corporate-secretarial-compliance?index=equities&symbol={sym}",
        "/api/corporate-secretarial-compliance-report?index=equities&symbol={sym}",
        "/api/secretarial-compliance?index=equities&symbol={sym}",
        "/api/corporate-secretarial-compliance-master?index=equities&symbol={sym}",
        "/api/corporate-secretarial?index=equities&symbol={sym}",
        "/api/corporate-secretarial-compliances-master?index=equities&symbol={sym}",
        "/api/secretarial-compliance-master?index=equities&symbol={sym}",
        "/api/secretarial-compliance-report?index=equities&symbol={sym}",
        "/api/secretarial-compliance-reports?index=equities&symbol={sym}",
        "/api/annual-secretarial-compliance?index=equities&symbol={sym}",
        "/api/corporate-secretarial-report?index=equities&symbol={sym}"]),
]
DATE_KEYS = ["broadcastDate", "cgTimeStamp", "submissionDate", "submission_date", "submitDate", "broadcast_date", "filingDate",
             "filing_date", "an_dt", "sort_date", "creation_Date", "disseminationDateTime", "dissemination_date"]

def records_of(data):
    if isinstance(data, list): return data
    if isinstance(data, dict):
        for v in data.values():
            if isinstance(v, list) and v and isinstance(v[0], dict): return v
    return None

def pick_url(rec):
    best = ""
    for k, v in rec.items():
        if isinstance(v, str) and v.lower().startswith("http"):
            if v.lower().split("?")[0].endswith(".pdf"): return v
            if not best or "attach" in k.lower() or "pdf" in k.lower(): best = v
    return best

def nse_more():
    out = []
    host = HOSTS[0]
    for label, paths in SECTIONS:
        short = label.split(" ")[0]
        for path in paths:
            code, data, err = get_json(host, path.format(sym=SYMBOL), tries=2)
            ep = path.split("?")[0]
            if data is None:
                print(f"  NSE section [{short}] {ep}: not available ({err})")
                continue
            recs = records_of(data)
            if not recs:
                keys = ", ".join(list(data.keys())[:15]) if isinstance(data, dict) else type(data).__name__
                print(f"  NSE section [{short}] {ep}: HTTP {code}, no records (response: {keys})")
                continue
            n = 0
            alld = []
            for rec in recs:
                if not isinstance(rec, dict): continue
                d = next((to_date(rec[k]) for k in DATE_KEYS if k in rec and to_date(rec[k])), None)
                if d: alld.append(d)
                if not d or d < FROM or d > TO: continue
                subj = label + (f" as on {rec['date']}" if rec.get("date") else "")
                pdf = pick_url(rec)
                if not pdf and short == "Shareholding":
                    pdf = f"{host}/companies-listing/corporate-filings-shareholding-pattern?symbol={SYMBOL}"
                out.append({"date": d.isoformat(), "subject": subj, "pdf": pdf, "source": "NSE-more"})
                n += 1
            print(f"  NSE section [{short}] {ep}: HTTP {code}, {len(recs)} records, {n} used")
            if alld: print(f"    record dates run from {min(alld)} to {max(alld)}")
            print("    fields:", ", ".join(recs[0].keys()) if isinstance(recs[0], dict) else recs[0])
            print("    first record:", json.dumps(recs[0], default=str)[:400])
            if n: break                                                 # stop at the first endpoint that gives usable dates
    return out

# ---------------------------------------------------------------- BSE
BSE_HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate",
    "Origin": "https://www.bseindia.com",
    "Referer": "https://www.bseindia.com/",
    "Connection": "keep-alive",
    "sec-ch-ua": '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-site",
}

def bse():
    out, page = [], 1
    try:
        s = requests.Session()
        s.headers.update(BSE_HEADERS)
        try:
            s.get("https://www.bseindia.com/", headers={**BSE_HEADERS, "Sec-Fetch-Dest": "document",
                  "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "none", "Accept": "text/html,*/*"}, timeout=20)
        except Exception:
            pass
        time.sleep(1)
        while page <= 30:
            r = s.get("https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w", timeout=30, params={
                "pageno": page, "strCat": "-1", "strPrevDate": FROM.strftime("%Y%m%d"),
                "strScrip": SCRIP, "strSearch": "P", "strToDate": TO.strftime("%Y%m%d"),
                "strType": "C", "subcategory": "-1"})
            r.raise_for_status()
            rows = r.json().get("Table") or []
            if not rows: break
            for a in rows:
                dt = (a.get("NEWS_DT") or a.get("DissemDT") or "")[:10]
                try: d = datetime.strptime(dt, "%Y-%m-%d").date()
                except ValueError: continue
                att = a.get("ATTACHMENTNAME") or ""
                out.append({"date": d.isoformat(),
                            "subject": ((a.get("NEWSSUB") or a.get("HEADLINE") or "") + " " + (a.get("SUBCATNAME") or "")).strip(),
                            "pdf": ("https://www.bseindia.com/xml-data/corpfiling/AttachLive/" + att) if att else "",
                            "source": "BSE"})
            page += 1
        print(f"BSE: {len(out)} announcements")
    except Exception as e:
        print(f"BSE failed: {str(e)[:110]}")
    return out

# ---------------------------------------------------------------- NSE Integrated Filing (Governance)
def nse_integrated():
    """NSE's Integrated Filing section. Prints every filing type it finds, and keeps the Governance ones."""
    out, host = [], HOSTS[0]
    path = "/api/integrated-filing-results"
    kinds, n_all = {}, 0
    for page in range(1, 6):
        code, data, err = get_json(host, path, params={
            "index": "equities", "symbol": SYMBOL, "page_no": page, "page": page,
            "from_date": FROM.strftime("%d-%m-%Y"), "to_date": TO.strftime("%d-%m-%Y")}, tries=2)
        if data is None:
            print(f"  NSE integrated filing {path}: not available ({err[:80]})")
            return out
        recs = records_of(data)
        if not recs:
            if page == 1:
                keys = ", ".join(list(data.keys())[:15]) if isinstance(data, dict) else type(data).__name__
                print(f"  NSE integrated filing: HTTP {code}, no records (response: {keys})")
            break
        for rec in recs:
            if not isinstance(rec, dict): continue
            n_all += 1
            kind = f"{rec.get('type')} / {rec.get('type_Sub')}"
            kinds[kind] = kinds.get(kind, 0) + 1
            if page == 1 and n_all == 1:
                print("    fields:", ", ".join(rec.keys()))
                print("    first record:", json.dumps(rec, default=str)[:400])
            if "governance" not in kind.lower(): continue
            d = next((to_date(rec[k]) for k in ("broadcast_Date", "creation_Date", "revised_Date") if rec.get(k) and to_date(rec[k])), None)
            if not d or d < FROM or d > TO: continue
            pdf = rec.get("pdf_attach") or rec.get("ixbrl") or rec.get("xbrl") or ""
            out.append({"date": d.isoformat(),
                        "subject": f"Integrated Filing - Governance Corporate Governance Report as on {rec.get('qe_Date') or ''}",
                        "pdf": pdf if str(pdf).startswith("http") else "", "source": "NSE-integrated"})
        if len(recs) < 20: break
    print(f"  NSE integrated filing: {n_all} records; types seen: {kinds or 'none'}; {len(out)} governance rows used")
    return out

if __name__ == "__main__":
    print("fetch_filings.py version 8 - BSE browser headers, NSE Integrated Filing probe")
    fresh = nse() + nse_more() + nse_integrated() + bse()
    old = []
    if os.path.exists(OUT):
        try: old = json.load(open(OUT, encoding="utf-8"))
        except Exception: old = []
    if not fresh and not old:
        sys.exit("Nothing fetched from NSE or BSE (both may be blocking this server).")
    seen, uniq = set(), []
    for r in sorted(fresh + old, key=lambda x: (x["date"], x.get("source", ""))):
        k = (r["date"], r["subject"][:60].lower())
        if k in seen: continue
        seen.add(k); uniq.append(r)
    json.dump(uniq, open(OUT, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    print(f"Wrote {len(uniq)} filings to {OUT} ({len(fresh)} fetched this run)")
    if not fresh:
        sys.exit("Warning: nothing came back this run; kept the earlier data.")
