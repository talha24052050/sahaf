# Ortak arayüzler (geliştirici notu)

Bu dosya alt agentların paralel çalışırken uyacağı sözleşmedir. Modeller: `sahaf_ai/models.py` (DEĞİŞTİRMEYİN).

## sahaf_ai/config.py  (A)
```python
@dataclass(frozen=True)
class Settings:
    data_dir: Path            # SAHAF_DATA_DIR, varsayılan ./data
    db_path: Path             # data_dir / "sahaf.db"
    media_dir: Path           # data_dir / "media"
    export_dir: Path          # data_dir / "exports"
    confidence_threshold: float  # CONFIDENCE_THRESHOLD, varsayılan 0.85
    orchestrator_model: str   # SAHAF_ORCHESTRATOR_MODEL, varsayılan "opus"
    worker_model: str         # SAHAF_WORKER_MODEL, varsayılan "sonnet"
    max_budget_usd: float | None  # SAHAF_MAX_BUDGET_USD, opsiyonel
    anthropic_api_key: str | None
    google_books_api_key: str | None
    whatsapp_token: str | None
    whatsapp_phone_id: str | None
    whatsapp_verify_token: str | None
    def auth_mode(self) -> Literal["api_key", "claude_code_login"]: ...
    def ensure_dirs(self) -> None: ...

def load_settings(env_file: str | Path | None = ".env") -> Settings: ...  # python-dotenv; override=False
```

## sahaf_ai/tools/image_ops.py  (A)
```python
def image_info(image_path: str) -> dict           # {"width", "height", "format"}
def crop_spines(image_path: str, boxes: list[SpineBox], out_dir: str | Path) -> list[SpineBox]
    # normalize kutuları piksele çevirir, sınırlara kırpar, autocontrast uygular;
    # yüksek/dar sırtları (h > 1.5*w) 90° döndürüp yazıyı yataylaştırır;
    # <out_dir>/<görsel_adı>_spine_<index>.jpg kaydeder; crop_path dolu SpineBox listesi döner.
def make_synthetic_shelf(out_path: str | Path, books: list[dict]) -> str
    # books: [{"title", "author", "publisher"}]; renkli dikey sırtlar, döndürülmüş yazı; demo/test görseli.
```

## sahaf_ai/tools/media.py  (A)
```python
def store_image(src_path: str | Path, media_dir: Path, shop_id: str) -> dict
    # {"media_id": sha256[:16], "path": str, "url": "file://..."}; aynı içerik ikinci kez kopyalanmaz.
```

## sahaf_ai/tools/inventory.py  (A)
```python
class Inventory:
    def __init__(self, db_path: Path): ...   # SQLite, tablo yoksa oluşturur
    def find_duplicate(self, title: str, author: str | None = None, isbn: str | None = None) -> dict | None
        # ISBN eşleşmesi veya normalize (küçük harf, Türkçe karakter katlama, noktalama yok) başlık+yazar eşleşmesi
    def next_sku(self, shelf: str, on: date | None = None) -> str   # "SHF-<SHELF>-<YYYYMMDD>-<NNN>", günlük artan
    def add_book(self, record: BookRecord, shop_id: str) -> BookRecord  # sku yoksa üretir, kaydeder, döner
    def set_status(self, sku: str, status: BookStatus) -> None
    def get_book(self, sku: str) -> BookRecord | None
    def list_books(self, status: BookStatus | None = None) -> list[BookRecord]
```

## sahaf_ai/tools/catalog.py  (B)
```python
async def search_books(title: str, author: str | None = None, publisher: str | None = None,
                       *, client: httpx.AsyncClient | None = None, google_api_key: str | None = None,
                       limit: int = 5) -> list[BookCandidate]
    # Google Books + Open Library paralel; ISBN-13'e göre tekilleştir; hata olursa o kaynağı atla (log), boş liste dönebilir.
async def lookup_isbn(isbn: str, *, client=None, google_api_key=None) -> BookCandidate | None
def normalize_isbn(value: str) -> str | None   # ISBN-10 -> ISBN-13, geçersizse None
```

## sahaf_ai/tools/pricing.py  (B)
```python
def suggest_price(*, year: int | None, condition: str = "İyi", publisher: str | None = None,
                  is_first_edition: bool = False, comparable_prices: list[float] | None = None) -> PriceSuggestion
    # comparable_prices varsa medyan tabanlı; yoksa yaş/durum/ilk baskı sezgisi. TODO: nadirkitap benzer ilan taraması.
```

## sahaf_ai/tools/nadirkitap.py  (B)
```python
def build_listing(record: BookRecord, image_path: str | None = None) -> Listing   # sku ve price zorunlu, yoksa ValueError
def export_listings(listings: list[Listing], export_dir: Path, batch_name: str) -> dict  # {"json_path", "csv_path"} (CSV UTF-8 BOM, Excel uyumlu)
def publish_listings(listings: list[Listing], *, dry_run: bool = True, export_dir: Path, batch_name: str) -> list[dict]
    # dry_run=True: export + her ilan için {"sku", "status": "exported"}; dry_run=False: NotImplementedError (resmi API yok)
```

## sahaf_ai/tools/whatsapp.py  (B)
```python
@dataclass
class IncomingMessage: sender: str; message_id: str; type: Literal["text","image"]; text: str | None; media_id: str | None
class WhatsAppClient:
    def __init__(self, token: str | None, phone_id: str | None, *, client: httpx.AsyncClient | None = None): ...
    @property
    def enabled(self) -> bool
    async def send_text(self, to: str, text: str) -> dict      # token yoksa konsola yazar, {"status": "console"} döner
    async def download_media(self, media_id: str, out_dir: Path) -> Path
def parse_webhook(payload: dict) -> list[IncomingMessage]
```
Graph API: `https://graph.facebook.com/v21.0/{phone_id}/messages` ve `/{media_id}`.

## sahaf_ai/mcp_servers.py  (B)
```python
SERVER_TOOLS: dict[str, list[str]] = {
  "goruntu":    ["image_info", "crop_spines"],
  "katalog":    ["search_books", "lookup_isbn"],
  "envanter":   ["find_duplicate", "next_sku", "add_book", "list_books"],
  "piyasa":     ["suggest_price"],
  "medya":      ["store_image"],
  "nadirkitap": ["build_listing", "publish_listings"],
  "whatsapp":   ["send_message"],
}
def tool_name(server: str, tool: str) -> str      # "mcp__<server>__<tool>"
def build_mcp_servers(settings: Settings, *, http_client: httpx.AsyncClient | None = None) -> dict[str, McpSdkServerConfig]
```
Her araç `claude_agent_sdk.tool` ile JSON Schema girdili tanımlanır, sonucu `{"content": [{"type": "text", "text": json.dumps(...)}]}` döner; hata olursa `"is_error": True` ile anlaşılır Türkçe mesaj.

## Agentlar (C)
`sahaf_ai/agents.py`: `build_agents(settings) -> dict[str, AgentDefinition]` anahtarlar: goruntu, vision, eslestirme, dogrulama, fiyat, ilan, yayin, iletisim. Talimatlar `sahaf_ai/prompts/<ad>.md`.
`sahaf_ai/orchestrator.py`: `build_options(settings, *, phase) -> ClaudeAgentOptions`, `async run_batch(image_paths, *, shop_id, shelf, settings=None) -> BatchResult`, `async publish_batch(batch, *, approved_skus, phone=None, settings=None) -> list[dict]`.
