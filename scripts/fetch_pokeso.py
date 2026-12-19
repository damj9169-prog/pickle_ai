#!/usr/bin/env python3
"""GitHub Actions 用: pokeso.jp/chusen から関西＋通販の抽選データを取得して downloads/pokeso-kansai-online.json に保存する。
HeadlessChrome 判定を避けるため xvfb-run + google-chrome (非headless) + CDP でページから __next_f を取得する。
"""
import base64
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import urllib.request

URL = "https://pokeso.jp/chusen"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
KANSAI_PREFS = {"兵庫県", "大阪府", "京都府", "滋賀県", "奈良県", "和歌山県"}
JST = dt.timezone(dt.timedelta(hours=9))

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_JSON = os.path.join(ROOT_DIR, "downloads", "pokeso-kansai-online.json")


def _ws_eval(ws_url, js_expr):
    m = re.match(r"ws://([^/:]+):(\d+)(/.*)", ws_url)
    host, port, path = m.group(1), int(m.group(2)), m.group(3)
    sock = socket.create_connection((host, port), timeout=15)
    key = base64.b64encode(os.urandom(16)).decode()
    req = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        f"Upgrade: websocket\r\n"
        f"Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        f"Sec-WebSocket-Version: 13\r\n\r\n"
    )
    sock.sendall(req.encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        buf += sock.recv(4096)

    def send_frame(text):
        data = text.encode("utf-8")
        mask = os.urandom(4)
        header = bytearray([0x81])
        n = len(data)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", n))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", n))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        sock.sendall(bytes(header) + masked)

    def recv_frame():
        def read_exact(n):
            out = bytearray()
            while len(out) < n:
                chunk = sock.recv(n - len(out))
                if not chunk:
                    raise EOFError("ws closed")
                out.extend(chunk)
            return bytes(out)

        b1, b2 = read_exact(2)
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack("!H", read_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", read_exact(8))[0]
        if b2 & 0x80:
            mask = read_exact(4)
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(read_exact(length)))
        else:
            payload = read_exact(length)
        return payload.decode("utf-8", errors="ignore")

    send_frame(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {"expression": js_expr, "returnByValue": True}}))
    deadline = time.time() + 15
    while time.time() < deadline:
        msg = json.loads(recv_frame())
        if msg.get("id") == 1:
            sock.close()
            return msg.get("result", {}).get("result", {}).get("value")
    sock.close()
    return None


def fetch_via_xvfb_chrome():
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    xvfb = shutil.which("xvfb-run")
    print(f"[pokeso] env chrome={chrome} xvfb={xvfb}")
    if not chrome:
        return None, None, "no_chrome"

    tmpdir = tempfile.mkdtemp(prefix="pokeso_chrome_")
    port = 19222
    args = [
        chrome,
        f"--remote-debugging-port={port}",
        "--remote-allow-origins=*",
        f"--user-data-dir={tmpdir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--disable-gpu",
        "--disable-blink-features=AutomationControlled",
        "--window-size=1280,900",
        URL,
    ]
    cmd = ([xvfb, "-a", "-s", "-screen 0 1280x900x24"] + args) if xvfb else (args + ["--headless=new"])
    log_path = os.path.join(tmpdir, "chrome.log")
    log_f = open(log_path, "w", encoding="utf-8", errors="ignore")
    proc = subprocess.Popen(cmd, stdout=log_f, stderr=log_f)
    try:
        ws_url = None
        for _ in range(25):
            time.sleep(0.5)
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2) as r:
                    tabs = json.loads(r.read().decode())
                for t in tabs:
                    if t.get("type") == "page" and "pokeso" in (t.get("url") or ""):
                        ws_url = t.get("webSocketDebuggerUrl")
                        break
                if ws_url:
                    break
            except Exception:
                continue
        if not ws_url:
            log_f.flush()
            with open(log_path, "r", encoding="utf-8", errors="ignore") as lf:
                print(f"[pokeso] chrome log: {lf.read()[:600]}")
            return None, None, "no_cdp"

        js_extract = """(() => {
          const scripts = Array.from(document.querySelectorAll('script')).map(s => s.textContent || '');
          const flight = scripts.filter(t => t.includes('__next_f')).map(t => {
            const m = t.match(/self\\.__next_f\\.push\\(\\[1,(".*?")\\]\\)/s);
            if (!m) return '';
            try { return JSON.parse(m[1]); } catch { return ''; }
          }).join('');
          const idx = flight.indexOf('{"items":[');
          if (idx < 0) return JSON.stringify({ok: false, title: document.title, len: document.body ? document.body.innerText.length : 0});
          let d = 0, inS = false, esc = false, end = idx;
          for (let i = idx; i < flight.length; i++) {
            const c = flight[i];
            if (inS) { if (esc) esc = false; else if (c === '\\\\') esc = true; else if (c === '"') inS = false; }
            else { if (c === '"') inS = true; else if (c === '{') d++; else if (c === '}') { d--; if (d === 0) { end = i + 1; break; } } }
          }
          return flight.slice(idx, end);
        })()"""

        for attempt in range(10):
            time.sleep(2)
            raw = _ws_eval(ws_url, js_extract)
            if not raw:
                continue
            obj = json.loads(raw)
            if obj.get("items"):
                return obj["items"], obj.get("updatedAt"), "xvfb-chrome"
            print(f"[pokeso] wait {attempt+1}: {obj}")
        return None, None, "challenge_timeout"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        log_f.close()
        shutil.rmtree(tmpdir, ignore_errors=True)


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
    items, updated_at, method = fetch_via_xvfb_chrome()
    if not items:
        print(f"[pokeso] failed ({method})")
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
