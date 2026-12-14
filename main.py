import argparse
import hashlib
import html
import json
import logging
import os
import re
import smtplib
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import feedparser
import requests
import trafilatura
import yaml
from bs4 import BeautifulSoup
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
(ROOT / "data").mkdir(exist_ok=True)
(ROOT / "logs").mkdir(exist_ok=True)
(ROOT / "output").mkdir(exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.FileHandler(ROOT / "logs" / "agent.log", encoding="utf-8"),
        logging.StreamHandler()
    ]
)
log = logging.getLogger("geopolitical_agent")

def load_config():
    with open(ROOT / "config" / "settings.yaml", encoding="utf-8") as f:
        settings = yaml.safe_load(f)
    with open(ROOT / "config" / "sources.yaml", encoding="utf-8") as f:
        sources = yaml.safe_load(f)
    return settings, sources

def reporting_window(edition, tz_name):
    tz = ZoneInfo(tz_name)
    now = datetime.now(tz)
    today = now.date()
    if edition == "morning":
        start = datetime.combine(today - timedelta(days=1), datetime.min.time(), tz)
        start = start.replace(hour=17, minute=30)
        end = datetime.combine(today, datetime.min.time(), tz).replace(hour=6)
    else:
        start = datetime.combine(today, datetime.min.time(), tz).replace(hour=6)
        end = datetime.combine(today, datetime.min.time(), tz).replace(hour=17, minute=30)
    return start, end

