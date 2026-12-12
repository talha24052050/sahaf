"""Sahaf AI için süreç içi (in-process) MCP sunucuları.

Araç mantığı `sahaf_ai.tools.*` modüllerindedir; burada yalnızca ince sarmalayıcılar bulunur.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from pathlib import Path
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from claude_agent_sdk import SdkMcpTool, create_sdk_mcp_server, tool

from sahaf_ai.config import Settings
from sahaf_ai.models import BookRecord, SpineBox
from sahaf_ai.tools import catalog, image_ops, media, nadirkitap, pricing
from sahaf_ai.tools.inventory import Inventory
from sahaf_ai.tools.whatsapp import WhatsAppClient

logger = logging.getLogger(__name__)

SERVER_TOOLS: dict[str, list[str]] = {
    "goruntu": ["image_info", "crop_spines"],
    "katalog": ["search_books", "lookup_isbn"],
    "envanter": ["find_duplicate", "next_sku", "add_book", "list_books"],
    "piyasa": ["suggest_price"],
    "medya": ["store_image"],
    "nadirkitap": ["build_listing", "publish_listings"],
    "whatsapp": ["send_message"],
}

_STATUSES = ["ready", "needs_review", "duplicate", "rejected", "published"]

Handler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


def tool_name(server: str, tool: str) -> str:
    """MCP araç adı: mcp__<sunucu>__<araç>."""
    return f"mcp__{server}__{tool}"


def allowed_tool_names(servers: list[str] | None = None) -> list[str]:
    """Verilen sunucuların (varsayılan: hepsi) tam araç adlarını döner."""
    names = servers if servers is not None else list(SERVER_TOOLS)
    unknown = [s for s in names if s not in SERVER_TOOLS]
    if unknown:
        raise KeyError(f"Bilinmeyen MCP sunucusu: {', '.join(unknown)}")
    return [tool_name(s, t) for s in names for t in SERVER_TOOLS[s]]


def _ok(result: Any) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, default=str)}]}


def _err(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "is_error": True}


def _safe(label: str, fn: Handler) -> Handler:
    """Hataları Türkçe `is_error` sonucuna çevirir."""

    async def wrapper(args: dict[str, Any]) -> dict[str, Any]:
        try:
            return _ok(await fn(args))
        except (ValueError, FileNotFoundError, NotImplementedError, KeyError) as exc:
            logger.warning("%s hatası: %s", label, exc)
            return _err(f"{label} başarısız: {exc}")
        except httpx.HTTPError as exc:
            logger.warning("%s ağ hatası: %s", label, exc)
            return _err(f"{label} için ağ hatası: {exc}")
        except Exception as exc:  # noqa: BLE001 - araç sonucu olarak raporlanır
            logger.exception("%s beklenmeyen hata", label)
            return _err(f"{label} sırasında beklenmeyen hata: {type(exc).__name__}: {exc}")

    return wrapper


def _str(desc: str) -> dict[str, Any]:
    return {"type": "string", "description": desc}


def _schema(props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required}


def _digits(phone: str | None) -> str:
    return re.sub(r"\D", "", phone or "")


def _build_registry(
    settings: Settings,
    http_client: httpx.AsyncClient | None,
    *,
    approved_skus: Iterable[str] | None = None,
    allowed_recipient: str | None = None,
    allowed_dirs: Iterable[str | Path] = (),
) -> dict[str, SdkMcpTool[Any]]:
    inventory = Inventory(settings.db_path)
    approved: frozenset[str] | None = None if approved_skus is None else frozenset(approved_skus)
    recipient = _digits(allowed_recipient) or None
    roots = [Path(settings.data_dir).resolve()]
    roots += [Path(d).resolve() for d in allowed_dirs]

    def check_path(value: str, label: str = "Dosya yolu") -> str:
        """Yolu çözümler; izinli kök klasörlerin dışındaysa ValueError fırlatır."""
        resolved = Path(value).expanduser().resolve()
        if not any(resolved.is_relative_to(r) for r in roots):
            raise ValueError(f"{label} izinli klasörlerin dışında: {value}")
        return str(resolved)

    wa = WhatsAppClient(settings.whatsapp_token, settings.whatsapp_phone_id, client=http_client)
    registry: dict[str, SdkMcpTool[Any]] = {}

    def register(server: str, name: str, description: str, schema: dict[str, Any], fn: Handler) -> None:
        wrapped = _safe(f"{server}.{name}", fn)
        registry[tool_name(server, name)] = tool(name, description, schema)(wrapped)

    # ---- goruntu
    async def image_info(args: dict[str, Any]) -> Any:
        return image_ops.image_info(check_path(args["image_path"], "Görsel yolu"))

    register(
        "goruntu", "image_info",
        "Bir görselin boyutlarını döner. Girdi: image_path (yerel dosya yolu). "
        "Çıktı: {width, height, format} (piksel).",
        _schema({"image_path": _str("Görselin yerel dosya yolu")}, ["image_path"]),
        image_info,
    )

    async def crop_spines(args: dict[str, Any]) -> Any:
        boxes = [SpineBox.model_validate(b) for b in args["boxes"]]
        out_dir = settings.media_dir / "crops"
        out_dir.mkdir(parents=True, exist_ok=True)
        result = image_ops.crop_spines(check_path(args["image_path"], "Görsel yolu"), boxes, out_dir)
        return [b.model_dump() for b in result]

    register(
        "goruntu", "crop_spines",
        "Raf fotoğrafından kitap sırtlarını kırpar. Kutu koordinatları 0-1 arası oranlardır "
        "(x,y sol-üst köşe; w,h genişlik/yükseklik; index soldan sağa 0'dan başlar). "
        "Çıktı: crop_path alanı dolu kutu listesi; kırpılmış görseller okunabilir (yatay) hale getirilir.",
        _schema({
            "image_path": _str("Raf fotoğrafının yerel dosya yolu"),
            "boxes": {
                "type": "array",
                "description": "Kitap sırtı kutuları",
                "items": {
                    "type": "object",
                    "properties": {
                        "index": {"type": "integer", "description": "Soldan sağa sıra, 0'dan başlar"},
                        "x": {"type": "number", "minimum": 0, "maximum": 1},
                        "y": {"type": "number", "minimum": 0, "maximum": 1},
                        "w": {"type": "number", "exclusiveMinimum": 0, "maximum": 1},
                        "h": {"type": "number", "exclusiveMinimum": 0, "maximum": 1},
                    },
                    "required": ["index", "x", "y", "w", "h"],
                },
            },
        }, ["image_path", "boxes"]),
        crop_spines,
    )

    # ---- katalog
    async def search_books(args: dict[str, Any]) -> Any:
        found = await catalog.search_books(
            args["title"], args.get("author"), args.get("publisher"),
            client=http_client, google_api_key=settings.google_books_api_key,
        )
        return [c.model_dump() for c in found]

    register(
        "katalog", "search_books",
        "Google Books ve Open Library'de kitap arar. Girdi: title (zorunlu), author, publisher (isteğe bağlı). "
        "Çıktı: BookCandidate listesi (title, authors, publisher, year, isbn, source). Boş liste = eşleşme yok.",
        _schema({
            "title": _str("Kitap adı"),
            "author": _str("Yazar adı"),
            "publisher": _str("Yayınevi"),
        }, ["title"]),
        search_books,
    )

    async def lookup_isbn(args: dict[str, Any]) -> Any:
        cand = await catalog.lookup_isbn(
            args["isbn"], client=http_client, google_api_key=settings.google_books_api_key
        )
        return cand.model_dump() if cand else None

    register(
        "katalog", "lookup_isbn",
        "ISBN-10 veya ISBN-13 ile kitap bilgisi getirir (tire/boşluk serbest, sağlama toplamı doğrulanır). "
        "Çıktı: BookCandidate veya bulunamazsa null.",
        _schema({"isbn": _str("ISBN-10 veya ISBN-13")}, ["isbn"]),
        lookup_isbn,
    )

    # ---- envanter
    async def find_duplicate(args: dict[str, Any]) -> Any:
        return inventory.find_duplicate(
            args["title"], args.get("author"), args.get("isbn"), shop_id=args["shop_id"]
        )

    register(
        "envanter", "find_duplicate",
        "Sahafın envanterinde aynı kitap var mı bakar (ISBN veya normalize başlık+yazar; "
        "yalnızca verilen shop_id'nin kayıtları). Çıktı: mevcut kayıt veya null.",
        _schema({
            "title": _str("Kitap adı"),
            "author": _str("Yazar"),
            "isbn": _str("ISBN"),
            "shop_id": _str("Sahaf/dükkan kimliği"),
        }, ["title", "shop_id"]),
        find_duplicate,
    )

    async def next_sku(args: dict[str, Any]) -> Any:
        return {"sku": inventory.next_sku(args["shelf"])}

    register(
        "envanter", "next_sku",
        "Raf için yeni ürün kodu üretir (SHF-<RAF>-<YYYYMMDD>-<NNN>). Girdi: shelf (raf adı/kodu). "
        "Çıktı: {sku}.",
        _schema({"shelf": _str("Raf adı veya kodu, ör. A1")}, ["shelf"]),
        next_sku,
    )

    async def add_book(args: dict[str, Any]) -> Any:
        record = BookRecord.model_validate(args["record"])
        shop_id = args["shop_id"]
        # SKU'yu LLM seçemez: yalnızca aynı sahafta zaten var olan SKU (güncelleme) korunur.
        if record.sku and inventory.get_shop_id(record.sku) != shop_id:
            record = record.model_copy(update={"sku": None})
        return inventory.add_book(record, shop_id, shelf=args.get("shelf") or "GENEL").model_dump()

    register(
        "envanter", "add_book",
        "Kitabı envantere kaydeder. SKU her zaman araç tarafından raf koduyla üretilir; kayıttaki sku "
        "yalnızca aynı sahafta zaten varsa (güncelleme) korunur, aksi halde yok sayılır. Girdi: record "
        "(BookRecord JSON: index, title, confidence zorunlu; author, publisher, year, isbn, status, "
        "issues, price, condition, crop_path isteğe bağlı), shop_id ve isteğe bağlı shelf (raf kodu, "
        "varsayılan GENEL). Çıktı: kaydedilen BookRecord.",
        _schema({
            "record": {"type": "object", "description": "BookRecord JSON nesnesi",
                       "required": ["index", "title", "confidence"]},
            "shop_id": _str("Sahaf/dükkan kimliği"),
            "shelf": _str("Raf kodu, ör. A1 (SKU bu koda göre üretilir; varsayılan GENEL)"),
        }, ["record", "shop_id"]),
        add_book,
    )

    async def list_books(args: dict[str, Any]) -> Any:
        return [b.model_dump() for b in inventory.list_books(args.get("status"))]

    register(
        "envanter", "list_books",
        "Envanterdeki kitapları listeler. İsteğe bağlı status filtresi: "
        + ", ".join(_STATUSES) + ". Çıktı: BookRecord listesi.",
        _schema({"status": {"type": "string", "enum": _STATUSES, "description": "Durum filtresi"}}, []),
        list_books,
    )

    # ---- piyasa
    async def suggest_price(args: dict[str, Any]) -> Any:
        return pricing.suggest_price(
            year=args.get("year"),
            condition=args.get("condition") or "İyi",
            publisher=args.get("publisher"),
            is_first_edition=bool(args.get("is_first_edition", False)),
            comparable_prices=[float(p) for p in args.get("comparable_prices") or []] or None,
        ).model_dump()

    register(
        "piyasa", "suggest_price",
        "Sezgisel TL fiyat önerisi üretir (yıl, durum, ilk baskı). condition: 'Yeni gibi', 'Çok iyi', "
        "'İyi', 'Orta', 'Yıpranmış'. Çıktı: {amount_try, low_try, high_try, rationale}.",
        _schema({
            "year": {"type": "integer", "description": "Basım yılı"},
            "condition": _str("Kitap durumu (Türkçe etiket)"),
            "publisher": _str("Yayınevi"),
            "is_first_edition": {"type": "boolean", "description": "İlk baskı mı"},
            "comparable_prices": {
                "type": "array", "items": {"type": "number"},
                "description": "Benzer ilanların TL fiyatları (verilirse medyan esas alınır)",
            },
        }, []),
        suggest_price,
    )

    # ---- medya
    async def store_image(args: dict[str, Any]) -> Any:
        settings.media_dir.mkdir(parents=True, exist_ok=True)
        src = check_path(args["src_path"], "Kaynak görsel yolu")
        return media.store_image(src, settings.media_dir, args["shop_id"])

    register(
        "medya", "store_image",
        "Görseli medya deposuna kopyalar (aynı içerik tekrar kopyalanmaz). "
        "Çıktı: {media_id, path, url}.",
        _schema({
            "src_path": _str("Kaynak görselin yerel yolu"),
            "shop_id": _str("Sahaf/dükkan kimliği"),
        }, ["src_path", "shop_id"]),
        store_image,
    )

    # ---- nadirkitap
    def _listing_for(sku: str) -> Any:
        record = inventory.get_book(sku)
        if record is None:
            raise ValueError(f"Envanterde {sku} kodlu kitap bulunamadı.")
        return nadirkitap.build_listing(record)

    async def build_listing(args: dict[str, Any]) -> Any:
        image_path = args.get("image_path")
        if image_path:
            image_path = check_path(image_path, "İlan görseli yolu")
            if inventory.get_book(args["sku"]) is None:
                raise ValueError(f"Envanterde {args['sku']} kodlu kitap bulunamadı.")
            inventory.set_crop_path(args["sku"], image_path)  # sonraki yayın aşamasında da kalır
        return _listing_for(args["sku"]).model_dump()

    register(
        "nadirkitap", "build_listing",
        "Envanterdeki kitaptan nadirkitap.com ilanı oluşturur. Kitabın fiyatı olmalıdır. "
        "Girdi: sku ve isteğe bağlı image_path (medya deposundaki görsel yolu; kayda kalıcı yazılır). "
        "Çıktı: Listing (başlık, fiyat, Türkçe açıklama vb.).",
        _schema({
            "sku": _str("Ürün kodu"),
            "image_path": _str("İlan görselinin yolu (store_image çıktısındaki path)"),
        }, ["sku"]),
        build_listing,
    )

    async def publish_listings(args: dict[str, Any]) -> Any:
        # Onay kapısı kodda uygulanır (prompt'a güvenilmez).
        if approved is None:
            raise ValueError("Bu aşamada yayın yapılamaz: onaylı SKU listesi tanımlı değil.")
        skus: list[str] = list(dict.fromkeys(args["skus"]))
        rejected: list[str] = []
        valid: list[str] = []
        for sku in skus:
            if sku not in approved:
                rejected.append(f"{sku} (sahaf onayı yok)")
                continue
            book = inventory.get_book(sku)
            if book is None:
                rejected.append(f"{sku} (envanterde yok)")
            elif book.status != "ready":
                rejected.append(f"{sku} (durum 'ready' değil: {book.status})")
            else:
                valid.append(sku)
        if rejected:
            raise ValueError(
                "yayına uygun olmayan SKU'lar: "
                + "; ".join(rejected)
                + (f". Geçerli SKU'lar ({', '.join(valid)}) bu çağrıda dışa aktarılmadı; "
                   "yalnızca geçerlileri içeren yeni bir çağrı yapın." if valid else "")
            )
        listings = [_listing_for(s) for s in valid]
        results = nadirkitap.publish_listings(
            listings, dry_run=True, export_dir=settings.export_dir, batch_name=args["batch_name"]
        )
        for r in results:
            inventory.set_status(r["sku"], "published")
        return results

    register(
        "nadirkitap", "publish_listings",
        "İlanları CSV/JSON olarak dışa aktarır (gerçek yayın YAPILMAZ; nadirkitap'ın resmi API'si yok, "
        "dosya panelden elle yüklenir). Başarılı SKU'ların durumu 'published' olur. "
        "Girdi: skus (liste), batch_name. Çıktı: her ilan için {sku, status:'exported', json_path, csv_path}.",
        _schema({
            "skus": {"type": "array", "items": {"type": "string"}, "minItems": 1,
                     "description": "Dışa aktarılacak ürün kodları"},
            "batch_name": _str("Dışa aktarım adı (dosya adında kullanılır)"),
        }, ["skus", "batch_name"]),
        publish_listings,
    )

    # ---- whatsapp
    async def send_message(args: dict[str, Any]) -> Any:
        if recipient is None:
            raise ValueError("Mesaj gönderimi kapalı: izinli alıcı tanımlı değil.")
        if _digits(args["to"]) != recipient:
            raise ValueError("Bu numaraya mesaj gönderilemez: yalnızca izinli alıcıya gönderilebilir.")
        return await wa.send_text(recipient, args["text"])

    register(
        "whatsapp", "send_message",
        "WhatsApp'tan metin mesajı gönderir (yapılandırma yoksa konsola yazar). "
        "Girdi: to (telefon, ülke kodlu, + olmadan), text. Çıktı: API yanıtı veya {status:'console'}.",
        _schema({"to": _str("Alıcı telefon numarası, ör. 905551112233"), "text": _str("Mesaj metni")},
                ["to", "text"]),
        send_message,
    )

    return registry


def build_tool_registry(
    settings: Settings,
    *,
    http_client: httpx.AsyncClient | None = None,
    approved_skus: Iterable[str] | None = None,
    allowed_recipient: str | None = None,
    allowed_dirs: Iterable[str | Path] = (),
) -> dict[str, SdkMcpTool[Any]]:
    """Tam araç adı (mcp__sunucu__araç) -> SdkMcpTool sözlüğü; testlerde `.handler(args)` çağrılabilir.

    Güvenlik kapıları kodda uygulanır:
    - `approved_skus` None ise `publish_listings` tümüyle reddeder (analiz aşaması).
    - `allowed_recipient` None ise `send_message` reddeder; aksi halde yalnızca o numaraya gönderir.
    - Dosya yolu alan araçlar `settings.data_dir` ve `allowed_dirs` dışındaki yolları reddeder.
    """
    return _build_registry(
        settings, http_client,
        approved_skus=approved_skus, allowed_recipient=allowed_recipient, allowed_dirs=allowed_dirs,
    )


def build_mcp_servers(
    settings: Settings,
    *,
    http_client: httpx.AsyncClient | None = None,
    approved_skus: Iterable[str] | None = None,
    allowed_recipient: str | None = None,
    allowed_dirs: Iterable[str | Path] = (),
) -> dict[str, Any]:
    """Her sunucu için bir in-process MCP sunucu yapılandırması üretir (bkz. `build_tool_registry`)."""
    settings.ensure_dirs()
    registry = _build_registry(
        settings, http_client,
        approved_skus=approved_skus, allowed_recipient=allowed_recipient, allowed_dirs=allowed_dirs,
    )
    servers: dict[str, Any] = {}
    for server, names in SERVER_TOOLS.items():
        servers[server] = create_sdk_mcp_server(
            name=server, tools=[registry[tool_name(server, n)] for n in names]
        )
    return servers
