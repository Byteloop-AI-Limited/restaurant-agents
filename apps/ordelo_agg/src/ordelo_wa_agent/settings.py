"""Peer settings: the ``ordelo_wa`` WABA namespace, the shared database client and optional town hints.

Loaded once at composition from the AWS agent secret (same bootstrap as the restaurant apps). An incomplete
WABA namespace fails startup; there is no fallback to another number.

Keys (lowercase, in the agent secret):
  ordelo_wa_waa_*   WhatsApp Business settings for the Ordelo number (WabaBusinessSettings)
  sbase_ordelo_*    the Supabase values the restaurant apps already use: the service-key REST client (ordelo_config,
                    entry/hint/progress RPCs) and the direct DSN pool for conversation threads and checkpoints
  ordelo_wa_towns   optional comma list of town slugs recognised as hints
  llm_model, llm_openai_api_key
                    the same LLMSettings the restaurant apps build (config/bundle.py: LLMSettings(**env_values)),
                    used by the conversation graph (ADR-0029). If they cannot be read, customer turns fail as in SFCS
                    (no fixed reply); clear stop and no-more-offers requests are still handled without the model and order events still run.

Shopping links and public discovery use the storefront base from ordelo_config.
Process environment: ORDELO_WA_HOLD=on|off, read at startup and defaults to off.
"""

import os
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from restaurant_agent_runtime.config.waba_setting import WabaBusinessSettings

WABA_NAMESPACE = "ordelo_wa"
APP_KEY = "ORDELO_WA"
HOLD_ENV = "ORDELO_WA_HOLD"


@dataclass(frozen=True)
class OrdeloWaSettings:
    waba: Any
    database_client: Any = field(default=None, repr=False)
    towns: tuple[str, ...] = ()
    pg: Any = field(default=None, repr=False)  # PgSetting: owns the direct-DSN pool for conversation threads
    llm: Any = field(default=None, repr=False)  # LLMSettings for follow-ups, or None (model branch disabled)
    hold_enabled: bool = False

    @property
    def inbox(self) -> str:
        """The configured Ordelo inbox: this number's phone id, never a request field."""
        return str(self.waba.waa_phone_id)


def _pg(values: Mapping[str, Any]) -> Any:
    from restaurant_agent_runtime.config.pg_setting import PgSetting

    return PgSetting(**values)


def _database_client(values: Mapping[str, Any]) -> Any:
    return _pg(values).client


def settings_from_values(values: Mapping[str, Any],
                         database_client: Callable[[Mapping[str, Any]], Any] | None = None) -> OrdeloWaSettings:
    """Production builds ONE PgSetting for both the REST client and the pool; tests inject a REST fake (no pool)."""
    waba = WabaBusinessSettings.for_namespace(WABA_NAMESPACE, dict(values))
    raw_towns = str(values.get("ordelo_wa_towns") or "")
    towns = tuple(t.strip().lower() for t in raw_towns.split(",") if t.strip())
    hold = str(values.get(HOLD_ENV, "off")).strip().lower()
    if hold not in {"on", "off"}:
        raise ValueError(f"{HOLD_ENV} must be on or off")
    llm = _llm(values)
    if database_client is not None:
        return OrdeloWaSettings(waba=waba, database_client=database_client(values), towns=towns,
                                llm=llm, hold_enabled=hold == "on")
    pg = _pg(values)
    return OrdeloWaSettings(waba=waba, database_client=pg.client, towns=towns,
                            pg=pg, llm=llm, hold_enabled=hold == "on")


def _llm(values: Mapping[str, Any]) -> Any:
    """LLMSettings(**values), exactly as the restaurant apps build it; None when the keys are absent."""
    from pydantic import ValidationError

    from restaurant_agent_runtime.config.llm_setting import LLMSettings

    try:
        return LLMSettings(**dict(values))
    except ValidationError:
        return None


def load_settings() -> OrdeloWaSettings:
    from restaurant_agent_runtime.utils.aws_setting import DEFAULT_AGENT_SECRET_NAME, get_agent_env

    values = get_agent_env(secret_name=DEFAULT_AGENT_SECRET_NAME)
    if not values:
        raise RuntimeError("Unable to load application settings from AWS Secrets Manager.")
    return settings_from_values({**values, HOLD_ENV: os.getenv(HOLD_ENV, "off")})
