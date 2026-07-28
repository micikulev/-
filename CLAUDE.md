# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A tool that turns a list of Bulgarian companies into a network map of the people behind them: who sits in how many companies, which companies carry public tax debt, public procurement contracts, or grant funding, and which people overlap. Journalistic/OSINT tooling — mechanical, discovers nothing on its own, and only as good as the hand-collected input scope.

`README.md` (Bulgarian) is the user-facing manual. Its "Работата на терен" section is the methodological core and is not optional reading before changing analysis behaviour.

## Language convention

**Conversation is in English; all code is annotated in Bulgarian.** Docstrings, inline comments, log messages, CLI/GUI user-facing strings, and commit messages are Bulgarian. Domain identifiers and DB/Excel column names are already Bulgarian — match them rather than translating. Design prose (this file) stays in English.

## Commands

```bash
make help                  # all shortcuts
make up                    # docker compose up -d --build  → http://localhost:8000/docs
make down                  # stop, keep data
make clean                 # stop AND delete volumes (prompts; destroys ЕГН data)
make logs                  # follow api + both workers
make test                  # pytest
make check                 # ruff + mypy + pytest
make cli ARGS='project list'
make psql                  # DB console
make backup                # pg_dump into backups/ — contains ЕГН

pytest tests/test_ciela.py::TestРазчитане::test_лицата_остават_в_своето_дружество   # single test
```

Local (no Docker): `python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt`, then `python -m opg.cli init-db`. Tests need `pydantic`, `pydantic-settings`, `requests`, `SQLAlchemy`, `pytest`; none of them touches the network or Postgres. `tests/test_persons.py` is the one exception to "no database" — it raises the schema in in-memory SQLite, because `PersonResolver._merge` depends on the order SQLAlchemy emits UPDATE, DELETE and cascades, and both bugs that order has caused are invisible without a real session.

`init_db()` runs on API start (lifespan) and now handles both cases, because `create_all` alone silently skips new columns on an existing table — that shipped once and broke a populated install with `UndefinedColumn` on the first request:

- **empty database** → `create_all` builds everything at head, then `alembic stamp head`
- **existing database** → `alembic upgrade head`, the only thing that sees the difference

Migrations run in-process from the API container only (workers never call `init_db`, so nothing races for the schema). `migrations/` and `alembic.ini` are `COPY`d into the image — without them the container cannot migrate at all. Revisions must be **idempotent** (inspect first, then add): the two bootstrap paths coexist, and a database built by `create_all` after a column was added but before it was stamped would otherwise fail on "column already exists". `migrations/versions/20260728_01_companyinfo.py` is the first revision and the pattern to copy.

## Architecture

Postgres is the source of truth. Excel/CSV/HTML are derived exports produced on demand — never state carriers. This inverts the old design, where six standalone scripts passed `.xlsx` files to each other and tracked progress in `temp_*.jsonl`.

```
opg/config.py      env-driven settings (OPG_ prefix); every path is pathlib.Path
opg/constants.py   grant sources, roles, statuses, institutions
opg/normalize.py   name/ЕИК/ЕГН/status/money normalization
opg/db/            SQLAlchemy 2.0 models + session handling
opg/sources/       ciela (RTF/TXT/DOCX), gestapo, sigma (Selenium), nap, companyinfo
opg/services/      pipeline steps; OPGPipeline is the façade
opg/export/        gephi CSV, excel, html_report (Jinja2)
opg/api/           FastAPI: routers/{projects,data,network,jobs,ui}
                   ui.py serves templates/ui.html.j2 at / — one self-contained page,
                   zero external resources, builds DOM via textContent (never innerHTML:
                   firm names come from scraped third-party HTML)
opg/tasks/         Celery app + pipeline_tasks
opg/gui/           Tkinter desktop client for the whole pipeline — talks HTTP, never touches the DB
opg/cli.py         Typer CLI
```

### Things that will bite you

