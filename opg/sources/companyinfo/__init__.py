"""Четене от справочното API (собствен софтуер, отделна инсталация).

КАКВО Е ТОВА. Отделно наше приложение, което държи локално копие на публични
регистри и ги обслужва по HTTP: Търговският регистър (дружества, вписани лица
и роли), списъкът на длъжниците към НАП, регистрациите по ЗДДС и плащанията от
държавния бюджет през СЕБРА. Отговаря на групови заявки, не се обхожда с
браузър и не ни блокира.

ПОВЕРИТЕЛНОСТ. Адресът и ключът са тайни. Живеят единствено в .env
(OPG_COMPANYINFO_URL и OPG_COMPANYINFO_TOKEN) и не се логват — в съобщенията
за грешка се заместват с „<справочно API>". Никъде в кода, в документацията и
в изнесените файлове не бива да се появява нито адресът, нито ключът.

ДВА АДАПТЕРА
────────────
    registry      дружества, вписани лица и роли, ЗДДС, по избор финансиране;
                  и справка „в кои дружества участва това лице"
    public_money  списъкът на длъжниците към НАП и плащанията по СЕБРА

Адаптерите само разчитат отговорите до домейнните структури на проекта. Записът
в базата е в opg/services/companyinfo.py, както при gestapo и sigma.

МЯСТОТО ИМ ДО ДРУГИТЕ ИЗТОЧНИЦИ. Не заместват gestapo и sigma, а ги допълват:
идват от първичния регистър, носят устойчив идентификатор на лицето (indent) и
отговарят за стотици дружества наведнъж. Обществените поръчки (sigma) и пълните
суми по финансиранията (gestapo) остават извън обхвата им — виж коментара при
`FUNDING_AMOUNT_FIELDS` в registry.py.
"""
from opg.sources.companyinfo.client import MAX_BULK_ITEMS, CompanyInfoClient
from opg.sources.companyinfo.public_money import SebraRecord, parse_debtors, parse_sebra
from opg.sources.companyinfo.registry import (
    RegistryGrant,
    RegistryPerson,
    RegistrySnapshot,
    parse_company,
    parse_person_record,
)

__all__ = [
    'MAX_BULK_ITEMS',
    'CompanyInfoClient',
    'RegistryGrant',
    'RegistryPerson',
    'RegistrySnapshot',
    'SebraRecord',
    'parse_company',
    'parse_debtors',
    'parse_person_record',
    'parse_sebra',
]
