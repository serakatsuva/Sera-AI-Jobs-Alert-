#!/usr/bin/env python3
"""
Sera IA Jobs Alert — IM / Data / AI
Cherche des offres sur plusieurs sources, filtre par mots-clés,
envoie les nouvelles sur Telegram et publie une page web (GitHub Pages).
100 % bibliothèque standard Python : aucune dépendance à installer.
"""
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
SEEN_FILE = ROOT / "data" / "seen.json"
JOBS_FILE = ROOT / "docs" / "jobs.json"

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
RELIEFWEB_APPNAME = os.getenv("RELIEFWEB_APPNAME", "").strip()
UA = "SeraJobsAlert/1.0 (+https://github.com)"
MANUAL = os.getenv("GITHUB_EVENT_NAME") in ("workflow_dispatch", "push")
STATUS = {"token_present": bool(TOKEN), "chat_id_secret": bool(CHAT_ID), "sources": {}, "telegram": []}


# ---------------------------------------------------------------- utils
def http_get(url, data=None, headers=None, timeout=30):
    h = {"User-Agent": UA, "Accept": "*/*"}
    h.update(headers or {})
    if data is not None and not isinstance(data, bytes):
        data = json.dumps(data).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


def clean(text, limit=None):
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = html.unescape(re.sub(r"\s+", " ", text)).strip()
    return text[:limit] if limit else text


def job(title, org, location, url, source, posted="", deadline="", desc=""):
    return {
        "id": url.strip(),
        "title": clean(title, 200),
        "org": clean(org, 120),
        "location": clean(location, 120) or "Non précisé",
        "url": url.strip(),
        "source": source,
        "posted": posted[:10] if posted else "",
        "deadline": deadline[:10] if deadline else "",
        "desc": clean(desc, 600),
    }


# ---------------------------------------------------------------- sources
def src_reliefweb():
    """ReliefWeb (OCHA) — la référence humanitaire. Nécessite un appname approuvé."""
    if not RELIEFWEB_APPNAME:
        print("  ReliefWeb ignoré : secret RELIEFWEB_APPNAME absent.")
        return []
    out = []
    url = f"https://api.reliefweb.int/v2/jobs?appname={urllib.parse.quote(RELIEFWEB_APPNAME)}"
    for theme_q in CONFIG["reliefweb_queries"]:
        body = {
            "query": {"value": theme_q, "operator": "OR"},
            "fields": {"include": ["title", "url", "source.name", "country.name",
                                    "date.created", "date.closing", "body"]},
            "sort": ["date.created:desc"],
            "limit": 50,
        }
        data = json.loads(http_get(url, data=body))
        for it in data.get("data", []):
            f = it.get("fields", {})
            out.append(job(
                f.get("title", ""),
                ", ".join(s.get("name", "") for s in f.get("source", [])),
                ", ".join(c.get("name", "") for c in f.get("country", [])),
                f.get("url", ""), "ReliefWeb",
                f.get("date", {}).get("created", ""),
                f.get("date", {}).get("closing", ""),
                f.get("body", ""),
            ))
    return out


def src_remotive():
    out = []
    for q in ["data", "information management", "machine learning", "gis"]:
        d = json.loads(http_get("https://remotive.com/api/remote-jobs?search=" + urllib.parse.quote(q)))
        for it in d.get("jobs", []):
            out.append(job(it["title"], it.get("company_name", ""),
                           it.get("candidate_required_location", "Remote"),
                           it["url"], "Remotive", it.get("publication_date", ""),
                           desc=it.get("description", "")))
    return out


def src_jobicy():
    out = []
    for tag in ["data", "data-science", "ai", "machine-learning"]:
        d = json.loads(http_get(f"https://jobicy.com/api/v2/remote-jobs?count=50&tag={tag}"))
        for it in d.get("jobs", []):
            out.append(job(it["jobTitle"], it.get("companyName", ""),
                           it.get("jobGeo", "Remote"), it["url"], "Jobicy",
                           it.get("pubDate", ""), desc=it.get("jobExcerpt", "")))
    return out


