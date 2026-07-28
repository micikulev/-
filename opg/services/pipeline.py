"""OPGPipeline — целият конвейер за едно проучване в един обект.

Шестте скрипта бяха свързани само по подредбата, в която човек ги пуска, и по
имената на файловете, които си подаваха. Тук зависимостта е явна: всички стъпки
работят върху едно проучване и една сесия към базата.

    from opg.db import session_scope
    from opg.services import OPGPipeline

    with session_scope() as db:
        pipeline = OPGPipeline.for_slug(db, 'obshtina-x')
        pipeline.ingest(Path('spravka.rtf'))
        pipeline.collect_all()
        pipeline.import_nap(Path('dlazhnici.txt'))
        pipeline.check_procurement()
        run = pipeline.build_network()
        files = pipeline.export_all(run.run_id)

Редът остава фиксиран по същество: анализът може да се направи само върху
събраното. Стъпките обаче са възобновими и повторяемостта им е безопасна —
всяка пропуска вече свършеното.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from opg.config import settings
from opg.db.models import Firm, Participation, Person, Project, ProjectFirm
from opg.logging_utils import get_logger, section
from opg.services import collect as collect_service
from opg.services import companyinfo as companyinfo_service
from opg.services import ingest as ingest_service
from opg.services import nap as nap_service
from opg.services import network as network_service
from opg.services import procurement as procurement_service
from opg.services.projects import create_project, get_project

log = get_logger(__name__)


@dataclass(slots=True)
class PipelineStatus:
    """Докъде е стигнало проучването."""

    project_slug: str
    project_name: str
    firms_total: int
    firms_depth0: int
    firms_depth1: int
    firms_gestapo_pending: int
    firms_sigma_pending: int
    firms_registry_pending: int
    firms_sebra_pending: int
    persons: int
    participations: int
    nap_list: str | None
    network_runs: int

    def as_dict(self) -> dict[str, object]:
        return {
            'project_slug': self.project_slug,
            'project_name': self.project_name,
            'firms_total': self.firms_total,
            'firms_depth0': self.firms_depth0,
            'firms_depth1': self.firms_depth1,
            'firms_gestapo_pending': self.firms_gestapo_pending,
            'firms_sigma_pending': self.firms_sigma_pending,
            'firms_registry_pending': self.firms_registry_pending,
            'firms_sebra_pending': self.firms_sebra_pending,
            'persons': self.persons,
            'participations': self.participations,
            'nap_list': self.nap_list,
            'network_runs': self.network_runs,
        }


class OPGPipeline:
    """Конвейерът за едно проучване."""

    def __init__(self, db: Session, project: Project) -> None:
        self.db = db
        self.project = project

    # ── Създаване ────────────────────────────────────────────────────────────
    @classmethod
    def for_slug(cls, db: Session, slug: str) -> OPGPipeline:
        """Отваря съществуващо проучване."""
        project = get_project(db, slug)
        if project is None:
            raise LookupError(f'Няма проучване с машинно име {slug!r}')
        return cls(db, project)

    @classmethod
    def create(
        cls,
        db: Session,
        name: str,
        slug: str | None = None,
        description: str | None = None,
        source_depth: int | None = None,
        scope_notes: str | None = None,
    ) -> OPGPipeline:
        """Създава ново проучване.

        source_depth и scope_notes не са украса: те записват до кое ниво са
        извадени справките и на какво основание е избрана всяка изходна фирма.
        Ако обхватът бъде оспорен, отговорът трябва да е записан някъде.
        """
        project = create_project(
            db,
            name=name,
            slug=slug,
            description=description,
            source_depth=source_depth,
            scope_notes=scope_notes,
        )
        return cls(db, project)

    # ── 1. Внасяне на справките ──────────────────────────────────────────────
    def ingest(
        self,
        path: Path,
        include_state_eiks: set[str] | None = None,
    ) -> ingest_service.IngestStats:
        """Внася справка за фирмени взаимосвързаности (.rtf/.txt/.docx)."""
        section(log, f'ВНАСЯНЕ НА {path.name}')
        stats = ingest_service.ingest_file(self.db, self.project, path, include_state_eiks)
        self.db.commit()
        return stats

    def ingest_legacy(self, path: Path) -> ingest_service.IngestStats:
        """Внася стар data.txt от предишни проучвания."""
        section(log, f'ВНАСЯНЕ НА СТАР data.txt: {path.name}')
        stats = ingest_service.ingest_legacy_data_txt(self.db, self.project, path)
        self.db.commit()
        return stats

    # ── 2. Обхождане на gestapo.bg ───────────────────────────────────────────
    def collect(
        self,
        depth: int = 0,
        force: bool = False,
        limit: int | None = None,
        progress: collect_service.ProgressCallback | None = None,
    ) -> collect_service.CollectStats:
        """Обхожда дружествата на дадена дълбочина (0 = справката, 1 = шапката)."""
        section(log, f'ЦИКЪЛ {depth + 1} — GESTAPO (ниво {depth})')
        return collect_service.collect_gestapo(
            self.db,
            self.project,
            depth=depth,
            force=force,
            limit=limit,
            progress=progress,
        )

    def collect_all(
        self,
        force: bool = False,
        progress: collect_service.ProgressCallback | None = None,
    ) -> dict[str, collect_service.CollectStats]:
        """Двата цикъла: първо справката, после откритите вложени дружества.

        Цикъл 2 се пуска само ако Цикъл 1 е открил вложени фирми. Без
        по-нататъшно разклоняване — иначе обхватът се разлива.
        """
        first = self.collect(depth=0, force=force, progress=progress)
        second = collect_service.CollectStats()
        if first.nested_found or collect_service.pending_firms(self.db, self.project, depth=1):
            second = self.collect(depth=1, force=force, progress=progress)
        else:
            log.info('Няма вложени дружества — Цикъл 2 се пропуска.')
        return {'cycle1': first, 'cycle2': second}

    # ── 2а. Справочно API ────────────────────────────────────────────────────
    # Не заменя обхождането на gestapo, а го допълва: оттук идват първичните
    # данни от регистъра, устойчивият идентификатор на лицето и ЗДДС; оттам —
    # пълните суми по финансиранията. Реда между двете няма значение.
    def collect_registry(
        self,
        force: bool = False,
        limit: int | None = None,
        collect_nested: bool = True,
        progress: companyinfo_service.ProgressCallback | None = None,
    ) -> companyinfo_service.RegistryStats:
        """Взема дружествата, вписаните лица и ЗДДС от справочното API."""
        section(log, 'РЕГИСТЪР — СПРАВОЧНО API')
        return companyinfo_service.collect_registry(
            self.db,
            self.project,
            force=force,
            limit=limit,
            collect_nested=collect_nested,
            progress=progress,
        )

    def collect_sebra(
        self,
        force: bool = False,
        limit: int | None = None,
        progress: companyinfo_service.ProgressCallback | None = None,
    ) -> companyinfo_service.SebraStats:
        """Проверява колко е платила държавата на дружествата (СЕБРА)."""
        section(log, 'ПЛАЩАНИЯ ОТ ДЪРЖАВНИЯ БЮДЖЕТ — СЕБРА')
        return companyinfo_service.collect_sebra(
            self.db,
            self.project,
            force=force,
            limit=limit,
            progress=progress,
        )

    # ── 3. Списък на длъжниците ──────────────────────────────────────────────
    def import_nap(
        self,
        path: Path,
        replace: bool = True,
        force: bool = False,
    ) -> nap_service.NapImportStats:
        """Внася публикация на списъка на НАП (глобална, не на проучване).

        При настроено справочно API внасянето от файл е изключено — виж
        nap_service.file_import_enabled.
        """
        section(log, f'ВНАСЯНЕ НА СПИСЪКА НА НАП: {path.name}')
        stats = nap_service.import_debtor_list(self.db, path, replace=replace, force=force)
        self.db.commit()
        return stats

    def import_nap_from_api(self, force: bool = False) -> nap_service.NapSyncResult:
        """Взема списъка на НАП през справочното API, вместо от изтеглен файл.

        Внася само нова публикация. Непроменената не се внася наново: това би
        откачило досегашните анализи от списъка, с който са направени.
        """
        section(log, 'ПРОВЕРКА ЗА НОВ СПИСЪК НА НАП')
        result = nap_service.sync_debtors(self.db, force=force)
        self.db.commit()
        return result

    def nap_summary(self, nap_list_id: int | None = None) -> dict[str, object]:
        """Колко от дружествата в проучването са длъжници и на каква стойност."""
        return nap_service.debtor_summary(self.db, self.project, nap_list_id)

    # ── 4. Обществени поръчки ────────────────────────────────────────────────
    def check_procurement(
        self,
        force: bool = False,
        limit: int | None = None,
        progress: procurement_service.ProgressCallback | None = None,
    ) -> procurement_service.ProcurementStats:
        """Проверява дружествата за спечелени обществени поръчки."""
        section(log, 'ОБЩЕСТВЕНИ ПОРЪЧКИ — SIGMA')
        return procurement_service.collect_procurement(
            self.db,
            self.project,
            force=force,
            limit=limit,
            progress=progress,
        )

    # ── 5. Мрежата ───────────────────────────────────────────────────────────
    def build_network(
        self,
        min_firms: int | None = None,
        min_shared: int | None = None,
        nap_list_id: int | None = None,
    ) -> network_service.NetworkResult:
        """Изгражда мрежата и я записва като анализ с фиксирани прагове."""
        section(log, 'ИЗГРАЖДАНЕ НА МРЕЖАТА')
        result = network_service.build_network(
            self.db,
            self.project,
            min_firms=min_firms,
            min_shared=min_shared,
            nap_list_id=nap_list_id,
        )
        self.db.commit()
        return result

    # ── 6. Износ ─────────────────────────────────────────────────────────────
    def export_all(self, run_id: int | None = None) -> dict[str, Path]:
        """Изнася всички файлове за даден анализ.

        Без подаден run_id се ползва последният анализ на проучването.
        """
        from opg.export import export_all

        section(log, 'ИЗНОС НА ФАЙЛОВЕТЕ')
        run = self._resolve_run(run_id)
        return export_all(self.db, self.project, run)

    def _resolve_run(self, run_id: int | None):
        if run_id is not None:
            run = network_service.get_run(self.db, run_id)
            if run is None or run.project_id != self.project.id:
                raise LookupError(f'Няма анализ #{run_id} в това проучване')
            return run
        run = network_service.latest_run(self.db, self.project)
        if run is None:
            raise LookupError(
                'Проучването няма нито един анализ — пусни build_network() първо'
            )
        return run

    # ── Целият конвейер ──────────────────────────────────────────────────────
    def run_full(
        self,
        spravki: list[Path] | None = None,
        nap_file: Path | None = None,
        include_state_eiks: set[str] | None = None,
        skip_procurement: bool = False,
        min_firms: int | None = None,
        min_shared: int | None = None,
    ) -> dict[str, object]:
        """Изпълнява целия конвейер от край до край.

        Удобно за CLI и за еднократни пускания. При обхождане на хиляди
        дружества по-добре пускай стъпките поотделно през Celery — така
        блокирането от източник пренасрочва само засегнатата стъпка.

        При настроено справочно API стъпките за регистъра и за СЕБРА се
        добавят, а списъкът на НАП се взема оттам; подаденият nap_file се
        пренебрегва, за да не се смесват два източника с различна актуалност.
        """
        report: dict[str, object] = {}

        for path in spravki or []:
            report[f'ingest:{path.name}'] = self.ingest(path, include_state_eiks).as_dict()

        # Справочното API е групово и евтино — минава преди обхождането на
        # gestapo, за да влезе то вече с попълнени наименования и статуси.
        if settings.companyinfo_enabled:
            report['registry'] = self.collect_registry().as_dict()
            report['sebra'] = self.collect_sebra().as_dict()

        collected = self.collect_all()
        report['collect'] = {k: v.as_dict() for k, v in collected.items()}

        if settings.companyinfo_enabled:
            report['nap'] = self.import_nap_from_api().as_dict()
        elif nap_file is not None:
            report['nap'] = self.import_nap(nap_file).as_dict()

        if not skip_procurement:
            report['procurement'] = self.check_procurement().as_dict()

        result = self.build_network(min_firms=min_firms, min_shared=min_shared)
        report['network'] = result.totals
        report['exports'] = {k: str(v) for k, v in self.export_all(result.run_id).items()}
        return report

    # ── Състояние ────────────────────────────────────────────────────────────
    def status(self) -> PipelineStatus:
        """Докъде е стигнало проучването — за CLI, API и GUI."""
        db, project = self.db, self.project

        def count_firms(**filters: object) -> int:
            query = (
                select(func.count(Firm.id))
                .join(ProjectFirm, ProjectFirm.firm_id == Firm.id)
                .where(ProjectFirm.project_id == project.id)
            )
            if 'depth' in filters:
                query = query.where(ProjectFirm.depth == filters['depth'])
            if filters.get('gestapo_pending'):
                query = query.where(Firm.gestapo_checked_at.is_(None))
            if filters.get('sigma_pending'):
                query = query.where(Firm.sigma_checked_at.is_(None))
            if filters.get('registry_pending'):
                query = query.where(Firm.registry_checked_at.is_(None))
            if filters.get('sebra_pending'):
                query = query.where(Firm.sebra_checked_at.is_(None))
            return db.scalar(query) or 0

        participations = db.scalar(
            select(func.count(Participation.id))
            .join(ProjectFirm, ProjectFirm.firm_id == Participation.firm_id)
            .where(ProjectFirm.project_id == project.id)
        ) or 0
        persons = db.scalar(
            select(func.count(func.distinct(Person.id)))
            .select_from(Person)
            .join(Participation, Participation.person_id == Person.id)
            .join(ProjectFirm, ProjectFirm.firm_id == Participation.firm_id)
            .where(ProjectFirm.project_id == project.id)
        ) or 0

        latest_nap = nap_service.latest_nap_list(db)

        return PipelineStatus(
            project_slug=project.slug,
            project_name=project.name,
            firms_total=count_firms(),
            firms_depth0=count_firms(depth=0),
            firms_depth1=count_firms(depth=1),
            firms_gestapo_pending=count_firms(gestapo_pending=True),
            firms_sigma_pending=count_firms(sigma_pending=True),
            firms_registry_pending=count_firms(registry_pending=True),
            firms_sebra_pending=count_firms(sebra_pending=True),
            persons=persons,
            participations=participations,
            nap_list=latest_nap.label if latest_nap else None,
            network_runs=len(network_service.list_runs(db, project)),
        )

    def __repr__(self) -> str:
        return f'<OPGPipeline {self.project.slug}>'
