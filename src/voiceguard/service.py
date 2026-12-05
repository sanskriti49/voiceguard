"""FastAPI interfaces for trusted ingestion and privacy-preserving review."""

import asyncio
import hmac
import json
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from time import monotonic
from typing import Annotated, Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import Field, JsonValue, ValidationError

from .config import Principal, ServiceConfig
from .models import StrictModel
from .operations import (
    Decision,
    calls,
    detail,
    policy_summary,
    replay,
    review,
    review_queue,
    violations,
)
from .policy import Policy, PolicyError, compile_policy
from .runtime import Runtime, emit
from .scenarios import NOTICE, call, turn
from .streaming import MESSAGES, StreamError

IDENT = r"^[a-f0-9]{64}$"
Asset = Literal[
    "app.js",
    "styles.css",
    "tokens.css",
    "theme.js",
    "icons.js",
    "favicon.png",
    "README.md",
    "SUBMISSION.md",
    "SPEC.md",
    "AI_LOG.md",
]
DOCS = frozenset({"README.md", "SUBMISSION.md", "SPEC.md", "AI_LOG.md"})
REPO_ROOT = Path(__file__).resolve().parents[2]
FontFile = Literal[
    "source-serif-4-latin-400-normal.woff2",
    "source-serif-4-latin-600-normal.woff2",
    "ibm-plex-sans-latin-400-normal.woff2",
    "ibm-plex-sans-latin-500-normal.woff2",
    "ibm-plex-sans-latin-600-normal.woff2",
    "ibm-plex-mono-latin-400-normal.woff2",
    "ibm-plex-mono-latin-500-normal.woff2",
]
Format = Literal["json", "jsonl", "csv"]
WEB = Path(__file__).with_name("web")
UI_FONTS = Path(__file__).resolve().parents[2] / "ui" / "static" / "fonts"


class ReviewInput(StrictModel):
    finding: Annotated[str, Field(pattern=IDENT)]
    decision: Decision
    note: Annotated[str, Field(max_length=1000)] = ""


class ReplayInput(StrictModel):
    call_id: Annotated[str, Field(pattern=IDENT)]
    policy: dict[str, JsonValue] | None = None


class TransientEvidenceInput(StrictModel):
    reason: Annotated[str, Field(max_length=500)] = ""
    source_call: JsonValue | None = None
    source_format: Format = "json"


class Access:
    def __init__(self, cfg: ServiceConfig):
        self.cfg = cfg
        self.recent: dict[str, deque[float]] = defaultdict(deque)

    def verify(self, credential: str) -> Principal:
        if not credential or len(credential) > 200 or not credential.isascii():
            raise HTTPException(401, "invalid_api_key")
        for p in self.cfg.principals:
            if hmac.compare_digest(credential, p.key.get_secret_value()):
                return p
        raise HTTPException(401, "invalid_api_key")

    def take(self, principal: Principal) -> None:
        queue = self.recent[principal.name]
        now = monotonic()
        while queue and now - queue[0] >= 60:
            queue.popleft()
        if len(queue) >= self.cfg.rate_per_minute:
            raise HTTPException(429, "rate_limit", headers={"Retry-After": "60"})
        queue.append(now)

    def operator(self, principal: Principal) -> None:
        if principal.role != "operator":
            raise HTTPException(403, "operator_required")


async def payload(request: Request, maximum: int) -> bytes:
    length = request.headers.get("content-length")
    if length is not None and (
        not length.isascii()
        or not length.isdecimal()
        or len(length) > len(str(maximum))
        or int(length) > maximum
    ):
        raise HTTPException(413, "request_too_large")
    buffer = bytearray()
    async for piece in request.stream():
        if len(buffer) + len(piece) > maximum:
            raise HTTPException(413, "request_too_large")
        buffer.extend(piece)
    return bytes(buffer)


