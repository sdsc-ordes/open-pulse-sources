"""Unit tests verifying verbatim upstream wire JSON preservation in `raw` columns."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, get_args

import duckdb
import httpx
from huggingface_hub import hf_api as _hf_api

if TYPE_CHECKING:
    import pytest

from open_pulse_sources.common.cache import ProviderCache
from open_pulse_sources.common.providers.orcid_provider import RealORCIDProvider
from open_pulse_sources.index._huggingface_base.client import (
    HFClient,
    build_expand_properties,
    extract_raw_wire,
)
from open_pulse_sources.index.huggingface_datasets.ingest.datasets import (
    _DATASET_EXPAND,
    ingest_single_dataset,
)
from open_pulse_sources.index.huggingface_datasets.storage.duckdb_store import (
    HuggingFaceDatasetsStore,
)
from open_pulse_sources.index.huggingface_models.ingest.models import (
    _MODEL_EXPAND,
    ingest_single_model,
)
from open_pulse_sources.index.huggingface_models.storage.duckdb_store import (
    HuggingFaceModelsStore,
)
from open_pulse_sources.index.huggingface_organizations.ingest.organizations import (
    ingest_single_organization,
)
from open_pulse_sources.index.huggingface_organizations.storage.duckdb_store import (
    HuggingFaceOrganizationsStore,
)
from open_pulse_sources.index.huggingface_spaces.ingest.spaces import (
    _SPACE_EXPAND,
    ingest_single_space,
)
from open_pulse_sources.index.huggingface_spaces.storage.duckdb_store import (
    HuggingFaceSpacesStore,
)
from open_pulse_sources.index.huggingface_users.ingest.users import ingest_single_user
from open_pulse_sources.index.huggingface_users.storage.duckdb_store import (
    HuggingFaceUsersStore,
)
from open_pulse_sources.index.openalex.ingest import openalex_client
from open_pulse_sources.index.orcid.ingest.orcid_client import OrcidIndexClient
from open_pulse_sources.index.orcid.ingest.persons import ingest_single_orcid
from open_pulse_sources.index.orcid.storage.duckdb_store import OrcidStore
from open_pulse_sources.index.renkulab.storage.duckdb_store import RenkulabStore
from open_pulse_sources.index.ror.storage.duckdb_store import (
    RorStore,
    extract_record_columns,
)
from open_pulse_sources.index.swissubase.ingest.scope import Scope as SwissubaseScope
from open_pulse_sources.index.swissubase.ingest.studies import (
    ingest_single_study,
    persist_study,
    project_study,
)
from open_pulse_sources.index.swissubase.storage.duckdb_store import SwissubaseStore
from open_pulse_sources.index.zenodo_records.ingest.records import persist_record
from open_pulse_sources.index.zenodo_records.storage.duckdb_store import (
    ZenodoRecordsStore,
)

# ---------------------------------------------------------------------------
# 1. Hugging Face: full expand[] + verbatim _raw_wire preservation
# ---------------------------------------------------------------------------


def test_huggingface_expand_tuples_cover_full_supported_wire_properties() -> None:
    model_supported = set(get_args(_hf_api.ExpandModelProperty_T))
    dataset_supported = set(get_args(_hf_api.ExpandDatasetProperty_T))
    space_supported = set(get_args(_hf_api.ExpandSpaceProperty_T))

    assert set(_MODEL_EXPAND) <= model_supported
    assert {
        "siblings",
        "baseModels",
        "config",
        "safetensors",
        "gguf",
        "transformersInfo",
        "spaces",
        "disabled",
        "private",
        "trendingScore",
        "usedStorage",
        "resourceGroup",
    } <= set(_MODEL_EXPAND)

    assert set(_DATASET_EXPAND) <= dataset_supported
    assert {
        "siblings",
        "disabled",
        "private",
        "trendingScore",
        "usedStorage",
        "resourceGroup",
        "citation",
        "paperswithcode_id",
    } <= set(_DATASET_EXPAND)

    assert set(_SPACE_EXPAND) <= space_supported
    assert {
        "siblings",
        "models",
        "datasets",
        "disabled",
        "private",
        "subdomain",
        "trendingScore",
        "usedStorage",
        "resourceGroup",
    } <= set(_SPACE_EXPAND)

    # Filtering drops unsupported keys cleanly when an older literal union is supplied.
    from typing import Literal

    filtered = build_expand_properties(
        ("sha", "futureUnsupportedKey", "likes"),
        Literal["sha", "likes", "tags"],
    )
    assert filtered == ("sha", "likes", "tags")


def test_hf_client_preserves_unmutated_wire_json_across_all_five_entities(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import open_pulse_sources.index._huggingface_base.client as hf_client_mod

    model_wire = {
        "id": "epfl/llm",
        "author": "epfl",
        "sha": "deadbeef",
        "pipeline_tag": "text-generation",
        "library_name": "transformers",
        "downloads": 120,
        "downloadsAllTime": 900,
        "likes": 15,
        "private": False,
        "disabled": False,
        "tags": ["arxiv:2401.00001"],
        "cardData": {"license": "apache-2.0", "base_model": "meta-llama/Llama-3-8B"},
        "siblings": [{"rfilename": "model.safetensors"}],
        "safetensors": {"parameters": {"BF16": 8_000_000_000}, "total": 8_000_000_000},
        "customUpstreamWireKey": {"nested": [1, 2, 3]},
    }
    dataset_wire = {
        "id": "epfl/bench",
        "author": "epfl",
        "sha": "cafebabe",
        "downloads": 55,
        "likes": 4,
        "tags": ["language:en"],
        "cardData": {"license": "cc-by-4.0"},
        "siblings": [{"rfilename": "data/train.parquet"}],
        "usedStorage": 4096,
    }
    space_wire = {
        "id": "epfl/demo",
        "author": "epfl",
        "sha": "feedface",
        "sdk": "gradio",
        "likes": 9,
        "subdomain": "epfl-demo",
        "models": ["epfl/llm"],
        "datasets": ["epfl/bench"],
        "runtime": {"stage": "RUNNING", "hardware": {"current": "cpu-basic"}},
    }
    org_wire = {
        "avatarUrl": "https://hf.co/epfl.png",
        "fullname": "EPFL",
        "name": "epfl",
        "details": "Swiss Federal Institute of Technology Lausanne",
        "isVerified": True,
        "numModels": 12,
        "numDatasets": 5,
        "numSpaces": 3,
        "numUsers": 42,
        "numFollowers": 500,
    }
    user_wire = {
        "avatarUrl": "https://hf.co/alice.png",
        "fullname": "Alice Researcher",
        "user": "alice",
        "details": "ML Scientist",
        "isPro": False,
        "numModels": 2,
        "numDatasets": 1,
        "numSpaces": 1,
        "numDiscussions": 4,
        "numPapers": 3,
        "numUpvotes": 10,
        "numLikes": 7,
        "numFollowers": 88,
        "numFollowing": 12,
    }

    class _FakeSession:
        def get(self, url: str, **kwargs: Any) -> httpx.Response:
            del kwargs
            req = httpx.Request("GET", url)
            if url.endswith("/api/models/epfl/llm"):
                return httpx.Response(200, json=model_wire, request=req)
            if url.endswith("/api/datasets/epfl/bench"):
                return httpx.Response(200, json=dataset_wire, request=req)
            if url.endswith("/api/spaces/epfl/demo"):
                return httpx.Response(200, json=space_wire, request=req)
            if url.endswith("/api/organizations/epfl/overview"):
                return httpx.Response(200, json=org_wire, request=req)
            if url.endswith("/api/organizations/alice/overview"):
                return httpx.Response(404, json={"error": "Not found"}, request=req)
            if url.endswith("/api/users/alice/overview"):
                return httpx.Response(200, json=user_wire, request=req)
            raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr(hf_client_mod, "get_session", _FakeSession)
    cfg = SimpleNamespace(
        huggingface=SimpleNamespace(api_base="https://huggingface.co", token=None),
    )
    client = HFClient(cfg)

    models_store = HuggingFaceModelsStore.open(tmp_path / "hf_models.duckdb")
    datasets_store = HuggingFaceDatasetsStore.open(tmp_path / "hf_datasets.duckdb")
    spaces_store = HuggingFaceSpacesStore.open(tmp_path / "hf_spaces.duckdb")
    orgs_store = HuggingFaceOrganizationsStore.open(tmp_path / "hf_orgs.duckdb")
    users_store = HuggingFaceUsersStore.open(tmp_path / "hf_users.duckdb")
    try:
        assert ingest_single_model(
            config=cfg, store=models_store, client=client, repo_id="epfl/llm",
        ) == "ingested"
        stored_model = models_store.fetch_model("https://huggingface.co/epfl/llm")
        assert stored_model is not None
        assert json.loads(stored_model["raw"]) == model_wire

        assert ingest_single_dataset(
            config=cfg, store=datasets_store, client=client, repo_id="epfl/bench",
        ) == "ingested"
        stored_ds = datasets_store.fetch_dataset("https://huggingface.co/datasets/epfl/bench")
        assert stored_ds is not None
        assert json.loads(stored_ds["raw"]) == dataset_wire

        assert ingest_single_space(
            config=cfg, store=spaces_store, client=client, repo_id="epfl/demo",
        ) == "ingested"
        stored_space = spaces_store.fetch_space("https://huggingface.co/spaces/epfl/demo")
        assert stored_space is not None
        assert json.loads(stored_space["raw"]) == space_wire

        assert ingest_single_organization(
            config=cfg, store=orgs_store, client=client, slug="epfl",
        ) == "ingested"
        stored_org = orgs_store.fetch_organization("epfl")
        assert stored_org is not None
        assert json.loads(stored_org["raw"]) == org_wire

        assert ingest_single_user(
            config=cfg, store=users_store, client=client, slug="alice",
        ) == "ingested"
        stored_user = users_store.fetch_user("alice")
        assert stored_user is not None
        assert json.loads(stored_user["raw"]) == user_wire
    finally:
        models_store.close()
        datasets_store.close()
        spaces_store.close()
        orgs_store.close()
        users_store.close()


def test_extract_raw_wire_serialises_simple_namespace_cleanly() -> None:
    ns = SimpleNamespace(
        author="org",
        sha="123",
        tags=("a", "b"),
        _private_internal="hidden",
    )
    raw = extract_raw_wire(ns, fallback={"repo_id": "org/m"})
    assert raw == {
        "repo_id": "org/m",
        "author": "org",
        "sha": "123",
        "tags": ["a", "b"],
    }


# ---------------------------------------------------------------------------
# 2. OpenAlex: iter_* default to unprojected wire payloads
# ---------------------------------------------------------------------------


def test_openalex_iterators_omit_select_projection_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, list[str] | None]] = []

    class _FakeQuery:
        def __init__(self, entity: str) -> None:
            self.entity = entity
            self.selected: list[str] | None = None

        def filter(self, **_kwargs: Any) -> _FakeQuery:
            return self

        def search(self, _term: str) -> _FakeQuery:
            return self

        def select(self, fields: str) -> _FakeQuery:
            self.selected = fields.split(",")
            return self

        def paginate(self, **_kwargs: Any) -> list[list[dict[str, Any]]]:
            calls.append((self.entity, self.selected))
            return [[{"id": f"https://openalex.org/{self.entity[0]}1", "full_wire": True}]]

    monkeypatch.setattr(openalex_client, "_ensure_configured", lambda _cfg: None)
    for cls_name in ("Works", "Authors", "Institutions", "Sources", "Topics", "Concepts"):
        monkeypatch.setattr(
            openalex_client,
            cls_name,
            lambda name=cls_name: _FakeQuery(name),
        )

    cfg = SimpleNamespace(openalex=SimpleNamespace(per_page=25))
    assert next(openalex_client.iter_works(config=cfg, filters={"is_oa": True}))["full_wire"] is True
    assert next(openalex_client.iter_authors(config=cfg, filters={"ror": "x"}))["full_wire"] is True
    assert next(openalex_client.iter_institutions(config=cfg, filters={"country_code": "CH"}))["full_wire"] is True
    assert next(openalex_client.iter_sources(config=cfg, filters={"is_oa": True}))["full_wire"] is True
    assert next(openalex_client.iter_topics(config=cfg))["full_wire"] is True
    assert next(openalex_client.iter_concepts(config=cfg))["full_wire"] is True
    assert all(selected is None for _, selected in calls)

    # Explicit select_fields remains opt-in.
    calls.clear()
    list(
        openalex_client.iter_works(
            config=cfg,
            filters={"is_oa": True},
            select_fields=("id", "doi"),
        ),
    )
    assert calls == [("Works", ["id", "doi"])]


# ---------------------------------------------------------------------------
# 3. ORCID: get_raw_record persistence & fallback
# ---------------------------------------------------------------------------


def test_orcid_get_raw_record_persists_verbatim_v3_json_and_falls_back(
    tmp_path: Path,
) -> None:
    orcid = "0000-0002-1825-0097"
    verbatim_wire = {
        "orcid-identifier": {
            "uri": f"https://orcid.org/{orcid}",
            "path": orcid,
            "host": "orcid.org",
        },
        "person": {
            "name": {
                "given-names": {"value": "Josiah"},
                "family-name": {"value": "Carberry"},
            },
        },
        "activities-summary": {"employments": {"affiliation-group": []}},
    }

    class _FakeSession:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def get(self, url: str, **_kwargs: Any) -> Any:
            self.calls.append(url)
            return SimpleNamespace(
                status_code=200,
                raise_for_status=lambda: None,
                json=lambda: verbatim_wire,
            )

    cache = ProviderCache(str(tmp_path / "orcid_cache.db"))
    session = _FakeSession()
    real_provider = RealORCIDProvider(session=session, cache=cache)  # type: ignore[arg-type]
    client = OrcidIndexClient(provider=real_provider)
    assert client.get_raw_record(orcid) == verbatim_wire
    assert client.get_raw_record(orcid) == verbatim_wire
    assert session.calls == [f"https://pub.orcid.org/v3.0/{orcid}/record"]

    class _ProviderWithRaw:
        def get_person_by_orcid(self, oid: str) -> dict[str, Any]:
            return {
                "orcid_id": oid,
                "name": "Josiah Carberry",
                "employment": [
                    {
                        "organization": "EPFL",
                        "department": None,
                        "role": "Professor",
                        "start_date": "2020-01-01",
                        "end_date": None,
                    },
                ],
                "education": [],
                "affiliations": ["EPFL"],
            }

        def get_raw_record(self, _oid: str) -> dict[str, Any]:
            return verbatim_wire

    class _LegacyFakeProvider:
        def get_person_by_orcid(self, oid: str) -> dict[str, Any]:
            return {
                "orcid_id": oid,
                "name": "Legacy Researcher",
                "employment": [],
                "education": [],
                "affiliations": [],
            }

    from open_pulse_sources.index.orcid.config import load_config

    orcid_cfg = load_config()
    store = OrcidStore.open(tmp_path / "orcid.duckdb")
    try:
        outcome = ingest_single_orcid(
            config=orcid_cfg,
            store=store,
            orcid_id=orcid,
            scope="switzerland",
            provider=_ProviderWithRaw(),
        )
        assert outcome == "in_scope"
        raw_col = store.connect().execute(
            "SELECT raw FROM persons WHERE orcid_id = ?",
            [f"https://orcid.org/{orcid}"],
        ).fetchone()[0]
        assert json.loads(raw_col) == verbatim_wire

        other_orcid = "0000-0001-5109-3700"
        outcome2 = ingest_single_orcid(
            config=orcid_cfg,
            store=store,
            orcid_id=other_orcid,
            scope="switzerland",
            provider=_LegacyFakeProvider(),
        )
        assert outcome2 in {"in_scope", "out_of_scope"}
        fallback_col = store.connect().execute(
            "SELECT raw FROM persons WHERE orcid_id = ?",
            [f"https://orcid.org/{other_orcid}"],
        ).fetchone()[0]
        assert json.loads(fallback_col)["name"] == "Legacy Researcher"
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 4. Zenodo: creators.raw preserves verbatim metadata.creators[i]
# ---------------------------------------------------------------------------


def test_zenodo_persist_record_preserves_verbatim_creator_raw(tmp_path: Path) -> None:
    store = ZenodoRecordsStore.open(tmp_path / "zenodo_records.duckdb")
    upstream_creator = {
        "name": "Carberry, Josiah",
        "affiliation": "EPFL",
        "orcid": "0000-0002-1825-0097",
        "gnd": "170118215",
        "type": "ProjectLeader",
    }
    record_payload = {
        "id": 123456,
        "doi": "10.5281/zenodo.123456",
        "metadata": {
            "title": "Test Deposit",
            "publication_date": "2025-05-01",
            "creators": [upstream_creator],
        },
    }
    try:
        rid = persist_record(store, record_payload)
        assert rid == "https://zenodo.org/records/123456"
        row = store.connect().execute(
            "SELECT creator_key, orcid, raw FROM creators",
        ).fetchone()
        assert row is not None
        assert row[0] == "https://orcid.org/0000-0002-1825-0097"
        assert row[1] == "https://orcid.org/0000-0002-1825-0097"
        assert json.loads(row[2]) == upstream_creator
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 5. RenkuLab: member discovery does not clobber users.raw
# ---------------------------------------------------------------------------


def test_renkulab_member_discovery_never_clobbers_user_profile_raw(
    tmp_path: Path,
) -> None:
    store = RenkulabStore.open(tmp_path / "renkulab.duckdb")
    profile_wire = {
        "type": "User",
        "id": "u-1",
        "namespace": "alice",
        "firstName": "Alice",
        "lastName": "Smith",
        "email": "alice@epfl.ch",
    }
    member_wire = {
        "id": "u-1",
        "role": "owner",
    }
    try:
        # Case 1: full user profile ingested first, then member discovery runs.
        store.upsert_user(
            {
                "user_id": "https://renkulab.io/users/u-1",
                "slug": "alice",
                "path": "alice",
                "first_name": "Alice",
                "last_name": "Smith",
            },
            raw=profile_wire,
        )
        store.ensure_user_from_member(
            {
                "user_id": "https://renkulab.io/users/u-1",
                "slug": None,
                "path": None,
                "first_name": None,
                "last_name": None,
            },
            raw=member_wire,
        )
        fetched = store.fetch_entity("users", "https://renkulab.io/users/u-1")
        assert fetched is not None
        assert fetched["slug"] == "alice"
        assert fetched["first_name"] == "Alice"
        assert json.loads(fetched["raw"]) == profile_wire

        # Case 2: member stub inserted first, then upgraded by full user profile.
        store.ensure_user_from_member(
            {"user_id": "https://renkulab.io/users/u-2", "slug": "bob"},
            raw={"id": "u-2", "role": "viewer"},
        )
        bob_stub = store.fetch_entity("users", "https://renkulab.io/users/u-2")
        assert bob_stub is not None
        assert json.loads(bob_stub["raw"]) == {"id": "u-2", "role": "viewer"}

        full_bob = {"type": "User", "id": "u-2", "namespace": "bob", "firstName": "Bob"}
        store.upsert_user(
            {"user_id": "https://renkulab.io/users/u-2", "slug": "bob", "first_name": "Bob"},
            raw=full_bob,
        )
        bob_upgraded = store.fetch_entity("users", "https://renkulab.io/users/u-2")
        assert bob_upgraded is not None
        assert json.loads(bob_upgraded["raw"]) == full_bob
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 6. SWISSUbase: raw_main + combined studies.raw + legacy migration
# ---------------------------------------------------------------------------


def test_swissubase_persists_raw_main_and_combined_studies_raw_and_migrates_legacy(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "swissubase.duckdb"
    # Simulate a pre-migration studies table without `raw_main` or `raw`.
    legacy_conn = duckdb.connect(str(db_path))
    legacy_conn.execute(
        "CREATE TABLE studies ("
        "  study_id TEXT PRIMARY KEY, ref TEXT, title TEXT, description TEXT,"
        "  description_language TEXT, start_date DATE, end_date DATE,"
        "  progress TEXT, main_discipline TEXT, sub_discipline TEXT,"
        "  version TEXT, data_availability TEXT, dataset_count INTEGER,"
        "  affiliation_match BOOLEAN NOT NULL DEFAULT FALSE,"
        "  source_url TEXT NOT NULL, raw_overview JSON, raw_dynamic_blocks JSON,"
        "  ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"
        ")",
    )
    legacy_conn.close()

    store = SwissubaseStore.open(db_path)
    overview = {
        "referenceNumber": 2048,
        "institutions": [{"fullName": "EPFL"}],
        "persons": [{"personId": 7, "firstName": "Ada", "lastName": "Lovelace", "isPI": True}],
    }
    main = {
        "title": {"en": "Swiss Cohort Study"},
        "abstract": {"en": "Full study abstract."},
        "metadataLanguageCode": "en",
        "statusCode": "PUBLISHED",
    }
    dynamic_blocks = [{"blockType": "DATASETS", "items": [{"id": 1}]}]

    cfg = SimpleNamespace(
        catalogue=SimpleNamespace(
            language="en",
            base_url="https://www.swissubase.ch",
        ),
    )
    scope = SwissubaseScope(name="test", patterns=("epfl",))

    class _FakeSwissClient:
        def fetch_study_overview(self, _sid: str) -> dict[str, Any]:
            return overview

        def fetch_study_main(self, _sid: str) -> dict[str, Any]:
            return main

        def fetch_study_dynamic_blocks(self, _sid: str) -> list[dict[str, Any]]:
            return dynamic_blocks

    try:
        outcome = ingest_single_study(
            config=cfg,  # type: ignore[arg-type]
            client=_FakeSwissClient(),  # type: ignore[arg-type]
            store=store,
            scope=scope,
            study_id="9901",
        )
        assert outcome == "persisted"
        fetched = store.fetch_study("9901")
        assert fetched is not None
        assert json.loads(fetched["raw_overview"]) == overview
        assert json.loads(fetched["raw_main"]) == main
        assert json.loads(fetched["raw_dynamic_blocks"]) == dynamic_blocks
        assert json.loads(fetched["raw"]) == {
            "overview": overview,
            "main": main,
            "dynamic_blocks": dynamic_blocks,
        }

        # Direct persist_study without `main` argument stays backwards-compatible.
        row2 = project_study(
            config=cfg,  # type: ignore[arg-type]
            scope=scope,
            item={"studyVersionId": 9902},
            overview=overview,
            main=None,
        )
        assert row2 is not None
        persist_study(store=store, study_row=row2, overview=overview, dynamic_blocks=None)
        fetched2 = store.fetch_study("9902")
        assert fetched2 is not None
        assert json.loads(fetched2["raw"]) == {
            "overview": overview,
            "main": None,
            "dynamic_blocks": None,
        }
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 7. ROR: records.raw added, backfilled from record, and populated on writes
# ---------------------------------------------------------------------------


def test_ror_records_raw_backfills_legacy_db_and_populates_on_writes(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "ror.duckdb"
    legacy_record = {
        "id": "https://ror.org/02s376052",
        "names": [{"value": "EPFL", "types": ["ror_display"]}],
        "status": "active",
    }
    legacy_conn = duckdb.connect(str(db_path))
    legacy_conn.execute(
        "CREATE TABLE records ("
        "  ror_id TEXT PRIMARY KEY, ror_id_short TEXT UNIQUE, name TEXT,"
        "  search_blob TEXT, status TEXT, country_code TEXT, country_name TEXT,"
        "  city TEXT, region TEXT, established INTEGER, website TEXT,"
        "  types_json JSON, domains_json JSON, names_json JSON,"
        "  aliases_json JSON, acronyms_json JSON, external_ids_json JSON,"
        "  relationships_json JSON, record JSON, ror_release_version TEXT,"
        "  ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"
        ")",
    )
    legacy_conn.execute(
        "INSERT INTO records (ror_id, ror_id_short, name, record) VALUES (?, ?, ?, ?)",
        [
            "https://ror.org/02s376052",
            "02s376052",
            "EPFL",
            json.dumps(legacy_record),
        ],
    )
    legacy_conn.close()

    store = RorStore.open(db_path)
    try:
        # Legacy row backfilled during bootstrap().
        migrated = store.fetch_record("02s376052")
        assert migrated is not None
        assert migrated["record"] == legacy_record
        assert migrated["raw"] == legacy_record

        # Fresh upsert_record populates both `record` and `raw`.
        ethz = {
            "id": "https://ror.org/05a28rw58",
            "names": [{"value": "ETH Zurich", "types": ["ror_display"]}],
            "status": "active",
        }
        store.upsert_record(extract_record_columns(ethz))
        fetched_ethz = store.fetch_record("05a28rw58")
        assert fetched_ethz is not None
        assert fetched_ethz["record"] == ethz
        assert fetched_ethz["raw"] == ethz

        # bulk_replace_records via CSV COPY also populates `raw` alongside `record`.
        store.bulk_replace_records([extract_record_columns(ethz)])
        replaced = store.fetch_record("05a28rw58")
        assert replaced is not None
        assert replaced["raw"] == ethz
    finally:
        store.close()
