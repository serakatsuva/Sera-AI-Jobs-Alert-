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
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
SEEN_FILE = ROOT / "data" / "seen.json"
JOBS_FILE = ROOT / "docs" / "jobs.json"
REMIND_FILE = ROOT / "data" / "reminded.json"
TODAY = datetime.now(timezone.utc).date()


def days_left(j):
    try:
        return (datetime.strptime(j["deadline"], "%Y-%m-%d").date() - TODAY).days
    except (ValueError, KeyError, TypeError):
        return None


def expired(j):
    d = days_left(j)
    return d is not None and d < 0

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


def job(title, org, location, url, source, posted="", deadline="", desc="", grade=""):
    return {
        "grade": clean(grade, 40),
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


MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def norm_date(txt):
    """'06/27/2026 23:59' | '15 Dec 2026' | '2026-12-15' | 'Tue, 01 Dec 2026 …' -> '2026-12-15'."""
    txt = (txt or "").strip()
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", txt)
    if m:
        return m.group(0)
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", txt)
    if m:
        return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    m = re.search(r"(\d{1,2})\s+([A-Za-z]{3})[a-z]*\.?,?\s+(\d{4})", txt)
    if m and m.group(2).lower() in MONTHS:
        return f"{m.group(3)}-{MONTHS[m.group(2).lower()]:02d}-{int(m.group(1)):02d}"
    m = re.search(r"([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})", txt)
    if m and m.group(1).lower() in MONTHS:
        return f"{m.group(3)}-{MONTHS[m.group(1).lower()]:02d}-{int(m.group(2)):02d}"
    return ""


def fields(raw):
    """Lit les lignes 'Libellé : valeur' d'une description RSS (UN Careers, ReliefWeb)."""
    t = re.sub(r"(?i)<br\s*/?>|</(div|p|li|tr|h\d)>", "\n", raw or "")
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    out = {}
    for line in t.split("\n"):
        if ":" in line:
            k, v = line.split(":", 1)
            k, v = k.strip().lower(), re.sub(r"\s+", " ", v).strip()
            if k and v and len(k) < 30 and k not in out:
                out[k] = v
    return out


def pick(f, *keys):
    for k in keys:
        if f.get(k):
            return f[k]
    return ""


GRADE_RE = re.compile(
    r"(?<![\w-])(P-?[1-5]|D-?[12]|NO-?[A-D]|NO[A-D]|NO-?[1-4]|G-?[1-7]|GS-?[1-7]|SB-?[1-5]|"
    r"LICA-?\d{1,2}|IICA-?[1-3]|NPSA-?\d{1,2}|IPSA-?\d{1,2}|ICS-?\d{1,2}|SSA)(?![\w])")
GRADE_WORDS = [("international uv", "UNV (International)"), ("national uv", "UNV (National)"),
               ("un volunteer", "UNV"), ("unv", "UNV"), ("consultan", "Consultant"),
               ("internship", "Intern"), ("intern", "Intern")]


def guess_grade(j, raw=""):
    if j.get("grade"):
        return j["grade"]
    m = GRADE_RE.search(j["title"]) or GRADE_RE.search(clean(raw)[:3000])
    if m:
        return m.group(1).upper().replace("NOA", "NO-A").replace("NOB", "NO-B") \
            .replace("NOC", "NO-C").replace("NOD", "NO-D")
    low = j["title"].lower()
    for w, label in GRADE_WORDS:
        if w in low:
            return label
    for w in ("senior", "lead", "head of", "chief", "director"):
        if w in low:
            return "Senior"
    for w in ("assistant", "junior", "associate"):
        if w in low:
            return w.capitalize()
    return "Not specified"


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
        raw = it.findtext("description", "") or ""
        f = fields(raw)
        title = it.findtext("title", "")
        org = pick(f, "organization", "department/office", "source", "organisation") or name
        loc = pick(f, "duty station", "country", "location", "city")
        if "duty station" in f and f.get("country") and f["country"] not in loc:
            loc = f"{loc}, {f['country']}"
        j = job(title, org, loc, it.findtext("link", ""), name,
                norm_date(pick(f, "posted", "posting date", "date posted") or it.findtext("pubDate", "")),
                norm_date(pick(f, "deadline", "closing date", "closing", "application deadline")),
                desc=raw, grade=pick(f, "level", "grade", "category and level"))
        if not j["deadline"]:
            m = re.search(r"(?i)(closing date|deadline|apply by|date limite)\W{0,5}(.{0,40})", clean(raw))
            if m:
                j["deadline"] = norm_date(m.group(2))
        if pick(f, "years of experience", "experience") and j["grade"] == "":
            j["exp"] = pick(f, "years of experience", "experience")
        j["grade"] = guess_grade(j, raw)
        out.append(j)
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
    humanitarian = j["source"].startswith(("ReliefWeb", "UN Careers"))
    return humanitarian and any(has(k, text) for k in CONFIG["strong_keywords"])


def priority(j):
    """Met en avant RDC / Afrique / humanitaire."""
    t = f"{j['title']} {j['location']} {j['org']} {j['desc']}".lower()
    return sum(1 for k in CONFIG["priority_keywords"] if has(k, t))


# ---------------------------------------------------------------- telegram
def tg(method, **params):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    data = urllib.parse.urlencode(params).encode()
    for attempt in range(4):  # réessaie si Telegram coupe la connexion
        try:
            return json.loads(http_get(url, data=data))
        except urllib.error.HTTPError as e:
            if e.code == 429:  # trop de messages : on attend
                time.sleep(int(e.headers.get("Retry-After", 5)) + 1)
            elif attempt == 3 or e.code < 500:
                raise
        except Exception:
            if attempt == 3:
                raise
        time.sleep(3 * (attempt + 1))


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


def fmt_date(d):
    try:
        return datetime.strptime(d, "%Y-%m-%d").strftime("%d %b %Y")
    except ValueError:
        return d or "Not specified"


ICON_URL = os.getenv("ICON_URL") or \
    f"https://raw.githubusercontent.com/{os.getenv('GITHUB_REPOSITORY', 'serakatsuva/Sera-AI-Jobs-Alert-')}/main/docs/banner.png"
ICON_ID = None  # réutilisé après le premier envoi (plus rapide)


def urgency(j):
    d = days_left(j)
    if d is None or d > 3:
        return ""
    return " — 🔥 <b>closes today!</b>" if d == 0 else f" — 🔥 <b>{d} day{'s' if d > 1 else ''} left</b>"


def send(j, header=""):
    global ICON_ID
    flag = ""
    loc = j["location"] if j["location"] != "Non précisé" else "Not specified"
    grade = j.get("grade") or "Not specified"
    lines = [
        f"{header}{flag}<b>{html.escape(j['title'])}</b>",
        "",
        f"🏢 <b>Organization:</b> {html.escape(j['org'] or 'Not specified')}",
        f"🎖 <b>Grade:</b> {html.escape(grade)}",
        f"📍 <b>Location:</b> {html.escape(loc)}",
        f"⏳ <b>Deadline:</b> {fmt_date(j['deadline'])}{urgency(j)}",
        f"🔗 <b>Apply:</b> {html.escape(j['url'])}",
        f"📰 <b>Source:</b> {html.escape(j['source'])}",
        "",
        "<i>🍀 Ser@ AI EXPERT wishes you good luck with your application!</i>",
    ]
    caption = "\n".join(lines)
    if len(caption) > 1024:  # limite Telegram pour une légende de photo
        lines[0] = f"{flag}<b>{html.escape(j['title'][:150])}</b>"
        lines[6] = f"🔗 <b>Apply:</b> <a href=\"{html.escape(j['url'])}\">open the job</a>"
        caption = "\n".join(lines)
    share_text = f"{j['title']} – {grade} – {loc} – Deadline: {fmt_date(j['deadline'])}\nShared via Ser@ AI EXPERT Jobs Alert"
    share = "https://t.me/share/url?" + urllib.parse.urlencode({"url": j["url"], "text": share_text})
    keyboard = json.dumps({"inline_keyboard": [[
        {"text": "🔗 Apply", "url": j["url"]},
        {"text": "📤 Share", "url": share},
    ]]})
    try:
        r = tg("sendPhoto", chat_id=CHAT_ID, photo=ICON_ID or ICON_URL, caption=caption,
               parse_mode="HTML", reply_markup=keyboard)
        photos = r.get("result", {}).get("photo") or []
        if photos and not ICON_ID:
            ICON_ID = photos[-1]["file_id"]
    except Exception as e:  # si l'icône ne passe pas, on envoie le texte seul
        STATUS["telegram"].append(f"photo refusée, texte envoyé: {e}"[:200])
        tg("sendMessage", chat_id=CHAT_ID, text=caption, parse_mode="HTML",
           disable_web_page_preview="true", reply_markup=keyboard)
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

    for j in all_jobs:
        if not j.get("grade"):
            j["grade"] = guess_grade(j, j.get("desc", ""))
    uniq, keys = {}, set()
    for j in all_jobs:
        # même poste vu sur ReliefWeb et UN Careers -> une seule fois
        k = (re.sub(r"[^a-z0-9]", "", j["title"].lower()), j["deadline"] or j["org"].lower())
        if j["url"] and not expired(j) and matches(j) and j["id"] not in uniq and k not in keys:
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
        if MANUAL and not to_send:  # lancement manuel / mise à jour : aperçu des meilleures
            to_send = relevant[:3]
        if to_send:  # pas de message "rien de neuf" toutes les 4 h
            try:
                tg("sendMessage", chat_id=CHAT_ID,
                   text=f"✅ <b>Ser@ AI EXPERT Jobs Alert</b>\n{len(relevant)} open jobs tracked · "
                        f"<b>{len(new)} new</b>\nSending {len(to_send)} job(s)…", parse_mode="HTML")
            except Exception as e:
                STATUS["telegram"].append(f"message refusé: {e}"[:200])
        for j in to_send:
            try:
                send(j)
                sent += 1
                seen.add(j["id"])
            except Exception as e:
                print(f"  envoi échoué : {e}")
                STATUS["telegram"].append(f"envoi échoué: {e}"[:200])
        # rappel unique 2 jours avant la date limite, pour les postes RDC/Afrique/humanitaires
        reminded = set(json.loads(REMIND_FILE.read_text())) if REMIND_FILE.exists() else set()
        for j in relevant:
            if j["id"] in seen and j["id"] not in reminded and priority(j) and days_left(j) in (1, 2):
                try:
                    send(j, header="⏰ <b>REMINDER — deadline approaching</b>\n")
                    reminded.add(j["id"])
                    STATUS["reminders"] = STATUS.get("reminders", 0) + 1
                except Exception as e:
                    STATUS["telegram"].append(f"rappel échoué: {e}"[:200])
        REMIND_FILE.parent.mkdir(exist_ok=True)
        REMIND_FILE.write_text(json.dumps(sorted(reminded)[-2000:], indent=0))
    else:
        print("  Telegram non configuré : pas d'envoi.")

    STATUS.update(relevant=len(relevant), new=len(new), sent=sent,
                  at=datetime.now(timezone.utc).isoformat(timespec="minutes"))
    (ROOT / "docs" / "status.json").write_text(json.dumps(STATUS, ensure_ascii=False, indent=1))
    # seules les offres vraiment envoyées sont marquées "vues" (les autres partiront au prochain passage)
    if not (TOKEN and CHAT_ID):
        seen |= {j["id"] for j in relevant}
    SEEN_FILE.parent.mkdir(exist_ok=True)
    SEEN_FILE.write_text(json.dumps(sorted(seen)[-5000:], indent=0))

    # page web : on garde les 300 plus récentes
    old = json.loads(JOBS_FILE.read_text()).get("jobs", []) if JOBS_FILE.exists() else []
    allowed = ("ReliefWeb", "UN Careers", "Remotive", "Jobicy")
    merged = {j["id"]: j for j in old
              if j["source"].startswith(allowed) and matches(j) and not expired(j)}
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
