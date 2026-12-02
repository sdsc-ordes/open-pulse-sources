"""Direct MCP lookup contracts, with no upstream network access."""

import asyncio
from types import SimpleNamespace

import pytest
from pydantic import ValidationError


def catalog():
    from open_pulse_sources.mcp_server.direct import direct_tools

    return {tool.name: tool for tool in direct_tools()}


def invoke(name, payload, **providers):
    tool = catalog()[name]
    state = SimpleNamespace(retrieval_providers=providers)
    return asyncio.run(tool.handler(tool.input_model.model_validate(payload), state))


def test_catalog_has_source_lookup_tools_only():
    assert set(catalog()) == {
        "fetch_github_repository",
        "get_github_organization_metadata",
        "query_dependencies",
        "search_ror_organizations",
        "get_orcid_record",
        "query_orcid",
        "search_infoscience_person",
        "search_infoscience_orgunit",
        "search_infoscience_publications",
        "search_organization_identity",
    }


@pytest.mark.parametrize(
    ("section", "method"),
    [
        ("metadata", "get_repository"),
        ("readme", "get_repository_readme"),
        ("releases", "get_repository_releases"),
        ("aux_files", "get_repository_aux_files"),
    ],
)
def test_repository_sections_are_bounded(section, method):
    def fetch(full_name):
        assert full_name == "owner/repo"
        return "x" * 12001

    result = invoke(
        "fetch_github_repository",
        {"full_name": "owner/repo", "section": section},
        direct_github=SimpleNamespace(**{method: fetch}),
    )
    assert result == {
        "source_url": "https://github.com/owner/repo",
        "section": section,
        "content": "x" * 12000,
        "truncated": True,
    }


@pytest.mark.parametrize(
    ("name", "payload"),
    [
        ("fetch_github_repository", {"full_name": "../repo"}),
        ("fetch_github_repository", {"full_name": "owner/repo?token=secret"}),
        ("fetch_github_repository", {"full_name": "https://github.com/a/b"}),
        ("get_github_organization_metadata", {"org_name": "https://evil.test/org"}),
        (
            "get_github_organization_metadata",
            {"org_name": "https://github.com@evil.test/org"},
        ),
        ("get_github_organization_metadata", {"org_name": "../repo"}),
        ("get_orcid_record", {"orcid_id": "../../etc/passwd"}),
        ("get_orcid_record", {"orcid_id": "0000-0002-1825-0098"}),
        ("search_ror_organizations", {"query": " "}),
        ("query_orcid", {"query": "Jane", "rows": 201}),
        ("query_dependencies", {"full_name": "a/b", "limit": 501}),
        ("search_infoscience_person", {"query": "x" * 2001}),
    ],
)
def test_invalid_inputs_rejected_before_provider_construction(name, payload):
    with pytest.raises(ValidationError):
        catalog()[name].input_model.model_validate(payload)


def test_org_normalization_and_shape():
    def fetch(login):
        assert login == "epfl"
        return {"login": login, "name": "EPFL", "repositories": [" a ", None, ""]}

    result = invoke(
        "get_github_organization_metadata",
        {"org_name": "https://github.com/epfl/repo"},
        direct_github=SimpleNamespace(get_organization=fetch),
    )
    assert result["normalized_org_name"] == "epfl"
    assert result["organization"]["html_url"] == "https://github.com/epfl"
    assert result["organization"]["repositories"] == ["a"]


def test_dependencies_filter_and_limit():
    entries = [
        {"name": "SciPy", "ecosystem": "pypi", "version": "1", "spdxId": "a"},
        {"name": "scipy-js", "ecosystem": "npm"},
        {"name": "scipy-extra", "ecosystem": "pypi"},
    ]
    result = invoke(
        "query_dependencies",
        {"full_name": "a/b", "ecosystem": " PYPI ", "name_contains": "SCI", "limit": 1},
        direct_github=SimpleNamespace(get_repository_sbom=lambda _: entries),
    )
    assert result == entries[:1]


