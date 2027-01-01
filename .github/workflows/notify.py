#!/usr/bin/env python3
"""
Emails Ganesh Housing's new NSE / BSE announcements (the exact text as shown on the exchange)
and new NSE / BSE / SEBI circulars.

Runs on GitHub (see .github/workflows/notify.yml). Three ways to deliver, chosen automatically in this order:

  0) Your own Gmail through a small Google Apps Script (no App Password and no 2-step verification needed).
     Repository secrets: APPS_SCRIPT_URL and APPS_SCRIPT_KEY (see apps-script-mailer.gs).

  A) Real e-mail through any SMTP mailbox. Repository secrets: SMTP_HOST SMTP_PORT SMTP_USER SMTP_PASS (optional MAIL_FROM, MAIL_TO).
  B) No password at all: if the SMTP secrets are not set, each item is posted as a GitHub Issue and GitHub e-mails it to
     the repository owner (and anyone named in the NOTIFY_MENTION variable), because the issue @mentions them.

  python notify.py          check for new items and email them
  python notify.py --test   send a test email (with the latest announcements as a sample); changes nothing
"""
import json, os, sys, re, smtplib, ssl, hashlib, time
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from email.utils import formatdate
import xml.etree.ElementTree as ET
import requests
import fetch_filings as ff                       # same folder: NSE session handling

SYMBOL, SCRIP = ff.SYMBOL, ff.SCRIP
STATE_FILE = "notify_state.json"
MAIL_TO = os.environ.get("MAIL_TO") or "simran.bhaya@ganeshhousing.co.in"
MAX_PER_RUN = 15                                 # never send more than this many separate emails in one run
KEEP = 600                                       # remembered ids per source

# ------------------------------------------------------------------ email
def issue_mail(subject, body):
    """Post the message as a GitHub Issue; GitHub then e-mails everyone who is @mentioned."""
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not (token and repo):
        raise RuntimeError("Nothing to send with: add the SMTP_* secrets, or run this on GitHub Actions so it can post issues.")
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER") or repo.split("/")[0]
    names = [n.strip().lstrip("@") for n in (os.environ.get("NOTIFY_MENTION") or owner).replace(";", ",").split(",") if n.strip()]
    text = " ".join("@" + n for n in names) + "\n\n" + body
    r = requests.post(f"https://api.github.com/repos/{repo}/issues", timeout=40,
                      headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                      json={"title": subject[:240], "body": text[:60000]})
    if r.status_code >= 300:
        raise RuntimeError(f"GitHub refused the issue ({r.status_code}): {r.text[:200]}")

def script_mail(subject, body, to):
    """Send through the Google Apps Script web app that runs under the Gmail account."""
    r = requests.post(os.environ["APPS_SCRIPT_URL"], timeout=90, allow_redirects=True,
                      json={"key": os.environ.get("APPS_SCRIPT_KEY", ""), "to": to, "subject": subject, "body": body})
    try: res = r.json()
    except ValueError: raise RuntimeError(f"The Apps Script did not answer properly (HTTP {r.status_code}): {r.text[:160]}")
    if not res.get("ok"): raise RuntimeError("The Apps Script refused the message: " + str(res.get("error")))

def send_mail(subject, body, to=None):
    host, user, pw = os.environ.get("SMTP_HOST"), os.environ.get("SMTP_USER"), os.environ.get("SMTP_PASS")
    port = int(os.environ.get("SMTP_PORT") or 587)
    if os.environ.get("APPS_SCRIPT_URL"):
        return script_mail(subject, body, to or MAIL_TO)
    if not (host and user and pw):
        return issue_mail(subject, body)
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.environ.get("MAIL_FROM") or user
    msg["To"] = to or MAIL_TO
    msg["Date"] = formatdate(localtime=True)
    msg.set_content(body)
    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=ctx, timeout=60) as s:
            s.login(user, pw); s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=60) as s:
            s.ehlo(); s.starttls(context=ctx); s.ehlo(); s.login(user, pw); s.send_message(msg)

# ------------------------------------------------------------------ sources
def nse_announcements():
    """Latest NSE announcements, with the text exactly as NSE shows it."""
    host = ff.HOSTS[0]
    to, frm = date.today(), date.today() - timedelta(days=3)
    code, data, err = ff.get_json(host, "/api/corporate-announcements", params={
        "index": "equities", "symbol": SYMBOL,
        "from_date": frm.strftime("%d-%m-%Y"), "to_date": to.strftime("%d-%m-%Y")}, tries=3)
    if data is None:
        print(f"NSE announcements: not available ({err[:80]})")
        return None
    out = []
    for a in data:
        when = (a.get("an_dt") or a.get("sort_date") or "").strip()
        uid = str(a.get("seq_id") or "") or hashlib.sha1(f"{when}|{a.get('desc')}|{a.get('attchmntFile')}".encode()).hexdigest()[:16]
        out.append({"id": "nse:" + uid, "when": when,
                    "subject": f"[NSE] GANESH HOUSING LIMITED – {a.get('desc') or 'Announcement'}",
                    "body": (f"NSE announcement — GANESH HOUSING LIMITED ({SYMBOL})\n"
                             f"Date and time : {when}\n"
                             f"Subject       : {a.get('desc') or ''}\n\n"
                             f"{(a.get('attchmntText') or '').strip()}\n\n"
                             f"Attachment    : {a.get('attchmntFile') or 'none'}"
                             + (f"  ({a.get('fileSize')})" if a.get('fileSize') else "") + "\n"
                             f"Source        : https://www.nseindia.com/get-quote/equity/{SYMBOL}\n")})
    print(f"NSE announcements: {len(out)} in the last 3 days")
    return out

