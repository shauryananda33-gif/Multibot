# NSE Chart Timestamp and Session Contract — Unified Remediation Brief

**Status:** Engineering handoff / implementation required  
**Baseline:** `1c1899c1171def2266db335c1eda8c1d5eb1066a`  
**Branch:** `fix/nse-chart-time-contract`  
**CI run:** Python CI #428, run `48016948839`  
**Scope:** NSE/BSE historical spot and option chart data only  
**Release posture:** Do not deploy or restart production as part of this work

## 1. Executive decision

Deliver one coordinated, dependency-ordered implementation and documentation change set. Do not make a one-line timezone patch, relax the failing assertion, skip the test, or change the expected bar times to match the bad output.

The implementation must establish one explicit temporal data contract from Parquet ingestion through chart aggregation and API serialization. It must also make CI deterministic and retain a separate, opt-in real-dataset acceptance path.

The existing baseline is preserved. Do not amend, rebase, reset, force-push, or modify `main` directly. Work on this branch and submit one reviewable implementation commit (or a single PR containing the complete change set).

## 2. Verified evidence and what is not yet proven

### Verified

- GitHub Actions run `48016948839` failed in both Python 3.11 and 3.12.
- Both jobs failed at `tests/test_chart_api_pagination.py::test_spot_and_option_chart_queries_and_ist_session_alignment`, line 62, with `Bad 1h IST bar: 20:15`.
- Dependency installation/check, Gitleaks, Ruff, pip-audit, compileall, and runtime imports passed in both jobs. The full pytest step failed; PostgreSQL integration was consequently skipped.
- In `nse_data/catalog.py::query_chart_candles`, intraday bucket calculation creates an explicit `TIMESTAMPTZ` session anchor from `trading_day || ' 09:15:00+05:30'`, but calculates source time with `EPOCH(timestamp)` without first proving the Parquet timestamp type/semantics.
- The chart aggregation query does not explicitly restrict source rows to the regular NSE session.
- The failing test conditionally uses `DATA_DIR/fno/index/NIFTY.parquet` if present, otherwise it builds a fixture. Thus it is not guaranteed to exercise the same input in every environment.
- `open_duckdb()` sets DuckDB session timezone to `Asia/Kolkata`. The project pins DuckDB 1.5.6 in `requirements.lock`.

### Not yet proven — must be established before choosing the implementation

- The actual Parquet physical/logical timestamp type and whether it is timezone-aware.
- Whether naive source timestamps represent IST wall time, UTC wall time, or another convention.
- Whether the CI runner obtained a real `NIFTY.parquet` (including any Git LFS behavior) or used the synthetic fixture.
- Whether the offending 20:15 row is a genuine after-hours source row, a source timestamp convention mismatch, a DuckDB conversion behavior, or a combination.
- Whether other NSE consumers rely on the same source timestamp convention.

Do not state a timezone-offset root cause until these facts are captured from the exact CI-relevant file/schema and representative rows.

## 3. Required implementation outcome

### Canonical temporal contract

Create and document one shared temporal normalization/validation boundary for NSE historical data:

1. `trading_day` is the authoritative exchange session date, represented as a validated calendar date.
2. Every source timestamp is inspected by schema before interpretation.
3. A timezone-aware timestamp represents an absolute instant; preserve that instant and normalize it to UTC.
4. A naive timestamp must be interpreted only under a proven dataset-level contract. Do not infer its timezone from the machine, DuckDB session setting, or a few conveniently matching rows.
5. If the source convention is ambiguous or inconsistent, fail closed with a typed, actionable data-contract error. Do not silently guess.
6. Internal comparison, bucketing, ordering, and cursor values use a single canonical UTC instant representation (epoch seconds or an equivalent explicitly UTC representation). API output must remain epoch seconds with documented semantics; chart display converts that instant to Asia/Kolkata.
7. Cross-check the normalized timestamp's Asia/Kolkata trading date against `trading_day`. Mismatches are rejected/audited rather than silently moved to another session.
8. NSE regular-session filtering is explicit and centralized. Define the exact interval and bar-label convention once (expected minute-bar starts: 09:15 through 15:29 IST; 15:30 is the session end, not an additional minute-bar start, unless verified source semantics document otherwise).
9. Intraday buckets are anchored to 09:15 IST for each `trading_day`, not to UTC midnight or a machine-local date.
10. Daily and weekly buckets must have explicit exchange-calendar semantics. Weekly bars must not accidentally anchor to a non-trading Monday/holiday; use the first actual trading session in the week or document and test another deliberate rule.

