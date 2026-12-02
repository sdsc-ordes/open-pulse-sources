"""Blocking backend preflights must not monopolize the async service thread."""

import asyncio
import importlib
import threading
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize(("module", "class_name", "rcp"), [
    ("github", "GitHubRagProvider", False),
    ("epfl_graph", "EpflGraphRagProvider", False),
    ("swissubase", "SwissubaseRagProvider", False),
    ("zenodo", "ZenodoRagProvider", False),
    ("ror", "RorRagProvider", True),
    ("snsf", "SnsfRagProvider", True),
    ("openalex", "OpenAlexRagProvider", False),
    ("huggingface", "HuggingFaceRagProvider", False),
    ("orcid", "OrcidRagProvider", False),
    ("oamonitor", "OamonitorRagProvider", False),
    ("renkulab", "RenkulabRagProvider", False),
])
def test_collection_check_runs_outside_event_loop(module, class_name, rcp):
    threads = []

    def exists(collection):
        threads.append(threading.get_ident())
        return False

    async def embed(inputs):
        return [[0.1]]

    store = SimpleNamespace(client=SimpleNamespace(collection_exists=exists), collection_name=lambda scope: scope, collection=lambda scope: scope)
    provider_class = getattr(importlib.import_module(f"open_pulse_sources.retrieval.{module}_rag"), class_name)
    provider = provider_class(store=store, **({"rcp": None} if rcp else {"embedder": SimpleNamespace(embed_all=embed)}))

    async def run():
        loop_thread = threading.get_ident()
        assert await provider.search("test") == []
        assert threads
        assert all(thread != loop_thread for thread in threads)

    asyncio.run(run())
