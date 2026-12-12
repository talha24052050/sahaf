"""Şef agent: Claude Agent SDK ile çok agentlı işlem hattını çalıştırır.

İki aşama vardır:
- "analyze": fotoğraflar -> BatchResult (goruntu, vision, eslestirme, dogrulama, fiyat, ilan)
- "publish": onaylı SKU'lar -> yayın (yayin, iletisim)
"""

from __future__ import annotations

import copy
import json
import logging
import re
import time
import uuid
from pathlib import Path
from typing import Any, Iterable, Literal

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    ToolUseBlock,
    query,
)

from .agents import build_agents
from .config import Settings, load_settings
from .mcp_servers import SERVER_TOOLS, build_mcp_servers, tool_name
from .models import BatchResult, BookRecord
from .tools.inventory import Inventory

logger = logging.getLogger(__name__)

Phase = Literal["analyze", "publish"]

# Alt agent çağıran yerleşik araç: yeni Claude Code'da "Agent", eskisinde "Task".
SUBAGENT_TOOLS = ["Agent", "Task"]

ANALYZE_AGENTS = ["goruntu", "vision", "eslestirme", "dogrulama", "fiyat", "ilan"]
PUBLISH_AGENTS = ["yayin", "iletisim"]

# Aşama 1'de kullanılmayan araçlar (yayın ve mesaj gönderimi)
_ANALYZE_EXCLUDED = {tool_name("nadirkitap", "publish_listings"), tool_name("whatsapp", "send_message")}


class OrchestratorError(RuntimeError):
    """Şef agent çalışması başarısız oldu ya da çıktısı çözümlenemedi."""


# ---------------------------------------------------------------------------
# Şema yardımcıları
# ---------------------------------------------------------------------------


def inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """JSON Schema içindeki `$ref`/`$defs` başvurularını yerinde açar.

    Yapılandırılmış çıktı şemalarında başvuru desteği garanti olmadığından
    pydantic'in ürettiği şemayı tamamen düz hale getirir.
    """
    schema = copy.deepcopy(schema)
    defs: dict[str, Any] = {}
    defs.update(schema.pop("$defs", {}) or {})
    defs.update(schema.pop("definitions", {}) or {})

    def resolve(node: Any, stack: tuple[str, ...]) -> Any:
        if isinstance(node, list):
            return [resolve(item, stack) for item in node]
        if not isinstance(node, dict):
            return node
        ref = node.get("$ref")
        if isinstance(ref, str):
            name = ref.rsplit("/", 1)[-1]
            if name in stack:
                raise ValueError(f"Özyinelemeli şema desteklenmiyor: {name}")
            if name not in defs:
                raise ValueError(f"Bilinmeyen şema başvurusu: {ref}")
            target = resolve(defs[name], stack + (name,))
            extras = {k: resolve(v, stack) for k, v in node.items() if k != "$ref"}
            return {**target, **extras}
        return {k: resolve(v, stack) for k, v in node.items()}

    return resolve(schema, ())


def batch_result_schema() -> dict[str, Any]:
    return inline_refs(BatchResult.model_json_schema())


PUBLISH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "sku": {"type": "string"},
                    "status": {"type": "string"},
                    "detail": {"type": "string"},
                },
                "required": ["sku", "status"],
            },
        },
        "message": {"type": "string"},
    },
    "required": ["results"],
}


# ---------------------------------------------------------------------------
# Seçenekler
# ---------------------------------------------------------------------------


def _analyze_tool_names() -> list[str]:
    return [
        tool_name(server, t)
        for server, tools in SERVER_TOOLS.items()
        for t in tools
        if tool_name(server, t) not in _ANALYZE_EXCLUDED
    ]


def _publish_tool_names() -> list[str]:
    return [
        tool_name("nadirkitap", "build_listing"),
        tool_name("nadirkitap", "publish_listings"),
        tool_name("whatsapp", "send_message"),
    ]


