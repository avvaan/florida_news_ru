"""Входы для ИИ-агентов: /mcp (MCP, agents/mcp.py) и /ask (вопрос обычным языком, agents/ask.py).

Отдельно от закрытого Agent API (/api/): своя логика, без общих токенов и авторизации. Ответы — JSON, без
скрипта счётчика, поэтому в статистику читателей обращения агентов не попадают.
"""

from __future__ import annotations

import json
import time
from urllib.parse import urlsplit

from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt

from . import limits, mcp
from .models import AgentRequest, purge_old

MAX_BODY = 64 * 1024
MCP_PER_MINUTE = 120
MCP_PER_DAY = 3000
CORS = {
    # Ключей и cookie сервер не принимает (инструменты не смотрят на вошедшего пользователя), поэтому
    # разрешаем вызовы из браузерных MCP-клиентов с любого сайта.
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Accept, MCP-Protocol-Version, Mcp-Method, Mcp-Name, "
                                    "Mcp-Session-Id, Last-Event-ID",
    "Access-Control-Max-Age": "86400",
}


def _with_cors(response, extra: dict | None = None):
    for key, value in {**CORS, **(extra or {})}.items():
        response[key] = value
    response["Cache-Control"] = "no-store"
    return response


def valid_origin(origin: str) -> bool:
    """Защита от подмены DNS (требование спецификации): Origin, если он есть, должен быть веб-адресом.
    Кук и ключей сервер не принимает, поэтому сайт-источник не ограничиваем."""
    if not origin:
        return True
    parts = urlsplit(origin)
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def user_agent(request) -> str:
    return request.META.get("HTTP_USER_AGENT", "")[:300]


@csrf_exempt
def mcp_endpoint(request):
    if request.method == "OPTIONS":
        return _with_cors(HttpResponse(status=204))
    if request.method != "POST":
        response = JsonResponse({"error": "This is a Model Context Protocol endpoint (Streamable HTTP, stateless). "
                                          "Send JSON-RPC messages with POST. See /llms.txt."}, status=405)
        return _with_cors(response, {"Allow": "POST, OPTIONS"})
    if not valid_origin(request.headers.get("Origin", "")):
        return _with_cors(JsonResponse({"error": "Invalid Origin"}, status=403))
    if int(request.META.get("CONTENT_LENGTH") or 0) > MAX_BODY:
        return _with_cors(JsonResponse({"error": "Request too large"}, status=413))
    if limits.over_limit(request, "mcp", MCP_PER_MINUTE, 60) or limits.over_limit(request, "mcp-day", MCP_PER_DAY,
                                                                                    86400):
        body = {"jsonrpc": "2.0", "id": None, "error": {"code": mcp.RATE_LIMITED,
                                                       "message": "Rate limit exceeded, try again later"}}
        return _with_cors(JsonResponse(body, status=429), {"Retry-After": "60"})

    start = time.monotonic()
    raw = request.body[:MAX_BODY]
    reply, call = mcp.handle(request, raw)
    if call is not None and not call.logged:
        log_call(request, raw, call, mcp.monotonic_ms(start))
    if reply.body is None:
        response = HttpResponse(status=reply.status)
    else:
        response = HttpResponse(json.dumps(reply.body, ensure_ascii=False), status=reply.status,
                                content_type="application/json; charset=utf-8")
    return _with_cors(response, reply.headers)


QUESTION_KEYS = ("query", "article", "slug", "title", "category", "city", "day", "region", "topic", "section")


def log_call(request, raw: bytes, call: mcp.Call, duration_ms: int) -> None:
    from immigration.privacy import mask

    args = {k: v for k, v in call.arguments.items() if k not in ("contact_email", "contact_name")}
    question = " · ".join(f"{k}={args[k]}" for k in QUESTION_KEYS if args.get(k) not in (None, ""))
    items = call.result.get("items") if isinstance(call.result.get("items"), list) else []
    sources = [i.get("url") for i in items if isinstance(i, dict) and i.get("url")][:10]
    if not items and call.result.get("url"):
        sources = [call.result["url"]]
    answer = call.result.get("error") or call.result.get("message") or call.result.get("note") or ""
    AgentRequest.objects.create(
        channel=AgentRequest.Channel.MCP, tool=call.tool[:40], question=mask(question)[:2000],
        arguments=json.loads(mask(json.dumps(args, ensure_ascii=False))), language=str(args.get("lang", ""))[:5],
        status=call.status, answer=str(answer)[:2000], sources=sources,
        result_count=len(items) if items else int(bool(call.result.get("url"))),
        user_agent=user_agent(request), client=mcp.client_label(raw), ip_hash=limits.ip_hash(request),
        duration_ms=duration_ms)
    purge_old()


@csrf_exempt
def ask_endpoint(request):
    """/ask по образцу NLWeb: GET ?query=…&mode=… или POST JSON {"query": "…", "mode": "…"}.

    mode: generate (по умолчанию, ответ модели со сносками) или summarize (то же), list (только подобранные материалы,
    без модели). Потоковой отдачи нет: ответ всегда одним JSON (streaming игнорируется)."""
    from . import ask

    if request.method == "OPTIONS":
        return _with_cors(HttpResponse(status=204), {"Access-Control-Allow-Methods": "GET, POST, OPTIONS"})
    if request.method not in ("GET", "POST"):
        return _with_cors(JsonResponse({"error": "Use GET or POST"}, status=405), {"Allow": "GET, POST, OPTIONS"})
    if not valid_origin(request.headers.get("Origin", "")):
        return _with_cors(JsonResponse({"error": "Invalid Origin"}, status=403))
    if request.method == "POST":
        if int(request.META.get("CONTENT_LENGTH") or 0) > MAX_BODY:
            return _with_cors(JsonResponse({"error": "Request too large"}, status=413))
        try:
            payload = json.loads(request.body or b"{}") if "json" in request.content_type else request.POST.dict()
        except ValueError:
            return _with_cors(JsonResponse({"error": "Invalid JSON"}, status=400))
        payload = payload if isinstance(payload, dict) else {}
    else:
        payload = request.GET.dict()
    question = str(payload.get("query") or payload.get("question") or payload.get("q") or "")
    mode = "list" if payload.get("mode") == "list" else "generate"
    if not question.strip():
        return _with_cors(JsonResponse({
            "error": "Missing query",
            "usage": "GET /ask?query=<question>[&mode=list] or POST {\"query\": \"...\"}. Answers come only from "
                     "TutFlorida materials, with sources, dates and verification status.",
        }, status=400))
    if ask.over_ip_limits(request):
        result = ask.AskResult("limited", ask.detect_language(question), ask.text(ask.detect_language(question), "rate"))
        return _with_cors(JsonResponse(result.as_dict(question[:ask.MAX_QUESTION], ask.new_query_id()), status=429,
                                       json_dumps_params={"ensure_ascii": False}), {"Retry-After": "60"})
    body, result = ask.run_logged(question, request, mode=mode, lang=payload.get("lang"))
    status = {"invalid": 400, "busy": 503, "limited": 503, "error": 503}.get(result.status, 200)
    extra = {"Retry-After": str(result.retry_after)} if result.retry_after else {}
    return _with_cors(JsonResponse(body, status=status, json_dumps_params={"ensure_ascii": False}), extra)
