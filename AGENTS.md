# MULTIBOT2 Agent Governance & Coding Rules

1. **Reading Order**: Read `FINALIZATION_RULEBOOK.md`, `AI_CONTEXT.md`, `config.py`, and `release_notes.py` before editing.
2. **Non-Negotiable Invariants**:
   - Strictly **paper-only** (`trading.py`: ₹100,000 capital, ₹2,000 base risk, 1× leverage) and Yahoo Finance market data.
   - OpenAlgo remains an isolated read-only / preview UI capability (`#openalgo`); never wire live broker execution into the trading pipeline.
   - `main.py` is the single canonical entrypoint; `release_notes.py` is the version source of truth.
3. **Fail-Closed Security**:
   - Mutating/admin/sandbox routes MUST enforce `_admin_api_guard` (`hmac.compare_digest` on `ADMIN_API_TOKEN`).
   - Telegram admin commands MUST validate both `chat.id` and `from.id in ADMIN_USER_IDS`.
   - Never hardcode `/home/ubuntu/...` paths (use `config.DATA_DIR`) or commit `.env`/keys.
4. **Pre-Completion Verification**:
   - Run `ruff check .`, `python -m compileall -q .`, `python -c "import main"`, and `python -m pytest -q`.
