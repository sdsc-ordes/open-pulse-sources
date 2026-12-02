"""Single-target ensure-indexed jobs on the existing index job infrastructure."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from open_pulse_sources.service.api_models import IndexIngestJobStatus
from open_pulse_sources.service.indices._embed_step import (
    _maybe_checkpoint,
    _maybe_snapshot,
    run_embed_step,
)
from open_pulse_sources.service.indices._ingest_pool import run_in_ingest_pool
from open_pulse_sources.service.indices._writer_lock import writer_lock


def _backend(index: str):
    # This is an explicit server-owned operation table, never a callable from a request.
    if index == "github_repos":
        from open_pulse_sources.index.github_repos.embed.pipeline import embed_repos
        from open_pulse_sources.service.indices.github_repos import (
            _ingest_one_repo,
            get_or_create_github_repos_resources,
        )
        return get_or_create_github_repos_resources, _ingest_one_repo, "fetch_repo", embed_repos
    if index == "github_users":
        from open_pulse_sources.index.github_users.embed.pipeline import embed_users
        from open_pulse_sources.service.indices.github_users import (
            _ingest_one_user,
            get_or_create_github_users_resources,
        )
        return get_or_create_github_users_resources, _ingest_one_user, "fetch_user", embed_users
    if index == "github_organizations":
        from open_pulse_sources.index.github_organizations.embed.pipeline import (
            embed_organizations,
        )
        from open_pulse_sources.service.indices.github_organizations import (
            _ingest_one_org,
            get_or_create_github_orgs_resources,
        )
        return get_or_create_github_orgs_resources, _ingest_one_org, "fetch_organization", embed_organizations
    raise ValueError("Unsupported ensure-indexed target")


async def run_ensure_indexed(*, payload: Any, app_state: Any, job_store: Any, job_id: str) -> None:
    job = job_store.get(job_id)
    if job is None:
        return
    try:
        async with writer_lock(app_state, payload.index):
            job.status = IndexIngestJobStatus.RUNNING
            job.started_at = datetime.now(timezone.utc)
            job_store.set(job)
            resource_factory, ingest, fetch_name, embed = _backend(payload.index)
            resources = await run_in_ingest_pool(resource_factory, app_state)
            if resources is None:
                raise RuntimeError("Index resources unavailable; check service configuration")  # noqa: TRY301 — fails the job below
            config, store, client = resources
            present = await run_in_ingest_pool(getattr(store, fetch_name), payload.target)
            if payload.skip_existing and present is not None:
                item = {"target": payload.target, "outcome": "skipped_already_indexed"}
            else:
                item = await run_in_ingest_pool(
                    ingest, payload.target, config=config, store=store, client=client,
                )
            outcome = item["outcome"]
            embed_result: dict[str, Any] = {"enabled": payload.embed, "ran": False}
            if outcome.startswith("ingested"):
                if payload.embed:
                    embed_result = await run_embed_step(
                        provider=payload.index, job_id=job_id,
                        embed_call=lambda: embed(config=config, store=store),
                        checkpoint_store=store,
                    )
                    embed_result.update(enabled=True, ran=True)
                else:
                    embed_result["checkpoint"] = await _maybe_checkpoint(
                        provider=payload.index, job_id=job_id, store=store,
                    )
                    embed_result["snapshot"] = await _maybe_snapshot(
                        provider=payload.index, job_id=job_id, store=store,
                    )
            job.summary = {"requested": 1, "items": [item], "embed": embed_result}
            job.status = (
                IndexIngestJobStatus.FAILED if outcome == "failed"
                else IndexIngestJobStatus.COMPLETED
            )
            if outcome == "failed":
                job.error = "Source ingestion failed; inspect service logs"
            job.completed_at = datetime.now(timezone.utc)
            job_store.set(job)
    except Exception:
        job.status = IndexIngestJobStatus.FAILED
        job.completed_at = datetime.now(timezone.utc)
        job.error = "Ensure-indexed failed; inspect source service configuration and logs"
        job_store.set(job)
