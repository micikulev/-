"""Команден интерфейс.

    opg init-db
    opg project create "Проучване Х" --depth 2
    opg project list
    opg project status proучване-h
    opg ingest proучване-h spravka.rtf
    opg registry proучване-h
    opg nap sync
    opg collect proучване-h --depth 0
    opg sigma proучване-h
    opg sebra proучване-h
    opg network proучване-h --min-firms 3 --min-shared 2
    opg export proучване-h

Без настроено справочно API стъпките `registry`, `sebra` и `nap sync` отпадат,
а списъкът на длъжниците се внася от изтеглен файл:

    opg nap import dlazhnici.txt

По подразбиране стъпките се изпълняват на място. С --async се пускат през
Celery и командата връща веднага — така обхождане на хиляди дружества не виси
на терминала.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from opg.config import settings
from opg.db.base import init_db, session_scope
from opg.logging_utils import configure_logging, get_logger
from opg.services import nap as nap_service
from opg.services.pipeline import OPGPipeline
from opg.services.projects import list_projects

log = get_logger(__name__)

app = typer.Typer(
    help='Мрежов анализ на фирмени взаимосвързаности',
    no_args_is_help=True,
    add_completion=False,
)
project_app = typer.Typer(help='Управление на проучванията', no_args_is_help=True)
nap_app = typer.Typer(help='Списъкът на длъжниците към НАП', no_args_is_help=True)
app.add_typer(project_app, name='project')
app.add_typer(nap_app, name='nap')


@app.callback()
def main() -> None:
    """Настройва логването и работните папки преди всяка команда."""
    configure_logging()
    settings.ensure_dirs()


def _echo_json(payload: object) -> None:
    typer.echo(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _require_companyinfo() -> None:
    """Спира командата, ако справочното API не е настроено."""
    if not settings.companyinfo_enabled:
        typer.secho(
            'Справочното API не е настроено — задай OPG_COMPANYINFO_URL и '
            'OPG_COMPANYINFO_TOKEN в .env.',
            fg=typer.colors.YELLOW,
        )
        raise typer.Exit(code=1)


# ══════════════════════════════════════════════════════════════════════════════
# СЛУЖЕБНИ
# ══════════════════════════════════════════════════════════════════════════════
@app.command('init-db')
def cmd_init_db() -> None:
    """Създава липсващите таблици в базата."""
    init_db()
    typer.secho('Схемата е готова.', fg=typer.colors.GREEN)


@app.command('worker')
def cmd_worker(
    queues: Annotated[str, typer.Option(help='Опашки, разделени със запетая')] = 'opg',
    concurrency: Annotated[int, typer.Option(help='Брой работни процеса')] = 2,
    loglevel: Annotated[str, typer.Option()] = 'info',
) -> None:
    """Пуска Celery worker (пряк път вместо дългата команда на celery)."""
    from opg.tasks.celery_app import celery_app

    celery_app.worker_main([
        'worker',
        '--queues', queues,
        '--concurrency', str(concurrency),
        '--loglevel', loglevel,
    ])


# ══════════════════════════════════════════════════════════════════════════════
# ПРОУЧВАНИЯ
# ══════════════════════════════════════════════════════════════════════════════
@project_app.command('create')
def cmd_project_create(
    name: Annotated[str, typer.Argument(help='Заглавие на проучването')],
    slug: Annotated[str | None, typer.Option(help='Машинно име')] = None,
    depth: Annotated[int | None, typer.Option(help='До кое ниво са справките (2 или 4)')] = None,
    notes: Annotated[str | None, typer.Option(help='На какво основание е избран обхватът')] = None,
) -> None:
    """Създава ново проучване."""
    with session_scope() as db:
        pipeline = OPGPipeline.create(
            db, name=name, slug=slug, source_depth=depth, scope_notes=notes
        )
        typer.secho(f'Създадено: {pipeline.project.slug}', fg=typer.colors.GREEN)


@project_app.command('list')
def cmd_project_list() -> None:
    """Изброява проучванията."""
    with session_scope() as db:
        for project in list_projects(db):
            typer.echo(f'{project.slug:30s} {project.name}')


@project_app.command('status')
def cmd_project_status(slug: str) -> None:
    """Показва докъде е стигнало проучването."""
    with session_scope() as db:
        _echo_json(OPGPipeline.for_slug(db, slug).status().as_dict())


# ══════════════════════════════════════════════════════════════════════════════
# КОНВЕЙЕРЪТ
# ══════════════════════════════════════════════════════════════════════════════
@app.command('ingest')
def cmd_ingest(
    slug: str,
    files: Annotated[list[Path], typer.Argument(help='Справки .rtf/.txt/.docx')],
    include_state: Annotated[
        list[str] | None,
        typer.Option('--include-state', help='ЕИК на 000-дружество, което да влезе'),
    ] = None,
    run_async: Annotated[bool, typer.Option('--async', help='През Celery')] = False,
) -> None:
    """Внася справки за фирмени взаимосвързаности."""
    if run_async:
        from opg.tasks import pipeline_tasks

        for path in files:
            task = pipeline_tasks.ingest_file_task.delay(slug, str(path), include_state or [])
            typer.echo(f'{path.name} → задача {task.id}')
        return

    with session_scope() as db:
        pipeline = OPGPipeline.for_slug(db, slug)
        for path in files:
            _echo_json(pipeline.ingest(path, set(include_state or [])).as_dict())


@app.command('preview')
def cmd_preview(file: Path) -> None:
    """Разчита справка и показва какво съдържа, без да пипа базата.

    Полезно за преглед на дружествата с ЕИК 000... преди внасяне.
    """
    from opg.services.ingest import preview_file

    parsed = preview_file(file)
    _echo_json({
        'firms': len(parsed.firms),
        'persons': parsed.person_count,
        'participations': parsed.participation_count,
        'skipped_lines': parsed.skipped_lines,
        'state_trees': [
            {'eik': t.eik, 'name': t.name, 'children': len(t.children)}
            for t in parsed.state_trees.values()
        ],
    })


@app.command('collect')
def cmd_collect(
    slug: str,
    depth: Annotated[int, typer.Option(help='0 = справката, 1 = вложените')] = 0,
    all_cycles: Annotated[bool, typer.Option('--all', help='И двата цикъла')] = False,
    force: Annotated[bool, typer.Option(help='Проверява наново и проверените')] = False,
    limit: Annotated[int | None, typer.Option(help='Само първите N (за проба)')] = None,
    run_async: Annotated[bool, typer.Option('--async', help='През Celery')] = False,
) -> None:
    """Обхожда gestapo.bg за участници, роли и финансирания."""
    if run_async:
        from opg.tasks import pipeline_tasks

        if all_cycles:
            result = pipeline_tasks.collect_gestapo_all_task.delay(slug, force)
        else:
            result = pipeline_tasks.collect_gestapo_task.delay(slug, depth, force, limit)
        typer.echo(f'Задача {result.id}')
        return

    with session_scope() as db:
        pipeline = OPGPipeline.for_slug(db, slug)
        if all_cycles:
            stats = pipeline.collect_all(force=force)
            _echo_json({k: v.as_dict() for k, v in stats.items()})
        else:
            _echo_json(pipeline.collect(depth=depth, force=force, limit=limit).as_dict())


@app.command('sigma')
def cmd_sigma(
    slug: str,
    force: Annotated[bool, typer.Option()] = False,
    limit: Annotated[int | None, typer.Option()] = None,
    run_async: Annotated[bool, typer.Option('--async')] = False,
) -> None:
    """Проверява дружествата за обществени поръчки."""
    if run_async:
        from opg.tasks import pipeline_tasks

        typer.echo(f'Задача {pipeline_tasks.collect_procurement_task.delay(slug, force, limit).id}')
        return

    with session_scope() as db:
        pipeline = OPGPipeline.for_slug(db, slug)
        _echo_json(pipeline.check_procurement(force=force, limit=limit).as_dict())


@app.command('registry')
def cmd_registry(
    slug: str,
    force: Annotated[bool, typer.Option(help='Проверява наново и проверените')] = False,
    limit: Annotated[int | None, typer.Option(help='Само първите N (за проба)')] = None,
    nested: Annotated[bool, typer.Option(help='Събира и вложените юридически лица')] = True,
    run_async: Annotated[bool, typer.Option('--async', help='През Celery')] = False,
) -> None:
    """Взема дружества, вписани лица и ЗДДС от справочното API."""
    _require_companyinfo()
    if run_async:
        from opg.tasks import pipeline_tasks

        task = pipeline_tasks.collect_registry_task.delay(slug, force, limit, nested)
        typer.echo(f'Задача {task.id}')
        return

    with session_scope() as db:
        pipeline = OPGPipeline.for_slug(db, slug)
        _echo_json(
            pipeline.collect_registry(force=force, limit=limit, collect_nested=nested).as_dict()
        )


@app.command('sebra')
def cmd_sebra(
    slug: str,
    force: Annotated[bool, typer.Option()] = False,
    limit: Annotated[int | None, typer.Option()] = None,
    run_async: Annotated[bool, typer.Option('--async')] = False,
) -> None:
    """Проверява колко е платила държавата на дружествата (СЕБРА)."""
    _require_companyinfo()
    if run_async:
        from opg.tasks import pipeline_tasks

        typer.echo(f'Задача {pipeline_tasks.collect_sebra_task.delay(slug, force, limit).id}')
        return

    with session_scope() as db:
        pipeline = OPGPipeline.for_slug(db, slug)
        _echo_json(pipeline.collect_sebra(force=force, limit=limit).as_dict())


@app.command('api-status')
def cmd_api_status() -> None:
    """Показва отговаря ли справочното API и колко пресни са данните му.

    Полезно преди анализ: старите данни не са грешка, но правят анализа стар.
    Адресът не се изписва — той е тайна и стои само в .env.
    """
    _require_companyinfo()
    from opg.sources.companyinfo import CompanyInfoClient

    with CompanyInfoClient() as client:
        if not client.healthy():
            typer.secho('Справочното API не отговаря.', fg=typer.colors.RED)
            raise typer.Exit(code=1)
        _echo_json(client.stats())


@nap_app.command('import')
def cmd_nap_import(
    file: Path,
    replace: Annotated[bool, typer.Option(help='Заменя предишен внос за същата дата')] = True,
    force: Annotated[
        bool,
        typer.Option(help='Внася файла и когато справочното API е настроено'),
    ] = False,
) -> None:
    """Внася публикация на списъка на длъжниците от изтеглен файл."""
    with session_scope() as db:
        try:
            stats = nap_service.import_debtor_list(db, file, replace=replace, force=force)
        except nap_service.NapFileImportDisabled as exc:
            typer.secho(str(exc), fg=typer.colors.YELLOW)
            raise typer.Exit(code=1) from exc
        _echo_json(stats.as_dict())


@nap_app.command('sync')
def cmd_nap_sync(
    force: Annotated[
        bool,
        typer.Option(help='Внася и когато публикацията не се е променила'),
    ] = False,
) -> None:
    """Проверява справочното API за нова публикация и я внася, ако има такава.

    Непроменена публикация НЕ се внася наново: това трие и създава наново реда
    в nap_lists, а всеки анализ сочи към конкретен ред. Повторният внос би
    откачил досегашните анализи от списъка, с който са направени.
    """
    _require_companyinfo()
    with session_scope() as db:
        _echo_json(nap_service.sync_debtors(db, force=force).as_dict())


@nap_app.command('list')
def cmd_nap_list() -> None:
    """Изброява внесените публикации."""
    with session_scope() as db:
        for nap_list in nap_service.list_nap_lists(db):
            marker = '' if nap_list.has_bgn_amounts else '  (само в евро)'
            typer.echo(f'#{nap_list.id:<4} {nap_list.label:<40} {nap_list.row_count:>7} реда{marker}')


@app.command('network')
def cmd_network(
    slug: str,
    min_firms: Annotated[int | None, typer.Option(help='Минимален брой участия за ядрото')] = None,
    min_shared: Annotated[int | None, typer.Option(help='Минимален брой общи дружества')] = None,
    nap_list_id: Annotated[int | None, typer.Option(help='Коя публикация на НАП')] = None,
    export: Annotated[bool, typer.Option(help='Да изнесе ли файловете веднага')] = True,
) -> None:
    """Изгражда мрежата.

    Праговете се записват заедно с резултата. Всяка тяхна промяна променя
    картината и трябва да се посочва във всеки публикуван материал.
    """
    with session_scope() as db:
        pipeline = OPGPipeline.for_slug(db, slug)
        result = pipeline.build_network(
            min_firms=min_firms, min_shared=min_shared, nap_list_id=nap_list_id
        )
        _echo_json(result.totals)
        if export and result.run_id is not None:
            _echo_json({k: str(v) for k, v in pipeline.export_all(result.run_id).items()})


@app.command('export')
def cmd_export(
    slug: str,
    run_id: Annotated[int | None, typer.Option(help='По подразбиране последният анализ')] = None,
) -> None:
    """Изнася Gephi CSV, Excel и HTML доклада за даден анализ."""
    with session_scope() as db:
        pipeline = OPGPipeline.for_slug(db, slug)
        _echo_json({k: str(v) for k, v in pipeline.export_all(run_id).items()})


@app.command('run-full')
def cmd_run_full(
    slug: str,
    spravki: Annotated[list[Path] | None, typer.Option('--spravka', help='Справка за внасяне')] = None,
    nap_file: Annotated[Path | None, typer.Option(help='dlazhnici.txt')] = None,
    skip_sigma: Annotated[bool, typer.Option(help='Пропуска обществените поръчки')] = False,
    min_firms: Annotated[int | None, typer.Option()] = None,
    min_shared: Annotated[int | None, typer.Option()] = None,
) -> None:
    """Изпълнява целия конвейер от край до край."""
    with session_scope() as db:
        pipeline = OPGPipeline.for_slug(db, slug)
        _echo_json(pipeline.run_full(
            spravki=list(spravki or []),
            nap_file=nap_file,
            skip_procurement=skip_sigma,
            min_firms=min_firms,
            min_shared=min_shared,
        ))


@app.command('gui')
def cmd_gui() -> None:
    """Пуска настолния импортьор (изисква Tkinter)."""
    from opg.gui.app import run

    run()


if __name__ == '__main__':
    app()
