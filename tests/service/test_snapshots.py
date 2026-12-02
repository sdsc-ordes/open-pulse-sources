"""Read-only snapshot HTTP boundary and Rete process constraints."""
from __future__ import annotations

import json
import asyncio
import os
import shutil
import subprocess
import sys
from contextlib import nullcontext

import pytest
import yaml
from fastapi.testclient import TestClient

from open_pulse_sources.service.app import app

AUTH = {"Authorization": "Bearer test-api-token"}


@pytest.fixture
def registry(tmp_path, monkeypatch):
    snapshot = tmp_path / "fixture.rete"
    snapshot.write_bytes(b"rete-fixture-header")
    config = {
        "revision": "test-v1",
        "sources": {"ror": {
            "path": str(snapshot), "id": "ror-fixture", "version": "2026-01",
            "queries": {"search_organizations": {
                "sparql": "SELECT ?id ?name WHERE { ?id <urn:name> ?name . FILTER(CONTAINS(LCASE(STR(?name)), {{query}})) } LIMIT {{rows}}",
                "adapter": "ror", "input": "search",
            }},
        }},
    }
    path = tmp_path / "snapshots.yaml"
    path.write_text(yaml.safe_dump(config))
    monkeypatch.setenv("SNAPSHOT_REGISTRY_PATH", str(path))
    return path, snapshot, config


def test_manifest_authenticated_and_identifies_actual_file(registry):
    with nullcontext(TestClient(app)) as client:
        assert client.get("/v2/snapshots/manifest").status_code == 401
        first = client.get("/v2/snapshots/manifest", headers=AUTH)
        assert first.status_code == 200
        payload = first.json()
        assert payload["snapshots"][0]["version"].startswith("2026-01+")
        assert payload["data"]["sources"]["ror"]["available"] is True
        assert str(registry[1]) not in json.dumps(payload)
        registry[1].write_bytes(b"changed-file-header")
        second = client.get("/v2/snapshots/manifest", headers=AUTH).json()
        assert second["data"]["fingerprint"] != payload["data"]["fingerprint"]
        assert second["snapshots"][0]["id"] != payload["snapshots"][0]["id"]


def test_missing_snapshot_and_unsupported_operation_are_not_empty_matches(registry):
    with nullcontext(TestClient(app)) as client:
        assert client.post("/v2/snapshots/openalex/search", json={"query": "test"}, headers=AUTH).status_code == 501
        registry[1].unlink()
        result = client.post("/v2/snapshots/ror/search_organizations", json={"query": "test"}, headers=AUTH)
        assert result.status_code == 503
        assert "data" not in result.json()


def test_rejects_user_paths_queries_and_unbounded_inputs(registry):
    with nullcontext(TestClient(app)) as client:
        for payload in ({"query": "x", "path": "/etc/passwd"}, {"query": "x", "sparql": "SELECT * {}"}, {"query": "x", "rows": 1001}, {"query": "x" * 513}):
            result = client.post("/v2/snapshots/ror/search_organizations", json=payload, headers=AUTH)
            assert result.status_code == 422


def test_invalid_registry_is_sanitized(registry):
    registry[0].write_text("sources: [invalid]")
    with nullcontext(TestClient(app)) as client:
        response = client.get("/v2/snapshots/manifest", headers=AUTH)
        assert response.status_code == 503
        assert str(registry[0]) not in response.text


def test_registry_rejects_source_names_outside_http_contract(registry):
    config = registry[2]
    config["sources"]["UpperCase/invalid"] = config["sources"].pop("ror")
    registry[0].write_text(yaml.safe_dump(config))
    response = TestClient(app).get("/v2/snapshots/manifest", headers=AUTH)
    assert response.status_code == 503


def test_snapshot_adapters_preserve_provider_contract_and_multivalues():
    from open_pulse_sources.service.snapshot_adapters import adapt_rows
    rows = [{"id": "https://ror.org/02s376052", "name": "EPFL", "type": "https://w3id.org/rete/ror#Education", "parent": "https://ror.org/01rvn4p91", "website": "https://epfl.ch", "country_code": "CH"}]
    ror = adapt_rows("ror", rows)[0]
    assert ror["id"] == rows[0]["id"]
    assert ror["types"] == ["Education"]
    assert ror["relationships"] == [{"type": "Parent", "id": rows[0]["parent"]}]
    assert ror["country"]["country_code"] == "CH"
    person = adapt_rows("orcid", [{"id": "https://orcid.org/0000-0002-1825-0097", "name": "Josiah Carberry", "affiliation": "urn:a", "affiliation_type": "https://w3id.org/rete/orcid#Employment", "organization": "Brown University", "start_year": "1929"}])[0]
    assert person["employment"][0] == {"organization": "Brown University", "department": None, "role": None, "start_date": "1929", "end_date": None}
    assert person["education"] == []
    publications = adapt_rows("infoscience_publication", [{"id": "urn:pub", "uuid": "abc", "title": "Paper", "author": author} for author in ("Alice", "Bob", "Alice")])
    assert publications[0]["authors"] == ["Alice", "Bob"]
    assert set(publications[0]) >= {"infosciencePublicationIdentifier", "title", "authors", "publicationDate", "doi", "url"}


