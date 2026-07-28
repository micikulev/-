#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════════════
# Стартова точка на контейнера.
#
#   api              вдига HTTP интерфейса
#   worker           работник за обхожданията и анализа
#   worker-browser   работник само за браузърните задачи (sigma)
#   beat             планировчик на Celery
#   cli ...          еднократна команда, например: cli project list
#
# Всичко друго се изпълнява както е подадено.
# ══════════════════════════════════════════════════════════════════════════════
set -euo pipefail

wait_for_postgres() {
    # Изчакваме базата, защото depends_on пуска контейнера, а не готовността ѝ.
    local url="${OPG_DATABASE_URL:-}"
    if [[ -z "$url" ]]; then
        return 0
    fi

    # postgresql+psycopg://user:pass@host:port/db → host и port
    local hostport="${url#*@}"
    hostport="${hostport%%/*}"
    local host="${hostport%%:*}"
    local port="${hostport##*:}"
    [[ "$port" == "$host" ]] && port=5432

    echo "Изчакване на Postgres на ${host}:${port} ..."
    for _ in $(seq 1 60); do
        if pg_isready -h "$host" -p "$port" -q; then
            echo "Postgres е готов."
            return 0
        fi
        sleep 1
    done

    echo "Postgres не отговори за 60 секунди." >&2
    return 1
}

case "${1:-api}" in
    api)
        wait_for_postgres
        # Схемата се създава от самото приложение при старт (lifespan).
        exec uvicorn opg.api.main:app \
            --host 0.0.0.0 \
            --port "${OPG_API_PORT:-8000}" \
            --proxy-headers \
            --forwarded-allow-ips '*'
        ;;

    worker)
        wait_for_postgres
        exec celery -A opg.tasks.celery_app:celery_app worker \
            --queues "${OPG_QUEUES:-opg}" \
            --concurrency "${OPG_CONCURRENCY:-2}" \
            --loglevel "${OPG_LOG_LEVEL:-info}" \
            --hostname "worker@%h"
        ;;

    worker-browser)
        wait_for_postgres
        # Браузърните задачи са бавни и тежки — по един процес на контейнер.
        exec celery -A opg.tasks.celery_app:celery_app worker \
            --queues "${OPG_QUEUES:-opg-browser}" \
            --concurrency "${OPG_CONCURRENCY:-1}" \
            --loglevel "${OPG_LOG_LEVEL:-info}" \
            --hostname "browser@%h"
        ;;

    beat)
        wait_for_postgres
        # Състоянието отива в тома, а не в образа: иначе рестартът губи кога
        # за последно е пускана всяка задача и разписанието тръгва отначало.
        exec celery -A opg.tasks.celery_app:celery_app beat \
            --schedule "${OPG_DATA_DIR:-/data}/celerybeat-schedule" \
            --loglevel "${OPG_LOG_LEVEL:-info}"
        ;;

    cli)
        wait_for_postgres
        shift
        exec python -m opg.cli "$@"
        ;;

    *)
        exec "$@"
        ;;
esac
