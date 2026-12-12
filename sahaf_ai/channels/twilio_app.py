"""Twilio WhatsApp sandbox kanalı + demo mağaza sitesi (tek FastAPI uygulaması).

Çalıştırma:
    uvicorn sahaf_ai.channels.twilio_app:app --host 0.0.0.0 --port ${PORT:-8000}

Ortam değişkenleri:
    ANTHROPIC_API_KEY          vision çağrısı için
    TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN
    TWILIO_WHATSAPP_FROM       ör. whatsapp:+14155238886 (sandbox numarası)
    PUBLIC_BASE_URL            ör. https://sahaf.up.railway.app (imza doğrulaması ve linkler için)
    SAHAF_SHOP_NAME            mağazada görünen sahaf adı (varsayılan "Demo Sahaf")
    SAHAF_DATA_DIR             veri klasörü (varsayılan ./data)
    SAHAF_DEV_INSECURE_WEBHOOK=1  yalnızca yerel geliştirmede imza doğrulamasını atlar
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import logging
import os
import re
from pathlib import Path

import httpx
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

from dotenv import load_dotenv

from sahaf_ai.fastpath.conversation import Conversation, Out
from sahaf_ai.fastpath.store import Store

load_dotenv(override=False)

logger = logging.getLogger(__name__)

TWIML_EMPTY = '<?xml version="1.0" encoding="UTF-8"?><Response></Response>'
MAX_BODY = 1500  # WhatsApp/Twilio gövde sınırı 1600


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


DATA_DIR = Path(_env("SAHAF_DATA_DIR", "data")).expanduser().resolve()
EXPORT_DIR = DATA_DIR / "exports"
COVER_DIR = DATA_DIR / "kapaklar"  # kendi sunucumuzdan verilen kapak resimleri
SHOP = _env("SAHAF_SHOP_NAME", "Demo Sahaf")


def base_url() -> str:
    return _env("PUBLIC_BASE_URL").rstrip("/")


store = Store(DATA_DIR / "magaza.db")
conversation = Conversation(store, EXPORT_DIR, base_url() or "http://localhost:8000", SHOP)
_locks: dict[str, asyncio.Lock] = {}

app = FastAPI(title="Sahaf Pazarı (demo)")
_bot_task: asyncio.Task | None = None


@app.on_event("startup")
async def _start_telegram() -> None:
    """TELEGRAM_BOT_TOKEN tanımlıysa Telegram botunu aynı süreçte başlatır."""
    global _bot_task
    from sahaf_ai.channels.telegram_bot import from_env

    bot = from_env(conversation)
    if bot:
        _bot_task = asyncio.create_task(bot.run())


_price_task: asyncio.Task | None = None


@app.on_event("startup")
async def _start_prices() -> None:
    """Fiyatı olmayan kitapları web aramasıyla arka planda fiyatlandırır (SAHAF_PRICES=0 ile kapalı)."""
    global _price_task
    if _env("SAHAF_PRICES", "1") != "0":
        from sahaf_ai.fastpath.prices import price_worker

        _price_task = asyncio.create_task(price_worker(store))


# ---------------------------------------------------------------- Twilio yardımcıları
def twilio_signature(url: str, params: dict[str, str], token: str) -> str:
    data = url + "".join(k + params[k] for k in sorted(params))
    return base64.b64encode(hmac.new(token.encode(), data.encode(), hashlib.sha1).digest()).decode()


def split_body(text: str, limit: int = MAX_BODY) -> list[str]:
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > limit and cur:
            chunks.append(cur)
            cur = ""
        cur = f"{cur}\n{line}" if cur else line
    if cur:
        chunks.append(cur)
    return chunks or [""]


async def send(to: str, out: Out) -> None:
    sid, token, sender = _env("TWILIO_ACCOUNT_SID"), _env("TWILIO_AUTH_TOKEN"), _env("TWILIO_WHATSAPP_FROM")
    if not (sid and token and sender):
        logger.warning("Twilio ayarları eksik, mesaj gönderilmedi: %s", out.text[:80])
        return
    url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
    async with httpx.AsyncClient(timeout=20) as client:
        for i, chunk in enumerate(split_body(out.text)):
            data = {"From": sender, "To": to, "Body": chunk}
            if out.media_url and i == 0:
                data["MediaUrl"] = out.media_url
            r = await client.post(url, data=data, auth=(sid, token))
            if r.status_code >= 300:
                logger.error("Twilio gönderim hatası %s: %s", r.status_code, r.text[:300])


async def download_media(url: str) -> bytes:
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        r = await client.get(url, auth=(_env("TWILIO_ACCOUNT_SID"), _env("TWILIO_AUTH_TOKEN")))
        r.raise_for_status()
        return r.content


async def handle(sender: str, params: dict[str, str]) -> None:
    lock = _locks.setdefault(sender, asyncio.Lock())
    async with lock:
        try:
            if int(params.get("NumMedia", "0") or 0) > 0:
                await send(sender, Out("📷 Fotoğrafı aldım, kitapları okuyorum… (yaklaşık 20-40 sn)"))
                image = await download_media(params["MediaUrl0"])
                outs = await conversation.on_image(sender, image, params.get("MediaContentType0", "image/jpeg"))
            else:
                outs = await conversation.on_text(sender, params.get("Body", ""))
        except Exception:
            logger.exception("Mesaj işlenemedi")
            outs = [Out("Bir hata oldu, lütfen tekrar dener misiniz? 🙏")]
        for out in outs:
            await send(sender, out)


# ---------------------------------------------------------------- uç noktalar
@app.post("/twilio/whatsapp")
async def twilio_whatsapp(request: Request, background: BackgroundTasks) -> Response:
    form = await request.form()
    params = {k: str(v) for k, v in form.items()}
    if _env("SAHAF_DEV_INSECURE_WEBHOOK") != "1":
        token = _env("TWILIO_AUTH_TOKEN")
        if not token or not base_url():
            raise HTTPException(503, "TWILIO_AUTH_TOKEN ve PUBLIC_BASE_URL gerekli")
        expected = twilio_signature(base_url() + request.url.path, params, token)
        if not hmac.compare_digest(expected, request.headers.get("X-Twilio-Signature", "")):
            raise HTTPException(403, "Geçersiz Twilio imzası")
    sender = params.get("From", "")
    if sender:
        background.add_task(handle, sender, params)
    return Response(TWIML_EMPTY, media_type="application/xml")


@app.get("/exports/{name}")
async def export_file(name: str) -> FileResponse:
    if not re.fullmatch(r"[\w\-]+\.csv", name):
        raise HTTPException(404)
    path = EXPORT_DIR / name
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="text/csv", filename=name)


@app.get("/kapaklar/{name}")
async def cover_file(name: str) -> FileResponse:
    if not re.fullmatch(r"[\w\-]+\.jpg", name):
        raise HTTPException(404)
    path = COVER_DIR / name
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="image/jpeg")


@app.get("/api/kitaplar")
async def api_books() -> JSONResponse:
    return JSONResponse(store.list())


@app.get("/healthz")
async def healthz() -> dict:
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
@app.get("/magaza", response_class=HTMLResponse)
async def magaza() -> HTMLResponse:
    return HTMLResponse(PAGE.replace("{{SHOP}}", html.escape(SHOP)))


PAGE = """<!DOCTYPE html>
<html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sahaf Pazarı · demo</title>
<style>
:root{--ink:#2b2118;--muted:#7a6a5a;--paper:#f7f1e6;--card:#fffdf8;--accent:#9b3d1f;--line:#e6dccb}
*{box-sizing:border-box}body{margin:0;font-family:Georgia,'Times New Roman',serif;background:var(--paper);color:var(--ink)}
header{padding:28px 32px 16px;border-bottom:1px solid var(--line);display:flex;justify-content:space-between;align-items:flex-end;gap:16px;flex-wrap:wrap}
h1{margin:0;font-size:30px;letter-spacing:.5px}h1 span{color:var(--accent)}
.sub{color:var(--muted);font-size:14px;margin-top:6px;font-family:system-ui,sans-serif}
.demo{background:#efe4d0;color:#6b4e2e;font:12px system-ui,sans-serif;padding:8px 32px;border-bottom:1px solid var(--line)}
.stats{font:14px system-ui,sans-serif;color:var(--muted)}.stats b{color:var(--ink);font-size:22px}
input{font:15px system-ui,sans-serif;padding:10px 14px;border:1px solid var(--line);border-radius:10px;width:280px;background:#fff}
main{padding:24px 32px;display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:18px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:hidden;display:flex;flex-direction:column;transition:transform .2s}
.card.new{animation:pop 1.2s ease-out;border-color:var(--accent)}
@keyframes pop{0%{transform:scale(.85);opacity:0}60%{transform:scale(1.03);opacity:1}100%{transform:scale(1)}}
.cover{aspect-ratio:2/3;background:linear-gradient(160deg,#8a5a3b,#4e3222);display:flex;align-items:center;justify-content:center;color:#f7e9d4;text-align:center;padding:14px;font-size:15px;position:relative}
.cover img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
.body{padding:10px 12px 14px;font-family:system-ui,sans-serif}
.t{font-weight:600;font-size:14px;line-height:1.3}.a{color:var(--muted);font-size:13px;margin-top:3px}
.m{color:var(--muted);font-size:12px;margin-top:6px}.pr{margin-top:8px;font-weight:700;font-size:16px;color:var(--accent)}.pr span{display:block;font-weight:400;font-size:11px;color:var(--muted);margin-top:2px}.pr a{color:inherit}.pr.wait{font-weight:400;font-size:12px;color:var(--muted);font-style:italic}.badge{display:inline-block;background:var(--accent);color:#fff;font-size:11px;padding:2px 7px;border-radius:999px;margin-top:8px}
.empty{grid-column:1/-1;text-align:center;color:var(--muted);padding:80px 0;font-family:system-ui,sans-serif}
</style></head><body>
<div class="demo">Bu sayfa COSMOPOL Hackathon için hazırlanmış bir demodur; gerçek bir satış platformu değildir.</div>
<header><div><h1>Sahaf <span>Pazarı</span></h1><div class="sub">{{SHOP}} · Telegram'dan gelen raf fotoğraflarıyla otomatik listelenen kitaplar</div></div>
<div class="stats"><b id="count">0</b> kitap &nbsp; <input id="q" placeholder="Kitap ya da yazar ara…"></div></header>
<main id="grid"><div class="empty">Henüz kitap yok. Sahaf Telegram'dan bir raf fotoğrafı gönderip onaylayınca burada belirecek.</div></main>
<script>
const seen=new Set();let first=true,data=[];
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function card(b,isNew){const src=b.kapak||(b.isbn?`https://covers.openlibrary.org/b/isbn/${b.isbn}-M.jpg?default=false`:'');const img=src?`<img src="${esc(src)}" onerror="this.remove()" alt="">`:'';
const meta=[b.yayinevi,b.yil].filter(Boolean).map(esc).join(' · ');
const price=b.fiyat_durum==='ok'?`<div class="pr">${Math.round(b.fiyat)} TL<span>${[b.fiyat_yeni?`Yenisi ${Math.round(b.fiyat_yeni)} TL`:'',b.fiyat_kaynak==='Tahmini'?'Tahmini fiyat':(b.fiyat_kaynak?(b.fiyat_url?`<a href="${esc(b.fiyat_url)}" target="_blank" rel="noopener noreferrer">${esc(b.fiyat_kaynak)}</a>`:esc(b.fiyat_kaynak)):'')].filter(Boolean).join(' · ')}</span></div>`:(b.fiyat_durum==='yok'?'':'<div class="pr wait">Fiyat araştırılıyor…</div>');
return `<div class="card${isNew?' new':''}"><div class="cover">${esc(b.baslik)}${img}</div><div class="body"><div class="t">${esc(b.baslik)}</div><div class="a">${esc(b.yazar)}</div>${meta?`<div class="m">${meta}</div>`:''}${price}${(Date.now()/1000-b.created_at)<120?'<span class="badge">Yeni</span>':''}</div></div>`}
function render(){const q=document.getElementById('q').value.toLocaleLowerCase('tr');const rows=data.filter(b=>!q||(b.baslik+' '+(b.yazar||'')).toLocaleLowerCase('tr').includes(q));
document.getElementById('count').textContent=data.length;const g=document.getElementById('grid');
if(!rows.length){g.innerHTML='<div class="empty">'+(data.length?'Sonuç yok.':'Henüz kitap yok. Sahaf Telegram\\'dan bir raf fotoğrafı gönderip onaylayınca burada belirecek.')+'</div>';return}
g.innerHTML=rows.map(b=>{const n=!first&&!seen.has(b.id);seen.add(b.id);return card(b,n)}).join('');first=false}
async function load(){try{const r=await fetch('/api/kitaplar');data=await r.json();render()}catch(e){}}
document.getElementById('q').addEventListener('input',render);load();setInterval(load,3000);
</script></body></html>"""
