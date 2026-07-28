"""Износ към Excel с форматирането от старите скриптове.

Два файла:

    opg.data.xlsx       дружествата с участници, дълг, поръчки и финансирания
    persons_report.xlsx пълен профил на всеки участник от ядрото

Широкият формат „Участник N ..." се пази заради вече изградените навици за
работа с файловете. Разликата е, че вече не е носител на данните, а само
представяне: броят колони се определя от най-многолюдното дружество, вместо
да реже мълчаливо на тридесет.
"""
from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from opg.constants import GRANT_BY_KEY, GRANT_SOURCES, GROUP_COLORS
from opg.db.models import Firm, NetworkNode, NetworkRun, Participation, Project, ProjectFirm
from opg.logging_utils import get_logger
from opg.services.nap import debts_for_project

log = get_logger(__name__)

# Горна граница на колоните с участници. Дружества с повече вписани лица
# съществуват, но таблица с петстотин колони не се отваря.
MAX_PEOPLE_COLUMNS = 60

HEADER_FILL = PatternFill('solid', start_color='1F4E79')
HEADER_FONT = Font(bold=True, color='FFFFFF', name='Calibri', size=10)
BODY_FONT = Font(name='Calibri', size=10)
CENTER = Alignment(horizontal='center', vertical='center')
LEFT = Alignment(horizontal='left', vertical='center')
RIGHT = Alignment(horizontal='right', vertical='center')
THIN_BORDER = Border(
    left=Side(style='thin'), right=Side(style='thin'),
    top=Side(style='thin'), bottom=Side(style='thin'),
)

COLOR_DEBTOR = 'FFCCCC'
COLOR_CLEAN = 'CCFFCC'
COLOR_SIGMA = 'CCEBFF'
MONEY_FORMAT = '#,##0.00'

# Заглавия, които се ползват и при подредбата, и при форматирането.
COL_FIRM = 'Фирма'
COL_EIK = 'ЕИК'
COL_STATUS = 'Статус'
COL_DEBTOR = 'Длъжник към НАП'
COL_NAP_BGN = 'НАП сума (лв)'
COL_NAP_EUR = 'НАП сума (евро)'
COL_NAP_TD = 'НАП териториална дирекция'
COL_NAP_DATE = 'НАП дата в списъка'
COL_SIGMA = 'SIGMA участие'
COL_SIGMA_EUR = 'SIGMA обща сума (€)'
COL_SIGMA_LINK = 'SIGMA линк'
COL_GRANTS_TOTAL = 'Финансирания общо (€)'

# Колко колони заема всеки цветен блок при оцветяването на реда.
NAP_BLOCK_WIDTH = 5
SIGMA_BLOCK_WIDTH = 7
# Полета на един участник в широкия формат.
PERSON_FIELDS = 5


def _style_header(sheet: Worksheet, columns: int) -> None:
    for index in range(1, columns + 1):
        cell = sheet.cell(row=1, column=index)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = CENTER
    sheet.freeze_panes = 'A2'


def _autosize(sheet: Worksheet, widths: dict[str, int], headers: list[str]) -> None:
    for name, width in widths.items():
        if name in headers:
            sheet.column_dimensions[get_column_letter(headers.index(name) + 1)].width = width


# ══════════════════════════════════════════════════════════════════════════════
# ДРУЖЕСТВА
# ══════════════════════════════════════════════════════════════════════════════
def export_firms_workbook(
    db: Session,
    project: Project,
    run: NetworkRun,
    path: Path,
) -> Path:
    """Дружествата с всичко събрано за тях.

    Цветовете следват старата логика: червено за длъжници, зелено за чисти,
    синьо за спечелени обществени поръчки.
    """
    firms = list(
        db.scalars(
            select(Firm)
            .join(ProjectFirm, ProjectFirm.firm_id == Firm.id)
            .where(ProjectFirm.project_id == project.id)
            .options(
                selectinload(Firm.grants),
                selectinload(Firm.participations).selectinload(Participation.person),
            )
            .order_by(Firm.name)
        )
    )
    debts = debts_for_project(db, project, run.nap_list_id)

    people_per_firm = {firm.id: _merge_firm_people(firm) for firm in firms}
    max_people = _people_column_count(people_per_firm)
    headers = _firm_headers(max_people)

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Фирми'
    sheet.append(headers)
    for firm in firms:
        sheet.append(
            _firm_row(firm, debts.get(firm.eik), people_per_firm[firm.id], max_people)
        )

    _style_header(sheet, len(headers))
    _style_firm_rows(sheet, headers)
    _autosize(sheet, {
        COL_FIRM: 45, COL_EIK: 14, COL_STATUS: 20,
        COL_DEBTOR: 18, COL_NAP_BGN: 18, COL_NAP_EUR: 18,
        COL_NAP_TD: 24, COL_NAP_DATE: 20,
        COL_SIGMA: 16, COL_SIGMA_EUR: 20, COL_SIGMA_LINK: 40,
        COL_GRANTS_TOTAL: 20,
    }, headers)
    sheet.auto_filter.ref = sheet.dimensions

    _add_metadata_sheet(workbook, project, run, len(firms), len(debts))
    _add_top_debtors_sheet(workbook, firms, debts)

    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)
    log.info('opg.data.xlsx — %d дружества, до %d участници на ред', len(firms), max_people)
    return path


