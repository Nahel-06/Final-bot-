# bot_vinted_leboncoin.py (worker)
import os, time, json, re, unicodedata, hashlib, logging, datetime as dt
import requests
from bs4 import BeautifulSoup

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
if not TOKEN or not CHAT_ID:
    raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID")
API_BASE = f"https://api.telegram.org/bot{TOKEN}"
HEADERS = {"User-Agent":"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

CONFIG_PATH = "config.json"
last_scan_at = None

def load_cfg():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)

def normalize(txt):
    if not txt: return ""
    txt = unicodedata.normalize("NFKD", txt).encode("ascii","ignore").decode("ascii")
    return re.sub(r"\s+", " ", txt.strip().lower())

def parse_price(text):
    if not text: return None
    text = text.replace("\xa0"," ")
    m = re.search(r"(\d[\d\s]{0,6})\s*€", text)
    if m:
        try: return int(m.group(1).replace(" ", ""))
        except: return None
    return None

def fingerprint(url): return hashlib.sha1(url.encode()).hexdigest()

def in_models(title, models):
    if not models: return True
    t = normalize(title)
    return any(normalize(m) in t for m in models)

def price_ok(price, cfg):
    if price is None: return True
    try:
        p = float(price)
        return cfg.get("price_min", 0) <= p <= cfg.get("price_max", 10**9)
    except: return True

def shipping_passes(title, desc, cfg):
    if not cfg.get("require_shipping", False): return True
    t = normalize(f"{title} {desc}")
    has_pos = any(normalize(w) in t for w in cfg.get("shipping_positive", []))
    has_neg = any(normalize(w) in t for w in cfg.get("shipping_negative", []))
    if has_pos: return True
    if has_neg and not has_pos: return False
    return False

def terms_pass(title, desc, cfg):
    t = normalize(f"{title or ''} {desc or ''}")
    groups = cfg.get("terms_any", [])
    exclude = [normalize(x) for x in cfg.get("terms_exclude", [])]
    ok_any = any(any(normalize(term) in t for term in g) for g in groups) if groups else True
    ok_exc = not any(x in t for x in exclude) if exclude else True
    return ok_any and ok_exc

def tg_send_message(text):
    try:
        r = requests.post(f"{API_BASE}/sendMessage", data={"chat_id": CHAT_ID, "text": text})
        r.raise_for_status()
    except Exception as e:
        logging.warning(f"sendMessage failed: {e}")

def tg_send_photo(photo_url, caption):
    try:
        r = requests.post(f"{API_BASE}/sendPhoto", data={"chat_id": CHAT_ID, "photo": photo_url, "caption": caption})
        r.raise_for_status()
    except Exception as e:
        logging.warning(f"sendPhoto failed: {e}")

def notify(item, tag=None):
    prefix = f"{tag} " if tag else ""
    msg = "\n".join([
        f"{prefix}{'📱' if 'iphone' in normalize(item.get('title','')) else '📟'} {item.get('title','(Sans titre)')}",
        f"💶 {item.get('price','?')}",
        f"🔗 {item.get('url')}"
    ])
    if item.get("photo"): tg_send_photo(item["photo"], msg)
    else: tg_send_message(msg)

def fetch_leboncoin(url):
    r = requests.get(url, headers=HEADERS, timeout=20)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    out = []
    for a in soup.select("a[href*='/vi/']"):
        href = a.get("href") or ""
        if not href: continue
        link = "https://www.leboncoin.fr" + href if href.startswith("/") else href
        title = a.get_text(" ", strip=True)
        price_el = a.find_next(lambda tag: tag.name in ["span","div"] and "€" in (tag.get_text() or ""))
        price = parse_price(price_el.get_text() if price_el else None)
        img = None
        imgtag = a.find("img")
        if imgtag: img = imgtag.get("src") or imgtag.get("data-src")
        desc = ""
        sib = a.find_next("p")
        if sib: desc = sib.get_text(" ", strip=True)
        out.append({"title": title, "price": price, "url": link, "photo": img, "desc": desc, "platform": "leboncoin"})
    return out

def fetch_vinted(url):
    r = requests.get(url, headers=HEADERS, timeout=20)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    out = []
    for a in soup.select("a[href*='/items/']"):
        href = a.get("href") or ""
        if not href: continue
        link = "https://www.vinted.fr" + href if href.startswith("/") else href
        title = a.get_text(" ", strip=True)
        price_el = a.find(lambda tag: tag.name in ["span","div"] and "€" in (tag.get_text() or ""))
        price = parse_price(price_el.get_text() if price_el else None)
        img = None
        imgtag = a.find("img")
        if imgtag: img = imgtag.get("src") or imgtag.get("data-src")
        desc = ""
        out.append({"title": title, "price": price, "url": link, "photo": img, "desc": desc, "platform": "vinted"})
    return out

def paged(base, pages):
    urls = []
    for p in range(1, pages+1):
        sep = "&" if "?" in base else "?"
        if "page=" in base:
            urls.append(re.sub(r"([?&])page=\\d+", rf"\\1page={p}", base))
        else:
            urls.append(f"{base}{sep}page={p}")
    return urls

def main():
    global last_scan_at
    tg_send_message("Bot prêt ✅")
    seen = set()
    while True:
        try:
            cfg = load_cfg()
            pages_lbc = int(cfg.get("pages_per_source", {}).get("leboncoin", 10))
            pages_vtd = int(cfg.get("pages_per_source", {}).get("vinted", 10))
            results = []

            if "leboncoin" in cfg and "base_urls" in cfg.get("leboncoin", {}):
                for base in cfg["leboncoin"]["base_urls"]:
                    for u in paged(base, pages_lbc):
                        try: results += fetch_leboncoin(u)
                        except Exception as e: logging.warning(f"LBC fetch fail: {e}"); time.sleep(1)

            if "vinted" in cfg and "base_urls" in cfg.get("vinted", {}):
                for base in cfg["vinted"]["base_urls"]:
                    for u in paged(base, pages_vtd):
                        try: results += fetch_vinted(u)
                        except Exception as e: logging.warning(f"Vinted fetch fail: {e}"); time.sleep(1)

            sent = 0
            for it in results:
                fid = fingerprint(it["url"])
                if fid in seen: continue
                title, desc, price = it.get("title",""), it.get("desc",""), it.get("price")
                if not in_models(title, cfg.get("models", [])): continue
                if not price_ok(price, cfg): continue
                if not terms_pass(title, desc, cfg): continue
                if not shipping_passes(title, desc, cfg): continue
                notify(it, tag=cfg.get("tag_prefix"))
                seen.add(fid); sent += 1

            last_scan_at = dt.datetime.now()
            logging.info(f"Scan done — sent {sent} items.")
            # Handle /status quickly
            try:
                res = requests.get(f"{API_BASE}/getUpdates", timeout=5).json()
                for upd in res.get("result", []):
                    chat = (upd.get("message") or {}).get("chat") or {}
                    text = ((upd.get("message") or {}).get("text") or "").strip().lower()
                    if str(chat.get("id")) == str(CHAT_ID) and text == "/status":
                        ts = last_scan_at.strftime("%H:%M:%S") if last_scan_at else "n/a"
                        tg_send_message(f"✅ Bot actif — dernière recherche: {ts}")
            except Exception: pass

            time.sleep(int(cfg.get("search_interval_seconds", 180)))
        except Exception as e:
            logging.error(f"Loop error: {e}")
            try: tg_send_message(f"⚠️ Bot: {e}")
            except: pass
            time.sleep(120)

if __name__ == "__main__":
    main()