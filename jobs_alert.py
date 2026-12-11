#!/usr/bin/env python3
"""
Sera IA Jobs Alert — IM / Data / AI
Cherche des offres sur plusieurs sources, filtre par mots-clés,
envoie les nouvelles sur Telegram et publie une page web (GitHub Pages).
100 % bibliothèque standard Python : aucune dépendance à installer.
"""
import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sys
import time
import urllib.parse
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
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
COMMANDS_ONLY = "--commands" in sys.argv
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


def src_workday(name, base, tenant, site, queries):
    """Portails Workday (HCR, PAM…) : recherche par mots-clés puis détail des offres pertinentes."""
    api = f"{base}/wday/cxs/{tenant}/{site}"

    def get(url, data=None):  # Workday limite le débit : on ralentit et on réessaie
        for attempt in range(3):
            try:
                time.sleep(1.5)
                return json.loads(http_get(url, data=data))
            except urllib.error.HTTPError as e:
                if e.code != 429 or attempt == 2:
                    raise
                time.sleep(15 * (attempt + 1))
    found = {}
    for q in queries:
        d = get(api + "/jobs", data={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": q})
        for it in d.get("jobPostings", []):
            found.setdefault(it.get("externalPath", ""), it)
    out = []
    for path, it in list(found.items())[:80]:
        j = job(it.get("title", ""), name, it.get("locationsText", ""), f"{base}/en-US/{site}{path}", name)
        if not matches(j):
            continue
        try:  # détail : date limite, grade, lieu exact
            info = get(api + path).get("jobPostingInfo", {})
            raw = info.get("jobDescription", "")
            j["desc"] = clean(raw, 600)
            j["location"] = clean(info.get("location") or j["location"], 120)
            j["posted"] = (info.get("startDate") or "")[:10]
            m = re.search(r"(?i)(closing date|deadline|date limite)[^0-9a-z]{0,20}(.{0,40})", clean(raw))
            j["deadline"] = norm_date(info.get("endDate") or (m.group(2) if m else ""))
            j["grade"] = guess_grade(j, raw)
        except Exception:
            pass
        out.append(j)
    return out


MANUAL_FILE = ROOT / "data" / "manual_jobs.json"


def src_manual():
    """Offres ajoutées à la main (LinkedIn, WhatsApp…) via /postjob ou data/manual_jobs.json."""
    out = []
    for it in load(MANUAL_FILE, []):
        j = job(it["title"], it.get("org", ""), it.get("location", ""), it["url"], it.get("source", "Ser@ AI EXPERT"),
                it.get("posted", ""), it.get("deadline", ""), it.get("desc", ""), it.get("grade", ""))
        j["manual"] = True
        out.append(j)
    return out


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


REMOTE_SOURCES = ("Remotive", "Jobicy")


def open_to_africa(j):
    """Postes en télétravail : on garde seulement ceux ouverts au monde entier, à l'Afrique ou à l'EMEA."""
    if not j["source"].startswith(REMOTE_SOURCES):
        return True
    loc = j["location"].lower()
    ok = CONFIG.get("remote_allowed_locations", [])
    return any(has(w, loc) for w in ok)


def matches(j):
    if j.get("manual"):  # offres publiées à la main : toujours retenues
        return True
    if not open_to_africa(j):
        return False
    text = f"{j['title']} {j['desc']}".lower()
    title = j["title"].lower()
    if any(has(x, title) for x in CONFIG["exclude_keywords"]):
        return False
    if any(has(k, title) for k in CONFIG["title_keywords"]):
        return True
    # la description ne compte que pour les sources humanitaires (sinon trop de bruit)
    humanitarian = j["source"].startswith(("ReliefWeb", "UN Careers", "UNHCR", "WFP"))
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


# ---------------------------------------------------------------- bot public
OFFSET_FILE = ROOT / "data" / "tg_offset.json"
STORE_FILE = ROOT / "data" / "store.enc"            # abonnés chiffrés (dépôt public)
OLD_SUBS_FILE = ROOT / "data" / "subscribers.json"   # ancien format en clair (migré puis supprimé)
CHANNEL = os.getenv("TELEGRAM_CHANNEL", "").strip()  # ex. @SeraAIJobs (optionnel)
BOT_USERNAME = os.getenv("BOT_USERNAME", "SeraIAJobsAlertIMs_bot")
PROFILE_VERSION = "6"
STORE_KEY_SRC = os.getenv("STORE_KEY", "").strip() or TOKEN


def load(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return default


def save(path, data):
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


# ---- chiffrement (bibliothèque standard : flux SHA-256 + HMAC) -------------
def _key():
    return hashlib.sha256(("sera-store:" + STORE_KEY_SRC).encode()).digest()


def _stream(key, nonce, n):
    out, c = bytearray(), 0
    while len(out) < n:
        out += hashlib.sha256(key + nonce + c.to_bytes(8, "big")).digest()
        c += 1
    return bytes(out[:n])


def encrypt(obj):
    key, data, nonce = _key(), json.dumps(obj, ensure_ascii=False).encode(), secrets.token_bytes(16)
    ct = bytes(a ^ b for a, b in zip(data, _stream(key, nonce, len(data))))
    tag = hmac.new(key, nonce + ct, "sha256").digest()
    return base64.b64encode(nonce + tag + ct).decode()


def decrypt(text):
    key, raw = _key(), base64.b64decode(text)
    nonce, tag, ct = raw[:16], raw[16:48], raw[48:]
    if not hmac.compare_digest(tag, hmac.new(key, nonce + ct, "sha256").digest()):
        raise ValueError("clé incorrecte")
    return json.loads(bytes(a ^ b for a, b in zip(ct, _stream(key, nonce, len(ct)))))


def load_store():
    """Renvoie (store, ok). ok=False -> on ne réécrit surtout pas le fichier."""
    if STORE_FILE.exists():
        try:
            return decrypt(STORE_FILE.read_text().strip()), True
        except Exception as e:
            STATUS["telegram"].append(f"store illisible (token changé ?): {e}"[:200])
            return {"subs": {}}, False
    store = {"subs": load(OLD_SUBS_FILE, {})}
    for cid, s in store["subs"].items():  # le propriétaire = le premier « Seraphin »
        if (s.get("name") or "").lower().startswith("seraphin"):
            store["owner"] = cid
            break
    return store, True


STORE, STORE_OK = load_store() if TOKEN else ({"subs": {}}, False)
SUBS = STORE.setdefault("subs", {})
OWNER = os.getenv("TELEGRAM_CHAT_ID", "").strip() or STORE.get("owner", "")


def save_store():
    if not (TOKEN and STORE_OK):
        return
    STORE_FILE.parent.mkdir(exist_ok=True)
    STORE_FILE.write_text(encrypt(STORE) + "\n")
    if OLD_SUBS_FILE.exists():
        OLD_SUBS_FILE.unlink()  # plus aucun nom en clair sur GitHub


# ---- préférences : domaines, région, langue ---------------------------------
TOPICS = {
    "data": ("📊 Data", ["data", "database", "analyst", "analytics", "business intelligence", "power bi",
                         "dashboard", "data scientist", "data engineer", "données"]),
    "im": ("🗂 IM", ["information management", "information manager", "im officer", "im assistant",
                     "im associate", "im specialist", "reporting officer", "knowledge management",
                     "gestion de l'information", "information systems"]),
    "ict": ("💻 ICT / IT", ["ict", "ict4d", "it officer", "it assistant", "it associate", "it specialist",
                           "it technician", "it support", "information technology", "telecommunications",
                           "telecom", "network engineer", "network administrator", "systems administrator",
                           "system administrator", "software", "developer", "programmer", "cybersecurity",
                           "cyber security", "information security", "cloud", "devops", "erp", "helpdesk",
                           "help desk", "service desk", "sharepoint"]),
    "gis": ("🗺 GIS / Mapping", ["gis", "geospatial", "mapping", "cartograph", "remote sensing", "sig", "dtm",
                                "displacement tracking"]),
    "me": ("📈 M&E / MEAL", ["monitoring", "evaluation", "m&e", "meal", "mel", "suivi-évaluation",
                            "suivi et évaluation", "accountability"]),
    "ai": ("🤖 AI / ML", ["ai", "artificial intelligence", "machine learning", "ml engineer", "data scientist",
                         "llm", "nlp", "deep learning"]),
    "stats": ("📉 Statistics", ["statistic", "statistics", "statistician", "survey", "census", "demograph"]),
}
REGIONS = {"all": "🌍 Worldwide", "africa": "🌍 Africa + remote", "drc": "🇨🇩 DRC + remote"}
DRC_WORDS = ["congo", "drc", "rdc", "kinshasa", "goma", "bunia", "ituri", "kivu", "lubumbashi", "kalemie",
             "kananga", "mbuji-mayi", "kisangani", "uvira", "bukavu", "beni", "butembo", "tanganyika", "kasai"]
AFRICA_WORDS = DRC_WORDS + [
    "africa", "afrique", "algeria", "angola", "benin", "botswana", "burkina", "burundi", "cameroon", "cameroun",
    "cabo verde", "central african", "centrafrique", "chad", "tchad", "comoros", "djibouti", "egypt", "eritrea",
    "eswatini", "ethiopia", "gabon", "gambia", "ghana", "guinea", "guinée", "ivoire", "kenya", "lesotho",
    "liberia", "libya", "madagascar", "malawi", "mali", "mauritania", "mauritius", "morocco", "maroc",
    "mozambique", "namibia", "niger", "nigeria", "rwanda", "senegal", "sénégal", "sierra leone", "somalia",
    "sudan", "soudan", "tanzania", "togo", "tunisia", "uganda", "zambia", "zimbabwe", "nairobi", "dakar",
    "addis ababa", "abidjan", "kampala", "kigali", "juba", "maiduguri", "bangui", "n'djamena", "ndjamena"]
REMOTE_OK = ["worldwide", "anywhere", "global", "remote", "home-based", "home based", "emea"]


def region_ok(j, region):
    if region in (None, "", "all"):
        return True
    where = f"{j['location']} {j['title']} {j['org']}".lower()
    if any(has(w, where) for w in REMOTE_OK):
        return True
    words = DRC_WORDS if region == "drc" else AFRICA_WORDS
    return any(has(w, where) or has(w, j.get("desc", "")[:400].lower()) for w in words)


def topic_ok(j, topics):
    if not topics:
        return True
    t = j["title"].lower()
    return any(has(k, t) for tp in topics for k in TOPICS.get(tp, ("", []))[1])


def wants(chat, j):
    s = SUBS.get(str(chat), {})
    if not topic_ok(j, s.get("topics")) or not region_ok(j, s.get("region")):
        return False
    kws = s.get("kw") or []
    t = f"{j['title']} {j['org']} {j['location']} {j.get('grade', '')}".lower()
    return not kws or any(k.lower() in t for k in kws)


# ---- textes FR / EN ----------------------------------------------------------
TXT = {
    "en": {
        "org": "Organization", "grade": "Grade", "loc": "Location", "deadline": "Deadline", "apply": "Apply",
        "source": "Source", "ns": "Not specified", "luck": "🍀 Ser@ AI EXPERT wishes you good luck with your application!",
        "alerts": "Get free job alerts", "save": "⭐ Save", "saved_ok": "⭐ Saved! See /saved",
        "share": "📤 Share", "today": "closes today!", "left": "{d} day(s) left",
        "reminder": "⏰ <b>REMINDER — deadline approaching</b>\n",
        "my_reminder": "⏰ <b>REMINDER — a job you saved closes soon</b>\n",
        "welcome": (
            "👋 <b>Welcome to Ser@ AI EXPERT Jobs Alert!</b>\n\n"
            "You are subscribed ✅. You'll receive new jobs in <b>Data, Information Management, ICT, GIS, "
            "M&E/MEAL, Statistics and AI</b> from the UN, NGOs and humanitarian organisations.\n\n"
            "<b>Commands</b>\n/latest — latest jobs\n/closing — closing within 3 days\n/drc — DRC, Africa & humanitarian\n"
            "/search <i>keyword</i> — e.g. <code>/search GIS Goma</code>\n/topics — choose your fields\n"
            "/region — DRC, Africa or worldwide\n/saved — your saved jobs ⭐\n/news — key articles 📚\n"
            "/feedback — send us your idea 💬\n/lang — Français / English\n"
            "/stop — unsubscribe\n\n<i>New jobs are checked every hour. Every Monday you get a weekly summary.</i>"),
        "topics_q": "🎯 <b>Which fields interest you?</b>\nTap to select (✅). Nothing selected = all fields.",
        "region_q": "📍 <b>Where do you want jobs from?</b>",
        "lang_q": "🌐 Choose your language / Choisissez votre langue",
        "done": "✅ Saved. You can change it anytime with /topics, /region or /lang.",
        "stop": "You are unsubscribed 👋. Send /start anytime to subscribe again.",
        "none": "No open jobs right now.", "none_closing": "No jobs closing in the next 3 days.",
        "none_drc": "No DRC/Africa/humanitarian jobs right now.",
        "search_help": "Type a keyword after /search, e.g. <code>/search GIS Goma</code>",
        "no_match": "No open job matches “{q}”. Try another keyword.",
        "more": "…and {n} more. Use /search with a keyword to narrow down, e.g. <code>/search GIS</code>",
        "no_saved": "You have no saved jobs yet. Tap ⭐ Save under any job.",
        "unknown": "I didn't understand 🤔. Try /latest, /search GIS, or /help.",
        "filter_off": "✅ Keyword filter removed.", "filter_on": "✅ You'll only receive jobs matching: <b>{k}</b>",
        "start_first": "Please open the bot and press START first.",
        "digest_title": "📬 <b>Your weekly job summary</b>",
        "digest_new": "<b>{n} new jobs this week.</b> Top picks for you:",
        "digest_closing": "⏳ <b>{n} job(s) close within 3 days</b> — see /closing",
        "digest_none": "No new jobs matched your preferences this week. Check /topics or /region.",
    },
    "fr": {
        "org": "Organisation", "grade": "Grade", "loc": "Lieu", "deadline": "Date limite", "apply": "Postuler",
        "source": "Source", "ns": "Non précisé", "luck": "🍀 Ser@ AI EXPERT vous souhaite bonne chance pour votre candidature !",
        "alerts": "Recevez les offres", "save": "⭐ Sauver", "saved_ok": "⭐ Enregistrée ! Voir /saved",
        "share": "📤 Partager", "today": "ferme aujourd'hui !", "left": "{d} jour(s) restant(s)",
        "reminder": "⏰ <b>RAPPEL — date limite proche</b>\n",
        "my_reminder": "⏰ <b>RAPPEL — une offre que vous avez sauvée ferme bientôt</b>\n",
        "welcome": (
            "👋 <b>Bienvenue sur Ser@ AI EXPERT Jobs Alert !</b>\n\n"
            "Vous êtes abonné(e) ✅. Vous recevrez les nouvelles offres en <b>Data, Gestion de l'information, ICT, SIG, "
            "Suivi-Évaluation/MEAL, Statistiques et IA</b> de l'ONU, des ONG et des organisations humanitaires.\n\n"
            "<b>Commandes</b>\n/latest — dernières offres\n/closing — clôture sous 3 jours\n/drc — RDC, Afrique & humanitaire\n"
            "/search <i>mot-clé</i> — ex. <code>/search GIS Goma</code>\n/topics — choisir vos domaines\n"
            "/region — RDC, Afrique ou monde\n/saved — vos offres sauvées ⭐\n/news — articles clés 📚\n"
            "/feedback — envoyez-nous votre idée 💬\n/lang — Français / English\n"
            "/stop — se désabonner\n\n<i>Nouvelles offres vérifiées toutes les heures. Résumé chaque lundi.</i>"),
        "topics_q": "🎯 <b>Quels domaines vous intéressent ?</b>\nTouchez pour sélectionner (✅). Rien = tous les domaines.",
        "region_q": "📍 <b>D'où voulez-vous recevoir les offres ?</b>",
        "lang_q": "🌐 Choisissez votre langue / Choose your language",
        "done": "✅ Enregistré. Modifiable à tout moment avec /topics, /region ou /lang.",
        "stop": "Vous êtes désabonné(e) 👋. Envoyez /start pour revenir.",
        "none": "Aucune offre ouverte pour le moment.", "none_closing": "Aucune offre ne ferme dans les 3 prochains jours.",
        "none_drc": "Aucune offre RDC/Afrique/humanitaire pour le moment.",
        "search_help": "Tapez un mot-clé après /search, ex. <code>/search GIS Goma</code>",
        "no_match": "Aucune offre ne correspond à « {q} ». Essayez un autre mot-clé.",
        "more": "…et {n} autres. Affinez avec /search, ex. <code>/search GIS</code>",
        "no_saved": "Aucune offre sauvée. Touchez ⭐ Sauver sous une offre.",
        "unknown": "Je n'ai pas compris 🤔. Essayez /latest, /search GIS ou /help.",
        "filter_off": "✅ Filtre par mots-clés retiré.", "filter_on": "✅ Vous ne recevrez que : <b>{k}</b>",
        "start_first": "Ouvrez d'abord le bot et appuyez sur START.",
        "digest_title": "📬 <b>Votre résumé hebdomadaire</b>",
        "digest_new": "<b>{n} nouvelles offres cette semaine.</b> Notre sélection :",
        "digest_closing": "⏳ <b>{n} offre(s) ferment sous 3 jours</b> — voir /closing",
        "digest_none": "Aucune nouvelle offre selon vos préférences cette semaine. Voir /topics ou /region.",
    },
}
REGION_FR = {"all": "🌍 Monde entier", "africa": "🌍 Afrique + télétravail", "drc": "🇨🇩 RDC + télétravail"}


def lang(chat):
    return SUBS.get(str(chat), {}).get("lang", "en")


def T(chat, key, **kw):
    return TXT[lang(chat) if chat != CHANNEL else "en"][key].format(**kw)


def say(chat, text, **kw):
    return tg("sendMessage", chat_id=chat, text=text, parse_mode="HTML",
              disable_web_page_preview="true", **kw)


def kb(rows):
    return json.dumps({"inline_keyboard": rows})


def topics_kb(cid):
    sel = set(SUBS.get(cid, {}).get("topics") or [])
    btn = [{"text": ("✅ " if k in sel else "▫️ ") + v[0], "callback_data": f"t:{k}"} for k, v in TOPICS.items()]
    rows = [btn[i:i + 2] for i in range(0, len(btn), 2)]
    return kb(rows + [[{"text": "✔️ OK", "callback_data": "ok"}]])


def region_kb(cid):
    cur = SUBS.get(cid, {}).get("region", "all")
    names = REGION_FR if lang(cid) == "fr" else REGIONS
    return kb([[{"text": ("✅ " if k == cur else "") + v, "callback_data": f"r:{k}"}] for k, v in names.items()])


def lang_kb(cid):
    cur = lang(cid)
    return kb([[{"text": ("✅ " if cur == "fr" else "") + "🇫🇷 Français", "callback_data": "l:fr"},
                {"text": ("✅ " if cur == "en" else "") + "🇬🇧 English", "callback_data": "l:en"}]])


def jkey(j):
    return hashlib.sha1(j["id"].encode()).hexdigest()[:12]


def setup_profile():
    flag = ROOT / "data" / "bot_profile.txt"
    if flag.exists() and flag.read_text().strip() == PROFILE_VERSION:
        return
    cmds = [("start", "Subscribe to job alerts"), ("latest", "Latest jobs"),
            ("closing", "Jobs closing within 3 days"), ("drc", "Jobs in DRC / Africa / humanitarian"),
            ("search", "Search jobs, e.g. /search GIS"), ("topics", "Choose your fields"),
            ("region", "DRC, Africa or worldwide"), ("saved", "Your saved jobs"),
            ("news", "Key articles: daily / weekly / off"), ("lang", "Français / English"),
            ("feedback", "Send us your idea or problem"), ("stop", "Unsubscribe"), ("help", "How it works")]
    tg("setMyCommands", commands=json.dumps([{"command": c, "description": d} for c, d in cmds]))
    tg("setMyShortDescription", short_description=(
        "Job alerts for Data, Information Management, ICT, GIS, M&E and AI — UN, NGOs & humanitarian. By Ser@ AI EXPERT."))
    tg("setMyDescription", description=(
        "🌍 Ser@ AI EXPERT Jobs Alert\n\n"
        "Get new job offers in Data, Information Management, ICT, GIS, M&E/MEAL, Statistics and AI, "
        "from the UN, NGOs and humanitarian organisations (ReliefWeb, UN Careers and more).\n\n"
        "✅ Grade, location, deadline and apply link\n🎯 Choose your fields and region\n"
        "⭐ Save jobs and get reminders\n📬 Weekly summary\n🇫🇷 / 🇬🇧 French or English\n\n"
        "Press START to subscribe."))
    flag.write_text(PROFILE_VERSION)


def search(jobs, words):
    words = [w for w in words.lower().split() if w]
    return [j for j in jobs if all(
        w in f"{j['title']} {j['org']} {j['location']} {j.get('grade', '')}".lower() for w in words)]


def send_list(chat, jobs, empty_key, n=5, **kw):
    if not jobs:
        say(chat, T(chat, empty_key, **kw))
        return
    for j in jobs[:n]:
        send(j, chat)
    if len(jobs) > n:
        say(chat, T(chat, "more", n=len(jobs) - n))


def is_owner(cid):
    return OWNER and str(cid) == str(OWNER)


def stats_text(open_jobs):
    week = (TODAY - timedelta(days=7)).isoformat()
    subs = SUBS.values()
    by_lang = {k: sum(1 for s in subs if s.get("lang", "en") == k) for k in ("en", "fr")}
    by_reg = {k: sum(1 for s in subs if s.get("region", "all") == k) for k in REGIONS}
    by_top = {v[0]: sum(1 for s in subs if k in (s.get("topics") or [])) for k, v in TOPICS.items()}
    last = load(ROOT / "docs" / "status.json", {})
    lines = [
        "📊 <b>Ser@ AI EXPERT Jobs Alert — stats</b>", "",
        f"👥 Subscribers: <b>{len(SUBS)}</b>",
        f"🆕 New today: <b>{sum(1 for s in subs if s.get('since') == TODAY.isoformat())}</b> · "
        f"this week: <b>{sum(1 for s in subs if s.get('since', '') >= week)}</b>",
        f"🌐 Language: EN {by_lang['en']} · FR {by_lang['fr']}",
        "📍 Region: " + " · ".join(f"{REGIONS[k]} {v}" for k, v in by_reg.items()),
        "🎯 Topics: " + (" · ".join(f"{k} {v}" for k, v in by_top.items() if v) or "none chosen"),
        f"⭐ Saved jobs: {sum(len(s.get('saved') or []) for s in subs)}",
        "📚 Articles: " + " · ".join(f"{k} {sum(1 for s in subs if s.get('news', 'daily') == k)}"
                                    for k in ("daily", "weekly", "off")),
        "👋 Why people left: " + (" · ".join(f"{k} {v}" for k, v in STORE.get("stop_reasons", {}).items()) or "—"),
        f"💬 Feedback received: {len(STORE.get('feedback', []))}"
        + (f" · last: “{html.escape(STORE['feedback'][-1]['text'][:80])}”" if STORE.get("feedback") else ""),
        f"🗳 Polls sent: {len(STORE.get('polls', []))}", "",
        f"💼 Open jobs tracked: <b>{len(open_jobs)}</b>",
        f"📤 Last scan: {last.get('at', '?')} UTC · {last.get('new', 0)} new · {last.get('sent', 0)} messages",
    ]
    return "\n".join(lines)


def handle_updates(open_jobs):
    """Lit les messages et boutons reçus par le bot et y répond."""
    offset = load(OFFSET_FILE, {}).get("offset", 0)
    try:
        upd = tg("getUpdates", offset=offset, timeout=0,
                 allowed_updates=json.dumps(["message", "my_chat_member", "callback_query"])).get("result", [])
    except Exception as e:
        STATUS["telegram"].append(f"getUpdates: {e}"[:200])
        return
    STATUS["updates"] = len(upd)
    newest = sorted(open_jobs, key=lambda j: j["posted"], reverse=True)
    index = {jkey(j): j for j in open_jobs}
    done = set()
    for u in upd:
        offset = max(offset, u["update_id"] + 1)
        try:
            if u.get("callback_query"):
                handle_button(u["callback_query"], index)
                continue
            mcm = u.get("my_chat_member")
            if mcm and mcm.get("new_chat_member", {}).get("status") in ("kicked", "left"):
                SUBS.pop(str(mcm["chat"]["id"]), None)
                continue
            msg = u.get("message") or {}
            chat = msg.get("chat", {}).get("id")
            text = (msg.get("text") or "").strip()
            if not chat or not text:
                continue
            cid = str(chat)
            cmd, _, arg = text.partition(" ")
            cmd = cmd.split("@")[0].lower()
            if (cid, cmd, arg) in done:
                continue
            done.add((cid, cmd, arg))
            handle_command(chat, cid, cmd, arg.strip(), msg, open_jobs, newest, index)
        except urllib.error.HTTPError as e:
            if e.code == 403:
                cid = str((u.get("message") or {}).get("chat", {}).get("id", ""))
                SUBS.pop(cid, None)
        except Exception as e:
            STATUS["telegram"].append(f"update: {e}"[:200])
    save(OFFSET_FILE, {"offset": offset})


def send_subscribers(chat):
    rows = sorted(SUBS.values(), key=lambda x: x.get("since", ""), reverse=True)
    lines, day = [f"👥 <b>{len(rows)} subscribers</b> (newest first)"], None
    for i, x in enumerate(rows, 1):
        if x.get("since") != day:
            day = x.get("since")
            lines += ["", f"📅 <b>{fmt_date(day)}</b>"]
        extra = " · ".join(filter(None, [x.get("lang", "en").upper(),
                                         REGIONS.get(x.get("region", "all"), ""),
                                         ", ".join(TOPICS[t][0] for t in x.get("topics") or [] if t in TOPICS)]))
        lines.append(f"{i}. {html.escape(x.get('name') or '(no name)')} — <i>{extra}</i>")
    text = "\n".join(lines)
    for part in range(0, len(text), 3800):   # Telegram : 4096 caractères max par message
        say(chat, text[part:part + 3800])


def owner_tasks():
    """Demandes ponctuelles du propriétaire déposées dans data/owner_tasks.json (ex. ["subscribers"])."""
    f = ROOT / "data" / "owner_tasks.json"
    tasks = load(f, [])
    if not tasks or not OWNER:
        return
    for t in tasks:
        try:
            if t == "subscribers":
                send_subscribers(OWNER)
            elif t == "stats":
                say(OWNER, stats_text(load(JOBS_FILE, {}).get("jobs", [])))
        except Exception as e:
            STATUS["telegram"].append(f"tâche {t}: {e}"[:200])
    save(f, [])


def handle_command(chat, cid, cmd, arg, msg, open_jobs, newest, index):
    if cmd == "/start":
        if cid not in SUBS:
            code = (msg.get("from") or {}).get("language_code", "")
            SUBS[cid] = {"name": msg["chat"].get("first_name") or msg["chat"].get("title", ""),
                         "since": TODAY.isoformat(), "kw": [], "lang": "fr" if code.startswith("fr") else "en"}
        say(chat, T(chat, "welcome"))
        say(chat, T(chat, "topics_q"), reply_markup=topics_kb(cid))
        say(chat, T(chat, "region_q"), reply_markup=region_kb(cid))
        send_list(chat, [j for j in open_jobs if wants(chat, j)], "none", n=3)
    elif cid not in SUBS and cmd not in ("/help", "/lang"):
        say(chat, T(chat, "start_first") + " /start")
    elif cmd == "/stop":
        lg = lang(cid)
        SUBS.pop(cid, None)
        say(chat, TXT[lg]["stop"])
        say(chat, STOP_REASONS[lg]["q"], reply_markup=kb(
            [[{"text": STOP_REASONS[lg][k], "callback_data": f"why:{k}:{lg}"}] for k in ("many", "irrelevant", "found", "other")]))
    elif cmd == "/latest":
        send_list(chat, [j for j in newest if wants(chat, j)] or newest, "none")
    elif cmd == "/closing":
        soon = sorted([j for j in open_jobs if days_left(j) is not None and days_left(j) <= 3],
                      key=lambda j: j["deadline"])
        send_list(chat, soon, "none_closing")
    elif cmd == "/drc":
        send_list(chat, [j for j in newest if priority(j)], "none_drc")
    elif cmd == "/search":
        if not arg:
            say(chat, T(chat, "search_help"))
        else:
            send_list(chat, search(newest, arg), "no_match", q=html.escape(arg))
    elif cmd == "/topics":
        say(chat, T(chat, "topics_q"), reply_markup=topics_kb(cid))
    elif cmd == "/region":
        say(chat, T(chat, "region_q"), reply_markup=region_kb(cid))
    elif cmd == "/lang":
        say(chat, T(chat, "lang_q"), reply_markup=lang_kb(cid))
    elif cmd == "/saved":
        saved = [index[k] for k in SUBS[cid].get("saved") or [] if k in index]
        send_list(chat, sorted(saved, key=lambda j: j["deadline"] or "9999"), "no_saved", n=10)
    elif cmd == "/filter":
        if not arg or arg.lower() in ("off", "none", "all"):
            SUBS[cid]["kw"] = []
            say(chat, T(chat, "filter_off"))
        else:
            SUBS[cid]["kw"] = [k.strip() for k in re.split(r"[,;]", arg) if k.strip()][:10]
            say(chat, T(chat, "filter_on", k=html.escape(", ".join(SUBS[cid]["kw"]))))
    elif cmd == "/news":
        if arg.lower() in ("daily", "weekly", "off"):
            SUBS[cid]["news"] = arg.lower()
        say(chat, NEWS_TXT[lang(cid)]["q"], reply_markup=news_kb(cid))
        if not send_news(cid, load(NEWS_FILE, {}).get("articles", []), 5):
            say(chat, NEWS_TXT[lang(cid)]["none"])
    elif cmd == "/feedback":
        F = FEEDBACK_TXT[lang(cid)]
        if not arg:
            say(chat, F["help"])
        else:
            STORE.setdefault("feedback", []).append({"day": TODAY.isoformat(), "text": arg[:500]})
            del STORE["feedback"][:-200]
            if OWNER:
                say(OWNER, f"💬 <b>Feedback</b> from {html.escape(SUBS[cid].get('name') or '?')} "
                           f"({SUBS[cid].get('lang', 'en').upper()}):\n\n{html.escape(arg[:1500])}")
            say(chat, F["ok"])
    elif cmd == "/postjob" and is_owner(cid):
        p = [x.strip() for x in arg.split("|")]
        if len(p) < 5 or not p[4].startswith("http"):
            say(chat, "Usage:\n<code>/postjob Title | Organization | Location | Deadline (DD/MM/YYYY) | Apply link | Grade (optional)</code>\n\n"
                      "Example:\n<code>/postjob GIS Officer | FAO | Goma, DRC | 20/12/2026 | https://… | NO-B</code>")
            return
        d = re.match(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", p[3])
        item = {"title": p[0], "org": p[1], "location": p[2], "url": p[4],
                "deadline": f"{d.group(3)}-{int(d.group(2)):02d}-{int(d.group(1)):02d}" if d else norm_date(p[3]),
                "grade": p[5] if len(p) > 5 else "", "posted": TODAY.isoformat(),
                "source": p[1] if len(p[1]) <= 40 else "Ser@ AI EXPERT"}
        items = [x for x in load(MANUAL_FILE, []) if x["url"] != item["url"]] + [item]
        save(MANUAL_FILE, items[-300:])
        j = src_manual()[-1]
        j["grade"] = guess_grade(j)
        n = broadcast([j])
        save(SEEN_FILE, sorted(set(load(SEEN_FILE, [])) | {j["id"]})[-5000:])
        say(chat, f"✅ Job posted to {n} subscriber(s).")
    elif cmd == "/poll" and is_owner(cid):
        send_poll(chat, arg)
    elif cmd == "/stats" and is_owner(cid):
        say(chat, stats_text(open_jobs))
    elif cmd in ("/subscribers", "/abonnes") and is_owner(cid):
        send_subscribers(chat)
    elif cmd == "/announce" and is_owner(cid):
        if not arg:
            say(chat, "Usage: <code>/announce your message</code> (HTML allowed: &lt;b&gt;, &lt;i&gt;, links)")
            return
        n = 0
        targets = list(SUBS) + ([CHANNEL] if CHANNEL else [])
        for t in targets:
            try:
                say(t, "📢 <b>Ser@ AI EXPERT</b>\n\n" + arg)
                n += 1
            except urllib.error.HTTPError as e:
                if e.code == 403:
                    SUBS.pop(t, None)
            except Exception:
                pass
            time.sleep(0.05)
        say(chat, f"✅ Announcement sent to {n} chat(s).")
    elif cmd == "/help":
        say(chat, T(chat, "welcome"))
    else:
        say(chat, T(chat, "unknown"))


def handle_button(cq, index):
    data = cq.get("data", "")
    user = str((cq.get("from") or {}).get("id", ""))
    msg = cq.get("message") or {}
    chat = str(msg.get("chat", {}).get("id", user))
    cid = chat if chat in SUBS else user
    note = ""
    if data.startswith("why:"):                     # raison du désabonnement
        _, reason, lg = (data.split(":") + ["en"])[:3]
        reasons = STORE.setdefault("stop_reasons", {})
        reasons[reason] = reasons.get(reason, 0) + 1
        note = STOP_REASONS.get(lg, STOP_REASONS["en"])["thanks"]
        try:
            tg("editMessageText", chat_id=chat, message_id=msg.get("message_id"), text=note)
        except Exception:
            pass
    elif data.startswith("s:"):                     # ⭐ sauver une offre
        if user not in SUBS:
            note = T(user, "start_first")
        else:
            saved = SUBS[user].setdefault("saved", [])
            if data[2:] not in saved:
                saved.append(data[2:])
                del saved[:-50]
            note = T(user, "saved_ok")
    elif cid in SUBS:
        s = SUBS[cid]
        markup = None
        if data.startswith("t:"):
            tops = s.setdefault("topics", [])
            tops.remove(data[2:]) if data[2:] in tops else tops.append(data[2:])
            markup = topics_kb(cid)
        elif data.startswith("r:") and data[2:] in REGIONS:
            s["region"] = data[2:]
            markup = region_kb(cid)
        elif data.startswith("l:") and data[2:] in TXT:
            s["lang"] = data[2:]
            markup = lang_kb(cid)
        elif data.startswith("n:") and data[2:] in ("daily", "weekly", "off"):
            s["news"] = data[2:]
            markup = news_kb(cid)
            note = NEWS_TXT[lang(cid)]["ok"].format(v=NEWS_TXT[lang(cid)][data[2:]])
        elif data == "ok":
            note = T(cid, "done")
        if markup:
            try:
                tg("editMessageReplyMarkup", chat_id=chat, message_id=msg.get("message_id"), reply_markup=markup)
            except Exception:
                pass
            if data.startswith(("r:", "l:")):
                note = T(cid, "done")
    try:
        tg("answerCallbackQuery", callback_query_id=cq["id"], text=note[:190])
    except Exception:
        pass  # réponse trop tardive : Telegram l'ignore, ce n'est pas grave
    if note and data == "ok":
        try:
            say(cid, note)
        except Exception:
            pass


def broadcast(jobs, header_key=None, only=None):
    """Envoie chaque offre aux abonnés (selon leurs préférences) et au canal."""
    sent = 0
    for j in jobs:
        if CHANNEL and only is None:
            try:
                send(j, CHANNEL, TXT["en"][header_key] if header_key else "")
            except Exception as e:
                STATUS["telegram"].append(f"canal: {e}"[:200])
        for cid in list(only or SUBS):
            if cid not in SUBS or not wants(cid, j):
                continue
            try:
                send(j, cid, T(cid, header_key) if header_key else "")
                sent += 1
            except urllib.error.HTTPError as e:
                if e.code in (403, 400):  # bot bloqué / chat supprimé
                    SUBS.pop(cid, None)
            except Exception as e:
                STATUS["telegram"].append(f"envoi {cid}: {e}"[:200])
        time.sleep(1)
    return sent


def personal_reminders(open_jobs):
    """Rappel personnel pour les offres sauvées (⭐) qui ferment dans 1 ou 2 jours."""
    index, n = {jkey(j): j for j in open_jobs}, 0
    for cid, s in list(SUBS.items()):
        done = s.setdefault("rem", [])
        for k in s.get("saved") or []:
            j = index.get(k)
            if j and k not in done and days_left(j) in (1, 2):
                try:
                    send(j, cid, T(cid, "my_reminder"))
                    done.append(k)
                    n += 1
                except Exception as e:
                    STATUS["telegram"].append(f"rappel perso: {e}"[:200])
        s["saved"] = [k for k in s.get("saved") or [] if k in index]   # on oublie les offres fermées
        s["rem"] = [k for k in done if k in index]
    return n


def weekly_digest(open_jobs):
    """Chaque lundi : résumé de la semaine, une seule fois par semaine."""
    week = TODAY.strftime("%G-W%V")
    if TODAY.weekday() != 0 or STORE.get("digest_week") == week:
        return 0
    since = (TODAY - timedelta(days=7)).isoformat()
    n = 0
    for cid in list(SUBS):
        mine = [j for j in open_jobs if wants(cid, j) and (j.get("posted") or "") >= since]
        closing = [j for j in open_jobs if wants(cid, j) and days_left(j) is not None and days_left(j) <= 3]
        lines = [T(cid, "digest_title"), ""]
        if mine:
            lines.append(T(cid, "digest_new", n=len(mine)))
            for j in mine[:10]:
                lines.append(f"• <a href=\"{html.escape(j['url'])}\">{html.escape(j['title'][:80])}</a>"
                             f" — {html.escape(j.get('grade') or '')} · {html.escape(j['location'][:30])}"
                             f" · ⏳ {fmt_date(j['deadline'])}")
        else:
            lines.append(T(cid, "digest_none"))
        if closing:
            lines += ["", T(cid, "digest_closing", n=len(closing))]
        lines += ["", f"<i>{T(cid, 'luck')}</i>"]
        try:
            say(cid, "\n".join(lines))
            n += 1
        except urllib.error.HTTPError as e:
            if e.code == 403:
                SUBS.pop(cid, None)
        except Exception as e:
            STATUS["telegram"].append(f"résumé: {e}"[:200])
        time.sleep(0.05)
    STORE["digest_week"] = week
    return n


# ---------------------------------------------------------------- articles (Ser@ Knowledge Alerts)
NEWS_FILE = ROOT / "docs" / "news.json"
NEWS_SEEN_FILE = ROOT / "data" / "news_seen.json"
NEWS_TXT = {
    "en": {"title": "📚 <b>Ser@ Knowledge Alerts</b> — key reads in Data, IM, ICT, GIS, M&E & AI",
           "read": "Read", "none": "No new articles right now. Check again later!",
           "q": "📚 <b>Knowledge Alerts</b>\nHow often do you want key articles (Data, IM, ICT, GIS, M&E, AI, careers)?",
           "daily": "📅 Daily", "weekly": "🗓 Weekly (Monday)", "off": "🔕 Off", "ok": "✅ Saved: {v}"},
    "fr": {"title": "📚 <b>Ser@ Knowledge Alerts</b> — lectures clés en Data, IM, ICT, SIG, S&E et IA",
           "read": "Lire", "none": "Pas de nouvel article pour le moment. Revenez plus tard !",
           "q": "📚 <b>Knowledge Alerts</b>\nÀ quelle fréquence voulez-vous recevoir les articles clés (Data, IM, ICT, SIG, S&E, IA, carrière) ?",
           "daily": "📅 Chaque jour", "weekly": "🗓 Chaque semaine (lundi)", "off": "🔕 Désactivé",
           "ok": "✅ Enregistré : {v}"},
}
CAREER_WORDS = ["career", "job", "interview", "cv", "resume", "p11", "fellowship", "scholarship", "internship",
                "training", "course", "certificate", "webinar", "skills", "carrière", "formation", "bourse"]


def src_news(name, url, tags):
    raw = http_get(url)
    raw = re.sub(r"&(?!(?:[a-zA-Z]+|#\d+|#x[0-9a-fA-F]+);)", "&amp;", raw)  # flux mal formés (& isolés)
    raw = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", raw)
    root = ET.fromstring(raw.encode("utf-8"))
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out = []
    items = [(it.findtext("title", ""), it.findtext("link", ""), it.findtext("pubDate", ""),
              it.findtext("description", "")) for it in root.iter("item")]
    for it in root.findall("a:entry", ns):
        link = it.find("a:link", ns)
        items.append((it.findtext("a:title", "", ns), link.get("href", "") if link is not None else "",
                      it.findtext("a:published", "", ns) or it.findtext("a:updated", "", ns),
                      it.findtext("a:summary", "", ns) or it.findtext("a:content", "", ns)))
    for title, link, date, desc in items[:15]:
        summary = clean(desc)
        summary = summary[:220].rsplit(" ", 1)[0] + "…" if len(summary) > 220 else summary
        out.append({"id": link.strip(), "title": clean(title, 180), "url": link.strip(), "source": name,
                    "date": norm_date(date), "summary": summary, "tags": tags})
    return out


def news_topics(a):
    t = f"{a['title']} {a['summary']}".lower()
    found = [k for k, (_, kws) in TOPICS.items() if any(has(w, t) for w in kws)]
    if any(has(w, t) for w in CAREER_WORDS):
        found.append("career")
    return sorted(set(found) | set(a.get("tags", [])))


def collect_news():
    """Lit les flux d'articles, garde les récents (7 jours) et non encore vus."""
    arts = []
    for name, f in CONFIG.get("news_feeds", {}).items():
        try:
            got = src_news(name, f["url"], f.get("tags", []))
            STATUS["sources"]["📚 " + name] = len(got)
            arts += got
        except Exception as e:
            STATUS["sources"]["📚 " + name] = f"erreur: {e}"[:150]
    week = (TODAY - timedelta(days=7)).isoformat()
    seen = set(load(NEWS_SEEN_FILE, []))
    fresh, keys = [], set()
    for a in arts:
        k = re.sub(r"[^a-z0-9]", "", a["title"].lower())[:60]
        if a["url"] and a["id"] not in seen and k not in keys and (not a["date"] or a["date"] >= week):
            a["topics"] = news_topics(a)
            fresh.append(a)
            keys.add(k)
    fresh.sort(key=lambda a: a["date"] or "", reverse=True)
    old = [a for a in load(NEWS_FILE, {}).get("articles", []) if (a.get("date") or week) >= week]
    store = {a["id"]: a for a in old}
    store.update({a["id"]: a for a in fresh})
    articles = sorted(store.values(), key=lambda a: a.get("date") or "", reverse=True)[:150]
    save(NEWS_FILE, {"updated": datetime.now(timezone.utc).isoformat(timespec="minutes"), "articles": articles})
    STATUS["news_new"] = len(fresh)
    return articles


def news_for(cid, articles, n=5):
    tops = set(SUBS.get(str(cid), {}).get("topics") or [])
    sent = set(SUBS.get(str(cid), {}).get("news_sent") or [])
    pool = [a for a in articles if a["id"] not in sent]
    if tops:  # ses domaines d'abord, puis les conseils carrière
        pool = [a for a in pool if tops & set(a.get("topics", [])) or "career" in a.get("topics", [])] or pool
    # une seule fois par source dans la sélection, pour varier
    picked, srcs = [], set()
    for a in pool:
        if a["source"] not in srcs:
            picked.append(a)
            srcs.add(a["source"])
        if len(picked) == n:
            break
    return picked


def news_message(cid, arts):
    L = NEWS_TXT[lang(cid)]
    lines = [L["title"], ""]
    for a in arts:
        lines.append(f"🔹 <b>{html.escape(a['title'])}</b>")
        if a.get("summary"):
            lines.append(f"<i>{html.escape(a['summary'])}</i>")
        lines.append(f"📰 {html.escape(a['source'])} · <a href=\"{html.escape(a['url'])}\">{L['read']} →</a>")
        lines.append("")
    lines.append(f"🤖 https://t.me/{BOT_USERNAME}")
    return "\n".join(lines)


def send_news(cid, articles, n=5):
    arts = news_for(cid, articles, n)
    if not arts:
        return False
    say(cid, news_message(cid, arts))
    s = SUBS.get(str(cid))
    if s is not None:
        s["news_sent"] = ([*(s.get("news_sent") or []), *[a["id"] for a in arts]])[-200:]
    return True


def news_kb(cid):
    cur = SUBS.get(cid, {}).get("news", "daily")
    L = NEWS_TXT[lang(cid)]
    return kb([[{"text": ("✅ " if cur == k else "") + L[k], "callback_data": f"n:{k}"}] for k in ("daily", "weekly", "off")])


def news_round(articles):
    """Envoi automatique : chaque jour (à partir de 7 h à Kinshasa) ou le lundi pour 'weekly'."""
    if datetime.now(timezone.utc).hour < 6 or STORE.get("news_day") == TODAY.isoformat():
        return 0
    n = 0
    for cid, s in list(SUBS.items()):
        mode = s.get("news", "daily")
        if mode == "off" or (mode == "weekly" and TODAY.weekday() != 0):
            continue
        try:
            n += send_news(cid, articles, 5 if mode == "daily" else 8)
        except urllib.error.HTTPError as e:
            if e.code == 403:
                SUBS.pop(cid, None)
        except Exception as e:
            STATUS["telegram"].append(f"articles {cid}: {e}"[:200])
        time.sleep(0.05)
    if CHANNEL:
        try:
            say(CHANNEL, news_message(CHANNEL, articles[:5]))
        except Exception as e:
            STATUS["telegram"].append(f"canal articles: {e}"[:200])
    STORE["news_day"] = TODAY.isoformat()
    save(NEWS_SEEN_FILE, sorted({a["id"] for a in articles} | set(load(NEWS_SEEN_FILE, [])))[-3000:])
    return n


# ---------------------------------------------------------------- feedback, sondages, rapports
STOP_REASONS = {
    "en": {"many": "📨 Too many messages", "irrelevant": "🎯 Jobs not relevant to me", "found": "🎉 I found a job",
           "other": "💬 Other reason", "q": "Before you go 🙏 — why are you leaving? (one tap, it helps us improve)",
           "thanks": "Thank you for your feedback 🙏"},
    "fr": {"many": "📨 Trop de messages", "irrelevant": "🎯 Offres pas pour moi", "found": "🎉 J'ai trouvé un emploi",
           "other": "💬 Autre raison", "q": "Avant de partir 🙏 — pourquoi nous quittez-vous ? (un clic, ça nous aide)",
           "thanks": "Merci pour votre retour 🙏"},
}
FEEDBACK_TXT = {
    "en": {"help": "💬 Send your idea or problem like this:\n<code>/feedback I would like jobs in Uganda</code>",
           "ok": "✅ Thank you! Your message was sent to the Ser@ AI EXPERT team 🙏"},
    "fr": {"help": "💬 Envoyez votre idée ou problème ainsi :\n<code>/feedback J'aimerais des offres en Ouganda</code>",
           "ok": "✅ Merci ! Votre message a été transmis à l'équipe Ser@ AI EXPERT 🙏"},
}


def stop_kb(cid):
    R = STOP_REASONS[lang(cid)]
    return kb([[{"text": R[k], "callback_data": f"why:{k}"}] for k in ("many", "irrelevant", "found", "other")])


def send_poll(owner_chat, arg):
    """/poll Question | choix 1 | choix 2 … : un seul sondage transféré à tous -> résultats cumulés."""
    parts = [p.strip() for p in arg.split("|") if p.strip()]
    if len(parts) < 3:
        say(owner_chat, "Usage: <code>/poll Your question | Option 1 | Option 2 | Option 3</code> (2 to 10 options)")
        return
    r = tg("sendPoll", chat_id=owner_chat, question=parts[0][:300],
           options=json.dumps([{"text": o[:100]} for o in parts[1:11]]), is_anonymous="true")
    mid = r.get("result", {}).get("message_id")
    n = 0
    for cid in list(SUBS):
        if str(cid) == str(owner_chat):
            continue
        try:
            tg("forwardMessage", chat_id=cid, from_chat_id=owner_chat, message_id=mid)
            n += 1
        except urllib.error.HTTPError as e:
            if e.code == 403:
                SUBS.pop(cid, None)
        except Exception:
            pass
        time.sleep(0.05)
    if CHANNEL:
        try:
            tg("forwardMessage", chat_id=CHANNEL, from_chat_id=owner_chat, message_id=mid)
        except Exception:
            pass
    STORE.setdefault("polls", []).append({"q": parts[0][:100], "day": TODAY.isoformat(), "sent": n})
    say(owner_chat, f"✅ Poll sent to {n} subscriber(s). Results are combined in the poll above ☝️")


def monthly_report(open_jobs):
    """Le 1er de chaque mois : rapport au propriétaire."""
    month = TODAY.strftime("%Y-%m")
    if TODAY.day != 1 or not OWNER or STORE.get("report_month") == month:
        return
    try:
        say(OWNER, "🗓 <b>Monthly report</b>\n\n" + stats_text(open_jobs))
        STORE["report_month"] = month
    except Exception as e:
        STATUS["telegram"].append(f"rapport mensuel: {e}"[:200])


def fmt_date(d):
    try:
        return datetime.strptime(d, "%Y-%m-%d").strftime("%d %b %Y")
    except (ValueError, TypeError):
        return d or "—"


ICON_URL = os.getenv("ICON_URL") or \
    f"https://raw.githubusercontent.com/{os.getenv('GITHUB_REPOSITORY', 'serakatsuva/Sera-AI-Jobs-Alert-')}/main/docs/banner.png"
ICON_ID = None  # réutilisé après le premier envoi (plus rapide)


def urgency(j, chat):
    d = days_left(j)
    if d is None or d > 3:
        return ""
    return f" — 🔥 <b>{T(chat, 'today') if d == 0 else T(chat, 'left', d=d)}</b>"


def send(j, chat, header=""):
    global ICON_ID
    L = TXT[lang(chat) if chat != CHANNEL else "en"]
    ns = L["ns"]
    loc = j["location"] if j["location"] not in ("Non précisé", "") else ns
    grade = j.get("grade") if j.get("grade") not in (None, "", "Not specified") else ns
    dl = fmt_date(j["deadline"]) if j.get("deadline") else ns
    lines = [
        f"{header}<b>{html.escape(j['title'])}</b>",
        "",
        f"🏢 <b>{L['org']}:</b> {html.escape(j['org'] or ns)}",
        f"🎖 <b>{L['grade']}:</b> {html.escape(grade)}",
        f"📍 <b>{L['loc']}:</b> {html.escape(loc)}",
        f"⏳ <b>{L['deadline']}:</b> {dl}{urgency(j, chat)}",
        f"🔗 <b>{L['apply']}:</b> {html.escape(j['url'])}",
        f"📰 <b>{L['source']}:</b> {html.escape(j['source'])}",
        "",
        f"<i>{L['luck']}</i>",
        "",
        f"🤖 <b>{L['alerts']}:</b> https://t.me/{BOT_USERNAME}",
    ]
    caption = "\n".join(lines)
    if len(caption) > 1024:  # limite Telegram pour une légende de photo
        lines[0] = f"{header}<b>{html.escape(j['title'][:150])}</b>"
        lines[6] = f"🔗 <b>{L['apply']}:</b> <a href=\"{html.escape(j['url'])}\">{L['apply']}</a>"
        caption = "\n".join(lines)
    share_text = f"{j['title']} – {grade} – {loc} – Deadline: {dl}\n\n🤖 Job alerts: https://t.me/{BOT_USERNAME}"
    share = "https://t.me/share/url?" + urllib.parse.urlencode({"url": j["url"], "text": share_text})
    keyboard = kb([[{"text": f"🔗 {L['apply']}", "url": j["url"]}, {"text": L["share"], "url": share}],
                   [{"text": L["save"], "callback_data": f"s:{jkey(j)}"}]])
    try:
        r = tg("sendPhoto", chat_id=chat, photo=ICON_ID or ICON_URL, caption=caption,
               parse_mode="HTML", reply_markup=keyboard)
        photos = r.get("result", {}).get("photo") or []
        if photos and not ICON_ID:
            ICON_ID = photos[-1]["file_id"]
    except Exception as e:  # si l'icône ne passe pas, on envoie le texte seul
        if isinstance(e, urllib.error.HTTPError) and e.code == 403:
            raise  # utilisateur qui a bloqué le bot
        STATUS["telegram"].append(f"photo refusée, texte envoyé: {e}"[:200])
        tg("sendMessage", chat_id=chat, text=caption, parse_mode="HTML",
           disable_web_page_preview="true", reply_markup=keyboard)
    time.sleep(0.05)  # limite Telegram (30 messages/seconde au total)


# ---------------------------------------------------------------- main
def main():
    if COMMANDS_ONLY:  # mode rapide : on répond aux commandes avec les offres déjà connues
        relevant = [j for j in load(JOBS_FILE, {}).get("jobs", []) if not expired(j)]
        relevant.sort(key=priority, reverse=True)
        return finish(relevant)
    sources = [("Manual", src_manual), ("ReliefWeb", src_reliefweb), ("Remotive", src_remotive),
               ("Jobicy", src_jobicy)]
    for name, url in CONFIG.get("rss_feeds", {}).items():
        sources.append((name, lambda n=name, u=url: src_rss(n, u)))
    for name, w in CONFIG.get("workday", {}).items():
        sources.append((name, lambda n=name, w=w: src_workday(n, w["base"], w["tenant"], w["site"],
                                                              CONFIG["workday_queries"])))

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
    return finish(relevant)


def finish(relevant):
    open_jobs = relevant
    seen = set(load(SEEN_FILE, []))
    new = [j for j in relevant if j["id"] not in seen][: CONFIG["max_per_run"]]
    sent = reminders = mine = digests = 0
    if TOKEN:
        try:
            STATUS["bot"] = tg("getMe").get("result", {}).get("username")
            setup_profile()
        except Exception as e:
            STATUS["telegram"].append(f"profil: {e}"[:200])
        if not STORE_OK:
            STATUS["telegram"].append("abonnés illisibles : envois annulés pour ne rien perdre")
        else:
            handle_updates(open_jobs)
            owner_tasks()
            if not COMMANDS_ONLY:
                sent = broadcast(new)
                seen |= {j["id"] for j in new}
                # rappel unique 2 jours avant la date limite (RDC/Afrique/humanitaire)
                reminded = set(load(REMIND_FILE, []))
                due = [j for j in relevant if j["id"] in seen and j["id"] not in reminded and (
                       (priority(j) and days_left(j) in (1, 2))
                       or (j.get("manual") and days_left(j) in (0, 1, 2)))]   # offres publiées à la main
                reminders = broadcast(due, header_key="reminder")
                reminded |= {j["id"] for j in due}
                save(REMIND_FILE, sorted(reminded)[-2000:])
                mine = personal_reminders(open_jobs)
                digests = weekly_digest(open_jobs)
                try:
                    STATUS["news_sent"] = news_round(collect_news())
                except Exception as e:
                    STATUS["telegram"].append(f"articles: {e}"[:200])
                monthly_report(open_jobs)
            save_store()
    if not COMMANDS_ONLY:
        if not TOKEN:
            seen |= {j["id"] for j in relevant}
        save(SEEN_FILE, sorted(seen)[-5000:])
    STATUS.update(relevant=len(relevant), new=len(new), sent=sent, reminders=reminders,
                  saved_reminders=mine, digests=digests, subscribers=len(SUBS), store_ok=STORE_OK,
                  channel=CHANNEL or None, mode="commands" if COMMANDS_ONLY else "full",
                  at=datetime.now(timezone.utc).isoformat(timespec="minutes"))
    if not COMMANDS_ONLY or STATUS.get("updates") or STATUS["telegram"]:
        save(ROOT / "docs" / ("status_commands.json" if COMMANDS_ONLY else "status.json"), STATUS)
    if COMMANDS_ONLY:
        return
    # page web : on garde les 300 plus récentes
    old = json.loads(JOBS_FILE.read_text()).get("jobs", []) if JOBS_FILE.exists() else []
    allowed = ("ReliefWeb", "UN Careers", "Remotive", "Jobicy", "UNHCR", "WFP", "FAO", "Ser@")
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
    print(f"✔ {len(new)} new · {sent} messages · {len(SUBS)} subscribers")
    return 0


if __name__ == "__main__":
    sys.exit(main())
