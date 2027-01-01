from __future__ import annotations

import os
from typing import Any, Protocol

import httpx

from ..settings import Settings, data
from ..state.idempotency import DefiniteFailure

API = "https://api.todoist.com/api/v1"


class Tasks(Protocol):
    def create(self, key: str, title: str, description: str, priority: int, due: str | None = None) -> str: ...
    def find(self, key: str) -> str | None: ...
    def update(self, task_id: str, description: str) -> None: ...
    def close(self, task_id: str) -> None: ...


class FakeTasks:
    def __init__(self) -> None:
        self.created: dict[str, tuple[str, str]] = {}
        self.updated: dict[str, str] = {}
        self.closed: list[str] = []

    def create(self, key: str, title: str, description: str, priority: int, due: str | None = None) -> str:
        self.created[key] = (title, description)
        return f"SIM-{key}"

    def find(self, key: str) -> str | None:
        return f"SIM-{key}" if key in self.created else None

    def update(self, task_id: str, description: str) -> None:
        self.updated[task_id] = description

    def close(self, task_id: str) -> None:
        self.closed.append(task_id)


class Todoist:
    """Creates tasks and reads them. It edits and closes only the tasks of a platform problem that the engine made itself
    (see pipelines/manual.py). It reschedules nothing."""

    def __init__(self, s: Settings, client: httpx.Client | None = None) -> None:
        self.client = client or httpx.Client(timeout=30)
        self.headers = {"Authorization": f"Bearer {s.todoist_token}"}
        self.project = os.environ.get("TODOIST_PROJECT_ID", "") or data("writing")["todoist_project_id"]
        self.section = os.environ.get("TODOIST_SECTION_ID", "")
        if not self.project:
            raise DefiniteFailure("TODOIST_PROJECT_MISSING")

    def _call(self, method: str, path: str, **kw: Any) -> Any:
        r = self.client.request(method, API + path, headers=self.headers, **kw)
        if 400 <= r.status_code < 500:
            raise DefiniteFailure(f"TODOIST_HTTP_{r.status_code}")
        if r.status_code >= 500:
            raise RuntimeError(f"TODOIST_HTTP_{r.status_code}")
        return r.json() if r.content else None

    def create(self, key: str, title: str, description: str, priority: int, due: str | None = None) -> str:
        body: dict[str, Any] = {
            "content": title,
            "description": f"{description}\n\nref: {key}",
            "project_id": self.project,
            "priority": 5 - priority,
        }  # Todoist's API counts p1 as 4
        if due:
            body["due_datetime"] = due
        if self.section:
            body["section_id"] = self.section
        return str(self._call("POST", "/tasks", json=body)["id"])

    def update(self, task_id: str, description: str) -> None:
        self._call("POST", f"/tasks/{task_id}", json={"description": description})

    def close(self, task_id: str) -> None:
        self._call("POST", f"/tasks/{task_id}/close")

    def find(self, key: str) -> str | None:
        cursor = None
        for _ in range(20):
            page = self._call(
                "GET",
                "/tasks",
                params={"project_id": self.project, "limit": 200} | ({"cursor": cursor} if cursor else {}),
            )
            for t in page["results"]:
                if (t.get("description") or "").rstrip().endswith(f"ref: {key}"):
                    return str(t["id"])
            cursor = page.get("next_cursor")
            if not cursor:
                return None
        return None


def tasks(s: Settings) -> Tasks:
    return FakeTasks() if s.dry_run else Todoist(s)
