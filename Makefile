# ══════════════════════════════════════════════════════════════════════════════
# Съкращения за често използваните команди.
#     make help    показва всички
# ══════════════════════════════════════════════════════════════════════════════
.DEFAULT_GOAL := help
COMPOSE := docker compose
PY := python3

.PHONY: help
help: ## Показва тази справка
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

# ── Локална разработка ───────────────────────────────────────────────────────
.PHONY: venv
venv: ## Създава виртуална среда и инсталира зависимостите за разработка
	$(PY) -m venv .venv
	.venv/bin/pip install --upgrade pip
	.venv/bin/pip install -r requirements-dev.txt
	@echo 'Готово. Активирай със: source .venv/bin/activate'

.PHONY: lint
lint: ## Проверка на кода
	ruff check opg/
	ruff format --check opg/

.PHONY: fix
fix: ## Автоматично поправя каквото може
	ruff check --fix opg/
	ruff format opg/

.PHONY: typecheck
typecheck: ## Проверка на типовете
	mypy opg/

.PHONY: test
test: ## Пуска тестовете
	pytest

.PHONY: check
check: lint typecheck test ## Всички проверки

# ── Docker ───────────────────────────────────────────────────────────────────
.PHONY: up
up: ## Вдига целия набор услуги
	$(COMPOSE) up -d --build
	@echo 'API: http://localhost:8000/docs'

.PHONY: down
down: ## Спира услугите (данните остават)
	$(COMPOSE) down

.PHONY: clean
clean: ## Спира услугите И ИЗТРИВА данните (включително ЕГН)
	@printf 'Това ще изтрие базата и всички изнесени файлове. Продължаваш? [y/N] '; \
	read answer; [ "$$answer" = 'y' ] || exit 1
	$(COMPOSE) down -v

.PHONY: logs
logs: ## Следи дневниците
	$(COMPOSE) logs -f api worker worker-browser

.PHONY: ps
ps: ## Състояние на услугите
	$(COMPOSE) ps

.PHONY: shell
shell: ## Обвивка в контейнера на API-то
	$(COMPOSE) exec api bash

.PHONY: psql
psql: ## Конзола към базата
	$(COMPOSE) exec db psql -U $${POSTGRES_USER:-opg} -d $${POSTGRES_DB:-opg}

.PHONY: cli
cli: ## Команда към конвейера, напр. make cli ARGS='project list'
	$(COMPOSE) exec api python -m opg.cli $(ARGS)

.PHONY: monitoring
monitoring: ## Вдига Flower за наблюдение на задачите
	$(COMPOSE) --profile monitoring up -d flower
	@echo 'Flower: http://localhost:5555'

# ── База данни ───────────────────────────────────────────────────────────────
.PHONY: migrate
migrate: ## Прилага миграциите
	$(COMPOSE) exec api alembic upgrade head

.PHONY: revision
revision: ## Нова миграция, напр. make revision MSG='добавя колона X'
	$(COMPOSE) exec api alembic revision --autogenerate -m "$(MSG)"

.PHONY: backup
backup: ## Резервно копие на базата (СЪДЪРЖА ЕГН — пази го на място)
	@mkdir -p backups
	$(COMPOSE) exec -T db pg_dump -U $${POSTGRES_USER:-opg} $${POSTGRES_DB:-opg} \
		| gzip > backups/opg-$$(date +%Y%m%d-%H%M%S).sql.gz
	@echo 'Копието е в backups/ — съдържа лични данни.'
