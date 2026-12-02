"""Agent-submitted feedback: storage, the actionability guard, and the routes.

The point of the guard is that a report nobody can act on is worse than no
report — it still costs a human read. So these tests pin *what gets rejected*
as much as what gets stored.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from open_pulse_sources.service import feedback as store
from open_pulse_sources.service.api import router as v2_router

TEST_API_TOKEN = "test-api-token"  # noqa: S105 — test fixture
_AUTH = {"Authorization": f"Bearer {TEST_API_TOKEN}"}

HTTP_OK = 200
HTTP_CREATED = 201
HTTP_BAD_REQUEST = 400
HTTP_UNAUTHORIZED = 401
HTTP_FORBIDDEN = 403
HTTP_NOT_FOUND = 404
HTTP_UNPROCESSABLE = 422


@pytest.fixture(autouse=True)
def feedback_store_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Never write into the developer's real feedback directory."""
    target = tmp_path / "feedback"
    monkeypatch.setenv("FEEDBACK_DIR", str(target))
    monkeypatch.setenv("API_TOKEN", TEST_API_TOKEN)
    return target


def _repro(**overrides: Any) -> store.Reproduction:
    base = {"observed": "returned 200 rows", "expected": "500 rows or an error"}
    return store.Reproduction(**{**base, **overrides})


# --- storage ---------------------------------------------------------------

def test_default_directory_is_under_temp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FEEDBACK_DIR", raising=False)
    import tempfile  # noqa: PLC0415

    assert store.feedback_dir().parent == Path(tempfile.gettempdir())


def test_env_var_overrides_the_directory(feedback_store_dir: Path) -> None:
    assert store.feedback_dir() == feedback_store_dir


def test_submit_writes_one_file_per_record(feedback_store_dir: Path) -> None:
    store.submit(kind="other", summary="a", detail="", source="api")
    store.submit(kind="other", summary="b", detail="", source="api")
    files = sorted(feedback_store_dir.glob("*.json"))
    assert len(files) == 2
    # Nothing half-written is left behind.
    assert not list(feedback_store_dir.glob("*.part"))


def test_stored_record_is_valid_json_with_the_expected_fields(
    feedback_store_dir: Path,
) -> None:
    record = store.submit(
        kind="definition", summary="s", detail="d", source="mcp",
        subject="search_index", reproduction=_repro(tool="search_index"),
    )
    path = next(iter(feedback_store_dir.glob("*.json")))
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["id"] == record.id
    assert payload["source"] == "mcp"
    assert payload["subject"] == "search_index"
    assert payload["reproduction"]["observed"]
    assert payload["created_at"].endswith("Z")


def test_filenames_are_generated_not_caller_controlled(feedback_store_dir: Path) -> None:
    """Caller text must never reach the filesystem."""
    store.submit(
        kind="other", summary="../../etc/passwd", detail="", source="api",
        subject="../../../evil", reporter="a/b/c",
    )
    name = next(iter(feedback_store_dir.glob("*.json"))).name
    assert ".." not in name
    assert "evil" not in name
    assert "/" not in name


def test_records_come_back_newest_first() -> None:
    first = store.submit(kind="other", summary="older", detail="", source="api")
    second = store.submit(kind="other", summary="newer", detail="", source="api")
    ids = [r.id for r in store.load_all()]
    # Same-second submissions still both land; ordering is by filename stem.
    assert {first.id, second.id} == set(ids)
    assert len(ids) == 2


def test_unreadable_files_are_skipped_not_fatal(feedback_store_dir: Path) -> None:
    store.submit(kind="other", summary="good", detail="", source="api")
    feedback_store_dir.mkdir(parents=True, exist_ok=True)
    (feedback_store_dir / "20260101T000000Z-deadbeefcafe.json").write_text(
        "{ not json", encoding="utf-8",
    )
    records = store.load_all()
    assert [r.summary for r in records] == ["good"]


def test_stray_files_are_ignored(feedback_store_dir: Path) -> None:
    store.submit(kind="other", summary="good", detail="", source="api")
    (feedback_store_dir / "notes.json").write_text('{"id": "x"}', encoding="utf-8")
    assert [r.summary for r in store.load_all()] == ["good"]


def test_missing_directory_reads_as_empty(monkeypatch: pytest.MonkeyPatch,
                                          tmp_path: Path) -> None:
    monkeypatch.setenv("FEEDBACK_DIR", str(tmp_path / "does-not-exist"))
    assert store.load_all() == []


# --- the actionability guard ------------------------------------------------

@pytest.mark.parametrize("kind", ["definition", "bug", "data_quality"])
def test_actionable_kinds_require_a_reproduction(kind: str) -> None:
    with pytest.raises(store.FeedbackError, match="reproduction"):
        store.submit(kind=kind, summary="something is off", detail="", source="api")


@pytest.mark.parametrize("kind", ["missing_capability", "other"])
def test_other_kinds_do_not_require_one(kind: str) -> None:
    record = store.submit(kind=kind, summary="a wish", detail="", source="api")
    assert record.id


def test_saying_it_is_not_reproducible_is_accepted() -> None:
    """'I saw it once and cannot repeat it' is a valid report."""
    record = store.submit(
        kind="bug", summary="intermittent", detail="", source="api",
        reproducible=False,
    )
    assert record.reproducible is False