### Scope audit

Trace and update every NSE historical timestamp consumer, not just the failing SQL expression. At minimum inspect:

- `nse_data/catalog.py::query_chart_candles`
- `nse_data/catalog.py::load_day_option_bars`
- `nse_data/catalog.py` manifest/audit/quarantine paths that read or stringify `timestamp`
- Chart/API adapters and response serialization in `main.py`
- Any replay, backtest, settlement, or session helpers that consume these Parquets or epoch values
- Frontend chart time handling and cursor/pagination assumptions

Do not alter unrelated Forex/Crypto/Yahoo candle pipelines. If a consumer is intentionally outside the shared NSE contract, document why and prove it is unaffected.

### Data integrity

- Never modify, rewrite, rename, re-encode, or delete the original Parquet files.
- Do not download market data or call external data providers.
- Do not fabricate production candles or use generated fixtures as production fallback.
- Preserve deterministic duplicate handling and duplicate/conflict audit from commit `1c1899c`.
- Preserve existing API response keys and auth/ownership enforcement unless a backwards-compatible extension is required and fully tested.
- Preserve the existing DuckDB resource limits (1536 MB, one thread, bounded temp directory) and Oracle ARM64 compatibility.

## 4. Dependency order for the single change set

This is an implementation dependency graph, not a phased rollout. Complete all dependent work before presenting the change as ready.

| Order | Dependency / work package | Required result |
|---|---|---|
| 1 | Source evidence | Record Parquet schema, timezone annotations, representative raw values, min/max, duplicates, and relationship to `trading_day`; establish CI fixture selection. |
| 2 | Temporal contract | Write the precise naive/aware timestamp interpretation, UTC canonical form, IST session bounds, daily/weekly rules, error behavior, and API epoch semantics. |
| 3 | Shared normalization layer | Implement schema-aware timestamp normalization and validation with typed errors; no per-query ad-hoc timezone casts. |
| 4 | Consumer integration | Update chart aggregation, option-day loader, audit/quarantine and all affected NSE consumers to use the shared contract. |
| 5 | Session/calendar aggregation | Centralize regular-session filtering and 09:15-anchored intraday/daily/weekly bucketing; preserve stable pagination and deterministic dedup. |
| 6 | Deterministic test architecture | Separate pure synthetic unit fixtures from optional real-Parquet integration tests; CI must not change behavior based on a local data file. |
| 7 | API/UI compatibility | Prove UTC epoch contract, IST display, cursor ordering, replay and chart behavior; preserve existing response shape. |
| 8 | Documentation and operational evidence | Update all affected docs, data contract, API, test instructions, known limitations, and change log/release metadata only where appropriate. |
| 9 | Full acceptance | Run full local suite, both CI Python versions, real-data audit where data is available, browser checks, ARM64 resource checks, and protected-surface diff audit. |

## 5. Required test and acceptance matrix

### Deterministic unit tests (always run in CI)

- Naive timestamp with the explicitly configured and documented source convention.
- Timezone-aware timestamp with +05:30 offset.
- Equivalent UTC and IST-aware timestamps normalize to the same instant.
- UTC-naive input under a UTC source contract, if that contract is supported.
- Ambiguous naive input fails closed.
- Invalid/unsupported Parquet timestamp type fails with actionable diagnostics.
- Timestamp/trading_day disagreement is rejected and audited.
- Exact session boundary cases: 09:14, 09:15, 09:16, 15:29, 15:30, 15:31, and 20:15 IST.
- Each intraday timeframe aligns to 09:15 IST across multiple trading days.
- Daily and weekly aggregation use explicit tested exchange-calendar rules.
- DST is irrelevant to IST, but tests must ensure host timezone does not change results.
- DuckDB session timezone changes must not change canonical results.
- Duplicate and conflicting OHLC rows remain deterministic and do not inflate volume.
- CE/PE and different strikes remain isolated.
- Cursor pagination has no duplicates, omissions, or ordering changes across page boundaries.
- API epoch values round-trip to the expected IST labels.
- Replay, option chart and spot chart preserve contract selection and visible-range behavior.
- Existing auth, ownership, cross-account isolation and admin behavior remain unchanged.