def bse_announcements():
    """BSE announcements. BSE usually refuses GitHub's servers (403); then this is skipped."""
    try:
        s = requests.Session(); s.headers.update(ff.BSE_HEADERS)
        r = s.get("https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w", timeout=30, params={
            "pageno": 1, "strCat": "-1", "strPrevDate": (date.today() - timedelta(days=3)).strftime("%Y%m%d"),
            "strScrip": SCRIP, "strSearch": "P", "strToDate": date.today().strftime("%Y%m%d"), "strType": "C", "subcategory": "-1"})
        r.raise_for_status()
        rows = r.json().get("Table") or []
    except Exception as e:
        print(f"BSE announcements: not available ({str(e)[:80]})")
        return None
    out = []
    for a in rows:
        att = a.get("ATTACHMENTNAME") or ""
        uid = str(a.get("NEWSID") or "") or hashlib.sha1(f"{a.get('NEWS_DT')}|{a.get('NEWSSUB')}".encode()).hexdigest()[:16]
        out.append({"id": "bse:" + uid, "when": str(a.get("NEWS_DT") or ""),
                    "subject": f"[BSE] GANESH HOUSING LIMITED – {a.get('NEWSSUB') or 'Announcement'}",
                    "body": (f"BSE announcement — GANESH HOUSING LIMITED ({SCRIP})\n"
                             f"Date and time : {a.get('NEWS_DT') or ''}\n"
                             f"Category      : {a.get('CATEGORYNAME') or ''} / {a.get('SUBCATNAME') or ''}\n\n"
                             f"{(a.get('HEADLINE') or a.get('NEWSSUB') or '').strip()}\n\n"
                             f"Attachment    : " + (("https://www.bseindia.com/xml-data/corpfiling/AttachLive/" + att) if att else "none") + "\n"
                             f"Source        : https://www.bseindia.com/stock-share-price/ganesh-housing-ltd/ganeshhou/{SCRIP}/\n")})
    print(f"BSE announcements: {len(out)} in the last 3 days")
    return out

def sebi_circulars():
    """SEBI circulars from SEBI's RSS feed."""
    try:
        r = requests.get("https://www.sebi.gov.in/sebirss.xml", timeout=40, headers={"User-Agent": ff.UA})
        r.raise_for_status()
        root = ET.fromstring(r.content)
    except Exception as e:
        print(f"SEBI circulars: not available ({str(e)[:80]})")
        return None
    out = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip(); link = (it.findtext("link") or "").strip(); pub = (it.findtext("pubDate") or "").strip()
        if not title: continue
        if not ("/legal/circulars/" in link or "/legal/master-circulars/" in link or "circular" in title.lower()): continue
        out.append({"id": "sebi:" + (link or title), "when": pub,
                    "subject": f"[SEBI circular] {title}",
                    "body": f"New SEBI circular\n\nTitle : {title}\nDate  : {pub}\nLink  : {link}\n"})
    print(f"SEBI circulars: {len(out)} in the feed")
    return out

def nse_circulars():
    """NSE circulars (address not documented; tries the ones the NSE site uses)."""
    host = ff.HOSTS[0]
    for path, params in (("/api/latest-circular", None),
                         ("/api/circulars", {"from_date": (date.today() - timedelta(days=5)).strftime("%d-%m-%Y"), "to_date": date.today().strftime("%d-%m-%Y")})):
        code, data, err = ff.get_json(host, path, params=params, tries=2)
        recs = ff.records_of(data) if data is not None else None
        if not recs:
            continue
        out = []
        for c in recs:
            if not isinstance(c, dict): continue
            title = next((str(c[k]) for k in ("sub", "subject", "circSubject", "title", "circDisplayNo") if c.get(k)), "")
            num = next((str(c[k]) for k in ("circDisplayNo", "circNumber", "circNo") if c.get(k)), "")
            when = next((str(c[k]) for k in ("cirDate", "circDate", "date", "dt") if c.get(k)), "")
            link = next((str(c[k]) for k in ("circFilelink", "fileLink", "link", "attachment") if str(c.get(k) or "").startswith("http")), "")
            if not (title or num): continue
            out.append({"id": "nsec:" + (num or hashlib.sha1((title + when).encode()).hexdigest()[:14]), "when": when,
                        "subject": f"[NSE circular] {num + ' – ' if num else ''}{title}",
                        "body": f"New NSE circular\n\nNumber : {num}\nSubject: {title}\nDate   : {when}\nLink   : {link or 'https://www.nseindia.com/resources/exchange-communication-circulars'}\n"})
        if out:
            print(f"NSE circulars: {len(out)} from {path}")
            return out
    print("NSE circulars: not available")
    return None