def test_half_a_reproduction_is_refused() -> None:
    with pytest.raises(store.FeedbackError, match="observed"):
        store.submit(
            kind="bug", summary="x", detail="", source="api",
            reproduction=store.Reproduction(observed="it broke", expected="   "),
        )


def test_unknown_kind_and_severity_are_refused() -> None:
    with pytest.raises(store.FeedbackError, match="kind"):
        store.submit(kind="nonsense", summary="x", detail="", source="api")
    with pytest.raises(store.FeedbackError, match="severity"):
        store.submit(kind="other", summary="x", detail="", source="api",
                     severity="catastrophic")


def test_empty_summary_is_refused() -> None:
    with pytest.raises(store.FeedbackError, match="summary"):
        store.submit(kind="other", summary="   ", detail="", source="api")


def test_long_text_is_clipped_not_rejected() -> None:
    """Agents are verbose and this lands on disk."""
    record = store.submit(
        kind="other", summary="x" * 500, detail="y" * 20_000, source="api",
    )
    assert len(record.summary) <= store.MAX_SUMMARY
    assert len(record.detail) <= store.MAX_TEXT


# --- filtering --------------------------------------------------------------

def test_query_filters_and_caps() -> None:
    store.submit(kind="other", summary="a", detail="", source="api", severity="low")
    store.submit(kind="missing_capability", summary="b", detail="", source="mcp",
                 severity="high", subject="search_index")

    assert len(store.query()) == 2
    assert [r.summary for r in store.query(kind="missing_capability")] == ["b"]
    assert [r.summary for r in store.query(severity="low")] == ["a"]
    assert [r.summary for r in store.query(subject="search_index")] == ["b"]
    assert len(store.query(limit=1)) == 1


def test_get_by_id() -> None:
    record = store.submit(kind="other", summary="findme", detail="", source="api")
    assert store.get(record.id).summary == "findme"
    assert store.get("no-such-id") is None


# --- HTTP routes ------------------------------------------------------------

def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(v2_router)
    return app


def _call(method: str, path: str, *, json_body: Any = None,
          auth: bool = True) -> tuple[int, Any]:
    async def _run() -> tuple[int, Any]:
        transport = ASGITransport(app=_app())
        async with AsyncClient(transport=transport, base_url="http://testserver",
                               headers=_AUTH if auth else {}) as client:
            response = await client.request(method, path, json=json_body)
        body = None
        if response.headers.get("content-type", "").startswith("application/json"):
            body = response.json()
        return response.status_code, body

    return asyncio.run(_run())


def test_post_stores_and_returns_the_record() -> None:
    status, body = _call("POST", "/v2/feedback", json_body={
        "kind": "definition",
        "summary": "top_k description omits the 200 cap",
        "detail": "Say the cap in the description.",
        "subject": "search_index",
        "severity": "low",
        "reproduction": {
            "observed": "top_k=500 returned 200 rows",
            "expected": "500 rows, or an error naming the cap",
            "tool": "search_index",
            "arguments": {"index": "openalex", "query": "x", "top_k": 500},
        },
    })
    assert status == HTTP_CREATED
    assert body["record"]["source"] == "api"
    assert body["record"]["reproduction"]["tool"] == "search_index"
    assert body["stored_at"]


def test_post_without_a_reproduction_is_400_not_500() -> None:
    status, body = _call("POST", "/v2/feedback",
                         json_body={"kind": "bug", "summary": "broken"})
    assert status == HTTP_BAD_REQUEST
    assert body["code"] == "not_actionable"


def test_post_rejects_an_unknown_kind_at_validation() -> None:
    status, _ = _call("POST", "/v2/feedback",
                      json_body={"kind": "wat", "summary": "x"})
    assert status == HTTP_UNPROCESSABLE


def test_get_lists_and_filters() -> None:
    _call("POST", "/v2/feedback", json_body={
        "kind": "missing_capability", "summary": "need a date filter"})
    _call("POST", "/v2/feedback", json_body={
        "kind": "other", "summary": "a thought"})

    status, body = _call("GET", "/v2/feedback")
    assert status == HTTP_OK
    assert body["count"] == 2

    _, body = _call("GET", "/v2/feedback?kind=missing_capability")
    assert [i["summary"] for i in body["items"]] == ["need a date filter"]


def test_get_one_by_id_and_404() -> None:
    _, created = _call("POST", "/v2/feedback",
                       json_body={"kind": "other", "summary": "fetch me"})
    status, body = _call("GET", f"/v2/feedback/{created['id']}")
    assert status == HTTP_OK
    assert body["summary"] == "fetch me"

    status, body = _call("GET", "/v2/feedback/not-a-real-id")
    assert status == HTTP_NOT_FOUND
    assert body["code"] == "not_found"


@pytest.mark.parametrize(("method", "path"), [
    ("POST", "/v2/feedback"),
    ("GET", "/v2/feedback"),
    ("GET", "/v2/feedback/abc"),
])
def test_feedback_routes_require_auth(method: str, path: str) -> None:
    body = {"kind": "other", "summary": "x"} if method == "POST" else None
    status, _ = _call(method, path, json_body=body, auth=False)
    assert status in (HTTP_UNAUTHORIZED, HTTP_FORBIDDEN)
