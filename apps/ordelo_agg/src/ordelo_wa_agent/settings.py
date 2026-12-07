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
                    (no fixed reply); STOP still gets its Yes/No card and order events still run.

Shopping links and public discovery use the storefront base from ordelo_config. Signed saved-address
commands use the separately configured OrdeloAgent origin and server-side credentials.
"""

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from restaurant_agent_runtime.config.waba_setting import WabaBusinessSettings

WABA_NAMESPACE = "ordelo_wa"
APP_KEY = "ORDELO_WA"


@dataclass(frozen=True)
class OrdeloWaSettings:
    waba: Any
    database_client: Any = field(default=None, repr=False)
    towns: tuple[str, ...] = ()
    pg: Any = field(default=None, repr=False)  # PgSetting: owns the direct-DSN pool for conversation threads
    llm: Any = field(default=None, repr=False)  # LLMSettings for follow-ups, or None (model branch disabled)
    profile_command_origin: str = ""
    profile_command_key_id: str = ""
    profile_command_key: str = field(default="", repr=False)
    profile_command_replay_key: str = field(default="", repr=False)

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
    llm = _llm(values)
    profile = {
        "profile_command_origin": str(values.get("ordelo_profile_command_origin") or ""),
        "profile_command_key_id": str(values.get("ordelo_profile_command_current_id") or ""),
        "profile_command_key": str(values.get("ordelo_profile_command_current_key") or ""),
        "profile_command_replay_key": str(values.get("ordelo_profile_command_replay_key") or ""),
    }
    if database_client is not None:
        return OrdeloWaSettings(waba=waba, database_client=database_client(values), towns=towns, llm=llm, **profile)
    pg = _pg(values)
    return OrdeloWaSettings(waba=waba, database_client=pg.client, towns=towns, pg=pg, llm=llm, **profile)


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
    return settings_from_values(values)
