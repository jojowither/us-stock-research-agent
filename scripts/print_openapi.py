"""Print the OpenAPI description of the API, for the types of the page in web/ (`npm run types`).
It needs no settings, server or database."""

import json

from pydantic_ai.models.test import TestModel

from stock_agent.api import create_app
from stock_agent.settings import Settings

if __name__ == "__main__":
    # Neither is ever used: only the routes and their models are described.
    settings = Settings.model_construct(database_url="postgresql://unused")
    print(json.dumps(create_app(settings, TestModel()).openapi()))