def test_orcid_record_projection():
    result = invoke(
        "get_orcid_record",
        {"orcid_id": "0000-0002-1825-0097"},
        direct_orcid=SimpleNamespace(
            get_person_by_orcid=lambda _: {
                "orcid_id": "0000-0002-1825-0097",
                "name": "Jane",
                "extra": True,
            },
        ),
    )
    assert result == {
        "orcid_id": "0000-0002-1825-0097",
        "name": "Jane",
        "employment": [],
        "education": [],
        "affiliations": [],
    }


def test_query_orcid_rag_primary_and_pagination_live_fallback():
    calls = []

    async def search(query, **kwargs):
        calls.append((query, kwargs))
        return [
            {
                "orcid_id": "0000-0002-1825-0097",
                "given_name": "Jane",
                "display_name": "Jane Doe",
            },
        ]

    def live(query, **kwargs):
        calls.append((query, kwargs))
        return [{"orcid_id": "live"}]

    providers = {
        "direct_orcid_rag": SimpleNamespace(search=search),
        "direct_orcid": SimpleNamespace(search_persons=live),
    }
    result = invoke("query_orcid", {"query": "Jane", "rows": 2}, **providers)
    assert result[0]["given_names"] == ["Jane"]
    assert result[0]["source"] == "rag"
    assert calls == [("Jane", {"entity_type": "persons", "top_k": 25, "rerank": True})]
    assert invoke("query_orcid", {"query": "Jane", "start": 3}, **providers) == [
        {"orcid_id": "live", "source": "orcid_api"},
    ]
    assert calls[-1] == ("Jane", {"rows": 50, "start": 3})


def test_query_orcid_rag_failure_falls_back():
    async def search(*args, **kwargs):
        raise RuntimeError("secret backend URL")

    assert (
        invoke(
            "query_orcid",
            {"query": "Jane"},
            direct_orcid_rag=SimpleNamespace(search=search),
            direct_orcid=SimpleNamespace(search_persons=lambda *_a, **_k: []),
        )
        == []
    )


@pytest.mark.parametrize(
    ("name", "method", "record", "expected"),
    [
        (
            "search_ror_organizations",
            "search_organizations",
            {"id": "ror"},
            {"id": "ror"},
        ),
        (
            "search_infoscience_orgunit",
            "search_orgunit",
            {"name": "Lab"},
            {"name": "Lab"},
        ),
        (
            "search_infoscience_person",
            "search_person",
            {"name": "Jane", "private": 42},
            {
                "name": "Jane",
                "infosciencePersonIdentifier": None,
                "orcid": None,
                "affiliations": [],
                "profileUrl": None,
                "score": None,
            },
        ),
        (
            "search_infoscience_publications",
            "search_publications",
            {"title": "Paper", "private": 42},
            {
                "infosciencePublicationIdentifier": None,
                "title": "Paper",
                "authors": [],
                "publicationDate": None,
                "doi": None,
                "url": None,
                "sourceOrganization": None,
            },
        ),
    ],
)
def test_search_projection(name, method, record, expected):
    key = "direct_ror" if name == "search_ror_organizations" else "direct_infoscience"
    assert invoke(
        name,
        {"query": "example"},
        **{key: SimpleNamespace(**{method: lambda _: [record]})},
    ) == [expected]


def test_organization_identity_expansion_and_deduplication():
    ror_calls, info_calls = [], []

    def ror(query):
        ror_calls.append(query)
        return [
            {
                "id": "https://ror.org/02s376052",
                "name": "Research Centre",
                "aliases": ["RC"],
            },
        ]

    def info(query):
        info_calls.append(query)
        return [{"infoscienceOrgUnitIdentifier": "unit", "name": "Research Center"}]

    result = invoke(
        "search_organization_identity",
        {"query": "research"},
        direct_ror=SimpleNamespace(search_organizations=ror),
        direct_infoscience=SimpleNamespace(search_orgunit=info),
    )
    assert len(result["ror_candidates"]) == len(result["infoscience_candidates"]) == 1
    assert result["linked_candidates"][0]["match_reason"] == "normalized_name_match"
    assert info_calls == ["research", "Research Centre", "RC"]
    assert ror_calls == ["research", "Research Center"]


