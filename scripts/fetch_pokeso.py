#!/usr/bin/env python3
"""GitHub Actions 用: pokeso.jp/chusen から関西＋通販の抽選データを取得して downloads/pokeso-kansai-online.json に保存する。
1) まず urllib で取得を試み、429(Vercel Challenge) なら google-chrome --headless で取得する。
"""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import urllib.request

URL = "https://pokeso.jp/chusen"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
KANSAI_PREFS = {"兵庫県", "大阪府", "京都府", "滋賀県", "奈良県", "和歌山県"}
JST = dt.timezone(dt.timedelta(hours=9))

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_JSON = os.path.join(ROOT_DIR, "downloads", "pokeso-kansai-online.json")


def fetch_html():
    req = urllib.request.Request(URL, headers={"User-Agent": UA, "Accept": "text/html"})
    try:
        with urllib.request.urlopen(req, timeout=15) as res:
            return res.read().decode("utf-8", errors="ignore"), "urllib"
    except Exception as e:
        print(f"[pokeso] urllib failed ({e}), trying headless chrome...")

    for browser in ("google-chrome", "chromium", "chromium-browser"):
        path = shutil.which(browser)
        if not path:
            continue
        cmd = [
            path,
            "--headless=new",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            f"--user-agent={UA}",
            "--virtual-time-budget=10000",
            "--dump-dom",
            URL,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
        if res.returncode == 0 and "__next_f" in res.stdout:
            return res.stdout, browser
        print(f"[pokeso] {browser} rc={res.returncode} len={len(res.stdout)}")
    return "", "none"


def extract_payload(page_html):
    chunks = re.findall(r'self\.__next_f\.push\(\[1,(".*?")\]\)</script>', page_html, flags=re.DOTALL)
    texts = []
    for c in chunks:
        try:
            texts.append(json.loads(c))
        except Exception:
            continue
    flight = "".join(texts)
    for blob in (flight, page_html.replace('\\"', '"')):
        idx = blob.find('{"items":[')
        if idx < 0:
            continue
        try:
            obj, _ = json.JSONDecoder().raw_decode(blob, idx)
        except Exception:
            continue
        items = obj.get("items")
        if isinstance(items, list) and items:
            return items, obj.get("updatedAt")
    return [], None


def is_kansai_or_online(it):
    prefs = it.get("prefectures") or []
    if any(p in KANSAI_PREFS for p in prefs):
        return True
    if it.get("area") == "通販" or it.get("receive") == "ship":
        return True
    if not prefs and not it.get("place"):
        return True
    return False


def update():
    page_html, method = fetch_html()
    if not page_html:
        print("[pokeso] failed to fetch HTML")
        return False
    items, updated_at = extract_payload(page_html)
    if not items:
        print(f"[pokeso] no items extracted via {method}")
        return False
    filtered = [it for it in items if is_kansai_or_online(it)]
    os.makedirs(os.path.dirname(OUT_JSON), exist_ok=True)
    payload = {
        "saved_at": dt.datetime.now(JST).isoformat(),
        "updated_at": updated_at,
        "fetch_method": method,
        "total_all": len(items),
        "count": len(filtered),
        "items": filtered,
    }
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    print(f"[pokeso] saved {len(filtered)}/{len(items)} items via {method} (updatedAt={updated_at})")
    return True


if __name__ == "__main__":
    ok = update()
    raise SystemExit(0 if ok else 1)