### Real-data integration tests (separate from deterministic CI)

- Run against the actual stored Parquet files without editing them.
- Record exact file path, file size, SHA-256, schema, logical/physical timestamp type, null counts, min/max raw timestamp, representative rows and session-date consistency.
- Report counts for in-session, pre-session, post-session, invalid, ambiguous and cross-date rows.
- Compare old/new output for valid in-session rows and explain every changed or rejected bar.
- Do not require private production data to be present in GitHub Actions. If the file is absent, report a clear skip for this integration suite only; unit tests must still execute.

### Required full regression

- `ruff check .`
- `python -m compileall -q .`
- `python -c "import main, supabase_db"`
- Full `pytest` suite on Python 3.11 and 3.12.
- PostgreSQL migration/adapter integration tests.
- Existing chart pagination, duplicate-dedup, API auth, NSE engine/backtest, margin, costs, settlement, Forex/Crypto and paper-trading regression tests.
- Browser QA for spot and option charts, all supported timeframes, replay, pagination, timezone labels, mobile layout and no console/network errors.
- ARM64/Oracle bounded resource verification; no new long-lived service or infrastructure dependency.

No test may be deleted, skipped, weakened, xfailed, or have its expected values changed merely to turn CI green. A test may be rewritten only to make its contract deterministic and more rigorous, with equivalent or stronger coverage.

## 6. Risk register and preplanned responses

| Risk | Detection / expected symptom | Required response |
|---|---|---|
| Naive source timezone is unknown | Mixed or implausible session hours; metadata has no timezone contract | Stop interpretation; raise typed contract error; obtain authoritative dataset documentation/producer confirmation. Never guess. |
| Source timestamps contain after-hours rows | 15:30+ / 20:15 values appear in raw audit | Keep raw data untouched; exclude from regular-session chart bars and count/report them. Do not relabel them into the session. |
| Timestamp and trading_day disagree | Normalized IST date differs from trading_day | Reject/quarantine row with reason and counts; investigate source convention. |
| Aware and naive Parquet files coexist | Schema/type differs by file or expiry | Normalize per verified schema, or reject unsupported mixed schema. Do not apply one cast blindly to all files. |
| DuckDB version semantics differ | CI 1.5.6 output differs from ARM64 or supported version | Add version-pinned behavioral tests; use explicit conversions independent of session timezone; do not upgrade DuckDB as a speculative fix. |
| Historical weekly calendar edge | Holiday/Monday anchor produces non-session timestamp | Use actual trading-day calendar semantics and dedicated holiday/week tests. |
| Filtering changes chart counts | Previously visible off-session bars disappear | Expected if off-session; quantify and document. Valid in-session OHLC must reconcile. |
| Cursor pagination regression | Duplicates, omissions, unstable page boundaries | Keep cursor based on canonical UTC bucket key; add multi-page cross-timeframe tests. |
| Performance or memory regression | DuckDB scan time/RSS/temp files increase | Profile on representative files; retain bounded memory/threads; avoid loading full Parquet into Python/pandas. |
| API/frontend timezone regression | Correct epoch displays wrong IST label or replay offset | Keep API epoch contract explicit; test round-trip at API and browser layers. |
| Real dataset absent in CI | Optional integration suite cannot locate Parquet | Explicitly skip only integration test with reason; deterministic unit suite remains mandatory and complete. |
| Existing non-NSE behavior regresses | Forex/Crypto or shared chart paths change | Revert unrelated changes; isolate NSE-specific contract and run parity/regression. |
| Unexpected schema/data corruption | Parser/type validation fails on a file | Fail closed for that file and provide path/schema diagnostics; do not rewrite source files or silently drop whole dataset. |

