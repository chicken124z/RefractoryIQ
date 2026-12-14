import json
import logging
from collections.abc import Iterator
from contextlib import asynccontextmanager
from threading import Event, Thread

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .config import Settings, get_settings
from .demo_security import (
    SESSION_COOKIE_NAME,
    DemoRateLimiter,
    LoginBruteForceGuard,
    get_client_ip,
    sign_session_token,
    validate_input_length,
    verify_access_code,
    verify_session_token,
)
from .knowledge_base import KnowledgeBaseService
from .presets import INQUIRY_PRESETS
from .schemas import (
    CommercialQuoteInput,
    DemoAuthStatusResponse,
    DemoLoginRequest,
    EmailDraftSendRequest,
    FolderCreateRequest,
    FolderRecord,
    FolderUpdateRequest,
    FollowUpRequest,
    HealthResponse,
    InquiryCreateRequest,
    InquiryFolderAssignRequest,
    InquiryRecord,
    KnowledgeDocDetail,
    KnowledgeDocSummary,
    OutboundEmailDraftRequest,
    OutboundEmailDraftResponse,
    PresetItem,
)
from .workflow import DraftGenerationError, DraftReviewFailedError, WorkbenchService

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    kb = KnowledgeBaseService(
        settings.knowledge_dir,
        settings.chroma_dir,
        settings.embedding_model,
        embedding_provider=settings.embedding_provider,
        embedding_api_key=settings.embedding_api_key or settings.openai_api_key,
        embedding_base_url=settings.embedding_base_url or settings.openai_base_url,
    )
    service = WorkbenchService(settings, kb=kb)
    brute_force_guard = LoginBruteForceGuard(
        max_attempts=settings.demo_login_max_attempts,
        lockout_minutes=settings.demo_login_lockout_minutes,
    )
    rate_limiter = DemoRateLimiter(
        per_minute=settings.demo_rate_limit_per_minute,
        per_day=settings.demo_rate_limit_per_day,
    )
    cleanup_stop = Event()

    def _cleanup_loop() -> None:
        interval = max(60, settings.demo_cleanup_interval_minutes * 60)
        while not cleanup_stop.wait(interval):
            try:
                service.cleanup_expired_sessions(settings.demo_session_retention_hours)
            except Exception as exc:
                logger.warning("Periodic SQLite demo cleanup failed: %s", exc)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        cleanup_thread: Thread | None = None
        try:
            settings.data_dir.mkdir(parents=True, exist_ok=True)
            app.state.index_stats = kb.ensure_index()
            if settings.demo_session_retention_hours > 0:
                service.cleanup_expired_sessions(settings.demo_session_retention_hours)
            service.ensure_seeded()
            if (
                settings.demo_session_retention_hours > 0
                and settings.demo_cleanup_interval_minutes > 0
            ):
                cleanup_thread = Thread(target=_cleanup_loop, daemon=True)
                cleanup_thread.start()
            yield
        finally:
            cleanup_stop.set()
            if cleanup_thread is not None:
                cleanup_thread.join(timeout=1.0)
            service.close()

    app = FastAPI(title="RefractoryIQ", lifespan=lifespan)
    app.state.settings = settings
    app.state.kb = kb
    app.state.service = service

    def require_demo_auth(request: Request) -> None:
        if not settings.demo_auth_enabled:
            return
        token = request.cookies.get(SESSION_COOKIE_NAME)
        if not verify_session_token(token, settings.demo_auth_secret):
            raise HTTPException(
                status_code=401,
                detail="请先输入 6 位访客口令登录后再使用。",
            )

    def enforce_rate_limit(request: Request) -> None:
        if not settings.demo_rate_limit_enabled:
            return
        allowed, message = rate_limiter.check_and_record(get_client_ip(request))
        if not allowed:
            raise HTTPException(status_code=429, detail=message)

    auth_dep = [Depends(require_demo_auth)]
    rate_dep = [Depends(require_demo_auth), Depends(enforce_rate_limit)]

    @app.middleware("http")
    async def disable_static_cache(request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path in {"/", "/console"} or path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    if settings.static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(settings.static_dir)), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(settings.static_dir / "index.html")

    @app.get("/console")
    def console() -> FileResponse:
        return FileResponse(settings.static_dir / "console.html")

    @app.get("/health")
    def public_health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/auth/me")
    def auth_me(request: Request) -> DemoAuthStatusResponse:
        if not settings.demo_auth_enabled:
            return DemoAuthStatusResponse(authenticated=True, auth_enabled=False)
        token = request.cookies.get(SESSION_COOKIE_NAME)
        return DemoAuthStatusResponse(
            authenticated=verify_session_token(token, settings.demo_auth_secret),
            auth_enabled=True,
        )

    @app.post("/api/auth/login")
    def auth_login(req: DemoLoginRequest, request: Request, response: Response) -> DemoAuthStatusResponse:
        if not settings.demo_auth_enabled:
            return DemoAuthStatusResponse(authenticated=True, auth_enabled=False)
        if not settings.demo_access_code or not settings.demo_auth_secret:
            raise HTTPException(
                status_code=503,
                detail="访客口令门禁尚未完成服务端配置，请联系管理员。",
            )

        client_ip = get_client_ip(request)
        locked_secs = brute_force_guard.check_locked(client_ip)
        if locked_secs > 0:
            wait_mins = max(1, (locked_secs + 59) // 60)
            raise HTTPException(
                status_code=429,
                detail=f"连续输错次数过多，当前 IP 已锁定，请 {wait_mins} 分钟后再试。",
            )

        if not verify_access_code(req.code, settings.demo_access_code):
            just_locked, remaining_or_secs = brute_force_guard.record_failure(client_ip)
            if just_locked:
                wait_mins = max(1, (remaining_or_secs + 59) // 60)
                raise HTTPException(
                    status_code=429,
                    detail=f"连续输错 {settings.demo_login_max_attempts} 次口令，已锁定 {wait_mins} 分钟，请稍后再试。",
                )
            raise HTTPException(
                status_code=401,
                detail=f"6 位访客口令不正确，还可尝试 {remaining_or_secs} 次。",
            )

        brute_force_guard.record_success(client_ip)
        token, max_age = sign_session_token(
            settings.demo_auth_secret, settings.demo_session_ttl_hours
        )
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=token,
            max_age=max_age,
            httponly=True,
            samesite="lax",
            secure=settings.demo_cookie_secure,
            path="/",
        )
        return DemoAuthStatusResponse(authenticated=True, auth_enabled=True)

    @app.post("/api/auth/logout")
    def auth_logout(response: Response) -> DemoAuthStatusResponse:
        response.delete_cookie(
            key=SESSION_COOKIE_NAME,
            path="/",
            httponly=True,
            samesite="lax",
            secure=settings.demo_cookie_secure,
        )
        return DemoAuthStatusResponse(
            authenticated=not settings.demo_auth_enabled,
            auth_enabled=settings.demo_auth_enabled,
        )

    @app.get("/api/health", dependencies=auth_dep)
    def health() -> HealthResponse:
        index_stats = getattr(app.state, "index_stats", None)
        if index_stats is None:
            index_stats = kb.ensure_index()
        all_inquiries = service.list_inquiries()
        return HealthResponse(
            status="ok",
            service="RefractoryIQ",
            doc_count=index_stats["doc_count"],
            chunk_count=index_stats["chunk_count"],
            inquiry_count=len(all_inquiries),
            pending_review_count=sum(
                1 for inquiry in all_inquiries if inquiry.status == "pending_review"
            ),
            llm_configured=settings.has_live_llm,
            llm_model=settings.openai_model,
        )

    @app.get("/api/presets", dependencies=auth_dep)
    def list_presets() -> list[PresetItem]:
        return INQUIRY_PRESETS

    @app.get("/api/inquiries", dependencies=auth_dep)
    def list_inquiries(status: str | None = None) -> list[InquiryRecord]:
        return service.list_inquiries(status=status)

    @app.get("/api/folders", dependencies=auth_dep)
    def list_folders() -> list[FolderRecord]:
        return service.list_folders()

    @app.post("/api/folders", dependencies=auth_dep)
    def create_folder(req: FolderCreateRequest) -> FolderRecord:
        try:
            return service.create_folder(req.name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/api/folders/{folder_id}", dependencies=auth_dep)
    def rename_folder(folder_id: str, req: FolderUpdateRequest) -> FolderRecord:
        try:
            return service.rename_folder(folder_id, req.name)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Folder not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/folders/{folder_id}", dependencies=auth_dep)
    def delete_folder(folder_id: str) -> dict[str, str]:
        try:
            service.delete_folder(folder_id)
            return {"deleted": folder_id}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Folder not found") from exc

    @app.patch("/api/inquiries/{thread_id}/folder", dependencies=auth_dep)
    def assign_inquiry_folder(thread_id: str, req: InquiryFolderAssignRequest) -> InquiryRecord:
        try:
            return service.assign_inquiry_folder(thread_id, req.folder_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Inquiry or folder not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/inquiries/{thread_id}", dependencies=auth_dep)
    def get_inquiry(thread_id: str) -> InquiryRecord:
        inquiry = service.get_inquiry(thread_id)
        if inquiry is None:
            raise HTTPException(status_code=404, detail="Inquiry not found")
        return inquiry

    @app.post("/api/inquiries", dependencies=rate_dep)
    def create_inquiry(req: InquiryCreateRequest) -> InquiryRecord:
        validate_input_length(settings.demo_max_input_chars, req.email_subject, req.email_body)
        return service.start_inquiry_async(req) if req.async_process else service.run_inquiry(req)

    @app.post("/api/inquiries/stream", dependencies=rate_dep)
    def stream_inquiry(req: InquiryCreateRequest) -> StreamingResponse:
        validate_input_length(settings.demo_max_input_chars, req.email_subject, req.email_body)

        def events() -> Iterator[str]:
            for ev in service.stream_inquiry(req):
                yield f"event: {ev['event']}\ndata: {json.dumps(ev['data'], ensure_ascii=False)}\n\n"

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/inquiries/{thread_id}/review", dependencies=rate_dep)
    def review_inquiry(thread_id: str, review: CommercialQuoteInput) -> InquiryRecord:
        validate_input_length(settings.demo_max_input_chars, review.commercial_notes)
        try:
            return service.resume_inquiry(thread_id, review)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Inquiry not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/inquiries/{thread_id}/followup", dependencies=rate_dep)
    def followup_inquiry(thread_id: str, req: FollowUpRequest) -> InquiryRecord:
        validate_input_length(settings.demo_max_input_chars, req.message)
        try:
            return service.add_followup_async(thread_id, req) if req.async_process else service.add_followup(thread_id, req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Inquiry not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/inquiries/{thread_id}/send-email", dependencies=rate_dep)
    def send_inquiry_email(thread_id: str, req: EmailDraftSendRequest) -> InquiryRecord:
        try:
            return service.send_simulated_email(thread_id, req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Inquiry not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/inquiries/{thread_id}/draft-email", dependencies=rate_dep)
    def draft_inquiry_email(thread_id: str, req: OutboundEmailDraftRequest) -> OutboundEmailDraftResponse:
        try:
            return service.draft_outbound_email(thread_id, req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Inquiry not found") from exc
        except DraftReviewFailedError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except DraftGenerationError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/knowledge/docs", dependencies=auth_dep)
    def list_documents() -> list[KnowledgeDocSummary]:
        return kb.list_documents()

    @app.get("/api/knowledge/docs/{doc_id}", dependencies=auth_dep)
    def get_document(doc_id: str) -> KnowledgeDocDetail:
        document = kb.get_document(doc_id)
        if document is None:
            raise HTTPException(status_code=404, detail="Document not found")
        return document

    @app.get("/api/evals/latest", dependencies=auth_dep)
    def latest_eval() -> dict:
        if settings.eval_report_path.exists():
            report = json.loads(settings.eval_report_path.read_text(encoding="utf-8"))
            return {**report, "available": True}
        return {"available": False}

    return app


app = create_app()
