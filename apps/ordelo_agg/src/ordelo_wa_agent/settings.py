"""Peer settings: the ``ordelo_wa`` WABA namespace, the shared database client and optional town hints.

Loaded once at composition from the AWS agent secret (same bootstrap as the restaurant apps). An incomplete
WABA namespace fails startup; there is no fallback to another number.

Keys (lowercase, in the agent secret):
  ordelo_wa_waa_*   WhatsApp Business settings for the Ordelo number (WabaBusinessSettings)
  sbase_ordelo_*    the Supabase values the restaurant apps already use (service key), to read ordelo_config
  ordelo_wa_towns   optional comma list of town slugs recognised as hints

No shared secret and no URLs: the storefront base comes from ordelo_config (storefront.py), and the peer
makes no backend calls for entry (owner decision, 6 December 2026).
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

    @property
    def inbox(self) -> str:
        """The configured Ordelo inbox: this number's phone id, never a request field."""
        return str(self.waba.waa_phone_id)


def _database_client(values: Mapping[str, Any]) -> Any:
    from restaurant_agent_runtime.config.pg_setting import PgSetting

    return PgSetting(**values).client


def settings_from_values(values: Mapping[str, Any],
                         database_client: Callable[[Mapping[str, Any]], Any] = _database_client) -> OrdeloWaSettings:
    waba = WabaBusinessSettings.for_namespace(WABA_NAMESPACE, dict(values))
    raw_towns = str(values.get("ordelo_wa_towns") or "")
    towns = tuple(t.strip().lower() for t in raw_towns.split(",") if t.strip())
    return OrdeloWaSettings(waba=waba, database_client=database_client(values), towns=towns)


def load_settings() -> OrdeloWaSettings:
    from restaurant_agent_runtime.utils.aws_setting import DEFAULT_AGENT_SECRET_NAME, get_agent_env

    values = get_agent_env(secret_name=DEFAULT_AGENT_SECRET_NAME)
    if not values:
        raise RuntimeError("Unable to load application settings from AWS Secrets Manager.")
    return settings_from_values(values)