### Failure diagnostics contract

Every temporal data-contract failure should identify, without leaking secrets:

- dataset/file identifier and instrument type;
- source column type and whether timezone-aware;
- declared source-time convention;
- offending raw timestamp and trading_day (bounded sample);
- normalization rule attempted;
- reason code and affected-row count;
- remediation hint.

Do not log full datasets, account tokens, environment variables, or customer information.

## 7. Rollback and recovery plan

- Work only on `fix/nse-chart-time-contract`; preserve baseline commit `1c1899c`.
- No schema migration, data rewrite, catalog destructive refresh, or production configuration change is expected. If implementation discovers one is unavoidable, stop and present a separately reviewed migration/recovery design before proceeding.
- If any acceptance gate fails, do not merge or deploy. Keep the branch for diagnosis; do not force-push.
- Recovery is a code-only revert of the single implementation commit/PR. Original Parquet files and the baseline branch remain unchanged.
- Do not restart `multibot.service`, `openalgo.service`, Caddy, or the Oracle VM. Do not deploy.
- Do not touch Render, Supabase schemas, OpenAlgo broker configuration, Telegram, live strategy scheduling, paper-trading safeguards, or disabled OctoBot.

## 8. Documentation deliverables

Update documentation in the same implementation change set, based on the final implemented behavior:

- Add/maintain an NSE historical data timestamp contract: source schema, timezone interpretation, UTC internal semantics, IST display semantics, session bounds, trading_day authority, daily/weekly rules, and failure behavior.
- Update `docs/API.md` for chart epoch semantics, session filtering, pagination and error responses if externally observable.
- Update `README.md` architecture/data notes only where the current description is incomplete or misleading.
- Update `docs/LOCKED_RULES.md` only for actual invariants that should remain locked.
- Update `docs/MULTIBOT2_MASTER_AUDIT_FIX_PLAN.md` with the resolved finding, evidence, limitations and commit reference.
- Update test/developer instructions to distinguish deterministic CI from optional real-data integration.
- Update any NSE-specific architecture/data documentation discovered during the scope audit.
- Do not change `APP_VERSION` or `release_notes.py` merely to make CI pass. If this is declared a product release, update the canonical release metadata and generated What's New content consistently.

All docs must match actual code and test behavior; no aspirational claims.

## 9. Protected surfaces and explicit non-goals

Preserve without unrelated changes:

- Forex/Crypto strategy and market-data behavior.
- Live/paper trading, signal gate, trade execution, risk, Telegram, account limits and safeguards.
- NSE option/futures backtest execution, margin, costs, expiry settlement and job ownership, except where a timestamp consumer is demonstrably part of this defect.
- OpenAlgo as a separate trading terminal; no broker integration or live order placement.
- `main.py` as canonical runtime entrypoint and `release_notes.py` as canonical release metadata source.
- Raw Kaggle/Parquet source files and their provenance/licence restrictions.

No external market-data APIs, synthetic production data, new database, Redis, Celery, Docker, or additional always-on service.

## 10. Required Antigravity execution report

Before marking complete, provide:

1. Exact source-file schema/type evidence and raw timestamp examples from the real dataset/CI artifact.
2. Root cause statement separating proven facts from remaining limitations.
3. Full changed-file list and dependency rationale.
4. Temporal contract and why it is safe across all supported Parquet variants.
5. Tests added/changed and why coverage is stronger.
6. Exact commands and outcomes for lint, compile, imports, full suite on Python 3.11/3.12, PostgreSQL integration, real-data acceptance, browser QA and ARM64 resource check.
7. Before/after candle reconciliation and counts of rejected/off-session/mismatched rows.
8. Protected-surface diff audit.
9. Documentation inventory and confirmation each page matches implementation.
10. Commit SHA, branch name, CI run URL/status, and explicit statement: no production deploy/restart/data mutation occurred.

**Completion means all acceptance gates pass. A green isolated test or a passing synthetic fixture alone is not acceptance.**