def test_orcid_flat_queries_preserve_affiliation_types():
    from open_pulse_sources.service.snapshot_adapters import adapt_rows
    identifier = "https://orcid.org/0000-0002-1825-0097"
    vocab = "https://w3id.org/rete/orcid#"
    rows = [
        {"id": identifier, "p": "http://www.w3.org/2000/01/rdf-schema#label", "o": "Josiah Carberry"},
        {"id": identifier, "affiliation": "urn:aff", "p": "http://www.w3.org/1999/02/22-rdf-syntax-ns#type", "o": vocab + "Employment"},
        {"id": identifier, "affiliation": "urn:aff", "p": vocab + "organizationName", "o": "Brown University"},
        {"id": identifier, "affiliation": "urn:aff", "p": vocab + "startYear", "o": "1929"},
    ]
    person = adapt_rows("orcid_triples", rows)[0]
    assert person["name"] == "Josiah Carberry"
    assert person["employment"][0]["organization"] == "Brown University"
    assert person["employment"][0]["start_date"] == "1929"


def test_render_query_quotes_literal_injection(registry):
    from open_pulse_sources.service.snapshots import load_registry, render_query
    mapping = load_registry().sources["ror"].queries["search_organizations"]
    malicious = '\") } SERVICE <http://example.invalid/> { ?s ?p ?o } #\n'
    rendered = render_query(mapping, {"query": malicious, "rows": 5})
    assert json.dumps(malicious.casefold()) in rendered
    assert rendered.endswith("LIMIT 5")


def test_executor_kills_and_reaps_on_timeout_and_cancellation(tmp_path):
    from open_pulse_sources.service.snapshots import ReteExecutor, SnapshotRegistry
    script = tmp_path / "slow-rete"
    pid = tmp_path / "pid"
    script.write_text(f"#!{sys.executable}\nimport os,time\nfrom pathlib import Path\nPath({str(pid)!r}).write_text(str(os.getpid()))\ntime.sleep(30)\n")
    script.chmod(0o755)
    config = SnapshotRegistry(revision="test", executable=str(script), timeout_seconds=.2, sources={})

    async def run(cancel):
        task = asyncio.create_task(ReteExecutor(1).query(config, "/unused.rete", "SELECT * {} LIMIT 1"))
        if cancel:
            for _ in range(100):
                if pid.exists():
                    break
                await asyncio.sleep(.01)
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else TimeoutError):
            await task
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid.read_text()), 0)
        pid.unlink()
    asyncio.run(run(False))
    asyncio.run(run(True))


@pytest.mark.skipif(shutil.which("rete") is None, reason="Pinned Rete binary required")
def test_real_rete_provider_operation_and_injection(registry):
    path, snapshot, config = registry
    ttl = snapshot.with_suffix(".ttl")
    ttl.write_text('<https://ror.org/02s376052> <urn:name> "EPFL" .\n')
    subprocess.run(["rete", "build", str(ttl), "-o", str(snapshot), "--no-pyramid"], check=True, capture_output=True)
    with nullcontext(TestClient(app)) as client:
        response = client.post("/v2/snapshots/ror/search_organizations", json={"query": "EPFL"}, headers=AUTH)
        assert response.status_code == 200, response.text
        assert response.json()["data"][0]["name"] == "EPFL"
        injection = client.post("/v2/snapshots/ror/search_organizations", json={"query": '\") } UNION {?s ?p ?o} #'}, headers=AUTH)
        assert injection.status_code == 200, injection.text
        assert injection.json()["data"] == []


def test_executor_bounds_concurrency_and_output(tmp_path):
    from open_pulse_sources.service.snapshots import ReteExecutor, SnapshotRegistry
    script = tmp_path / "bounded-rete"
    marker = tmp_path / "busy"
    script.write_text(f"#!{sys.executable}\nimport time, os\nfd=os.open({str(marker)!r},os.O_CREAT|os.O_EXCL|os.O_WRONLY)\ntime.sleep(.03)\nos.close(fd)\nos.unlink({str(marker)!r})\nprint('{{\"results\":{{\"bindings\":[]}}}}')\n")
    script.chmod(0o755)
    config = SnapshotRegistry(revision="test", executable=str(script), sources={})
    async def run():
        executor = ReteExecutor(1)
        assert await asyncio.gather(*(executor.query(config, "unused.rete", "SELECT * {} LIMIT 1") for _ in range(4))) == [[], [], [], []]
    asyncio.run(run())
    script.write_text(f"#!{sys.executable}\nprint('x'*20000)\n")
    config.max_output_bytes = 1024
    with pytest.raises(ValueError, match="output exceeds"):
        asyncio.run(ReteExecutor(1).query(config, "unused.rete", "SELECT * {} LIMIT 1"))


@pytest.mark.skipif(shutil.which("rete") is None, reason="Pinned Rete binary required")
def test_shipped_mappings_join_linked_publication_authors(tmp_path, monkeypatch):
    from pathlib import Path
    config = yaml.safe_load(Path("config/snapshots.yaml").read_text())
    ttl = tmp_path / "fixture.ttl"
    ttl.write_text('''@prefix i: <https://w3id.org/rete/infoscience#> .
@prefix dct: <http://purl.org/dc/terms/> .
<urn:paper> a i:Publication ; i:title "Test paper" ; i:uuid "uuid-1" ; dct:creator "External Author" ; i:hasAuthor <urn:person> .
<urn:person> a i:Person ; i:title "Local Author" .
''')
    snapshot = tmp_path / "fixture.rete"
    subprocess.run(["rete", "build", str(ttl), "-o", str(snapshot), "--no-pyramid"], check=True, capture_output=True)
    config["sources"]["infoscience"]["path"] = str(snapshot)
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(config))
    monkeypatch.setenv("SNAPSHOT_REGISTRY_PATH", str(path))
    response = TestClient(app).post("/v2/snapshots/infoscience/search_publications", headers=AUTH, json={"query": "test"})
    assert response.status_code == 200, response.text
    assert set(response.json()["data"][0]["authors"]) == {"External Author", "Local Author"}

