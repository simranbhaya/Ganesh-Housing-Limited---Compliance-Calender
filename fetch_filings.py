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

def chunk_ranges(days=183):
    d = FROM
    while d <= TO:
        e = min(d + timedelta(days=days - 1), TO)
        yield d, e
        d = e + timedelta(days=1)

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
            for a_from, a_to in chunk_ranges():                          # a few big requests are blocked less often than many small ones
                code, data, err = get_json(host, "/api/corporate-announcements", params={
                    "index": "equities", "symbol": SYMBOL,
                    "from_date": a_from.strftime("%d-%m-%Y"), "to_date": a_to.strftime("%d-%m-%Y")}, tries=4)
                if data is None:
                    print(f"  NSE {a_from:%d %b %Y} to {a_to:%d %b %Y}: could not be read ({err[:60]}) - kept earlier data, will retry next run")
                    continue
                n = 0
                for a in data:
                    d = to_date(a.get("an_dt") or a.get("sort_date"))
                    if not d: continue
                    n += 1
                    out.append({"date": d.isoformat(),
                                "subject": ((a.get("desc") or "") + " " + (a.get("attchmntText") or "")).strip(),
                                "pdf": a.get("attchmntFile") or "", "source": "NSE"})
                print(f"  NSE {a_from:%d %b %Y} to {a_to:%d %b %Y}: {n} announcements")
                time.sleep(2)
            if out:
                print(f"NSE: {len(out)} announcements")
                return out
        except Exception as e:
            print(f"NSE via {host} failed: {e}")
    return out