def src_arbeitnow():
    d = json.loads(http_get("https://www.arbeitnow.com/api/job-board-api"))
    return [job(it["title"], it.get("company_name", ""), it.get("location", ""),
                it["url"], "Arbeitnow",
                datetime.fromtimestamp(it.get("created_at", 0), timezone.utc).isoformat(),
                desc=it.get("description", ""))
            for it in d.get("data", [])]


def src_rss(name, url):
    """Flux RSS/Atom génériques (UNjobs, Impactpool, Devex…) définis dans config.json."""
    root = ET.fromstring(http_get(url).encode("utf-8"))
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out = []
    for it in root.iter("item"):
        out.append(job(it.findtext("title", ""), name, "",
                       it.findtext("link", ""), name,
                       it.findtext("pubDate", ""), desc=it.findtext("description", "")))
    for it in root.findall("a:entry", ns):
        link = it.find("a:link", ns)
        out.append(job(it.findtext("a:title", "", ns), name, "",
                       link.get("href", "") if link is not None else "", name,
                       it.findtext("a:updated", "", ns),
                       desc=it.findtext("a:summary", "", ns)))
    return out


# ---------------------------------------------------------------- filtre
def has(word, text):
    """Mot entier uniquement : 'iom' ne matche pas 'biométrie'."""
    return re.search(r"(?<![\w])" + re.escape(word.lower()) + r"(?![\w])", text) is not None


def matches(j):
    text = f"{j['title']} {j['desc']}".lower()
    title = j["title"].lower()
    if any(has(x, title) for x in CONFIG["exclude_keywords"]):
        return False
    if any(has(k, title) for k in CONFIG["title_keywords"]):
        return True
    # la description ne compte que pour les sources humanitaires (sinon trop de bruit)
    humanitarian = j["source"].startswith(("ReliefWeb", "UNjobs"))
    return humanitarian and any(has(k, text) for k in CONFIG["strong_keywords"])


def priority(j):
    """Met en avant RDC / Afrique / humanitaire."""
    t = f"{j['title']} {j['location']} {j['org']} {j['desc']}".lower()
    return sum(1 for k in CONFIG["priority_keywords"] if has(k, t))


# ---------------------------------------------------------------- telegram
def tg(method, **params):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    data = urllib.parse.urlencode(params).encode()
    return json.loads(http_get(url, data=data))


def resolve_chat_id():
    global CHAT_ID
    if CHAT_ID or not TOKEN:
        return
    try:
        me = tg("getMe").get("result", {})
        STATUS["bot"] = me.get("username")
        upd = tg("getUpdates").get("result", [])
    except Exception as e:
        STATUS["telegram"].append(f"token refusé par Telegram: {e}"[:200])
        return
    STATUS["updates_count"] = len(upd)
    for u in reversed(upd):
        msg = u.get("message") or u.get("channel_post") or {}
        if msg.get("chat", {}).get("id"):
            CHAT_ID = str(msg["chat"]["id"])
            print(f"  Chat ID détecté : {CHAT_ID} (ajoute-le en secret TELEGRAM_CHAT_ID)")
            return
    print("  Aucun chat trouvé : envoie /start à ton bot puis relance.")


def send(j):
    flag = "🇨🇩 " if priority(j) else ""
    lines = [
        f"{flag}<b>{html.escape(j['title'])}</b>",
        f"🏢 {html.escape(j['org'] or '—')}",
        f"📍 {html.escape(j['location'])}",
    ]
    if j["deadline"]:
        lines.append(f"⏳ Clôture : {j['deadline']}")
    lines.append(f"🔗 <a href=\"{html.escape(j['url'])}\">Voir l'offre</a>  ·  <i>{j['source']}</i>")
    tg("sendMessage", chat_id=CHAT_ID, text="\n".join(lines),
       parse_mode="HTML", disable_web_page_preview="true")
    time.sleep(1.1)  # limite Telegram


