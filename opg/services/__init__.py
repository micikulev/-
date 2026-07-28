"""Стъпките от конвейера.

Всяка стъпка е самостоятелна функция върху сесия към базата. OPGPipeline ги
събира в един обект с подредбата от ръководството.

OPGPipeline се внася отложено (PEP 562): самият той внася подмодулите на този
пакет и еager импорт тук би затворил кръг.
"""
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover — само за типовите проверки
    from opg.services.pipeline import OPGPipeline

__all__ = ['OPGPipeline']


def __getattr__(name: str):
    if name == 'OPGPipeline':
        from opg.services.pipeline import OPGPipeline as _OPGPipeline

        return _OPGPipeline
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