def bse_circulars():
    """BSE notices and circulars (BSE usually refuses GitHub's servers)."""
    try:
        s = requests.Session(); s.headers.update(ff.BSE_HEADERS)
        r = s.get("https://api.bseindia.com/BseIndiaAPI/api/NoticesCirculars/w", timeout=30, params={
            "pageno": 1, "strCat": "-1", "strPrevDate": (date.today() - timedelta(days=5)).strftime("%Y%m%d"),
            "strToDate": date.today().strftime("%Y%m%d"), "strSearch": "P", "strType": "C", "subcategory": "-1"})
        r.raise_for_status(); rows = r.json().get("Table") or []
    except Exception as e:
        print(f"BSE circulars: not available ({str(e)[:80]})")
        return None
    out = []
    for a in rows:
        title = str(a.get("NOTICE_SUBJECT") or a.get("SUBJECT") or a.get("NEWSSUB") or "").strip()
        no = str(a.get("NOTICE_NO") or a.get("NOTICENO") or "")
        when = str(a.get("NOTICE_DATE") or a.get("NEWS_DT") or "")
        att = a.get("ATTACHMENTNAME") or ""
        out.append({"id": "bsec:" + (no or hashlib.sha1((title + when).encode()).hexdigest()[:14]), "when": when,
                    "subject": f"[BSE circular] {no + ' – ' if no else ''}{title}",
                    "body": f"New BSE notice / circular\n\nNumber : {no}\nSubject: {title}\nDate   : {when}\nLink   : " +
                            (("https://www.bseindia.com/markets/MarketInfo/DispNewNoticesCirculars.aspx?page=" + no) if no else "https://www.bseindia.com/markets/MarketInfo/NoticesCirculars.aspx") + "\n"})
    print(f"BSE circulars: {len(out)}")
    return out

SOURCES = [("nse_announcements", nse_announcements), ("bse_announcements", bse_announcements),
           ("sebi_circulars", sebi_circulars), ("nse_circulars", nse_circulars), ("bse_circulars", bse_circulars)]

# ------------------------------------------------------------------ main
def load_state():
    try: return json.load(open(STATE_FILE, encoding="utf-8"))
    except Exception: return {}

def run_test():
    lines = ["This is a test email from the Ganesh Housing compliance notifier.", "",
             f"Sent to: {MAIL_TO}", f"Time   : {datetime.now():%d %b %Y %H:%M}", "",
             "From now on you will receive:",
             " - every new NSE / BSE announcement of the company, with the exact text shown on the exchange",
             " - every new NSE, BSE and SEBI circular", "",
             "Here is how an announcement email looks (the most recent one on NSE):", "-" * 60]
    ann = nse_announcements()
    if ann:
        a = sorted(ann, key=lambda x: x["when"])[-1]
        lines += [a["subject"], "", a["body"]]
    else:
        lines.append("(NSE could not be reached from this run, so no sample is shown.)")
    send_mail("TEST – Ganesh Housing compliance notifier", "\n".join(lines))
    print("Test email sent to", MAIL_TO)

def main():
    if "--test" in sys.argv:
        run_test(); return
    state = load_state(); first = not state
    sent, new_total, failed_sources = 0, 0, []
    queue = []
    for name, fn in SOURCES:
        items = fn()
        if items is None:
            failed_sources.append(name); continue
        seen = set(state.get(name, []))
        fresh = [i for i in items if i["id"] not in seen]
        if first or name not in state:
            print(f"{name}: baseline of {len(items)} items recorded, nothing emailed")
        else:
            queue += fresh
            new_total += len(fresh)
        state[name] = (list(seen) + [i["id"] for i in items if i["id"] not in seen])[-KEEP:]
    queue.sort(key=lambda x: x["when"])
    for item in queue[:MAX_PER_RUN]:
        send_mail(item["subject"], item["body"]); sent += 1; time.sleep(1)
    if len(queue) > MAX_PER_RUN:
        rest = queue[MAX_PER_RUN:]
        send_mail(f"{len(rest)} more new announcements / circulars", "\n".join(f"- {i['subject']}  ({i['when']})" for i in rest)); sent += 1
    if first:
        try:
            send_mail("Ganesh Housing compliance notifier is now active",
                      "The notifier is running. From now on you will be emailed every new NSE / BSE announcement of the company "
                      "(exact text as shown) and every new NSE, BSE and SEBI circular.\n\n"
                      "Sources that could not be read in this first run: " + (", ".join(failed_sources) or "none") + "\n"
                      "(BSE usually refuses GitHub's servers; the NSE announcements normally cover the same filings.)")
            sent += 1
        except Exception as e:
            print("Activation email not sent:", e)
    json.dump(state, open(STATE_FILE, "w", encoding="utf-8"), indent=1)
    print(f"Done: {new_total} new item(s), {sent} email(s) sent. Unavailable sources: {failed_sources or 'none'}")

if __name__ == "__main__":
    main()
