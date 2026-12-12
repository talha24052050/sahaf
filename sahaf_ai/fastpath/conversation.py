"""Sahafla WhatsApp sohbetinin durum makinesi (kanaldan bağımsız, test edilebilir).

Akış: fotoğraf -> okuma + katalog -> (baskı belirsizse) sırayla soru -> özet + CSV -> "evet" -> mağaza.
"""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .editions import Book, resolve_all
from .store import Store, write_csv
from .vision import read_shelf

LOW_CONFIDENCE = 0.6

HELP = (
    "📚 Merhaba! Rafınızın ya da kitap yığınınızın *fotoğrafını* gönderin, "
    "kitapları okuyup listesini çıkarayım. Onaylarsanız mağazaya eklerim."
)


@dataclass
class Out:
    text: str
    media_url: str | None = None
    file_path: str | None = None  # Telegram gibi dosyayı doğrudan yükleyen kanallar için


@dataclass
class Session:
    state: str = "idle"  # idle | asking | confirm
    books: list[Book] = field(default_factory=list)
    batch: str = ""
    updated: float = field(default_factory=time.time)
    last_text: str = ""

    def pending(self) -> list[int]:
        return [i for i, b in enumerate(self.books) if b.needs_choice or (b.guven < LOW_CONFIDENCE and not b.teyitli)]


def _line(i: int, b: Book, store: Store, shop: str) -> str:
    line = f"{i}. *{b.baslik}*" + (f" — {b.yazar}" if b.yazar else "")
    meta = ", ".join(x for x in [b.yayinevi, str(b.yil) if b.yil else ""] if x)
    if meta:
        line += f" ({meta})"
    flags = []
    if b.guven < LOW_CONFIDENCE and not b.teyitli:
        flags.append("⚠️ emin değilim")
    if store.exists(shop, b):
        flags.append("🔁 zaten mağazada")
    return line + (f"  [{', '.join(flags)}]" if flags else "")


def check_question(i: int, b: Book) -> str:
    seen = f"“{b.baslik}”" + (f" — {b.yazar}" if b.yazar else "")
    return (
        f"❓ {i}. kitabı tam okuyamadım. {seen} olarak okudum, doğru mu?\n"
        "• Doğruysa: *evet*\n"
        "• Değilse doğrusunu yazın: *Kitap Adı - Yazar*\n"
        "• Listeden çıkarmak için: *çıkar*"
    )


def question(b: Book) -> str:
    lines = [f"❓ *{b.baslik}*" + (f" — {b.yazar}" if b.yazar else ""), "Birden fazla baskı buldum, elinizdeki hangisi?"]
    for n, c in enumerate(b.options, 1):
        meta = ", ".join(x for x in [c.publisher or "yayınevi bilinmiyor", str(c.year) if c.year else "yıl yok", f"ISBN {c.isbn}" if c.isbn else ""] if x)
        lines.append(f"{n}) {meta}")
    lines.append("0) Hiçbiri / emin değilim")
    lines.append("Numarayı yazın.")
    return "\n".join(lines)


def text_orig(s: Session) -> str:
    return s.last_text


