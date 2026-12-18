import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .agent_api import router as agent_router
from .agent_runtime import agent_manager
from .api import router
from .config import settings
from .connectors.manager import connector_manager
from .database import SessionLocal, initialize_database, run_migrations
from .reminders import reminder_loop
from .services import seed_initial_state


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    run_migrations()
    initialize_database()
    with SessionLocal() as db:
        seed_initial_state(db)
    reminder_task = asyncio.create_task(reminder_loop(settings.reminder_poll_seconds))
    connector_task = asyncio.create_task(connector_manager.run(settings.connector_poll_seconds))
    agent_task = None
    if settings.agent_enabled:
        await agent_manager.recover()
        agent_task = asyncio.create_task(agent_manager.loop())
    yield
    if agent_task:
        await agent_manager.shutdown()
        agent_task.cancel()
        await asyncio.gather(agent_task, return_exceptions=True)
    reminder_task.cancel()
    connector_task.cancel()
    await connector_manager.shutdown()
    await asyncio.gather(reminder_task, connector_task, return_exceptions=True)


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url=None,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(router, prefix=settings.api_prefix)
app.include_router(agent_router, prefix=settings.api_prefix)


@app.exception_handler(RequestValidationError)
async def validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
    details = jsonable_encoder(
        [{k: err[k] for k in ("loc", "msg", "type")} for err in exc.errors()],
        custom_encoder={ValueError: str},
    )
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "validation_error",
                "message": "请求参数不正确",
                "details": details,
            }
        },
    )


@app.exception_handler(Exception)
async def unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "code": "internal_error",
                "message": "服务暂时无法处理该请求",
            }
        },
    )