def test_live_provider_construction_is_lazy_and_resources_close(monkeypatch):
    from open_pulse_sources.mcp_server.direct import _provider
    from open_pulse_sources.service.retrieval import close_retrieval_providers

    state = SimpleNamespace()
    for name in ("github", "ror", "orcid", "infoscience"):
        provider = _provider(state, name)
        assert _provider(state, name) is provider
    assert set(state.retrieval_providers) == {
        "direct_github",
        "direct_ror",
        "direct_orcid",
        "direct_infoscience",
    }
    asyncio.run(close_retrieval_providers(state))
    assert state.retrieval_providers == {}


def test_github_provider_fixed_endpoints_and_spdx_parser(monkeypatch):
    from open_pulse_sources.mcp_server.direct_github import DirectGitHubProvider

    provider = DirectGitHubProvider()
    requests = []

    def get(path, **kwargs):
        requests.append(path)
        return {
            "sbom": {
                "packages": [
                    {"name": "root"},
                    {
                        "SPDXID": "pkg",
                        "externalRefs": [
                            {
                                "referenceType": "purl",
                                "referenceLocator": "pkg:pypi/scipy@1.15",
                            },
                        ],
                    },
                ],
            },
        }

    monkeypatch.setattr(provider, "_get", get)
    assert provider.get_repository_sbom("a/b") == [
        {"name": "scipy", "ecosystem": "pypi", "version": "1.15", "spdxId": "pkg"},
    ]
    assert requests == ["/repos/a/b/dependency-graph/sbom"]


def test_github_aux_files_never_follow_upstream_urls(monkeypatch):
    import base64

    from open_pulse_sources.mcp_server.direct_github import DirectGitHubProvider

    provider = DirectGitHubProvider()
    requests = []

    def get(path, **kwargs):
        requests.append(path)
        if path.endswith("/contents/"):
            return [
                {
                    "type": "file",
                    "name": "CITATION.cff",
                    "download_url": "http://internal/secret",
                },
                {"type": "file", "name": "../CITATION.cff"},
                {"type": "file", "name": "unrelated.txt"},
            ]
        if path.endswith("/contents/.github"):
            return []
        return {"encoding": "base64", "content": base64.b64encode(b"citation").decode()}

    monkeypatch.setattr(provider, "_get", get)
    assert provider.get_repository_aux_files("a/b") == {"CITATION.cff": "citation"}
    assert requests == [
        "/repos/a/b/contents/",
        "/repos/a/b/contents/CITATION.cff",
        "/repos/a/b/contents/.github",
    ]


def test_ror_parser_retains_identifiers_and_relationships():
    from open_pulse_sources.common.providers.ror_provider import RealRORProvider

    class Response:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {
                "items": [
                    {
                        "id": "https://ror.org/02s376052",
                        "names": [{"value": "EPFL", "types": ["ror_display"]}],
                        "links": [{"value": "https://epfl.ch", "type": "website"}],
                        "relationships": [
                            {"type": "Parent", "id": "parent", "label": "Parent"},
                        ],
                    },
                ],
            }

    def get(url, **kwargs):
        assert url == "https://api.ror.org/v2/organizations"
        assert kwargs["params"] == {"query": "EPFL"}
        return Response()

    result = RealRORProvider(session=SimpleNamespace(get=get)).search_organizations(
        "EPFL",
    )
    assert result[0]["name"] == "EPFL"
    assert result[0]["links"] == ["https://epfl.ch"]
    assert result[0]["relationships"]["parent"] == {"id": "parent", "name": "Parent"}


def test_infoscience_adapter_preserves_source_records():
    from open_pulse_sources.common.providers.infoscience_provider import (
        RealInfoscienceProvider,
    )

    async def authors(query, limit):
        assert (query, limit) == ("Jane", 10)
        return {
            "authors": [
                {
                    "uuid": "person",
                    "name": "Jane",
                    "affiliation": "EPFL",
                    "orcid": "orcid",
                },
            ],
        }

    async def publications(query, limit):
        return {
            "publications": [
                {
                    "uuid": "paper",
                    "title": "Paper",
                    "publication_date": "2026",
                    "lab": "EPFL",
                    "authors": ["Jane"],
                    "doi": "10.1234/paper",
                },
            ],
        }

    provider = RealInfoscienceProvider(
        search_authors_func=authors, search_publications_func=publications,
    )
    assert provider.search_person("Jane")[0]["affiliations"] == ["EPFL"]
    publication = provider.search_publications("Paper")[0]
    assert publication["publicationDate"] == "2026"
    assert publication["sourceOrganization"] == "EPFL"


