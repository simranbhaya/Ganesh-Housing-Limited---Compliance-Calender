#!/usr/bin/env python3
"""
Downloads Ganesh Housing's announcements from NSE and BSE and writes filings.json
(date, subject, PDF link) for the compliance dashboard.

Runs automatically on GitHub (see .github/workflows/fetch-filings.yml) and saves filings.json,
which the dashboard reads. Can also be run by hand:  pip install requests ; python fetch_filings.py
"""
import json, sys, time
from datetime import date, datetime, timedelta
import requests

SYMBOL, SCRIP = "GANESHHOU", "526367"
FROM = date(2026, 4, 1)              # start of FY 2026-27
TO = date.today()
OUT = "filings.json"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

def month_ranges():
    d = FROM
    while d <= TO:
        nxt = date(d.year + (d.month == 12), (d.month % 12) + 1, 1)
        yield d, min(nxt - timedelta(days=1), TO)
        d = nxt

def nse():
    out = []
    for host in ("https://www.nseindia.com", "https://www.nseindia.in"):
        try:
            s = requests.Session()
            s.headers.update({"User-Agent": UA, "Accept": "application/json, text/plain, */*",
                              "Accept-Language": "en-US,en;q=0.9", "Referer": host + "/"})
            s.get(host + "/", timeout=20)                       # picks up the session cookies
            s.get(host + "/companies-listing/corporate-filings-announcements", timeout=20)
            time.sleep(1)
            for a_from, a_to in month_ranges():                 # one month at a time, so no result cap is hit
                r = s.get(host + "/api/corporate-announcements", timeout=30, params={
                    "index": "equities", "symbol": SYMBOL,
                    "from_date": a_from.strftime("%d-%m-%Y"), "to_date": a_to.strftime("%d-%m-%Y")})
                r.raise_for_status()
                n_month = 0
                for a in r.json():
                    dt = (a.get("an_dt") or a.get("sort_date") or "")[:11]
                    d = None
                    for f in ("%d-%b-%Y", "%Y-%m-%d"):
                        try: d = datetime.strptime(dt.strip(), f).date(); break
                        except ValueError: pass
                    if not d: continue
                    n_month += 1
                    out.append({"date": d.isoformat(),
                                "subject": ((a.get("desc") or "") + " " + (a.get("attchmntText") or "")).strip(),
                                "pdf": a.get("attchmntFile") or "", "source": "NSE"})
                print(f"  NSE {a_from:%b %Y}: {n_month}")
                time.sleep(0.5)
            print(f"NSE: {len(out)} announcements")
            return out
        except Exception as e:
            print(f"NSE via {host} failed: {e}")
    return out

def bse():
    out, page = [], 1
    try:
        s = requests.Session()
        s.headers.update({"User-Agent": UA, "Accept": "application/json, text/plain, */*",
                          "Origin": "https://www.bseindia.com", "Referer": "https://www.bseindia.com/"})
        while page <= 20:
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
                            "subject": (a.get("NEWSSUB") or a.get("HEADLINE") or "").strip(),
                            "pdf": ("https://www.bseindia.com/xml-data/corpfiling/AttachLive/" + att) if att else "",
                            "source": "BSE"})
            page += 1
        print(f"BSE: {len(out)} announcements")
    except Exception as e:
        print(f"BSE failed: {e}")
    return out

if __name__ == "__main__":
    import os
    fresh = nse() + bse()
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
        sys.exit("Warning: both exchanges returned nothing this run; kept the earlier data.")
