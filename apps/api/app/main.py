from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager
from sqlalchemy import text

from app.db import engine
from app.db.engine import connect_db, close_db
from app.db.requests import fail_orphaned_requests
from app.api import auth, users, requests, leads, request_intake, competitors, tech_stack
from app.api import google_auth
from app.api import connections
from app.api import organizations
from app.api import product_suggestions
from app.api import jobs as jobs_router
from app import jobs
from app.usage import BudgetExceeded
from app.services import pipeline_jobs
from app.crm import jobs as crm_jobs
from app.api import verification as verification_router
from app.api import compliance as compliance_router
from app.api import usage as usage_router
from app.api import lists as lead_lists_router
from app.api import teams as teams_router, integrations as integrations_router
from app.core.config import settings
from app.core.security_crypto import validate_encryption_config
from app.p3 import wiring as p3_wiring
from app.core.logger import logger
import traceback


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(f"Starting up {settings.PROJECT_NAME}...")
    validate_encryption_config()
    await connect_db()
    pipeline_jobs.register_handlers()
    crm_jobs.register_handlers()
    await jobs.start_worker()  # re-queues jobs left running by a previous process, then polls for work
    # Requests a queued/resumed pipeline job will re-run are not orphans.
    orphaned = await fail_orphaned_requests(exclude_ids=await pipeline_jobs.pending_pipeline_request_ids())
    if orphaned:
        logger.warning("Marked %d interrupted request(s) as Failed after restart", orphaned)
    p3_wiring.start_background()
    yield
    await p3_wiring.stop_background()
    logger.info(f"Shutting down {settings.PROJECT_NAME}...")
    await jobs.stop_worker()
    await close_db()


app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    lifespan=lifespan,
)

from app.services.connections import ConnectionRequired  # noqa: E402


@app.exception_handler(ConnectionRequired)
async def missing_ai_connection(request: Request, exc: ConnectionRequired):
    return JSONResponse(status_code=409, content={'detail': str(exc)})


@app.exception_handler(BudgetExceeded)
async def provider_budget_exceeded(request: Request, exc: BudgetExceeded):
    return JSONResponse(status_code=429, content={'detail': str(exc)})


@app.exception_handler(RequestValidationError)
async def safe_request_validation(request: Request, exc: RequestValidationError):
    if '/users/me/ai-connection' in request.url.path or request.url.path.endswith('/product-suggestions'):
        return JSONResponse(status_code=422, content={'detail': [
            {'loc': list(error['loc']), 'msg': error['msg'], 'type': error['type']}
            for error in exc.errors()
        ]})
    return await request_validation_exception_handler(request, exc)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error("Unhandled exception: %s\n%s", exc, traceback.format_exc())
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
    )

app.include_router(auth.router, prefix=settings.API_V1_STR)
app.include_router(users.router, prefix=settings.API_V1_STR)
app.include_router(connections.router, prefix=settings.API_V1_STR)
app.include_router(requests.router, prefix=settings.API_V1_STR)
app.include_router(leads.router, prefix=settings.API_V1_STR)
app.include_router(request_intake.router, prefix=settings.API_V1_STR)
app.include_router(competitors.router, prefix=settings.API_V1_STR)
app.include_router(tech_stack.router, prefix=settings.API_V1_STR)
app.include_router(organizations.router, prefix=settings.API_V1_STR)
app.include_router(google_auth.router, prefix=settings.API_V1_STR)
app.include_router(product_suggestions.router, prefix=settings.API_V1_STR)
app.include_router(lead_lists_router.router, prefix=settings.API_V1_STR)
app.include_router(jobs_router.router, prefix=settings.API_V1_STR)
app.include_router(verification_router.router, prefix=settings.API_V1_STR)
app.include_router(compliance_router.router, prefix=settings.API_V1_STR)
app.include_router(compliance_router.public_router, prefix=settings.API_V1_STR)
app.include_router(usage_router.router, prefix=settings.API_V1_STR)
p3_wiring.include_routers(app, settings.API_V1_STR)
app.include_router(teams_router.router, prefix=settings.API_V1_STR)
app.include_router(integrations_router.router, prefix=settings.API_V1_STR)
app.include_router(integrations_router.hooks_router, prefix=settings.API_V1_STR)


@app.get(f"{settings.API_V1_STR}/health")
async def health():
    return {"status": "ok", "project": settings.PROJECT_NAME, "version": settings.VERSION}


@app.get(f"{settings.API_V1_STR}/ready")
async def ready():
    try:
        async with engine.read_session() as session:
            await session.execute(text("SELECT 1 FROM schema_migrations LIMIT 1"))
    except Exception as exc:
        logger.warning("Readiness check failed: %s", type(exc).__name__)
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return {"status": "ok"}