# ── Съставяне на реда ────────────────────────────────────────────────────────
def _merge_firm_people(firm: Firm) -> list[tuple[str, str, str, str, int | None]]:
    """Участниците на едно дружество, по един ред на лице.

    Едно лице често заема повече от един слот (Управител И Едноличен
    собственик). Тук слотовете се сливат в един запис, а ролите се събират.
    Връща (име, ЕГН, person_id, роли, брой организации).
    """
    merged: dict[int, dict[str, object]] = {}
    for participation in firm.participations:
        person = participation.person
        entry = merged.setdefault(
            person.id,
            {
                'name': person.name,
                'egn': person.egn or '',
                'pid': person.gestapo_id or '',
                'roles': set(),
                'org_count': participation.org_count,
            },
        )
        if participation.role:
            entry['roles'].add(participation.role)  # type: ignore[union-attr]
        if participation.org_count is not None:
            entry['org_count'] = participation.org_count

    return [
        (
            str(entry['name']),
            str(entry['egn']),
            str(entry['pid']),
            '; '.join(sorted(entry['roles'])),  # type: ignore[arg-type]
            entry['org_count'],  # type: ignore[misc]
        )
        for entry in merged.values()
    ]


def _people_column_count(people_per_firm: dict[int, list]) -> int:
    """Колко групи колони за участници са нужни, с таван и предупреждение."""
    largest = max((len(people) for people in people_per_firm.values()), default=0)
    truncated = sum(
        1 for people in people_per_firm.values() if len(people) > MAX_PEOPLE_COLUMNS
    )
    if truncated:
        log.warning(
            '%d дружества имат над %d участници — в таблицата влизат първите %d. '
            'Пълните данни остават в базата.',
            truncated, MAX_PEOPLE_COLUMNS, MAX_PEOPLE_COLUMNS,
        )
    return min(largest, MAX_PEOPLE_COLUMNS)


def _firm_headers(max_people: int) -> list[str]:
    """Заглавният ред на листа с дружествата."""
    headers = [
        COL_FIRM, COL_EIK, COL_STATUS, 'Брой участници',
        COL_DEBTOR, COL_NAP_BGN, COL_NAP_EUR, COL_NAP_TD, COL_NAP_DATE,
        COL_SIGMA, COL_SIGMA_EUR, 'SIGMA брой договори', 'SIGMA брой институции',
        'SIGMA основен сектор', 'SIGMA период', COL_SIGMA_LINK,
        COL_GRANTS_TOTAL,
    ]
    for source in GRANT_SOURCES:
        headers += [source.amount_column, source.count_column]
    for index in range(1, max_people + 1):
        headers += [
            f'Участник {index} име',
            f'Участник {index} ЕГН',
            f'Участник {index} person_id',
            f'Участник {index} роля',
            f'Участник {index} брой орг.',
        ]
    return headers


def _firm_row(
    firm: Firm,
    debt,
    people: list[tuple[str, str, str, str, int | None]],
    max_people: int,
) -> list[object]:
    """Един ред от листа с дружествата."""
    grants = {grant.source_key: grant for grant in firm.grants}
    visible = people[:max_people]

    row: list[object] = [
        firm.name,
        firm.eik,
        firm.status,
        len(people),
        'ДА' if debt else 'НЕ',
        debt.amount_bgn if debt else None,
        debt.amount_eur if debt else None,
        debt.territorial_directorate if debt else '',
        debt.listed_on if debt else '',
        _sigma_label(firm),
        firm.sigma_total_eur,
        firm.sigma_contracts,
        firm.sigma_institutions,
        firm.sigma_sector or '',
        firm.sigma_period or '',
        firm.sigma_url or '',
        firm.grants_total_eur,
    ]
    for source in GRANT_SOURCES:
        grant = grants.get(source.key)
        row += [
            grant.amount_eur if grant else None,
            grant.project_count if grant else None,
        ]
    for name, egn, pid, roles, org_count in visible:
        row += [name, egn, pid, roles, org_count]
    row += [None] * ((max_people - len(visible)) * PERSON_FIELDS)
    return row