# ---------------------------------------------------------------- main
def main():
    sources = [("ReliefWeb", src_reliefweb), ("Remotive", src_remotive),
               ("Jobicy", src_jobicy)]
    for name, url in CONFIG.get("rss_feeds", {}).items():
        sources.append((name, lambda n=name, u=url: src_rss(n, u)))

    all_jobs = []
    for name, fn in sources:
        try:
            got = fn()
            print(f"✔ {name}: {len(got)} offres brutes")
            STATUS["sources"][name] = len(got)
            all_jobs += got
        except Exception as e:  # une source en panne ne bloque pas les autres
            print(f"✘ {name}: {e}")
            STATUS["sources"][name] = f"erreur: {e}"[:150]

    uniq, keys = {}, set()
    for j in all_jobs:
        k = (j["title"].lower(), j["org"].lower()) if not j["source"].startswith("ReliefWeb") else j["title"].lower()
        if j["url"] and matches(j) and j["id"] not in uniq and k not in keys:
            uniq[j["id"]] = j
            keys.add(k)
    relevant = sorted(uniq.values(), key=lambda j: j["posted"], reverse=True)
    relevant.sort(key=priority, reverse=True)  # RDC/Afrique d'abord, puis plus récentes
    print(f"→ {len(relevant)} offres pertinentes")

    seen = set(json.loads(SEEN_FILE.read_text())) if SEEN_FILE.exists() else set()
    first_run = not seen
    new = [j for j in relevant if j["id"] not in seen]

    if TOKEN:
        resolve_chat_id()
    STATUS["chat_id_found"] = bool(CHAT_ID)
    sent = 0
    if TOKEN and CHAT_ID:
        to_send = new[: CONFIG["max_per_run"]]
        if MANUAL and not to_send:  # lancement manuel : on montre quand même les meilleures
            to_send = relevant[:5]
        try:
            tg("sendMessage", chat_id=CHAT_ID,
               text=f"✅ Sera AI Jobs Alert : {len(relevant)} offres pertinentes, "
                    f"{len(new)} nouvelles. Envoi de {len(to_send)} offre(s)…")
        except Exception as e:
            STATUS["telegram"].append(f"message refusé: {e}"[:200])
        for j in to_send:
            try:
                send(j)
                sent += 1
            except Exception as e:
                print(f"  envoi échoué : {e}")
                STATUS["telegram"].append(f"envoi échoué: {e}"[:200])
    else:
        print("  Telegram non configuré : pas d'envoi.")

    STATUS.update(relevant=len(relevant), new=len(new), sent=sent,
                  at=datetime.now(timezone.utc).isoformat(timespec="minutes"))
    (ROOT / "docs" / "status.json").write_text(json.dumps(STATUS, ensure_ascii=False, indent=1))
    seen |= {j["id"] for j in relevant}
    SEEN_FILE.parent.mkdir(exist_ok=True)
    SEEN_FILE.write_text(json.dumps(sorted(seen)[-5000:], indent=0))

    # page web : on garde les 300 plus récentes
    old = json.loads(JOBS_FILE.read_text()).get("jobs", []) if JOBS_FILE.exists() else []
    allowed = ("ReliefWeb", "UNjobs", "Remotive", "Jobicy")
    merged = {j["id"]: j for j in old if j["source"].startswith(allowed) and matches(j)}
    merged.update({j["id"]: j for j in relevant})
    jobs = sorted(merged.values(), key=lambda j: j["posted"], reverse=True)[:300]
    for j in jobs:
        j["priority"] = priority(j)
    JOBS_FILE.parent.mkdir(exist_ok=True)
    JOBS_FILE.write_text(json.dumps(
        {"updated": datetime.now(timezone.utc).isoformat(timespec="minutes"), "jobs": jobs},
        ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"✔ {len(new)} nouvelles · page web : {len(jobs)} offres")


if __name__ == "__main__":
    sys.exit(main())
