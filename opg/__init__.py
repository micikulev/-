"""Мрежов анализ на фирмени взаимосвързаности.

Пакетът заменя шестте самостоятелни скрипта с обща структура:

    opg.sources    – четене от външните източници (Сиела, gestapo, sigma, НАП)
    opg.db         – моделите в Postgres и сесиите към нея
    opg.services   – стъпките от конвейера, събрани в класа OPGPipeline
    opg.export     – Excel, Gephi CSV и HTML докладът
    opg.api        – HTTP интерфейс (FastAPI)
    opg.tasks      – дълги задачи през Celery
    opg.gui        – настолният импортьор (Tkinter), клиент на API-то
"""

__version__ = '2.0.0'
