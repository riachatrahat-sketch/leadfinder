"""All configuration comes from environment variables (a local .env file is
read too, for development). Nothing secret is ever hard-coded."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(ValueError):
    pass


def load_dotenv(path: str | os.PathLike = ".env") -> None:
    p = Path(path)
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _list(value: str | None, default: list[str]) -> list[str]:
    if not value or not value.strip():
        return list(default)
    return [v.strip().lower() for v in value.split(",") if v.strip()]


def _int(name: str, value: str | None, default: int, lo: int, hi: int) -> int:
    if value is None or value.strip() == "":
        return default
    try:
        n = int(value)
    except ValueError:
        raise ConfigError(f"{name} must be a whole number") from None
    if not lo <= n <= hi:
        raise ConfigError(f"{name} must be between {lo} and {hi}")
    return n


@dataclass
class Settings:
    # --- Supabase ---------------------------------------------------------
    supabase_url: str = ""
    supabase_publishable_key: str = ""   # public (anon) key — the only key the browser gets
    supabase_secret_key: str = ""        # service_role/secret key — server only (user invites)
    supabase_jwt_secret: str = ""        # only for projects still on the legacy HS256 JWT secret
    database_url: str = ""

    # --- App --------------------------------------------------------------
    public_base_url: str = ""            # https://your-app.up.railway.app (webhook + invite links)
    bootstrap_admin_email: str = ""      # first login with this email becomes the platform admin
    run_worker: bool = True
    worker_concurrency: int = 2          # jobs at a time
    pipeline_concurrency: int = 6        # leads processed in parallel inside one search
    log_level: str = "INFO"
    http_timeout: float = 30.0
    api_rate_limit_per_minute: int = 120
    webhook_rate_limit_per_minute: int = 600

    # --- Sources ----------------------------------------------------------
    enabled_sources: list[str] = field(default_factory=lambda: ["google_maps", "npi"])
    google_maps_provider: str = "outscraper"
    outscraper_api_key: str = ""
    outscraper_enrichment: str = ""
    apify_token: str = ""
    apify_actor_id: str = "compass~crawler-google-places"
    apify_scrape_contacts: bool = False
    npi_base_url: str = "https://npiregistry.cms.hhs.gov/api/"
    search_overfetch_factor: int = 3     # look at up to limit × 3 places to reach `limit` new leads

    # --- Pipeline ---------------------------------------------------------
    default_country: str = "US"
    dedupe_strategies: list[str] = field(default_factory=lambda: ["source_id", "domain"])
    email_finder_providers: list[str] = field(default_factory=lambda: ["website", "hunter"])
    hunter_api_key: str = ""
    email_finder_paths: list[str] = field(
        default_factory=lambda: ["/", "/contact", "/contact-us", "/about", "/about-us"])
    email_finder_user_agent: str = "LeadFinderBot/1.0 (+business contact research)"
    email_verifier: str = "zerobounce"   # zerobounce | basic
    zerobounce_api_key: str = ""
    verification_cache_days: int = 30
    dns_over_https_url: str = "https://cloudflare-dns.com/dns-query"

    @classmethod
    def from_env(cls, load_file: bool = True) -> "Settings":
        if load_file:
            load_dotenv()
        e = os.environ.get
        d = cls()
        s = cls(
            supabase_url=(e("SUPABASE_URL") or "").rstrip("/"),
            supabase_publishable_key=e("SUPABASE_PUBLISHABLE_KEY") or e("SUPABASE_ANON_KEY") or "",
            supabase_secret_key=e("SUPABASE_SECRET_KEY") or e("SUPABASE_SERVICE_ROLE_KEY") or "",
            supabase_jwt_secret=e("SUPABASE_JWT_SECRET") or "",
            database_url=e("DATABASE_URL") or "",
            public_base_url=(e("PUBLIC_BASE_URL") or "").rstrip("/"),
            bootstrap_admin_email=(e("BOOTSTRAP_ADMIN_EMAIL") or "").strip().lower(),
            run_worker=_bool(e("RUN_WORKER"), True),
            worker_concurrency=_int("WORKER_CONCURRENCY", e("WORKER_CONCURRENCY"), d.worker_concurrency, 1, 16),
            pipeline_concurrency=_int("PIPELINE_CONCURRENCY", e("PIPELINE_CONCURRENCY"), d.pipeline_concurrency, 1, 32),
            log_level=(e("LOG_LEVEL") or "INFO").upper(),
            api_rate_limit_per_minute=_int("API_RATE_LIMIT_PER_MINUTE", e("API_RATE_LIMIT_PER_MINUTE"),
                                           d.api_rate_limit_per_minute, 10, 10_000),
            webhook_rate_limit_per_minute=_int("WEBHOOK_RATE_LIMIT_PER_MINUTE", e("WEBHOOK_RATE_LIMIT_PER_MINUTE"),
                                               d.webhook_rate_limit_per_minute, 10, 100_000),
            enabled_sources=_list(e("ENABLED_SOURCES"), d.enabled_sources),
            google_maps_provider=(e("GOOGLE_MAPS_PROVIDER") or d.google_maps_provider).lower(),
            outscraper_api_key=e("OUTSCRAPER_API_KEY") or "",
            outscraper_enrichment=e("OUTSCRAPER_ENRICHMENT") or "",
            apify_token=e("APIFY_TOKEN") or "",
            apify_actor_id=e("APIFY_ACTOR_ID") or d.apify_actor_id,
            apify_scrape_contacts=_bool(e("APIFY_SCRAPE_CONTACTS"), False),
            npi_base_url=e("NPI_BASE_URL") or d.npi_base_url,
            search_overfetch_factor=_int("SEARCH_OVERFETCH_FACTOR", e("SEARCH_OVERFETCH_FACTOR"),
                                         d.search_overfetch_factor, 1, 10),
            default_country=(e("DEFAULT_COUNTRY") or d.default_country).upper(),
            dedupe_strategies=_list(e("DEDUPE_STRATEGIES"), d.dedupe_strategies),
            email_finder_providers=_list(e("EMAIL_FINDER_PROVIDERS"), d.email_finder_providers),
            hunter_api_key=e("HUNTER_API_KEY") or "",
            email_finder_paths=[p.strip() for p in (e("EMAIL_FINDER_PATHS") or "").split(",") if p.strip()]
                               or d.email_finder_paths,
            email_finder_user_agent=e("EMAIL_FINDER_USER_AGENT") or d.email_finder_user_agent,
            email_verifier=(e("EMAIL_VERIFIER") or d.email_verifier).lower(),
            zerobounce_api_key=e("ZEROBOUNCE_API_KEY") or "",
            verification_cache_days=_int("VERIFICATION_CACHE_DAYS", e("VERIFICATION_CACHE_DAYS"),
                                         d.verification_cache_days, 0, 365),
            dns_over_https_url=e("DNS_OVER_HTTPS_URL") or d.dns_over_https_url,
        )
        return s

    def problems(self) -> list[str]:
        """Missing/invalid settings, in plain words. Empty list = ready."""
        out = []
        for key, value in [("SUPABASE_URL", self.supabase_url),
                           ("SUPABASE_PUBLISHABLE_KEY", self.supabase_publishable_key),
                           ("DATABASE_URL", self.database_url)]:
            if not value:
                out.append(f"{key} is not set")
        if self.supabase_url and not self.supabase_url.startswith("https://"):
            out.append("SUPABASE_URL must start with https://")
        if self.google_maps_provider not in {"outscraper", "apify"}:
            out.append("GOOGLE_MAPS_PROVIDER must be outscraper or apify")
        if self.email_verifier not in {"zerobounce", "basic"}:
            out.append("EMAIL_VERIFIER must be zerobounce or basic")
        if self.email_verifier == "zerobounce" and not self.zerobounce_api_key:
            out.append("EMAIL_VERIFIER is zerobounce but ZEROBOUNCE_API_KEY is empty")
        unknown = set(self.email_finder_providers) - {"website", "hunter", "none"}
        if unknown:
            out.append(f"EMAIL_FINDER_PROVIDERS has unknown values: {', '.join(sorted(unknown))}")
        return out

    def warnings(self) -> list[str]:
        out = []
        if "google_maps" in self.enabled_sources:
            if self.google_maps_provider == "outscraper" and not self.outscraper_api_key:
                out.append("OUTSCRAPER_API_KEY is empty: Google Maps searches are disabled")
            if self.google_maps_provider == "apify" and not self.apify_token:
                out.append("APIFY_TOKEN is empty: Google Maps searches are disabled")
        if "hunter" in self.email_finder_providers and not self.hunter_api_key:
            out.append("HUNTER_API_KEY is empty: only the website crawler will look for emails")
        if not self.supabase_secret_key:
            out.append("SUPABASE_SECRET_KEY is empty: inviting users from the dashboard is disabled")
        if not self.public_base_url:
            out.append("PUBLIC_BASE_URL is empty: webhook URLs and invite links cannot be built")
        return out
