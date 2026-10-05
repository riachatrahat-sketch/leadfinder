"""Composition root — the only place that picks concrete implementations."""
from __future__ import annotations

from dataclasses import dataclass

from leadfinder.core.config import ConfigError, Settings
from leadfinder.core.http import RateLimitedSession, RateLimiter, build_session
from leadfinder.db.database import Database, PsycopgDatabase
from leadfinder.engagement.service import EngagementService
from leadfinder.jobs.handlers import HandlerContext, build_handlers
from leadfinder.jobs.worker import Worker
from leadfinder.pipeline import LeadPipeline
from leadfinder.pipeline.dedupe import Deduplicator
from leadfinder.pipeline.email_find import EmailFinder, EmailFinderProvider, HunterProvider, WebsiteCrawlerProvider
from leadfinder.pipeline.email_verify import (
    BasicVerifier,
    DnsOverHttpsResolver,
    EmailVerifier,
    EmailVerifierProvider,
    ZeroBounceVerifier,
)
from leadfinder.pipeline.normalize import Normalizer
from leadfinder.pipeline.store import LeadStore
from leadfinder.scoring.service import ScoringService
from leadfinder.sources import build_registry
from leadfinder.sources.registry import SourceRegistry


@dataclass
class Container:
    settings: Settings
    db: Database
    registry: SourceRegistry
    pipeline: LeadPipeline
    scoring: ScoringService
    engagement: EngagementService
    worker: Worker
    session: object


def build_finder_providers(settings: Settings, session) -> list[EmailFinderProvider]:
    providers: list[EmailFinderProvider] = []
    for name in settings.email_finder_providers:
        if name == "website":
            providers.append(WebsiteCrawlerProvider(session, settings.email_finder_paths,
                                                    settings.email_finder_user_agent, timeout=10))
        elif name == "hunter":
            if settings.hunter_api_key:   # optional: skipped (with a startup warning) when no key
                providers.append(HunterProvider(RateLimitedSession(session, RateLimiter(10, 1.0)),
                                                settings.hunter_api_key))
        elif name != "none":
            raise ConfigError(f"Unknown email finder provider '{name}'")
    return providers


def build_verifier(settings: Settings, session) -> EmailVerifierProvider:
    basic = BasicVerifier(DnsOverHttpsResolver(session, settings.dns_over_https_url))
    if settings.email_verifier == "basic":
        return basic
    if settings.email_verifier == "zerobounce":
        if not settings.zerobounce_api_key:
            raise ConfigError("EMAIL_VERIFIER is zerobounce but ZEROBOUNCE_API_KEY is empty")
        return ZeroBounceVerifier(RateLimitedSession(session, RateLimiter(20, 1.0)), settings.zerobounce_api_key,
                                  precheck=basic)
    raise ConfigError(f"Unknown EMAIL_VERIFIER '{settings.email_verifier}'")


def build_container(settings: Settings, *, db: Database | None = None, session=None,
                    registry: SourceRegistry | None = None,
                    finder_providers: list[EmailFinderProvider] | None = None,
                    verifier_provider: EmailVerifierProvider | None = None) -> Container:
    session = session or build_session(settings.email_finder_user_agent)
    db = db or PsycopgDatabase(settings.database_url, max_size=max(4, settings.worker_concurrency *
                                                                    settings.pipeline_concurrency + 4))
    registry = registry or build_registry(settings, session)
    scoring = ScoringService()
    deduplicator = Deduplicator(settings.dedupe_strategies)
    pipeline = LeadPipeline(
        db=db,
        normalizer=Normalizer(settings.default_country or None),
        deduplicator=deduplicator,
        finder=EmailFinder(finder_providers if finder_providers is not None
                           else build_finder_providers(settings, session)),
        verifier=EmailVerifier(verifier_provider or build_verifier(settings, session)),
        store=LeadStore(deduplicator, scoring),
    )
    handlers = build_handlers(HandlerContext(db, settings, registry, pipeline, scoring))
    worker = Worker(db, handlers, concurrency=settings.worker_concurrency)
    return Container(settings, db, registry, pipeline, scoring, EngagementService(db, scoring), worker, session)