def build_options(
    settings: Settings,
    *,
    phase: Phase,
    extra_dirs: Iterable[str | Path] = (),
    approved_skus: Iterable[str] | None = None,
    allowed_recipient: str | None = None,
) -> ClaudeAgentOptions:
    """Aşamaya göre `ClaudeAgentOptions` kurar.

    `approved_skus` ve `allowed_recipient` yayın aşamasında MCP sunucularına kapatılır (closure);
    onay kapısı böylece kodda uygulanır. Analiz aşamasında verilmez, yayın/mesaj araçları reddeder.
    """
    if phase not in ("analyze", "publish"):
        raise ValueError(f"Bilinmeyen aşama: {phase!r}")

    all_agents = build_agents(settings)
    names = ANALYZE_AGENTS if phase == "analyze" else PUBLISH_AGENTS
    agents = {n: all_agents[n] for n in names}

    if phase == "analyze":
        # `tools` oturumdaki yerleşik araç havuzudur; alt agentlar yalnızca bu havuzdan seçebilir.
        # Bu yüzden Read burada olmalı. İzin ise yalnızca yola kapsamlı `Read(//dir/**)` kurallarıyla
        # verilir (dontAsk modunda diğer yollar reddedilir); şef agentın talimatı okumayı alt agentlara bırakır.
        builtin = ["Read", *SUBAGENT_TOOLS]
        mcp_tools = _analyze_tool_names()
        schema = batch_result_schema()
        max_turns = 200
    else:
        builtin = list(SUBAGENT_TOOLS)
        mcp_tools = _publish_tool_names()
        schema = copy.deepcopy(PUBLISH_SCHEMA)
        max_turns = 40

    settings.ensure_dirs()
    add_dirs = [str(settings.data_dir)]
    for d in extra_dirs:
        s = str(Path(d).resolve())
        if s not in add_dirs:
            add_dirs.append(s)

    # Alt agentların Read'i yalnızca izinli klasörlere açılır (mutlak yol: `//` öneki).
    read_rules = (
        [f"Read(/{d.rstrip('/')}/**)" for d in add_dirs] if phase == "analyze" else []
    )

    env: dict[str, str] = {}
    if settings.anthropic_api_key:
        env["ANTHROPIC_API_KEY"] = settings.anthropic_api_key

    return ClaudeAgentOptions(
        system_prompt=_orchestrator_prompt(),
        model=settings.orchestrator_model,
        agents=agents,
        mcp_servers=build_mcp_servers(
            settings,
            approved_skus=approved_skus,
            allowed_recipient=allowed_recipient,
            allowed_dirs=add_dirs,
        ),
        tools=builtin,
        allowed_tools=[*[t for t in builtin if t != "Read"], *read_rules, *mcp_tools],
        permission_mode="dontAsk",
        setting_sources=[],
        cwd=str(settings.data_dir),
        add_dirs=add_dirs,
        max_budget_usd=settings.max_budget_usd,
        max_turns=max_turns,
        env=env,
        output_format={"type": "json_schema", "schema": schema},
    )


def _orchestrator_prompt() -> str:
    from .agents import load_prompt

    return load_prompt("orchestrator")


# ---------------------------------------------------------------------------
# Sonuç çözümleme (saf fonksiyonlar)
# ---------------------------------------------------------------------------

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def _extract_payload(msg: Any) -> Any:
    """ResultMessage benzeri nesneden JSON verisini çıkarır."""
    subtype = getattr(msg, "subtype", None)
    errors = getattr(msg, "errors", None)
    if getattr(msg, "is_error", False):
        raise OrchestratorError(
            f"Şef agent hata ile bitti (subtype={subtype}, errors={errors}, "
            f"result={getattr(msg, 'result', None)!r})"
        )

    structured = getattr(msg, "structured_output", None)
    if structured is not None:
        if isinstance(structured, str):
            try:
                return json.loads(structured)
            except json.JSONDecodeError:
                pass
        else:
            return structured

    text = getattr(msg, "result", None)
    if isinstance(text, str) and text.strip():
        candidates = [m.strip() for m in _FENCE_RE.findall(text)]
        candidates.append(text.strip())
        # Metin içindeki ilk { ... son } aralığı
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            candidates.append(text[start : end + 1])
        for cand in candidates:
            try:
                return json.loads(cand)
            except json.JSONDecodeError:
                continue
    raise OrchestratorError(
        f"Şef agent çıktısı JSON olarak çözümlenemedi (subtype={subtype}, errors={errors}, "
        f"result={str(text)[:300]!r})"
    )


def parse_batch_result(msg: Any) -> BatchResult:
    """ResultMessage'dan `BatchResult` üretir; olmazsa `OrchestratorError`."""
    payload = _extract_payload(msg)
    try:
        return BatchResult.model_validate(payload)
    except Exception as exc:  # pydantic.ValidationError
        raise OrchestratorError(
            f"Çıktı BatchResult şemasına uymuyor (subtype={getattr(msg, 'subtype', None)}): {exc}"
        ) from exc


def parse_publish_result(msg: Any) -> list[dict[str, Any]]:
    payload = _extract_payload(msg)
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if isinstance(payload, dict) and isinstance(payload.get("results"), list):
        results = [r for r in payload["results"] if isinstance(r, dict)]
        if payload.get("message"):
            for r in results:
                r.setdefault("message", payload["message"])
        return results
    raise OrchestratorError(f"Yayın çıktısı beklenen biçimde değil: {str(payload)[:300]!r}")


# ---------------------------------------------------------------------------
# Çalıştırma
# ---------------------------------------------------------------------------