def db_connect(settings):
    path = ROOT / settings["storage"]["database_path"]
    path.parent.mkdir(exist_ok=True, parents=True)
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE IF NOT EXISTS sent_stories (
        title_hash TEXT, url TEXT, sent_at TEXT, edition TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS runs (
        edition TEXT, window_start TEXT, window_end TEXT, status TEXT,
        story_count INTEGER, PRIMARY KEY(edition,window_start,window_end))""")
    con.commit()
    return con

def hash_title(title):
    clean = re.sub(r"[^a-z0-9 ]", "", title.lower()).strip()
    return hashlib.sha256(clean.encode()).hexdigest()

def seen_before(con, item, days):
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    row = con.execute(
        "SELECT 1 FROM sent_stories WHERE (url=? OR title_hash=?) AND sent_at>? LIMIT 1",
        (item["url"], hash_title(item["title"]), cutoff)
    ).fetchone()
    return row is not None

def already_sent(con, edition, start, end):
    row = con.execute(
        "SELECT status FROM runs WHERE edition=? AND window_start=? AND window_end=?",
        (edition, start.isoformat(), end.isoformat())
    ).fetchone()
    return bool(row and row[0] == "sent")

def collect_rss(feeds, start, end, settings):
    results = []
    headers = {"User-Agent": settings["news"]["user_agent"]}
    timeout = settings["agent"]["request_timeout_seconds"]
    def fetch(feed):
        found = []
        try:
            r = requests.get(feed["url"], timeout=timeout, headers=headers)
            r.raise_for_status()
            parsed = feedparser.parse(r.content)
            for e in parsed.entries:
                title, url = (e.get("title") or "").strip(), (e.get("link") or "").strip()
                if not title or not url:
                    continue
                dt = None
                try:
                    raw = e.get("published") or e.get("updated")
                    if raw:
                        dt = parsedate_to_datetime(raw)
                    elif e.get("published_parsed"):
                        import calendar
                        dt = datetime.fromtimestamp(calendar.timegm(e.published_parsed), timezone.utc)
                except Exception:
                    pass
                if dt and dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if dt and not (start.astimezone(timezone.utc) <= dt.astimezone(timezone.utc) < end.astimezone(timezone.utc)):
                    continue
                found.append({"title": title, "url": url, "source": feed["name"],
                              "published": dt.isoformat() if dt else "",
                              "snippet": e.get("summary", "")[:5000], "origin": "RSS"})
        except Exception as exc:
            log.warning("RSS failed (%s): %s", feed["name"], exc)
        return found
    with ThreadPoolExecutor(max_workers=min(5, max(1, len(feeds)))) as pool:
        futures = [pool.submit(fetch, f) for f in feeds]
        for future in as_completed(futures):
            results.extend(future.result())
    return results

def collect_gdelt(groups, start, end, settings):
    results = []
    endpoint = "https://api.gdeltproject.org/api/v2/doc/doc"
    start_utc = start.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S")
    end_utc = end.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S")
    for group in groups:
        params = {
            "query": group["query"], "mode": "ArtList", "format": "json",
            "sort": "HybridRel",
            "maxrecords": settings["news"]["gdelt_max_records_per_query"],
            "startdatetime": start_utc, "enddatetime": end_utc
        }
        try:
            r = requests.get(endpoint, params=params,
                timeout=settings["agent"]["request_timeout_seconds"],
                headers={"User-Agent": settings["news"]["user_agent"]})
            r.raise_for_status()
            for a in r.json().get("articles", []):
                if a.get("title") and a.get("url"):
                    results.append({
                        "title": a["title"].strip(), "url": a["url"],
                        "source": a.get("domain") or group["name"],
                        "published": a.get("seendate", ""),
                        "snippet": a.get("snippet", "")[:5000], "origin": "GDELT"
                    })
        except Exception as exc:
            log.warning("GDELT search failed (%s): %s", group["name"], exc)
    return results

def collect_news(settings, sources, start, end):
    items = collect_rss(sources.get("rss_feeds", []), start, end, settings)
    if settings["news"].get("gdelt_enabled", True):
        items += collect_gdelt(sources.get("gdelt_queries", []), start, end, settings)
    unique, urls = [], set()
    for item in items:
        key = item["url"].split("#")[0].rstrip("/").lower()
        if key not in urls:
            urls.add(key)
            unique.append(item)
    return unique

def extract_article(item, settings):
    text = ""
    try:
        r = requests.get(item["url"], timeout=settings["agent"]["request_timeout_seconds"],
            headers={"User-Agent": settings["news"]["user_agent"]})
        r.raise_for_status()
        text = trafilatura.extract(r.text, include_comments=False,
                                   include_tables=False, favor_precision=True) or ""
    except Exception as exc:
        log.info("Full extraction unavailable (%s): %s", item["url"], exc)
    if len(text) < settings["news"]["minimum_article_characters"]:
        snippet = BeautifulSoup(item.get("snippet", ""), "html.parser").get_text(" ", strip=True)
        if len(snippet) > len(text):
            text = snippet
        item["content_basis"] = "available excerpt" if text else "headline only"
    else:
        item["content_basis"] = "extracted article text"
    item["text"] = text[:14000]
    return item

SYSTEM_PROMPT = """You are an evidence-disciplined geopolitical news editor.
Use only the supplied headline and article text. Never add facts from memory.
Do not invent dates, casualty figures, military outcomes, motives or quotations.
Attribute allegations and official claims to the actor making them.
Return valid JSON only with keys: category, headline, summary, significance,
actors, status, caveat. Summary must contain 3 or 4 concise sentences.
Significance is an integer from 1 to 10. Actors is an array.
Status must be reported, official_claim, developing, or unclear.
Caveat is a short string or empty. If the text is only an excerpt, state that.
Do not make predictions. Do not present interpretation as established fact."""

def fallback_summary(item):
    raw = BeautifulSoup(item.get("text", ""), "html.parser").get_text(" ", strip=True)
    parts = re.split(r"(?<=[.!?])\s+", re.sub(r"\s+", " ", raw))
    summary = " ".join(parts[:3]).strip()
    if not summary:
        summary = "The available source provides a headline but insufficient article text for a reliable summary. Open the original report for details."
    return {"category": "International affairs", "headline": item["title"],
            "summary": summary, "significance": 5, "actors": [],
            "status": "unclear", "caveat": "Automated summary unavailable; verify using the original source."}

def summarise(item, settings):
    text = item.get("text") or item.get("snippet") or ""
    if len(text.strip()) < 100:
        return fallback_summary(item)
    cfg = settings["ollama"]
    payload = {
        "model": cfg["model"], "stream": False, "format": "json",
        "options": {"temperature": cfg["temperature"], "num_ctx": cfg["num_ctx"],
                    "num_predict": cfg["num_predict"]},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": (
                "CONTENT BASIS: " + item.get("content_basis", "unknown") +
                "\nSOURCE: " + item.get("source", "unknown") +
                "\nHEADLINE: " + item["title"] + "\nARTICLE TEXT:\n" + text[:11000]
            )}
        ]
    }
    try:
        r = requests.post(cfg["base_url"].rstrip("/") + "/api/chat",
                          json=payload, timeout=cfg["timeout_seconds"])
        r.raise_for_status()
        data = json.loads(r.json()["message"]["content"])
        data["headline"] = str(data.get("headline") or item["title"])
        data["summary"] = re.sub(r"\s+", " ", str(data.get("summary", ""))).strip()
        data["significance"] = max(1, min(10, int(data.get("significance", 5))))
        data["actors"] = data.get("actors") if isinstance(data.get("actors"), list) else []
        if data.get("status") not in ["reported", "official_claim", "developing", "unclear"]:
            data["status"] = "unclear"
        if not data["summary"]:
            return fallback_summary(item)
        return data
    except Exception as exc:
        log.warning("Ollama summary failed for '%s': %s", item["title"], exc)
        return fallback_summary(item)

def make_email(stories, edition, start, end, settings):
    label = "MORNING" if edition == "morning" else "EVENING"
    subject = f'{settings["email"]["subject_prefix"]} {label} EDITION | {end:%d %B %Y}'
    sections, plain_sections = [], []
    for i, item in enumerate(stories, 1):
        ai = item["ai"]
        summary = re.split(r"(?<=[.!?])\s+", ai["summary"].strip())
        summary = "<br>".join(html.escape(s.strip()) for s in summary[:4] if s.strip())
        actors = ", ".join(str(a) for a in ai.get("actors", [])[:8]) or "Not specified"
        caveat = f'<p style="color:#8a5a00;font-size:12px">Note: {html.escape(str(ai.get("caveat","")))}</p>' if ai.get("caveat") else ""
        sections.append(f"""
        <section style="padding:17px 0;border-bottom:1px solid #e5e7eb">
          <div style="font-size:11px;color:#64748b;text-transform:uppercase">
            {i:02d} · {html.escape(str(ai.get("category","International affairs")))}
            · Significance {ai.get("significance",5)}/10
          </div>
          <h2 style="font-size:18px;line-height:1.4;color:#111827">{html.escape(str(ai.get("headline",item["title"])))}</h2>
          <p style="font-size:14px;line-height:1.75;color:#273449">{summary}</p>
          <p style="font-size:12px;color:#64748b"><b>Actors:</b> {html.escape(actors)}
          · <b>Basis:</b> {html.escape(item.get("content_basis","unknown"))}</p>
          {caveat}
          <p style="font-size:12px"><b>Source:</b> {html.escape(item["source"])} ·
          <a href="{html.escape(item["url"], quote=True)}">Read original article</a></p>
        </section>""")
        plain_sections.append(f'{i}. {ai.get("headline",item["title"])}\n{ai["summary"]}\nSource: {item["source"]} — {item["url"]}')
    if not sections:
        sections.append("<p>No qualifying stories were found in this reporting window. Review logs for source errors.</p>")
    note = ("<p style='font-size:11px;color:#64748b'>Summaries are generated locally from source text or available excerpts. "
            "Significance scores are editorial estimates. Verify material claims against original reporting and primary sources.</p>"
            if settings["report"].get("include_methodology_note", True) else "")
    body = f"""<!doctype html><html><body style="margin:0;background:#f3f4f6;font-family:Arial,sans-serif">
    <main style="max-width:760px;margin:24px auto;background:#fff;padding:28px 32px">
    <div style="font-size:11px;letter-spacing:.12em;color:#64748b">GEOPOLITICAL INTELLIGENCE DAILY</div>
    <h1 style="font-size:25px;color:#111827">{label} BRIEFING</h1>
    <p style="font-size:13px;color:#64748b">{end:%d %B %Y} · Coverage: {start:%d %b %H:%M} – {end:%d %b %H:%M} IST</p>
    <p style="font-size:13px;color:#475569">{len(stories)} selected stories</p>
    {''.join(sections)}{note}
    <p style="font-size:10px;color:#94a3b8;border-top:1px solid #e5e7eb;padding-top:14px">Automated personal research briefing. Not a substitute for primary-source verification.</p>
    </main></body></html>"""
    plain = f"{label} BRIEFING — {end:%d %B %Y}\nCoverage: {start} to {end}\n\n" + "\n\n".join(plain_sections)
    return subject, plain, body

def send_email(subject, plain, body, settings, dry_run=False):
    username = os.getenv("SMTP_USERNAME", "").strip()
    password = os.getenv("SMTP_APP_PASSWORD", "").replace(" ", "").strip()
    recipient = (settings["email"].get("recipient") or os.getenv("EMAIL_TO", "")).strip()
    sender = (os.getenv("EMAIL_FROM") or username).strip()
    host = os.getenv("SMTP_HOST") or settings["email"]["smtp_host"]
    port = int(os.getenv("SMTP_PORT") or settings["email"]["smtp_port"])
    if dry_run:
        return "dry-run"
    if not all([username, password, recipient, sender]):
        raise RuntimeError("Configure SMTP_USERNAME, SMTP_APP_PASSWORD, EMAIL_FROM and EMAIL_TO in .env")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f'{settings["email"]["sender_name"]} <{sender}>'
    msg["To"] = recipient
    msg.set_content(plain)
    msg.add_alternative(body, subtype="html")
    with smtplib.SMTP(host, port, timeout=30) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(username, password)
        server.send_message(msg)
    return "sent"

def test_email(settings):
    subject, plain, body = "Geopolitical Agent SMTP Test", "SMTP test successful.", "<p>SMTP test successful.</p>"
    send_email(subject, plain, body, settings)
    log.info("Test email sent.")

def run(edition, dry_run=False, force=False):
    settings, sources = load_config()
    start, end = reporting_window(edition, settings["agent"]["timezone"])
    con = db_connect(settings)
    if already_sent(con, edition, start, end) and not force:
        log.info("This edition/window has already been sent. Skipping.")
        return
    log.info("Starting %s edition: %s -> %s", edition, start, end)
    candidates = collect_news(settings, sources, start, end)
    log.info("Collected %d article candidates.", len(candidates))
    candidates = candidates[:settings["news"]["max_candidates"]]
    extracted = []
    with ThreadPoolExecutor(max_workers=settings["agent"]["article_workers"]) as pool:
        futures = [pool.submit(extract_article, x, settings) for x in candidates]
        for f in as_completed(futures):
            try:
                extracted.append(f.result())
            except Exception as exc:
                log.warning("Extraction worker failed: %s", exc)
    # Near-duplicate title filter.
    from difflib import SequenceMatcher
    unique = []
    for item in sorted(extracted, key=lambda x: len(x.get("text","")), reverse=True):
        title = re.sub(r"[^a-z0-9 ]", "", item["title"].lower())
        if any(SequenceMatcher(None, title, re.sub(r"[^a-z0-9 ]", "", old["title"].lower())).ratio() >= 0.91 for old in unique):
            continue
        if not seen_before(con, item, settings["storage"]["dedupe_days"]):
            unique.append(item)
    unique = unique[:settings["news"]["max_to_summarise"]]
    stories = []
    for n, item in enumerate(unique, 1):
        log.info("Summarising %d/%d: %s", n, len(unique), item["title"][:100])
        item["ai"] = summarise(item, settings)
        stories.append(item)
    threshold = settings["report"]["min_significance"]
    filtered = [s for s in stories if s["ai"].get("significance", 5) >= threshold]
    if len(filtered) >= min(5, len(stories)):
        stories = filtered
    stories.sort(key=lambda x: x["ai"].get("significance", 5), reverse=True)
    stories = stories[:settings["report"]["max_stories"]]
    subject, plain, body = make_email(stories, edition, start, end, settings)
    stamp = datetime.now(ZoneInfo(settings["agent"]["timezone"])).strftime("%Y%m%d_%H%M%S")
    (ROOT / "output" / f"{edition}_{stamp}.html").write_text(body, encoding="utf-8")
    (ROOT / "output" / f"{edition}_{stamp}.txt").write_text(plain, encoding="utf-8")
    result = send_email(subject, plain, body, settings, dry_run)
    status = "dry_run" if dry_run else "sent"
    if not dry_run:
        now = datetime.now(timezone.utc).isoformat()
        for s in stories:
            con.execute("INSERT INTO sent_stories VALUES(?,?,?,?)",
                        (hash_title(s["title"]), s["url"], now, edition))
    con.execute("""INSERT INTO runs VALUES(?,?,?,?,?)
        ON CONFLICT(edition,window_start,window_end)
        DO UPDATE SET status=excluded.status, story_count=excluded.story_count""",
        (edition, start.isoformat(), end.isoformat(), status, len(stories)))
    con.commit()
    log.info("%s: %d stories; status=%s", edition, len(stories), result)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--edition", choices=["morning","evening"], default="morning")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--test-email", action="store_true")
    args = parser.parse_args()
    settings, _ = load_config()
    if args.test_email:
        test_email(settings)
    else:
        run(args.edition, args.dry_run, args.force)

if __name__ == "__main__":
    main()