**`expire_on_commit=False`** is set on the sessionmaker. An already-loaded relationship collection is *not* refreshed after commit. This silently zeroed grant totals once. Two consequences to respect:
- mutate collections through the relationship (`firm.grants.append(...)`), never `db.add(FirmGrant(firm_id=...))`
- cross-step reads inside one session need `.execution_options(populate_existing=True)` — see [network.py:build_firm_profiles](opg/services/network.py)

**Identity resolution** ([services/persons.py](opg/services/persons.py)) is the hardest part. Ciela supplies ЕГН + uppercase names, gestapo supplies `person_id` + role + mixed case, companyinfo supplies `registry_indent` + Bulgarian role labels. `norm_name()` is the bridge. If normalization changes, people split in two, neither half reaches `MIN_FIRMS`, and their edges vanish — with no error. `PersonResolver` also merges rows when a name links records carrying different identifiers. Canonical key precedence: `pid_` > `egn_` > `ind_` > `name_`.

`_merge` has **three `flush()` calls whose order is load-bearing**, each covering a way to lose data silently — transferred participations must hit the DB before `db.delete(drop)` (the `delete-orphan` cascade loads the collection eagerly and the session is `autoflush=False`), and the unique identifiers must move onto `keep` only after `drop` is gone (a flush emits UPDATE before DELETE). `tests/test_persons.py` pins both.

**Resume is a schema property.** `firms.gestapo_checked_at IS NULL` means "pending"; same for `sigma_checked_at`. There are no temp files. `RateLimitedError` propagates out of the source layer and the Celery task reschedules with `countdown=exc.retry_after` instead of sleeping — the worker frees up and the DB holds the position.

**Grant sources are one record each** in `opg/constants.py` (`GrantSource`: key, label, short, category, project_starts, amount_keys). Adding a funder is one entry; the old code needed five coordinated edits. `label` is matched against gestapo's HTML — note `'Норвежи финансов механизъм'` is misspelled *in the source* and must stay that way.

**Report template.** `opg/export/templates/report.html.j2` was extracted verbatim from the old `report.py` f-string. Four placeholders: `d3_tag`, `data_json`, `node_count`, `report_date`. Autoescape is off by design; `data_json` is `json.dumps` output with `</` escaped so it cannot close the `<script>` block.

**The companyinfo adapters talk to a separate in-house service** that serves local copies of public registers (commercial register, NRA debtor list, VAT registrations, SEBRA payments) over HTTP. Four things about it:

- **Its URL and API key are secrets.** They live only in `.env` (`OPG_COMPANYINFO_URL`, `OPG_COMPANYINFO_TOKEN`) — never in code, docs, tests, or log output. `CompanyInfoClient._redact` scrubs the base URL (full, netloc, *and* bare host — requests writes `host='…', port=…` without either scheme or port) and the token out of every message that can reach a human. An empty URL disables the adapters; the pipeline runs without them.
- **The funding it returns is incomplete.** Its gestapo parser surfaces only three amount pockets (`Общ бюджет`, `БФП`, `Одобрен бюджет БФП`), which covers Еврофондове but not `Бюджет` (Еразъм+) or `Субсидия`/`Стойност` (ДФЗ, foundations). Hence `OPG_COMPANYINFO_INCLUDE_FUNDING=false` by default: enabled naively it would leave ДФЗ and grants at zero and re-type firms as `Структурна`. Unlike the gestapo path, `_apply_registry_snapshot` never deletes `FirmGrant` rows — it would eat what the scraper wrote.
- **`indent` is a SHA-256 of the ЕГН** for a natural person and the ЕИК itself for a legal entity — that is how `parse_people` tells them apart. Being a hash of a small, exhaustible space, it is *not* pseudonymised data; `persons.registry_indent` gets the same handling as ЕГН. It enters `Person.key` as `ind_` between `egn_` and `name_`, so people who already had a pid or ЕГН keep their key and old runs stay comparable.
- **SEBRA is linked by company name, not ЕИК** (the feed carries no ЕИК). `sebra_match_type` (`exact`/`despaced`/`ambiguous`) is stored next to the amount and an ambiguous match must not be published unverified.

