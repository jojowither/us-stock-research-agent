"""A Langfuse that lives in memory: answers the REST calls the SDK makes for datasets,
experiments and scores, and records them, so tests run the real SDK without a network."""

import json
import uuid
from datetime import UTC, datetime

import httpx

BASE_URL = "http://langfuse.test"
PROJECT_ID = "project-1"


class FakeLangfuse:
    def __init__(self) -> None:
        self.datasets: dict[str, dict] = {}
        self.items: dict[str, dict] = {}
        self.scores: list[dict] = []
        self.requests: list[httpx.Request] = []
        self.transport = httpx.MockTransport(self._respond)

    def add_item(self, dataset_name: str, item_id: str, question: str) -> None:
        """An item already in Langfuse, as an earlier run would have left it."""
        dataset = self._dataset(dataset_name)
        self.items[item_id] = _item(
            item_id, dataset, {"question": question}, {"facts": []}, "ACTIVE"
        )

    def _respond(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/api/public/projects":
            organization = {"id": "org-1", "name": "Org"}
            project = {"id": PROJECT_ID, "name": "Project", "organization": organization}
            return httpx.Response(200, json={"data": [{**project, "metadata": {}}]})
        if path.startswith("/api/public/v2/datasets/") and request.method == "GET":
            dataset = self.datasets.get(path.rsplit("/", 1)[1])
            return httpx.Response(200, json=dataset) if dataset else _not_found()
        if path == "/api/public/v2/datasets" and request.method == "POST":
            return httpx.Response(200, json=self._dataset(json.loads(request.content)["name"]))
        if path == "/api/public/dataset-items" and request.method == "POST":
            return httpx.Response(200, json=self._upsert_item(json.loads(request.content)))
        if path == "/api/public/dataset-items" and request.method == "GET":
            name = request.url.params["datasetName"]
            items = [item for item in self.items.values() if item["datasetName"] == name]
            meta = {"page": 1, "limit": 50, "totalItems": len(items), "totalPages": 1}
            return httpx.Response(200, json={"data": items, "meta": meta})
        if path == "/api/public/scores" and request.method == "POST":
            body = json.loads(request.content)
            self.scores.extend(body if isinstance(body, list) else [body])
            return httpx.Response(200, json={"id": str(uuid.uuid4())})
        return httpx.Response(404, json={"message": f"fake Langfuse has no {path}"})

    def _dataset(self, name: str) -> dict:
        if name not in self.datasets:
            now = _now()
            self.datasets[name] = {
                "id": f"dataset-{len(self.datasets) + 1}",
                "name": name,
                "metadata": None,
                "projectId": PROJECT_ID,
                "createdAt": now,
                "updatedAt": now,
            }
        return self.datasets[name]

    def _upsert_item(self, body: dict) -> dict:
        dataset = self.datasets[body["datasetName"]]
        item_id = body.get("id") or str(uuid.uuid4())
        previous = self.items.get(item_id, {})
        item = _item(
            item_id,
            dataset,
            body.get("input", previous.get("input")),
            body.get("expectedOutput", previous.get("expectedOutput")),
            body.get("status") or previous.get("status") or "ACTIVE",
        )
        self.items[item_id] = item
        return item


def _item(item_id: str, dataset: dict, input: object, expected: object, status: str) -> dict:
    now = _now()
    return {
        "id": item_id,
        "status": status,
        "input": input,
        "expectedOutput": expected,
        "metadata": None,
        "datasetId": dataset["id"],
        "datasetName": dataset["name"],
        "createdAt": now,
        "updatedAt": now,
        "mediaReferences": [],
    }


def _not_found() -> httpx.Response:
    return httpx.Response(404, json={"message": "not found"})


def _now() -> str:
    return datetime.now(UTC).isoformat()
