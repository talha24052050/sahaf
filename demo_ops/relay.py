"""Sunum anı için Twilio röle aracı: gelen mesajları bekler, medyayı indirir, cevap gönderir, katalogda arar.

Kimlik bilgileri repo DIŞINDAKİ bir dosyadan okunur (varsayılan ~/.twilio.env):
    TWILIO_ACCOUNT_SID=AC...
    TWILIO_AUTH_TOKEN=...
    TWILIO_WHATSAPP_FROM=whatsapp:+14155238886

Kullanım:
    python3 demo_ops/relay.py wait [--timeout 540]   # yeni gelen mesaj(lar) gelene kadar bekler, JSON basar
    python3 demo_ops/relay.py media <MessageSid>      # fotoğrafı indirir, dosya yollarını basar
    python3 demo_ops/relay.py send <to> <metin>       # WhatsApp mesajı gönderir (uzunsa böler)
    python3 demo_ops/relay.py search <başlık> [yazar] [yayınevi]   # baskı adaylarını JSON basar
    python3 demo_ops/relay.py mark                    # şu ana kadarki mesajları "görüldü" işaretler
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent
STATE = Path(os.environ.get("RELAY_STATE", Path.home() / ".twilio_relay_state.json"))
INBOX = Path(os.environ.get("RELAY_INBOX", Path.home() / "relay_inbox"))
API = "https://api.twilio.com/2010-04-01/Accounts/{sid}"


def creds() -> tuple[str, str, str]:
    path = Path(os.environ.get("TWILIO_ENV_FILE", Path.home() / ".twilio.env"))
    env = dict(os.environ)
    if path.is_file():
        for line in path.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                env.setdefault(k.strip(), v.strip())
    try:
        return env["TWILIO_ACCOUNT_SID"], env["TWILIO_AUTH_TOKEN"], env["TWILIO_WHATSAPP_FROM"]
    except KeyError as e:
        sys.exit(f"Eksik ayar: {e}. {path} dosyasına yazın.")


def load_state() -> dict:
    return json.loads(STATE.read_text()) if STATE.is_file() else {"seen": []}


def save_state(st: dict) -> None:
    st["seen"] = st["seen"][-500:]
    STATE.write_text(json.dumps(st))


def inbound(client: httpx.Client, sid: str, frm: str) -> list[dict]:
    r = client.get(f"{API.format(sid=sid)}/Messages.json", params={"To": frm, "PageSize": 30})
    r.raise_for_status()
    msgs = [m for m in r.json().get("messages", []) if m.get("direction") == "inbound"]
    return sorted(msgs, key=lambda m: m.get("date_created") or "")


def cmd_mark() -> None:
    sid, token, frm = creds()
    with httpx.Client(auth=(sid, token), timeout=20) as c:
        st = load_state()
        st["seen"] += [m["sid"] for m in inbound(c, sid, frm)]
        save_state(st)
    print("işaretlendi")


def cmd_wait(timeout: float) -> None:
    sid, token, frm = creds()
    st = load_state()
    seen = set(st["seen"])
    end = time.time() + timeout
    with httpx.Client(auth=(sid, token), timeout=20) as c:
        while time.time() < end:
            new = [m for m in inbound(c, sid, frm) if m["sid"] not in seen]
            if new:
                st["seen"] += [m["sid"] for m in new]
                save_state(st)
                print(json.dumps([
                    {"sid": m["sid"], "from": m["from"], "body": m.get("body", ""), "num_media": int(m.get("num_media") or 0), "date": m.get("date_created")}
                    for m in new
                ], ensure_ascii=False, indent=1))
                return
            time.sleep(1.5)
    print("[]  # zaman aşımı, yeni mesaj yok")


def cmd_media(msg_sid: str) -> None:
    sid, token, _ = creds()
    INBOX.mkdir(parents=True, exist_ok=True)
    with httpx.Client(auth=(sid, token), timeout=30, follow_redirects=True) as c:
        r = c.get(f"{API.format(sid=sid)}/Messages/{msg_sid}/Media.json")
        r.raise_for_status()
        for i, m in enumerate(r.json().get("media_list", [])):
            ctype = m.get("content_type", "image/jpeg")
            ext = {"image/png": ".png", "image/webp": ".webp"}.get(ctype, ".jpg")
            data = c.get(f"https://api.twilio.com{m['uri'].removesuffix('.json')}").content
            out = INBOX / f"{msg_sid}_{i}{ext}"
            out.write_bytes(data)
            print(out)


def cmd_send(to: str, text: str) -> None:
    sys.path.insert(0, str(ROOT.parent))
    from sahaf_ai.channels.twilio_app import split_body  # aynı bölme kuralı

    sid, token, frm = creds()
    with httpx.Client(auth=(sid, token), timeout=20) as c:
        for chunk in split_body(text.replace("\\n", "\n")):
            r = c.post(f"{API.format(sid=sid)}/Messages.json", data={"From": frm, "To": to, "Body": chunk})
            print(r.status_code, r.json().get("sid") or r.text[:200])


def cmd_search(title: str, author: str | None, publisher: str | None) -> None:
    sys.path.insert(0, str(ROOT.parent))
    from sahaf_ai.fastpath.editions import edition_options
    from sahaf_ai.fastpath.vision import SpineRead
    from sahaf_ai.tools.catalog import search_books

    from sahaf_ai.models import BookCandidate
    from sahaf_ai.tools.catalog import normalize_isbn

    cands = asyncio.run(search_books(title, author, publisher, limit=8))
    # Open Library eser başına tek kayıt döner; ilk eserin baskılarını da ekle
    work = next((c.source_id for c in cands if c.source == "open_library" and c.source_id), None)
    if work:
        try:
            r = httpx.get(f"https://openlibrary.org{work}/editions.json", params={"limit": 40}, timeout=10)
            for e in r.json().get("entries", []):
                isbns = (e.get("isbn_13") or []) + (e.get("isbn_10") or [])
                year = next((int(t) for t in str(e.get("publish_date", "")).split() if t.isdigit() and len(t) == 4), None)
                cands.append(BookCandidate(
                    title=e.get("title") or title, authors=[author] if author else [],
                    publisher=(e.get("publishers") or [None])[0], year=year,
                    isbn=next((normalize_isbn(i) for i in isbns if normalize_isbn(i)), None),
                    source="open_library", source_id=e.get("key"),
                ))
        except Exception as exc:  # baskı listesi alınamazsa ana sonuçla devam
            print(f"# baskı listesi alınamadı: {exc}", file=sys.stderr)
    opts = edition_options(cands, SpineRead(title, author or "", publisher or ""))
    print(json.dumps([c.model_dump() for c in opts], ensure_ascii=False, indent=1))


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a:
        sys.exit(__doc__)
    if a[0] == "wait":
        cmd_wait(float(a[2]) if len(a) > 2 and a[1] == "--timeout" else 540)
    elif a[0] == "media":
        cmd_media(a[1])
    elif a[0] == "send":
        cmd_send(a[1], a[2])
    elif a[0] == "search":
        cmd_search(a[1], a[2] if len(a) > 2 else None, a[3] if len(a) > 3 else None)
    elif a[0] == "mark":
        cmd_mark()
    else:
        sys.exit(__doc__)