**NAP file upload is disabled while companyinfo is configured** (`nap_service.file_import_enabled`) — CLI prints the reason, the API answers 409, and both UIs swap the upload control for a sync button. Two sources for the same list differ in age, and the list's date sets the whole analysis's date. `--force` / `force=true` still imports an archival publication the API does not remember.

**`sync_debtors` is not "import again".** Celery beat runs it several times a day (`OPG_NAP_SYNC_HOURS`), and re-importing an unchanged publication would delete and recreate the `nap_lists` row — `network_runs.nap_list_id` is `ON DELETE SET NULL`, so a nightly job would silently detach every past analysis from the list it was built on. It therefore reads the cheap `/stats` (`nra_through`), compares with the newest imported list, and pulls the ~100k rows only when the date actually moved. `tests/test_persons.py::TestРазписаниеНаНАП` pins this, with `PRAGMA foreign_keys=ON` in the fixture — SQLite does not enforce FK actions by default, and without it the reproducibility test passes no matter what the code does.

**UIs ask `GET /capabilities`** on load and hide what this installation cannot do (NAP upload vs sync, the registry/SEBRA buttons). Add a flag there rather than teaching each UI to guess from config it cannot see.

**Selenium runs as its own compose service**, not in the app image. `OPG_SELENIUM_REMOTE_URL` points at it; unset falls back to local Chrome via webdriver-manager. The `shm_size: 2gb` on that service is load-bearing — Chrome crashes without it.

**Tk is not thread-safe.** Every long GUI action runs in a worker thread via `_run_async`, so *all* `tk.StringVar.get()` reads must happen on the main thread before the thread starts — `_run_async` does the client sync itself, and handlers read their widget values into locals first. Reading a Tk variable from the worker raises `RuntimeError: main thread is not in main loop`, or worse passes silently and corrupts the Tcl interpreter. Relatedly, `_show_error` formats the *passed* exception: `traceback.format_exc()` returns `"NoneType: None"` there, because the exception belongs to another thread.

## Analysis semantics

`MIN_FIRMS` (3) gates entry to the core; `MIN_SHARED` (2) gates an edge. Both are stored on every `NetworkRun` because changing them changes the picture, and per the README they must be stated in any published material.

**Per-person sums double-count.** A company with three core participants contributes its debt to three profiles. `NetworkRun.totals` (and `GEPHI_totals.json`) recompute every aggregate over unique ЕИК — those are the publishable numbers.

Two deliberate behaviour changes from the old scripts, both in [services/network.py](opg/services/network.py):
1. financial significance is tested on the **euro** figure, not лева — the NAP list has been euro-only since 2026, so the лева column is 0 and debt-carrying firms were being typed as `Структурна`
2. **ДФЗ now counts** toward financial significance; previously it was the only public-money category excluded

Both shift the `Тип_връзка` distribution relative to old exports. If you are reconciling against an old run, this is why.

**SEBRA is deliberately NOT part of financial significance yet.** `firms.sebra_*` is collected and stored, but `FirmProfile.has_financial_significance` and `NetworkRun.totals` are untouched, so the adapters change no published number. Adding it would be a third behaviour change of the same class as the two above: it belongs in `build_firm_profiles` + `PersonProfile` + `NetworkNode`/`NetworkEdge` + the exports, and it must be a stated decision, not a side effect of turning an adapter on.

## Personal data

Input and output contain **ЕГН** (Bulgarian national IDs) — GDPR special-handling territory. `.gitignore` covers the data files, the Postgres and API ports bind to `127.0.0.1` only, and the API has **no authentication** by design (a half-measure would imply protection that isn't there). Do not add auth-shaped stubs; if the API needs exposing, put a real proxy in front.

Note: `data.txt` and `dlazhnici.rar` are still tracked in git history from before the refactor and `data.txt` contains a real ЕГН. Untracking them does not remove them from history — that needs `git filter-repo` and a force push, which is the maintainer's call.

## Conventions

`ruff` (line-length 100) and `mypy` are configured in `pyproject.toml`; `RUF001-003` are disabled because Cyrillic/Latin lookalikes in strings are intentional. Comments explain *why* a rule exists — usually a bug that was fixed — not what the line does. Keep that register.
