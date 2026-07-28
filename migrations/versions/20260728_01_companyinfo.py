"""Полета от справочното API: регистър, ЗДДС, СЕБРА и indent на лицето.

Първата миграция в хранилището. Дотук схемата се вдигаше само с create_all(),
което е достатъчно за празна база, но мълчаливо пропуска новите колони върху
вече напълнена — заварената инсталация просто получаваше
„column firms.registry_checked_at does not exist" при първата заявка.

ЗАЩО Е ИДЕМПОТЕНТНА. Двата начина за вдигане на схемата съжителстват: празна
база се създава от create_all() наведнъж (тоест ВЕЧЕ съдържа тези колони и се
подпечатва на тази ревизия), а заварена минава оттук. Между двете има и трети,
преходен случай — база, създадена с create_all() след добавянето на колоните,
но без подпечатване. Затова всяка стъпка първо пита какво вече съществува:
целта е крайното състояние, а не сляпото прилагане.

Revision ID: 20260728_01
Revises:
Create Date: 2026-07-28
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '20260728_01'
down_revision = None
branch_labels = None
depends_on = None

# ── Дружества ────────────────────────────────────────────────────────────────
# Двойки (наименование, тип), а не готови Column обекта: един Column принадлежи
# на таблица и повторното му ползване иска copy(), който е обявен за отпадащ.
FIRM_COLUMNS: tuple[tuple[str, sa.types.TypeEngine], ...] = (
    # Резултат от справката в регистъра. Отделно от gestapo_checked_at:
    # двата източника се пускат независимо и всеки помни своето.
    ('registry_checked_at', sa.DateTime(timezone=True)),
    ('registry_result', sa.String(16)),
    ('registry_error', sa.Text()),
    ('registry_source', sa.String(32)),
    ('legal_form', sa.String(64)),
    # Регистрация по ЗДДС. NULL значи „не е проверявано", а не „не е регистрирано".
    ('vat_number', sa.String(24)),
    ('vat_registered', sa.Boolean()),
    ('vat_status', sa.String(64)),
    # Плащания от държавния бюджет (СЕБРА). sebra_match_type казва колко е
    # сигурно свързването по наименование — без него сумата не бива да се ползва.
    ('sebra_checked_at', sa.DateTime(timezone=True)),
    ('sebra_total_eur', sa.Float()),
    ('sebra_total_bgn', sa.Float()),
    ('sebra_payments', sa.Integer()),
    ('sebra_first_date', sa.String(10)),
    ('sebra_last_date', sa.String(10)),
    ('sebra_match_type', sa.String(16)),
)

# ── Лица ─────────────────────────────────────────────────────────────────────
PERSON_INDENT = 'registry_indent'
PERSON_INDENT_INDEX = 'ix_persons_registry_indent'


def _column_names(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {column['name'] for column in inspector.get_columns(table)}


def _index_names(table: str) -> set[str]:
    # Безименен индекс е възможен по схемата на SQLAlchemy — пропускаме го,
    # защото и без това търсим индекс по конкретно име.
    inspector = sa.inspect(op.get_bind())
    return {name for index in inspector.get_indexes(table) if (name := index['name'])}


def upgrade() -> None:
    existing = _column_names('firms')
    for name, column_type in FIRM_COLUMNS:
        if name not in existing:
            op.add_column('firms', sa.Column(name, column_type))

    if PERSON_INDENT not in _column_names('persons'):
        op.add_column('persons', sa.Column(PERSON_INDENT, sa.String(64)))
    # Уникален, защото по него се разпознава едно и също лице между източниците.
    if PERSON_INDENT_INDEX not in _index_names('persons'):
        op.create_index(PERSON_INDENT_INDEX, 'persons', [PERSON_INDENT], unique=True)


def downgrade() -> None:
    if PERSON_INDENT_INDEX in _index_names('persons'):
        op.drop_index(PERSON_INDENT_INDEX, table_name='persons')
    if PERSON_INDENT in _column_names('persons'):
        op.drop_column('persons', PERSON_INDENT)

    existing = _column_names('firms')
    for name, _ in reversed(FIRM_COLUMNS):
        if name in existing:
            op.drop_column('firms', name)