async def _run(prompt: str, options: ClaudeAgentOptions, label: str) -> Any:
    """Sorguyu çalıştırır, etkinliği loglar, son ResultMessage'ı döndürür."""
    started = time.monotonic()
    result: ResultMessage | None = None
    async for message in query(prompt=prompt, options=options):
        if isinstance(message, AssistantMessage):
            who = "alt agent" if getattr(message, "parent_tool_use_id", None) else "şef"
            for block in message.content:
                if isinstance(block, ToolUseBlock):
                    if block.name in SUBAGENT_TOOLS:
                        inp = block.input or {}
                        logger.info(
                            "[%s] %s alt agent çağırıyor: %s (%s)",
                            label, who, inp.get("subagent_type"), inp.get("description", ""),
                        )
                    else:
                        logger.info("[%s] %s araç: %s", label, who, block.name)
        elif isinstance(message, ResultMessage):
            result = message
    if result is None:
        raise OrchestratorError("Şef agent sonuç mesajı döndürmedi.")
    logger.info(
        "[%s] bitti: subtype=%s tur=%s maliyet=$%s süre=%.1fs",
        label, result.subtype, result.num_turns, result.total_cost_usd, time.monotonic() - started,
    )
    return result


def _validate_images(image_paths: list[str | Path]) -> list[str]:
    if not image_paths:
        raise OrchestratorError("En az bir fotoğraf yolu gerekli.")
    resolved: list[str] = []
    for p in image_paths:
        path = Path(p).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Fotoğraf bulunamadı: {path}")
        resolved.append(str(path))
    return resolved


def reconcile_batch(batch: BatchResult, inventory: Inventory) -> BatchResult:
    """LLM çıktısını envanterle uzlaştırır (yerinde günceller).

    SKU'su olan her kitap için kayıt envanterde aranır: yoksa ya da başka sahafa aitse sku=None,
    status="needs_review" olur. Varsa sku, fiyat ve durum kayıttan alınır (gerçek kaynak envanterdir).
    """
    for book in batch.books:
        if not book.sku:
            continue
        stored = inventory.get_book(book.sku)
        if stored is None or inventory.get_shop_id(book.sku) != batch.shop_id:
            logger.warning("Envanterde bulunamayan/başka sahafa ait SKU temizlendi: %s", book.sku)
            book.sku = None
            book.status = "needs_review"
            if "Envanter kaydı bulunamadı" not in book.issues:
                book.issues.append("Envanter kaydı bulunamadı")
            continue
        book.sku = stored.sku
        book.price = stored.price
        book.status = stored.status
    return batch


async def run_batch(
    image_paths: list[str | Path],
    *,
    shop_id: str,
    shelf: str = "A1",
    settings: Settings | None = None,
) -> BatchResult:
    """Aşama 1: raf fotoğraflarını analiz edip `BatchResult` döndürür."""
    settings = settings or load_settings()
    paths = _validate_images(image_paths)
    options = build_options(
        settings, phase="analyze", extra_dirs={str(Path(p).parent) for p in paths}
    )
    prompt = (
        "Aşağıdaki raf fotoğraflarını analiz et ve BatchResult JSON'unu üret.\n"
        f"shop_id: {shop_id}\n"
        f"raf kodu: {shelf}\n"
        f"confidence_threshold: {settings.confidence_threshold}\n"
        "fotoğraflar (mutlak yol):\n" + "\n".join(f"- {p}" for p in paths)
    )
    result = await _run(prompt, options, "analyze")
    batch = parse_batch_result(result)
    if not batch.image_paths:
        batch.image_paths = paths
    reconcile_batch(batch, Inventory(settings.db_path))
    return batch


async def publish_batch(
    batch: BatchResult,
    *,
    approved_skus: list[str],
    phone: str | None = None,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    """Aşama 2: onaylı SKU'ları yayına alır; sonuç listesini döndürür."""
    settings = settings or load_settings()
    by_sku: dict[str, BookRecord] = {b.sku: b for b in batch.books if b.sku}
    approved = [s for s in dict.fromkeys(approved_skus) if s in by_sku]
    unknown = [s for s in approved_skus if s not in by_sku]
    if unknown:
        logger.warning("Partide olmayan SKU'lar yok sayıldı: %s", unknown)
    if not approved:
        return []

    options = build_options(
        settings, phase="publish", approved_skus=approved, allowed_recipient=phone
    )
    books = [by_sku[s].model_dump(mode="json") for s in approved]
    payload = {
        "shop_id": batch.shop_id,
        "batch_name": f"{batch.shop_id}-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}",
        "approved_skus": approved,
        "books": books,
        "phone": phone,
    }
    prompt = (
        "Sahaf aşağıdaki SKU'ları onayladı. Aşama 2'yi uygula: yayin agentı ile yayına al, "
        + ("ardından iletisim agentı ile sahafa bilgi ver.\n" if phone else
           "telefon numarası yok, iletisim adımını atla.\n")
        + json.dumps(payload, ensure_ascii=False, indent=2)
    )
    result = await _run(prompt, options, "publish")
    return parse_publish_result(result)
