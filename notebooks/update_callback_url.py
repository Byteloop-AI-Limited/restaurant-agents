"""Inspect and update one app's WABA-level Meta callback URL."""

# %% Select the app, using the same names accepted by scripts/run-agent.sh.
from importlib import import_module

from restaurant_agent_runtime.config.bundle import load_settings_bundle

# APP = "bnat"
APP = "elas"
# APP = "sfcs"
# APP = "ordelo_agg"

# %%

identity_modules = {
    "bnat": "bnat_agent.identity",
    "sfcs": "sfcs_agent.identity",
    "elas": "elas_agent.identity",
}
# Load only the selected app's WhatsApp configuration.
if APP == "ordelo_agg":
    from ordelo_wa_agent.settings import WABA_NAMESPACE
    from restaurant_agent_runtime.config.waba_setting import WabaBusinessSettings
    from restaurant_agent_runtime.utils.aws_setting import (
        DEFAULT_AGENT_SECRET_NAME,
        get_agent_env,
    )

    env_values = get_agent_env(secret_name=DEFAULT_AGENT_SECRET_NAME)
    if not env_values:
        raise RuntimeError("Unable to load application settings from AWS Secrets Manager.")
    waba_business_settings = WabaBusinessSettings.for_namespace(WABA_NAMESPACE, env_values)
else:
    try:
        identity_module = identity_modules[APP]
    except KeyError as exc:
        supported_apps = ", ".join((*identity_modules, "ordelo_agg"))
        raise ValueError(f"APP must be one of: {supported_apps}") from exc
    identity = import_module(identity_module).IDENTITY
    waba_business_settings = load_settings_bundle(identity).waba

# %% Construct a synchronous client.
wa_client = waba_business_settings.create_sync_client()
wa_client, waba_business_settings
# %% Inspect the phone's effective callback configuration before updating it.
business_phone_number = wa_client.get_business_phone_number(
    phone_id=waba_business_settings.waa_phone_id
)
(
    business_phone_number.verified_name,
    business_phone_number.webhook_configuration,
    waba_business_settings,
)


# %% Run - Update the WABA-level callback. Executing this cell changes live Meta state.
CALLBACK_URL = None  # Set the callback URL for the selected app.
# CALLBACK_URL = "https://rest-agent-test.ordelo.app/"
# CALLBACK_URL = "https://bnat-agent.fly.dev/"
# CALLBACK_URL = "https://sfcs-agent.fly.dev/"
# CALLBACK_URL = "https://elas-agg.ordelo.app/"
# CALLBACK_URL = "https://ordelo-wa-agent.fly.dev/"  # APP = "ordelo_agg"

if not CALLBACK_URL:
    raise ValueError("Set CALLBACK_URL before updating the selected app's Meta callback.")

update_result = wa_client.override_waba_callback_url(
    callback_url=CALLBACK_URL,
    verify_token=waba_business_settings.waa_verify_token,
    waba_id=waba_business_settings.waa_account_id,
)
update_result

# %% Fetch the effective phone configuration again after the update.
business_phone_number = wa_client.get_business_phone_number(
    phone_id=waba_business_settings.waa_phone_id
)
(
    business_phone_number.verified_name,
    business_phone_number.webhook_configuration,
)
