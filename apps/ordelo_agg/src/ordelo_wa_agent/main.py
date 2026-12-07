"""Production assembly for the Ordelo WhatsApp peer (APP_MODULE=ordelo_wa_agent.main:app)."""

from ordelo_wa_agent.app import create_ordelo_wa_app

app = create_ordelo_wa_app()