def test_infoscience_dspace_parser_keeps_publication_url(monkeypatch):
    from open_pulse_sources.common.providers import infoscience
    from open_pulse_sources.common.providers.infoscience_provider import (
        RealInfoscienceProvider,
    )

    identifier = "6ee0c77b-a54a-4186-8888-062ddd6f4431"

    async def request(endpoint, params):
        assert endpoint == "/discover/search/objects"
        assert params == {
            "query": "Paper",
            "size": 10,
            "configuration": "researchoutputs",
        }
        return {
            "_embedded": {
                "searchResult": {
                    "page": {"totalElements": 1},
                    "_embedded": {
                        "objects": [
                            {
                                "_embedded": {
                                    "indexableObject": {
                                        "uuid": identifier,
                                        "metadata": {
                                            "dc.title": [{"value": "Paper"}],
                                            "dc.date.issued": [{"value": "2026"}],
                                            "dc.contributor.author": [
                                                {
                                                    "value": "Jane",
                                                    "authority": "person-id",
                                                },
                                            ],
                                        },
                                    },
                                },
                            },
                        ],
                    },
                },
            },
        }

    monkeypatch.setattr(infoscience, "_make_api_request", request)
    result = RealInfoscienceProvider().search_publications("Paper")[0]
    assert result["infosciencePublicationIdentifier"] == identifier
    assert (
        result["url"]
        == f"https://infoscience.epfl.ch/entities/publication/{identifier}"
    )
    assert result["authors"] == ["Jane"]
    assert result["author_authorities"] == ["person-id"]


@pytest.mark.parametrize("status", [302, 429, 500])
def test_github_http_errors_do_not_follow_redirects_or_expose_upstream_body(status):
    from open_pulse_sources.mcp_server.direct_github import DirectGitHubProvider

    class Response:
        status_code = status

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def get(url, **kwargs):
        assert url == "https://api.github.com/repos/a/b"
        assert kwargs["allow_redirects"] is False
        assert kwargs["stream"] is True
        return Response()

    provider = DirectGitHubProvider()
    provider.close()
    provider._session = SimpleNamespace(get=get)  # noqa: SLF001
    with pytest.raises(RuntimeError, match=r"^GitHub source lookup failed$"):
        provider.get_repository("a/b")


def test_github_http_response_size_is_bounded():
    from open_pulse_sources.mcp_server.direct_github import DirectGitHubProvider

    class Response:
        status_code = 200
        closed = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.closed = True

        def iter_content(self, chunk_size):
            yield b"x" * 4_000_001

    response = Response()
    provider = DirectGitHubProvider()
    provider.close()
    provider._session = SimpleNamespace(get=lambda *_a, **_k: response)  # noqa: SLF001
    with pytest.raises(ValueError, match="size limit"):
        provider.get_repository("a/b")
    assert response.closed


def test_github_org_error_is_sanitized():
    def fetch(_login):
        raise RuntimeError("https://internal.test/?token=secret")

    result = invoke("get_github_organization_metadata", {"org_name": "epfl"},
                    direct_github=SimpleNamespace(get_organization=fetch))
    assert result["error"] == "source_lookup_failed"
    assert "secret" not in str(result)


@pytest.mark.parametrize("method", ["search_person", "search_orgunit", "search_publications"])
@pytest.mark.parametrize("failure", ["http", "timeout", "invalid_json", "non_object"])
def test_infoscience_transport_failures_are_errors_not_empty_results(monkeypatch, method, failure):
    import httpx

    from open_pulse_sources.common.providers import infoscience
    from open_pulse_sources.common.providers.infoscience_provider import (
        RealInfoscienceProvider,
    )

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, url, **kwargs):
            request = httpx.Request("GET", url + "?token=secret")
            if failure == "timeout":
                raise httpx.ReadTimeout("private backend secret", request=request)
            if failure == "http":
                return httpx.Response(503, request=request, text="private backend secret")
            if failure == "invalid_json":
                return httpx.Response(200, request=request, text="not JSON secret")
            return httpx.Response(200, request=request, json=["unexpected response"])

    monkeypatch.setattr(infoscience.httpx, "AsyncClient", lambda **_kwargs: Client())
    with pytest.raises(RuntimeError, match="Infoscience source lookup failed") as error:
        getattr(RealInfoscienceProvider(), method)("example")
    assert "secret" not in str(error.value)