# ---------------------------------------------------------------- NSE "More" sections
# label used in the subject (the dashboard matches on these words), candidate NSE endpoints
SECTIONS = [
    # label used in the subject (the dashboard matches on these words), candidate NSE endpoints
    ("Shareholding Pattern", ["/api/corporate-share-holdings-master?index=equities&symbol={sym}"]),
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

def shp_rows(recs):
    """One row for the original submission and, when NSE records one, another for the revision."""
    out = []
    for rec in recs:
        if not isinstance(rec, dict): continue
        cands = [to_date(rec.get(k)) for k in ("submissionDate", "broadcastDate") if rec.get(k)]
        cands = [c for c in cands if c]
        if not cands: continue
        orig, asof = min(cands), str(rec.get("date") or "")
        if FROM <= orig <= TO:
            out.append({"date": orig.isoformat(), "subject": f"Shareholding Pattern as on {asof}", "pdf": "", "source": "NSE-more"})
        revs = [to_date(rec.get(k)) for k in ("revisedDate", "revisionDate") if rec.get(k)]
        for r in sorted({r for r in revs if r and r > orig}):
            print(f"    SHP revision: as on {asof} - original {orig}, revised {r}")
            if FROM <= r <= TO:
                out.append({"date": r.isoformat(), "subject": f"Shareholding Pattern (revised) as on {asof}", "pdf": "", "source": "NSE-more"})
    return out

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
            if short == "Shareholding":
                rows = shp_rows(recs)
                out.extend(rows)
                print(f"  NSE section [{short}] {ep}: HTTP {code}, {len(recs)} records, {len(rows)} rows used ({sum('(revised)' in r['subject'] for r in rows)} revisions)")
                break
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

# ---------------------------------------------------------------- NSE Integrated Filing (Governance + Financials)
def nse_integrated():
    """NSE's Integrated Filing feed. Each record is either a Governance or a Financials filing."""
    out, host, seen, kinds, glines = [], HOSTS[0], set(), {}, []
    path = "/api/integrated-filing-results"
    base = {"index": "equities", "symbol": SYMBOL}

    def take(recs):
        for rec in recs:
            if not isinstance(rec, dict): continue
            sid = rec.get("seq_Id") or json.dumps(rec, sort_keys=True, default=str)[:80]
            if sid in seen: continue
            seen.add(sid)
            blob = " ".join(str(rec.get(k) or "") for k in ("type", "type_Sub", "ixbrl", "xbrl", "pdf_attach")).lower()
            if "governance" in blob: label = "Integrated Filing - Governance Corporate Governance Report"
            elif "indas" in blob or "financial" in blob or "result" in blob: label = "Integrated Filing - Financials Financial Results"
            else: label = ""
            kinds[label or "other"] = kinds.get(label or "other", 0) + 1
            if not label: continue
            if "Governance" in label:
                glines.append(f"    governance as on {rec.get('qe_Date')}: created {rec.get('creation_Date')} | broadcast {rec.get('broadcast_Date')} | revised {rec.get('revised_Date')}")
            d = next((to_date(rec[k]) for k in ("broadcast_Date", "creation_Date", "revised_Date") if rec.get(k) and to_date(rec[k])), None)
            if not d or d < FROM or d > TO: continue
            link = next((rec[k] for k in ("pdf_attach", "ixbrl", "xbrl") if str(rec.get(k) or "").startswith("http")), "")
            out.append({"date": d.isoformat(), "subject": f"{label} as on {rec.get('qe_Date') or ''}",
                        "pdf": link, "source": "NSE-integrated"})
            rd = to_date(rec.get("revised_Date")) if rec.get("revised_Date") else None
            if rd and rd > d and rd <= TO:
                out.append({"date": rd.isoformat(), "subject": f"{label} (revised) as on {rec.get('qe_Date') or ''}",
                            "pdf": link, "source": "NSE-integrated"})

    code, data, err = get_json(host, path, params=base, tries=3)
    if data is None:
        print(f"  NSE integrated filing: not available ({err[:80]})")
        return out
    recs = records_of(data) or []
    take(recs)
    total = data.get("totalCount") if isinstance(data, dict) else None
    # older records sit on later pages; the page parameter name is not documented, so try the likely ones
    for key in ("page_no", "page", "pageNo"):
        progressed = False
        for page in range(2, 8):
            code, d2, err = get_json(host, path, params={**base, key: page}, tries=1)
            r2 = records_of(d2) if d2 is not None else None
            if not r2 or not [r for r in r2 if isinstance(r, dict) and (r.get("seq_Id") or "x") not in seen]:
                break
            take(r2); progressed = True
        if progressed: break
    print(f"  NSE integrated filing: {len(seen)} records (NSE says {total} in total); kinds: {kinds}; {len(out)} rows used")
    for g in sorted(glines): print(g)
    return out

# ---------------------------------------------------------------- NSE Board Meetings (source of the Regulation 29 intimation date)
def nse_board_meetings():
    out, host = [], HOSTS[0]
    for path in ("/api/corporate-board-meetings", "/api/corporate-board-meeting"):
        code, data, err = get_json(host, path, params={"index": "equities", "symbol": SYMBOL}, tries=2)
        if data is None:
            print(f"  NSE board meetings {path}: not available ({err[:70]})")
            continue
        recs = records_of(data)
        if not recs:
            keys = ", ".join(list(data.keys())[:15]) if isinstance(data, dict) else type(data).__name__
            print(f"  NSE board meetings {path}: HTTP {code}, no records (response: {keys})")
            continue
        n = 0
        for rec in recs:
            if not isinstance(rec, dict): continue
            purpose = " ".join(str(rec.get(k) or "") for k in ("bm_purpose", "bm_desc", "purpose", "subject"))
            if "result" not in purpose.lower(): continue                     # only the meetings that approve financial results
            d = next((to_date(rec[k]) for k in ("bm_timestamp", "broadcastDate", "an_dt", "creation_Date") if rec.get(k) and to_date(rec[k])), None)
            if not d or d < FROM or d > TO: continue
            att = next((rec[k] for k in ("attachment", "attchmntFile") if str(rec.get(k) or "").startswith("http")), "")
            out.append({"date": d.isoformat(), "subject": "Board Meeting Intimation Prior Intimation of Board Meeting " + purpose[:80] +
                        (" meeting on " + str(rec.get("bm_date")) if rec.get("bm_date") else ""), "pdf": att, "source": "NSE-board-meetings"})
            n += 1
        print(f"  NSE board meetings {path}: HTTP {code}, {len(recs)} records, {n} used")
        print("    fields:", ", ".join(recs[0].keys()) if isinstance(recs[0], dict) else recs[0])
        print("    first record:", json.dumps(recs[0], default=str)[:400])
        if n: break
    return out

if __name__ == "__main__":
    print("fetch_filings.py version 13 - lists every Governance filing and Shareholding revision")
    fresh = nse() + nse_more() + nse_integrated() + nse_board_meetings() + bse()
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