class Conversation:
    def __init__(self, store: Store, export_dir: Path, base_url: str, shop: str, *, reader=read_shelf, resolver=resolve_all):
        self.store = store
        self.export_dir = export_dir
        self.base_url = base_url.rstrip("/")
        self.shop = shop
        self.reader = reader
        self.resolver = resolver
        self.sessions: dict[str, Session] = {}

    def session(self, sender: str) -> Session:
        return self.sessions.setdefault(sender, Session())

    # ------------------------------------------------------------------ fotoğraf
    async def on_image(self, sender: str, image: bytes, media_type: str) -> list[Out]:
        s = self.session(sender)
        reads = await self.reader(image, media_type)
        if not reads:
            s.state = "idle"
            return [Out("Fotoğrafta okuyabildiğim bir kitap sırtı bulamadım 😕 Biraz daha yakından, sırtlar net görünecek şekilde tekrar çeker misiniz?")]
        s.books = await self.resolver(reads)
        s.batch = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        s.updated = time.time()
        out = [Out(f"📖 {len(s.books)} kitap okudum.")]
        return out + self._next(s)

    # ------------------------------------------------------------------ metin
    async def on_text(self, sender: str, text: str) -> list[Out]:
        s = self.session(sender)
        t = (text or "").strip().lower()
        s.last_text = (text or "").strip()
        if s.state == "asking":
            return self._answer(s, t)
        if s.state == "confirm":
            return self._confirm(s, t)
        return [Out(HELP)]

    def _answer(self, s: Session, t: str) -> list[Out]:
        pending = s.pending()
        if not pending:
            return self._next(s)
        b = s.books[pending[0]]
        if not b.needs_choice:  # düşük güvenli okuma teyidi
            if t in ("evet", "e", "doğru", "dogru", "tamam", "ok"):
                b.teyitli = True
            elif t in ("çıkar", "cikar", "sil", "hayır", "hayir"):
                s.books.pop(pending[0])
                if not s.books:
                    s.state = "idle"
                    return [Out("Listede kitap kalmadı. Yeni bir fotoğraf gönderebilirsiniz.")]
            elif t:
                baslik, _, yazar = text_orig(s).partition(" - ")
                b.baslik, b.yazar = baslik.strip() or b.baslik, yazar.strip() or b.yazar
                b.teyitli, b.guven = True, 1.0
            return self._next(s)
        m = re.fullmatch(r"\s*(\d+)\s*\)?\s*", t)
        if not m or int(m.group(1)) > len(b.options):
            return [Out(f"Lütfen 0 ile {len(b.options)} arasında bir numara yazın.\n\n" + question(b))]
        n = int(m.group(1))
        if n == 0:
            b.options = []  # okunduğu gibi kalır, katalog bilgisi eklenmez
        else:
            b.apply(b.options[n - 1])
        return self._next(s)

    def _next(self, s: Session) -> list[Out]:
        pending = s.pending()
        if pending:
            s.state = "asking"
            b = s.books[pending[0]]
            return [Out(question(b) if b.needs_choice else check_question(pending[0] + 1, b))]
        s.state = "confirm"
        return [self._summary(s)]

    def _summary(self, s: Session) -> Out:
        path = write_csv(s.books, self.export_dir / f"{s.batch}.csv")
        lines = ["📋 *Liste hazır:*"] + [_line(i, b, self.store, self.shop) for i, b in enumerate(s.books, 1)]
        lines += [
            "",
            "Mağazaya eklememi onaylıyor musunuz? *evet* / *hayır*",
            "Bir kitabı çıkarmak için: *çıkar 3* (birden fazla: *çıkar 2 5*)",
        ]
        return Out("\n".join(lines), media_url=f"{self.base_url}/exports/{path.name}", file_path=str(path))

    def _confirm(self, s: Session, t: str) -> list[Out]:
        if t.startswith("çıkar") or t.startswith("cikar"):
            nums = sorted({int(x) for x in re.findall(r"\d+", t)}, reverse=True)
            removed = [s.books.pop(n - 1).baslik for n in nums if 1 <= n <= len(s.books)]
            if not s.books:
                s.state = "idle"
                return [Out("Listede kitap kalmadı. Yeni bir fotoğraf gönderebilirsiniz.")]
            msg = f"Çıkarıldı: {', '.join(removed)}" if removed else "Bu numarada kitap yok."
            return [Out(msg), self._summary(s)]
        if t in ("evet", "e", "onay", "onayla", "onaylıyorum", "tamam", "ok"):
            added, skipped = self.store.add_many(self.shop, s.books)
            s.state, s.books = "idle", []
            extra = f" ({skipped} kitap zaten mağazadaydı, atlandı)" if skipped else ""
            return [Out(f"✅ {added} kitap mağazaya eklendi{extra}.\n🛒 {self.base_url}/magaza")]
        if t in ("hayır", "hayir", "h", "iptal", "vazgeç", "vazgec"):
            s.state, s.books = "idle", []
            return [Out("Tamam, hiçbir şey eklemedim. Yeni bir fotoğraf gönderebilirsiniz.")]
        return [Out("Lütfen *evet*, *hayır* ya da *çıkar 3* yazın.")]