def create_app(cfg: ServiceConfig, policy: Policy) -> FastAPI:
    access = Access(cfg)
    uploads = asyncio.Lock()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            try:
                clockwork = Runtime(cfg, policy)
                await clockwork.open(stack)
            except Exception:
                emit("startup_failed")
                raise RuntimeError("service_startup_failed") from None
            app.state.runtime = clockwork
            model_version = clockwork.cpu.model_version
            emit(
                "started",
                policy=policy.sha256,
                model_version=model_version,
                audit_tier="tier1" if model_version else "tier0",
            )
            yield
            emit("stopping")

    app = FastAPI(
        title="VoiceGuard",
        version="0.3.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    def runtime() -> Runtime:
        state: Runtime = app.state.runtime
        return state

    def principal(request: Request) -> Principal:
        header = request.headers.get("authorization", "")
        key = header[7:] if header.startswith("Bearer ") else request.headers.get("x-api-key", "")
        actor = access.verify(key)
        access.take(actor)
        return actor

    @app.middleware("http")
    async def privacy_headers(request: Request, next_handler: Any) -> Response:
        try:
            response: Response = await next_handler(request)
        except Exception:
            emit("request_failed")
            response = JSONResponse({"detail": "service_error"}, status_code=503)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            {"detail": "invalid_request", "errors": [e["type"] for e in exc.errors()][:8]},
            status_code=422,
        )

    @app.exception_handler(StreamError)
    async def stream_error(_: Request, exc: StreamError) -> JSONResponse:
        return JSONResponse({"detail": exc.code, "durable": False}, status_code=exc.status)

    @app.get("/")
    async def dashboard() -> FileResponse:
        return FileResponse(WEB / "index.html")

    @app.get("/assets/{asset}")
    async def assets(asset: Asset) -> FileResponse:
        if asset in DOCS:
            doc_path = Path(asset) if Path(asset).is_file() else REPO_ROOT / asset
            if not doc_path.is_file():
                raise HTTPException(404, "doc_not_found")
            return FileResponse(doc_path, media_type="text/markdown; charset=utf-8")
        return FileResponse(WEB / asset)

    @app.get("/static/fonts/{font_file}")
    async def fonts(font_file: FontFile) -> FileResponse:
        bundled = WEB / "fonts" / font_file
        path = bundled if bundled.is_file() else UI_FONTS / font_file
        if not path.is_file():
            raise HTTPException(404, "font_not_found")
        return FileResponse(path, media_type="font/woff2")

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "alive"}

    @app.get("/readyz")
    async def ready() -> Response:
        state = runtime()
        try:
            state.store.conn.execute("SELECT 1").fetchone()
            if state.redis:
                await state.redis.ping()
            if state.kafka and not state.kafka.ready:
                raise RuntimeError
        except Exception:
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ready"})

    @app.post("/ingest")
    async def ingest(request: Request, format: Format = "json") -> Response:
        access.operator(principal(request))
        state = runtime()
        if uploads.locked() or state.batch_lock.locked():
            raise HTTPException(429, "batch_busy")
        if request.headers.get("content-encoding", "identity") != "identity":
            raise HTTPException(415, "unsupported_content_encoding")
        async with uploads:
            result = await state.batch(await payload(request, cfg.max_request_bytes), format)
        return JSONResponse(result, status_code=200 if result["items"] else 422)

    @app.post("/ingest/turn")
    async def incremental(request: Request) -> dict[str, Any]:
        actor = principal(request)
        access.operator(actor)
        try:
            message = MESSAGES.validate_json(await payload(request, cfg.max_stream_message))
        except ValidationError:
            raise HTTPException(422, "invalid_stream_message") from None
        return await runtime().stream(actor.name, message)

    @app.websocket("/ws/stream")
    async def websocket(ws: WebSocket) -> None:
        protocols = ws.scope.get("subprotocols", [])
        credential = ws.headers.get("x-api-key", "")
        if not credential:
            credential = next((value[4:] for value in protocols if value.startswith("key.")), "")
        origin = ws.headers.get("origin")
        scheme = "https" if ws.url.scheme == "wss" else "http"
        expected_origin = cfg.allowed_origin or f"{scheme}://{ws.url.netloc}"
        try:
            if origin and origin != expected_origin:
                raise HTTPException(403)
            actor = access.verify(credential)
            access.operator(actor)
            access.take(actor)
        except HTTPException:
            await ws.close(code=1008)
            return
        state = runtime()
        if state.ws >= cfg.max_streams:
            await ws.close(code=1013)
            return
        state.ws += 1
        try:
            await ws.accept(subprotocol="voiceguard.v1" if "voiceguard.v1" in protocols else None)
            while True:
                event = await ws.receive()
                if event["type"] == "websocket.disconnect":
                    return
                raw = event.get("bytes")
                if raw is None:
                    raw = (event.get("text") or "").encode()
                if len(raw) > cfg.max_stream_message:
                    await ws.close(code=1009)
                    return
                try:
                    access.take(actor)
                    message = MESSAGES.validate_json(raw)
                    answer = await state.stream(actor.name, message)
                except ValidationError:
                    answer = {"error": "invalid_stream_message", "durable": False}
                except StreamError as exc:
                    answer = {"error": exc.code, "durable": False}
                except HTTPException:
                    await ws.close(code=1008)
                    return
                except Exception:
                    emit("stream_failed")
                    await ws.close(code=1011)
                    return
                await ws.send_json(answer)
        except WebSocketDisconnect:
            return
        finally:
            state.ws -= 1

    @app.get("/calls")
    async def list_calls(
        request: Request,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
        offset: Annotated[int, Query(ge=0, le=50000)] = 0,
    ) -> dict[str, Any]:
        principal(request)
        return calls(runtime().store, limit, offset)

    @app.get("/calls/{job_id}")
    async def get_call(job_id: str, request: Request) -> dict[str, Any]:
        actor = principal(request)
        state = runtime()
        result = (
            detail(state.store, job_id)
            if len(job_id) == 64 and all(c in "0123456789abcdef" for c in job_id)
            else None
        )
        if result is None:
            raise HTTPException(404, "call_not_found")
        available, ttl_remaining = state.transient_status(job_id)
        return result | {
            "transient_available": available,
            "transient_ttl_remaining": ttl_remaining,
            "transient_authorized": actor.role != "viewer",
        }

    @app.post("/calls/{job_id}/transient-evidence")
    async def get_transient_evidence(job_id: str, request: Request) -> dict[str, Any]:
        actor = principal(request)
        if actor.role == "viewer":
            raise HTTPException(403, "reviewer_required")
        if len(job_id) != 64 or not all(c in "0123456789abcdef" for c in job_id):
            raise HTTPException(404, "call_not_found")
        raw = await payload(request, cfg.max_request_bytes)
        try:
            body = (
                TransientEvidenceInput.model_validate_json(raw)
                if raw.strip()
                else TransientEvidenceInput()
            )
        except ValidationError:
            raise HTTPException(422, "invalid_transient_request") from None
        source_blob: bytes | None = None
        if body.source_call is not None:
            if isinstance(body.source_call, str):
                source_blob = body.source_call.encode("utf-8")
            elif isinstance(body.source_call, (dict, list)):
                source_blob = json.dumps(body.source_call).encode("utf-8")
            else:
                raise HTTPException(422, "invalid_source_call")
        result = runtime().transient_evidence(
            job_id, source_blob=source_blob, source_format=body.source_format
        )
        if result is None:
            raise HTTPException(404, "call_not_found")
        emit("transient_evidence_accessed", source=result["source"], role=actor.role)
        return result

    @app.delete("/calls/{job_id}/transient-evidence")
    async def clear_transient_evidence(job_id: str, request: Request) -> dict[str, Any]:
        actor = principal(request)
        if actor.role == "viewer":
            raise HTTPException(403, "reviewer_required")
        state = runtime()
        if len(job_id) != 64 or not all(c in "0123456789abcdef" for c in job_id):
            raise HTTPException(404, "call_not_found")
        if detail(state.store, job_id) is None:
            raise HTTPException(404, "call_not_found")
        cleared = state.clear_transient(job_id)
        emit("transient_evidence_cleared", cleared=cleared, role=actor.role)
        return {"call_id": job_id, "cleared": cleared}

    @app.get("/violations")
    async def list_violations(
        request: Request,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
        offset: Annotated[int, Query(ge=0, le=50000)] = 0,
        severity: Literal["low", "medium", "high", "critical"] | None = None,
        rule: Annotated[str | None, Query(max_length=64)] = None,
        agent: Annotated[str | None, Query(max_length=32)] = None,
        status: Literal["open", "confirm", "dismiss", "escalate"] | None = None,
        since: Annotated[float | None, Query(ge=0)] = None,
        until: Annotated[float | None, Query(ge=0)] = None,
        search: Annotated[str | None, Query(max_length=96)] = None,
        queue: bool = False,
    ) -> dict[str, Any]:
        principal(request)
        if since is not None and until is not None and since > until:
            raise HTTPException(422, "invalid_date_range")
        select = review_queue if queue else violations
        return select(
            runtime().store,
            limit=limit,
            offset=offset,
            severity=severity,
            rule=rule,
            agent=agent,
            status=status,
            since=since,
            until=until,
            search=search,
        )

    @app.post("/reviews", status_code=201)
    async def record_review(request: Request) -> dict[str, Any]:
        actor = principal(request)
        if actor.role == "viewer":
            raise HTTPException(403, "reviewer_required")
        try:
            body = ReviewInput.model_validate_json(await payload(request, cfg.max_stream_message))
        except ValidationError:
            raise HTTPException(422, "invalid_review") from None
        result = review(runtime().store, body.finding, actor.name, body.decision, body.note)
        if result is None:
            raise HTTPException(404, "finding_not_found")
        emit("review_committed", action=body.decision)
        return result

    @app.post("/replays")
    async def run_replay(request: Request) -> dict[str, Any]:
        access.operator(principal(request))
        try:
            body = ReplayInput.model_validate_json(await payload(request, cfg.max_stream_message))
            rules = compile_policy(body.policy) if body.policy is not None else policy
        except (PolicyError, ValueError):
            raise HTTPException(422, "invalid_policy") from None
        result = replay(runtime().store, body.call_id, rules)
        if result is None:
            raise HTTPException(404, "call_not_found")
        return result

    @app.get("/metrics")
    async def metrics(request: Request) -> Response:
        principal(request)
        return Response(runtime().prometheus(), media_type="text/plain; version=0.0.4")

    @app.get("/report")
    async def report(request: Request) -> dict[str, Any]:
        principal(request)
        artifacts = {}
        for name in ("phase2_evaluation", "phase2_benchmark", "phase3_review"):
            location = Path("reports") / (name + ".json")
            if location.is_file():
                artifacts[name] = json.loads(location.read_text(encoding="utf-8"))
        current = Path("reports/metrics.json")
        try:
            measurement = json.loads(current.read_text(encoding="utf-8"))
            evaluation = measurement["evaluation"]["final"]
            artifacts["phase4"] = {
                "panels": {
                    name: {
                        "support": panel["sample_count"],
                        "before": panel["before"]["macro_f1"],
                        "after": panel["after"]["macro_f1"],
                        "confidence_interval": panel["after"]["paired_family_bootstrap_95"][
                            "macro_f1"
                        ],
                    }
                    for name, panel in evaluation.items()
                },
                "turn_categories": evaluation["standard"]["after"]["by_category"],
                "ece": evaluation["standard"]["after"]["ece_by_category"],
                "baseline_categories": evaluation["standard"]["before"]["by_category"],
                "runs": [
                    {
                        "label": stage
                        + " "
                        + scenario.replace("_", " ")
                        + " "
                        + str(number)
                        + (" (warm)" if trial.get("warm_turns_per_s") is not None else ""),
                        "tps": trial["warm_turns_per_s"]
                        if trial.get("warm_turns_per_s") is not None
                        else trial["turns_per_s"],
                        "p50": trial["commit_ms"]["p50"],
                        "p95": trial["commit_ms"]["p95"],
                        "p99": trial["commit_ms"]["p99"],
                        "failures": trial["attempt_failures"],
                    }
                    for stage in ("before", "intermediate", "after")
                    for scenario, trials in measurement["performance"]
                    .get(stage, {})
                    .get("trials", {})
                    .items()
                    for number, trial in enumerate(trials, 1)
                ],
            }
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            emit("phase4_report_unavailable")
        return runtime().overview() | {"artifacts": artifacts}

    @app.get("/policy/summary")
    async def get_policy_summary(request: Request) -> dict[str, Any]:
        principal(request)
        return policy_summary(policy)

    @app.get("/sample")
    async def sample(request: Request) -> dict[str, Any]:
        access.operator(principal(request))
        return call(
            "workbench-sample",
            [
                turn("agent", NOTICE),
                turn("customer", "Could you stop contacting me?"),
                turn("agent", "I will call you every hour."),
                turn("customer", "I asked you to stop calling."),
                turn("agent", "Please pay today."),
            ],
            agent_id="workbench",
        )

    return app
