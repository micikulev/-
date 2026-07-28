# syntax=docker/dockerfile:1
# ══════════════════════════════════════════════════════════════════════════════
# Образ за API-то, работниците и командния интерфейс.
#
# Chrome НЕ се инсталира тук. Браузърът върви в отделна услуга (selenium) и
# се ползва по мрежата през OPG_SELENIUM_REMOTE_URL. Така образът остава малък,
# ъпдейтът на браузъра не изисква пресъбиране, а браузърните задачи могат да се
# мащабират отделно от останалите.
# ══════════════════════════════════════════════════════════════════════════════

# ── Слой със зависимостите ───────────────────────────────────────────────────
FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# gcc е нужен само докато се строят колелата; в крайния образ го няма.
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY requirements.txt .
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip \
    && /opt/venv/bin/pip install -r requirements.txt


# ── Краен образ ──────────────────────────────────────────────────────────────
FROM python:3.12-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH" \
    OPG_DATA_DIR=/data

# tini подава сигналите правилно: без него Ctrl+C не спира Celery чисто.
# postgresql-client дава pg_isready за изчакването в entrypoint.
RUN apt-get update && apt-get install -y --no-install-recommends \
        tini \
        postgresql-client \
        locales \
    && sed -i '/bg_BG.UTF-8/s/^# //g' /etc/locale.gen \
    && locale-gen \
    && rm -rf /var/lib/apt/lists/*

# Кирилицата в логовете и в имената на файловете иска UTF-8 навсякъде.
ENV LANG=bg_BG.UTF-8 \
    LC_ALL=bg_BG.UTF-8

COPY --from=builder /opt/venv /opt/venv

# Работим като непривилегирован потребител — контейнерът пази лични данни.
RUN groupadd --gid 1000 opg \
    && useradd --uid 1000 --gid opg --create-home opg \
    && mkdir -p /data /app \
    && chown -R opg:opg /data /app

WORKDIR /app
COPY --chown=opg:opg opg/ ./opg/
# Миграциите пътуват с образа: без тях заварена база не получава новите колони
# и приложението се чупи чак при първата заявка, която ги иска.
COPY --chown=opg:opg migrations/ ./migrations/
COPY --chown=opg:opg alembic.ini pyproject.toml requirements.txt README.md ./
COPY --chown=opg:opg docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

USER opg
VOLUME ["/data"]
EXPOSE 8000

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/entrypoint.sh"]
CMD ["api"]
