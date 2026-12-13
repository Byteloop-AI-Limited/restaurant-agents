# Restaurant Agents

UV workspace for the independently deployed SFCS, Burger Nation and ELAS
WhatsApp agents and the Ordelo WhatsApp peer.

Read [`CONSTITUTION.md`](CONSTITUTION.md) before changing the architecture.
Use the [`docs/` index](docs/README.md) for the platform glossary, domain model,
ADRs, feature guides, and interactive architecture guide.

## Workspace commands

```bash
uv sync --all-packages
uv run ruff check .
uv run pytest
```

The applications remain separate entrypoints:

- `sfcs_agent.main:app`
- `bnat_agent.main:app`
- `elas_agent.main:app`
- `ordelo_wa_agent.main:app` (Ordelo WhatsApp peer, not a restaurant; ADR-0026)

The Ordelo peer supports linked orders, including [order progress, support
escalation and delivery instructions](docs/ordelo_whatsapp_support.md).

Deployment is manual and app-specific. From the workspace root, run
`scripts/deploy-agent.sh --app {sfcs|bnat|elas|ordelo_agg}`; see each
`apps/<app>/DEPLOYMENT.md` and `apps/<restaurant>/fly.toml` for
details, including how to follow runtime logs.
