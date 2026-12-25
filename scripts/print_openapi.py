"""Print the OpenAPI description of the earnings signals endpoints, for the types of the page in
web/ (`npm run types`). It needs no settings, server or database."""

import json

from fastapi import FastAPI

from earnings_signals.api import signals_router

if __name__ == "__main__":
    app = FastAPI()
    # Never connected to: only the routes and their models are described.
    app.include_router(signals_router("postgresql://unused"))
    print(json.dumps(app.openapi()))
