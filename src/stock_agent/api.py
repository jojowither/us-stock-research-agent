"""stock-api: the agent behind an HTTP API, one question and one complete Answer per request."""

import argparse
import logging
import os
import socket
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

import uvicorn
from fastapi import FastAPI, HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StringConstraints, ValidationError
from pydantic_ai.models import Model

from earnings_signals.api import signals_router
from stock_agent import answering
from stock_agent.agent import Answer
from stock_agent.prompt import FetchPrompt, instructions_for_run
from stock_agent.revision import GIT_COMMIT_VARIABLE, git_commit
from stock_agent.settings import ApiSettings, Settings, explain
from stock_agent.tracing import Tracing

# Far longer than any real question; a longer one only spends model tokens. The page
# (web/src/ask/AskPage.tsx) has the same limit.
MAX_QUESTION_LENGTH = 1000

# uvicorn's own logger, the only one it configures: warnings appear next to its request log.
log = logging.getLogger("uvicorn.error")


class Question(BaseModel):
    question: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_QUESTION_LENGTH),
    ]


class AnswerWithSources(BaseModel):
    answer: Answer
    sources: list[str] = Field(description="One readable line per source the answer relied on.")


class Problem(BaseModel):
    detail: str


class Health(BaseModel):
    status: str


class WebPage(StaticFiles):
    """The built web page."""

    def file_response(
        self, full_path: str | os.PathLike[str], *args: Any, **kwargs: Any
    ) -> Response:
        response = super().file_response(full_path, *args, **kwargs)
        if Path(full_path).name == "index.html":
            # It names the current build's files, so the browser must ask again after a rebuild.
            response.headers["Cache-Control"] = "no-cache"
        return response


def create_app(
    settings: Settings,
    model: Model,
    tracing: Tracing | None = None,
    fetch_prompt: FetchPrompt | None = None,
    web_dir: Path | None = None,
) -> FastAPI:
    """The API answering with `model`. `tracing` sends each question's trace and
    `fetch_prompt` serves the production prompt; None goes without. `web_dir` is the folder of
    the built web page, served at /."""

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        # Spans are sent in the background while serving; the last ones wait for this.
        if tracing is not None and not await run_in_threadpool(tracing.flush):
            log.warning("some traces were not sent to Langfuse; the answers are unaffected")

    app = FastAPI(
        title="US Stock Research Agent",
        description="Answers US stock research questions from SEC filings and prices.",
        lifespan=lifespan,
    )
    app.include_router(signals_router(settings.database_url))

    def require_database() -> None:
        if (problem := answering.database_problem(settings.database_url)) is not None:
            raise HTTPException(503, problem)

    @app.get("/health", responses={503: {"model": Problem}})
    def health() -> Health:
        """Whether the database can serve answers. Does not call the model."""
        require_database()
        return Health(status="ok")

    @app.post("/ask", responses={502: {"model": Problem}, 503: {"model": Problem}})
    async def ask(body: Question) -> AnswerWithSources:
        """Answer one question, with every source the answer relied on."""
        # Both block on the network, which would stall every other request on this loop.
        await run_in_threadpool(require_database)
        instructions = await run_in_threadpool(instructions_for_run, fetch_prompt)
        if fetch_prompt is not None and instructions.version is None:
            log.warning(
                "the production prompt could not be fetched from Langfuse, "
                "so this run uses the repository's instructions"
            )
        try:
            result = await answering.answer(
                body.question, instructions, model, settings, settings.database_url, tracing
            )
        except answering.MODEL_FAILURES as error:
            raise HTTPException(502, answering.describe_model_failure(error)) from error
        return AnswerWithSources(
            answer=result.output, sources=answering.describe_sources(result.output)
        )

    if web_dir is not None:
        # Last, because it answers every request that matches no route above exactly. So /health/
        # is not redirected and GET /ask is a 404, unlike without the page.
        app.mount("/", WebPage(directory=web_dir, html=True))
    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="stock-api", description="Serve the agent over HTTP.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)

    try:
        settings = ApiSettings()
    except ValidationError as error:
        for problem in error.errors():
            print(f"stock-api: {explain(problem)}", file=sys.stderr)
        return 2
    try:
        model = answering.build_model(settings)
    except ValueError as error:
        print(f"stock-api: {error}", file=sys.stderr)
        return 2
    if (missing := settings.missing_langfuse_key) is not None:
        print(f"stock-api: {missing} is not set, so questions are not traced", file=sys.stderr)
    langfuse = settings.langfuse
    tracing = None if langfuse is None else Tracing(langfuse)
    app = create_app(
        settings,
        model,
        tracing,
        None if tracing is None else tracing.fetch_production_prompt,
        web_dir=settings.web_dir,
    )
    # The code this process loaded: the checkout may move on while the server runs.
    os.environ[GIT_COMMIT_VARIABLE] = git_commit()
    try:
        listener = socket.create_server((args.host, args.port))
    except OSError as error:
        reason = error.strerror or error
        print(f"stock-api: cannot listen on {args.host}:{args.port} ({reason})", file=sys.stderr)
        return 2
    with listener:
        print(f"stock-api: listening on http://{args.host}:{args.port}", file=sys.stderr)
        uvicorn.Server(uvicorn.Config(app)).run(sockets=[listener])
    return 0