@pytest.mark.parametrize("method", ["search_person", "search_orgunit", "search_publications"])
def test_infoscience_successful_empty_response_stays_empty(monkeypatch, method):
    import httpx

    from open_pulse_sources.common.providers import infoscience
    from open_pulse_sources.common.providers.infoscience_provider import (
        RealInfoscienceProvider,
    )

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, url, **kwargs):
            return httpx.Response(200, request=httpx.Request("GET", url), json={
                "_embedded": {"searchResult": {"page": {"totalElements": 0},
                                               "_embedded": {"objects": []}}},
            })

    monkeypatch.setattr(infoscience.httpx, "AsyncClient", lambda **_kwargs: Client())
    assert getattr(RealInfoscienceProvider(), method)("example") == []


@pytest.mark.parametrize(("source", "tool_name", "arguments"), [
    ("ror", "search_ror_organizations", {"query": "EPFL"}),
    ("orcid", "query_orcid", {"query": "Jane", "start": 1}),
])
def test_concurrent_direct_first_calls_create_one_closeable_session(monkeypatch, source, tool_name, arguments):
    import threading
    import time

    import requests

    from open_pulse_sources.service.retrieval import close_retrieval_providers

    constructed, closed, threads = [], [], []
    main_thread = threading.get_ident()

    class Session:
        def __init__(self):
            constructed.append(self)
            threads.append(threading.get_ident())
            if threading.get_ident() != main_thread:
                # Expose simultaneous lazy construction on the old worker path.
                time.sleep(0.05)

        def get(self, url, **kwargs):
            response = requests.Response()
            response.status_code = 200
            response._content = b'{"items": [], "expanded-result": []}'  # noqa: SLF001
            return response

        def close(self):
            closed.append(self)

    monkeypatch.setattr(requests, "Session", Session)

    async def run():
        state = SimpleNamespace()
        tool = catalog()[tool_name]
        payload = tool.input_model.model_validate(arguments)
        assert await asyncio.gather(tool.handler(payload, state), tool.handler(payload, state)) == [[], []]
        assert set(state.retrieval_providers) == {f"direct_{source}"}
        await close_retrieval_providers(state)

    asyncio.run(run())
    assert len(constructed) == 1
    assert threads == [main_thread]
    assert closed == constructed


@pytest.mark.parametrize(("source", "tool_name", "arguments"), [
    ("ror", "search_ror_organizations", {"query": "EPFL"}),
    ("orcid", "query_orcid", {"query": "Jane", "start": 1}),
    ("orcid", "get_orcid_record", {"orcid_id": "0000-0002-1825-0097"}),
])
@pytest.mark.parametrize("failure", ["http", "timeout"])
def test_ror_orcid_transport_failures_reach_sanitized_mcp_errors(source, tool_name, arguments, failure):
    import requests
    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    from open_pulse_sources.common.providers.orcid_provider import RealORCIDProvider
    from open_pulse_sources.common.providers.ror_provider import RealRORProvider
    from open_pulse_sources.mcp_server.server import create_mcp

    class Session:
        def get(self, url, **kwargs):
            if failure == "timeout":
                raise requests.Timeout("private backend secret")
            response = requests.Response()
            response.url = url + "?token=secret"
            response.status_code = 503
            return response

    provider_type = RealRORProvider if source == "ror" else RealORCIDProvider

    async def run():
        state = SimpleNamespace(retrieval_providers={f"direct_{source}": provider_type(session=Session())})
        async with Client(create_mcp(state)) as client:
            with pytest.raises(ToolError) as error:
                await client.call_tool(tool_name, arguments)
            assert "Source lookup unavailable" in str(error.value)
            assert "secret" not in str(error.value)
            assert "private backend" not in str(error.value)

    asyncio.run(run())