def _style_firm_rows(sheet: Worksheet, headers: list[str]) -> None:
    """Оцветява редовете: червено за длъжници, зелено за чисти, синьо за поръчки."""
    debtor_column = headers.index(COL_DEBTOR) + 1
    sigma_column = headers.index(COL_SIGMA) + 1
    money_columns = [
        index + 1
        for index, name in enumerate(headers)
        if '(лв)' in name or '(евро)' in name or '(€)' in name
    ]
    debtor_fill = PatternFill('solid', start_color=COLOR_DEBTOR)
    clean_fill = PatternFill('solid', start_color=COLOR_CLEAN)
    sigma_fill = PatternFill('solid', start_color=COLOR_SIGMA)

    for row_index in range(2, sheet.max_row + 1):
        for column_index in (debtor_column, sigma_column):
            cell = sheet.cell(row=row_index, column=column_index)
            cell.alignment = CENTER
            cell.border = THIN_BORDER

        if sheet.cell(row=row_index, column=debtor_column).value == 'ДА':
            for offset in range(NAP_BLOCK_WIDTH):
                sheet.cell(row=row_index, column=debtor_column + offset).fill = debtor_fill
        else:
            sheet.cell(row=row_index, column=debtor_column).fill = clean_fill

        if sheet.cell(row=row_index, column=sigma_column).value == 'ДА':
            for offset in range(SIGMA_BLOCK_WIDTH):
                sheet.cell(row=row_index, column=sigma_column + offset).fill = sigma_fill

        for column_index in money_columns:
            cell = sheet.cell(row=row_index, column=column_index)
            if cell.value is not None:
                cell.number_format = MONEY_FORMAT
                cell.alignment = RIGHT


def _sigma_label(firm: Firm) -> str:
    if firm.sigma_checked_at is None:
        return ''
    if firm.sigma_error:
        return f'ГРЕШКА: {firm.sigma_error[:60]}'
    return 'ДА' if firm.sigma_participates else 'НЕ'


def _add_metadata_sheet(
    workbook: Workbook,
    project: Project,
    run: NetworkRun,
    firm_count: int,
    debtor_count: int,
) -> None:
    """Лист с произхода на данните — без него числата не могат да се защитят."""
    sheet = workbook.create_sheet('Метаданни')
    totals = run.totals or {}
    rows = [
        ('Проучване:', project.name),
        ('Машинно име:', project.slug),
        ('Дълбочина на справките:', project.source_depth or 'непосочена'),
        ('Анализ №:', run.id),
        ('Генериран на:', totals.get('generated', '')),
        ('MIN_FIRMS:', run.min_firms),
        ('MIN_SHARED:', run.min_shared),
        ('Курс BGN/EUR:', run.bgn_eur_rate),
        ('Списък на НАП:', run.nap_list_id or 'няма'),
        ('Дружества:', firm_count),
        ('Длъжници:', debtor_count),
        ('Лица в ядрото:', run.node_count),
        ('Връзки:', run.edge_count),
        ('Обхват (бележки):', project.scope_notes or ''),
    ]
    for index, (label, value) in enumerate(rows, 1):
        sheet.cell(index, 1).value = label
        sheet.cell(index, 1).font = Font(bold=True, name='Calibri')
        sheet.cell(index, 2).value = value
        sheet.cell(index, 2).font = BODY_FONT
    sheet.column_dimensions['A'].width = 30
    sheet.column_dimensions['B'].width = 60


def _add_top_debtors_sheet(workbook: Workbook, firms: list[Firm], debts: dict) -> None:
    sheet = workbook.create_sheet('Топ длъжници')
    headers = ['Фирма', 'ЕИК', 'Статус', 'НАП сума (лв)', 'НАП сума (евро)',
               'НАП ТД', 'В списъка от']
    sheet.append(headers)

    rows = sorted(
        ((firm, debts[firm.eik]) for firm in firms if firm.eik in debts),
        key=lambda pair: pair[1].amount_eur,
        reverse=True,
    )
    for firm, debt in rows:
        sheet.append([
            firm.name, firm.eik, firm.status,
            debt.amount_bgn, debt.amount_eur,
            debt.territorial_directorate, debt.listed_on,
        ])

    _style_header(sheet, len(headers))
    for row_index in range(2, sheet.max_row + 1):
        for column_index in (4, 5):
            cell = sheet.cell(row=row_index, column=column_index)
            cell.number_format = MONEY_FORMAT
            cell.font = Font(name='Calibri', size=10, bold=True, color='CC0000')
    _autosize(sheet, {
        'Фирма': 45, 'ЕИК': 14, 'Статус': 20,
        'НАП сума (лв)': 18, 'НАП сума (евро)': 18, 'НАП ТД': 22, 'В списъка от': 18,
    }, headers)


