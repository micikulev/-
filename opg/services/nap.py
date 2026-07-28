"""Внасяне и справки по списъка на длъжниците към НАП.

Заменя nap_check.py. Две разлики си струва да се знаят:

1.  Кръстосването вече не е стъпка, която дописва колони в Excel файл. Дългът
    е в отделна таблица и се свързва с дружествата при заявка — така един и
    същ набор фирми може да се погледне спрямо няколко публикации на списъка.

2.  nap_check.py презаписваше входния си файл (дедупликация и сортиране на
    opg.data.xlsx). Такава стъпка тук няма — уникалността на ЕИК е свойство
    на схемата, а не резултат от почистване след факта.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from opg.config import settings
from opg.db.models import Firm, NapDebt, NapList, Project, ProjectFirm
from opg.logging_utils import get_logger
from opg.sources.companyinfo import CompanyInfoClient, parse_debtors
from opg.sources.errors import SourceError
from opg.sources.nap import DebtorList, parse_debtors_file

log = get_logger(__name__)


@dataclass(slots=True)
class NapImportStats:
    nap_list_id: int
    label: str
    imported: int
    skipped: int
    has_bgn_amounts: bool
    total_eur: float

    def as_dict(self) -> dict[str, object]:
        return {
            'nap_list_id': self.nap_list_id,
            'label': self.label,
            'imported': self.imported,
            'skipped': self.skipped,
            'has_bgn_amounts': self.has_bgn_amounts,
            'total_eur': self.total_eur,
        }


class NapFileImportDisabled(RuntimeError):
    """Внасянето от файл е изключено, защото списъкът идва от справочното API."""


# Съобщението е едно за CLI, за API-то и за настолния клиент — така
# потребителят вижда една и съща причина, откъдето и да опита.
FILE_IMPORT_DISABLED_MESSAGE = (
    'Внасянето на dlazhnici.txt е изключено: справочното API е настроено и '
    'списъкът на длъжниците се взема оттам, където е винаги актуален. '
    'Пусни „opg nap sync". Ако все пак трябва да се внесе конкретен файл '
    '(например архивна публикация за сравнение), ползвай --force.'
)


def file_import_enabled() -> bool:
    """Разрешено ли е внасянето на списъка от изтеглен файл.

    Когато справочното API е настроено, файлът се изключва нарочно: два
    източника за едно и също нещо се разминават по актуалност, а датата на
    списъка определя актуалността на целия анализ. Мълчаливото ползване на
    по-стария би обявило погасен дълг за текущ.
    """
    return not settings.companyinfo_enabled


def import_debtor_list(
    db: Session,
    path: Path,
    replace: bool = True,
    force: bool = False,
) -> NapImportStats:
    """Внася публикация на списъка на длъжниците от изтеглен файл.

    replace=True изтрива предишен внос със същата дата, за да не се дублират
    редовете при повторно пускане върху същия файл.

    force заобикаля изключването при настроено справочно API — за внасяне на
    архивна публикация, каквато API-то не помни.
    """
    if not force and not file_import_enabled():
        raise NapFileImportDisabled(FILE_IMPORT_DISABLED_MESSAGE)
    return _persist_debtor_list(db, parse_debtors_file(path), replace=replace)


def import_debtors_from_api(
    db: Session,
    eiks: list[str] | None = None,
    replace: bool = True,
    client: CompanyInfoClient | None = None,
) -> NapImportStats:
    """Внася списъка на длъжниците през справочното API, вместо от файл.

    Резултатът е неразличим от вноса на файл: същата таблица, същото водене на
    версии, същият анализ. Спестява се тегленето и разархивирането на ръка.

    eiks ограничава отговора до конкретни дружества. Тогава вносът НЕ е пълна
    публикация и това се вижда в наименованието му — иначе по-късно някой би
    сметнал непълния списък за целия и би обявил дружество за нередовно, само
    защото не е било в обхвата на заявката.
    """
    owns_client = client is None
    api = client or CompanyInfoClient()
    try:
        parsed = parse_debtors(api.debtors(eiks=eiks))
    finally:
        if owns_client:
            api.close()

    label = parsed.label
    if eiks:
        label = f'{label} (само {len(eiks)} дружества)'
    # Частичен внос не бива да замества пълна публикация за същата дата.
    return _persist_debtor_list(db, parsed, replace=replace and not eiks, label=label)


@dataclass(slots=True)
class NapSyncResult:
    """Изход от проверката „има ли нова публикация".

    imported=False НЕ е грешка: най-честият случай е, че наличната публикация е
    все още актуалната.
    """

    imported: bool
    reason: str
    remote_date: str = ''
    local_date: str = ''
    stats: NapImportStats | None = None

    def as_dict(self) -> dict[str, object]:
        # Подробностите за вноса стоят вложени, а не слети: NapImportStats също
        # има поле „imported" (брой редове), а тук то значи „имаше ли внос".
        # Слети, по-долното мълчаливо изяжда по-горното.
        return {
            'imported': self.imported,
            'reason': self.reason,
            'remote_date': self.remote_date,
            'local_date': self.local_date,
            'rows': self.stats.imported if self.stats is not None else 0,
            'label': self.stats.label if self.stats is not None else '',
            'list': self.stats.as_dict() if self.stats is not None else None,
        }


def sync_debtors(
    db: Session,
    client: CompanyInfoClient | None = None,
    force: bool = False,
) -> NapSyncResult:
    """Внася списъка на НАП САМО ако публикацията е по-нова от наличната.

    Правена е за повтаряща се задача и заради това не е просто „внеси пак".
    Две причини, всяка от които сама по себе си стига:

    1.  ВЪЗПРОИЗВОДИМОСТ. Повторният внос на същата публикация трие и създава
        наново реда в nap_lists, а network_runs.nap_list_id е с ON DELETE SET
        NULL. Един нощен внос би откачил мълчаливо всички досегашни анализи от
        списъка, с който са направени — точно това, срещу което е воденето на
        версии.

    2.  ЦЕНА. Пълният списък е около сто хиляди реда. Тук първо се пита евтината
        справка за състоянието коя е датата на публикацията и списъкът се тегли
        само когато наистина е нов.

    force=True тегли независимо от датата — за ръчно пускане, когато има
    съмнение, че внесеното е повредено.
    """
    owns_client = client is None
    api = client or CompanyInfoClient()
    try:
        remote_date = _remote_list_date(api)
        local = latest_nap_list(db)
        local_date = local.list_date if local is not None else None

        # Условието е едно, а не флаг и после проверка: така и типовата
        # проверка вижда, че вътре в клона двете дати не са None.
        if (
            not force
            and remote_date is not None
            and local_date is not None
            and remote_date <= local_date
        ):
            log.info(
                'Списъкът на НАП е актуален (публикация към %s) — няма нов внос.',
                local_date.strftime('%d.%m.%Y'),
            )
            return NapSyncResult(
                imported=False,
                reason='наличната публикация е актуалната',
                remote_date=remote_date.strftime('%d.%m.%Y'),
                local_date=local_date.strftime('%d.%m.%Y'),
            )

        # Неизвестна дата отсреща значи „не знаем" — тогава теглим. По-добре
        # излишен внос, отколкото пропусната публикация.
        reason = 'нова публикация' if remote_date is not None else 'непозната дата отсреща'
        if force:
            reason = 'изрично поискан внос'

        stats = import_debtors_from_api(db, client=api)
        return NapSyncResult(
            imported=True,
            reason=reason,
            remote_date=remote_date.strftime('%d.%m.%Y') if remote_date else '',
            local_date=local_date.strftime('%d.%m.%Y') if local_date else '',
            stats=stats,
        )
    finally:
        if owns_client:
            api.close()


def _remote_list_date(client: CompanyInfoClient) -> date | None:
    """Датата на публикацията, която справочното API държи в момента."""
    from opg.sources.companyinfo.public_money import parse_list_date

    try:
        payload = client.stats()
    except SourceError as exc:
        log.warning('Състоянието на справочното API не се чете: %s', exc)
        return None
    local_db = payload.get('local_db')
    if not isinstance(local_db, dict):
        return None
    return parse_list_date(local_db.get('nra_through'))


def _persist_debtor_list(
    db: Session,
    parsed: DebtorList,
    replace: bool = True,
    label: str | None = None,
) -> NapImportStats:
    """Записва разчетена публикация, независимо откъде е дошла."""
    if replace and parsed.list_date is not None:
        existing = db.scalars(
            select(NapList).where(NapList.list_date == parsed.list_date)
        ).all()
        for old in existing:
            log.info('Изтривам предишен внос за същата дата: %s', old.label)
            db.delete(old)
        db.flush()

    nap_list = NapList(
        label=label or parsed.label,
        list_date=parsed.list_date,
        source_file=parsed.source_file,
        row_count=len(parsed.records),
        skipped_count=parsed.skipped,
        has_bgn_amounts=parsed.has_bgn_amounts,
    )
    db.add(nap_list)
    db.flush()

    # Един ЕИК може да се срещне в няколко териториални дирекции — пазим
    # най-големия дълг, защото ключът (списък, ЕИК) е уникален.
    by_eik: dict[str, NapDebt] = {}
    for record in parsed.records:
        current = by_eik.get(record.eik)
        if current is not None and current.amount_eur >= record.amount_eur:
            continue
        by_eik[record.eik] = NapDebt(
            nap_list_id=nap_list.id,
            eik=record.eik,
            firm_name=record.firm_name,
            territorial_directorate=record.territorial_directorate,
            amount_bgn=record.amount_bgn,
            amount_eur=record.amount_eur,
            listed_on=record.listed_on,
        )

    db.add_all(by_eik.values())
    db.flush()

    log.info('Внесени %d длъжници от %s', len(by_eik), nap_list.label)
    return NapImportStats(
        nap_list_id=nap_list.id,
        label=nap_list.label,
        imported=len(by_eik),
        skipped=parsed.skipped,
        has_bgn_amounts=parsed.has_bgn_amounts,
        total_eur=round(sum(d.amount_eur for d in by_eik.values()), 2),
    )


def latest_nap_list(db: Session) -> NapList | None:
    """Най-новата публикация на списъка."""
    return db.scalar(
        select(NapList).order_by(
            NapList.list_date.desc().nullslast(), NapList.imported_at.desc()
        ).limit(1)
    )


def list_nap_lists(db: Session) -> list[NapList]:
    return list(
        db.scalars(
            select(NapList).order_by(
                NapList.list_date.desc().nullslast(), NapList.imported_at.desc()
            )
        )
    )


def debts_for_project(
    db: Session,
    project: Project,
    nap_list_id: int | None = None,
) -> dict[str, NapDebt]:
    """Дълговете на дружествата от проучването, индексирани по ЕИК.

    Без подаден списък се ползва най-новият внесен.
    """
    if nap_list_id is None:
        latest = latest_nap_list(db)
        if latest is None:
            return {}
        nap_list_id = latest.id

    rows = db.scalars(
        select(NapDebt)
        .join(Firm, Firm.eik == NapDebt.eik)
        .join(ProjectFirm, ProjectFirm.firm_id == Firm.id)
        .where(
            ProjectFirm.project_id == project.id,
            NapDebt.nap_list_id == nap_list_id,
        )
    )
    return {debt.eik: debt for debt in rows}


def debtor_summary(db: Session, project: Project, nap_list_id: int | None = None) -> dict[str, object]:
    """Обобщение за проучването: колко длъжници и на каква стойност."""
    debts = debts_for_project(db, project, nap_list_id)
    firm_count = db.scalar(
        select(func.count(ProjectFirm.id)).where(ProjectFirm.project_id == project.id)
    ) or 0
    return {
        'firms': firm_count,
        'debtors': len(debts),
        'total_bgn': round(sum(d.amount_bgn for d in debts.values()), 2),
        'total_eur': round(sum(d.amount_eur for d in debts.values()), 2),
        'coverage_pct': round(len(debts) / firm_count * 100, 1) if firm_count else 0.0,
    }