# ══════════════════════════════════════════════════════════════════════════════
# УЧАСТНИЦИ
# ══════════════════════════════════════════════════════════════════════════════
PERSON_HEADERS = [
    'Пълно_име', 'Person_ID', 'ЕГН', 'Група',
    'Брой_фирми_общо', 'Активни_фирми', 'Неактивни_заличени', '%_Неактивни',
    'НАП_дълг_(лв)', 'НАП_дълг_(€)', 'НАП_фирми_длъжници',
    'Поръчки_(€)', 'Поръчки_фирми',
    'Еврофондове_(€)', 'ДФЗ_(€)', 'Грантове_(€)',
    'Роли', 'ЕИК_на_фирмите',
]


def export_persons_report(db: Session, run: NetworkRun, path: Path) -> Path:
    """Пълният профил на всеки участник от ядрото, оцветен по група."""
    nodes = list(
        db.scalars(
            select(NetworkNode)
            .where(NetworkNode.run_id == run.id)
            .order_by(NetworkNode.firms_total.desc(), NetworkNode.nap_eur.desc())
        )
    )

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Участници'
    sheet.append(PERSON_HEADERS)

    for node in nodes:
        sheet.append([
            node.label,
            node.gestapo_id or '',
            node.egn or '',
            node.group,
            node.firms_total,
            node.firms_active,
            node.firms_inactive,
            round(node.firms_inactive / max(node.firms_total, 1) * 100, 1),
            round(node.nap_bgn, 2),
            round(node.nap_eur, 2),
            node.nap_firms,
            round(node.sigma_eur, 2),
            node.sigma_firms,
            round(node.eu_eur, 2),
            round(node.dfz_eur, 2),
            round(node.grant_eur, 2),
            node.roles or '',
            '; '.join(node.firm_eiks or []),
        ])

    _style_header(sheet, len(PERSON_HEADERS))

    group_column = PERSON_HEADERS.index('Група') + 1
    text_columns = {
        PERSON_HEADERS.index(name) + 1
        for name in ('Пълно_име', 'Роли', 'ЕИК_на_фирмите')
    }
    money_columns = [
        PERSON_HEADERS.index(name) + 1
        for name in PERSON_HEADERS if '(лв)' in name or '(€)' in name
    ]
    percent_column = PERSON_HEADERS.index('%_Неактивни') + 1

    for row_index in range(2, sheet.max_row + 1):
        group = sheet.cell(row=row_index, column=group_column).value
        background, foreground = GROUP_COLORS.get(str(group), ('FFFFFF', '000000'))
        fill = PatternFill('solid', start_color=background)
        font = Font(color=foreground, name='Calibri', size=10)
        for column_index in range(1, len(PERSON_HEADERS) + 1):
            cell = sheet.cell(row=row_index, column=column_index)
            cell.fill = fill
            cell.font = font
            cell.alignment = LEFT if column_index in text_columns else CENTER
        for column_index in money_columns:
            sheet.cell(row=row_index, column=column_index).number_format = MONEY_FORMAT
        sheet.cell(row=row_index, column=percent_column).number_format = '0.0'

    _autosize(sheet, {
        'Пълно_име': 35, 'Person_ID': 12, 'ЕГН': 14, 'Група': 14,
        'Брой_фирми_общо': 16, 'Активни_фирми': 14, 'Неактивни_заличени': 18,
        '%_Неактивни': 14,
        'НАП_дълг_(лв)': 18, 'НАП_дълг_(€)': 18, 'НАП_фирми_длъжници': 18,
        'Поръчки_(€)': 18, 'Поръчки_фирми': 14,
        'Еврофондове_(€)': 18, 'ДФЗ_(€)': 16, 'Грантове_(€)': 18,
        'Роли': 40, 'ЕИК_на_фирмите': 60,
    }, PERSON_HEADERS)
    sheet.auto_filter.ref = sheet.dimensions

    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)
    log.info('persons_report.xlsx — %d участника', len(nodes))
    return path


def grant_column_map() -> dict[str, str]:
    """Ключ на финансиращ → заглавие на колоната. За външни справки."""
    return {key: source.amount_column for key, source in GRANT_BY_KEY.items()}
