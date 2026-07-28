"""HTTP клиент към API-то — ползва се от настолния импортьор.

Нарочно е тънък: GUI-то не пипа базата и не разчита справки само̀. Така
работната станция няма нужда нито от достъп до Postgres, нито от Chrome, нито
от паролите за тях.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from opg.config import settings


class ApiError(RuntimeError):
    """Грешка, върната от API-то или от мрежата."""


@dataclass(slots=True)
class StateTree:
    """Дружество с ЕИК 000..., предложено за преглед."""

    eik: str
    name: str
    children: int


@dataclass(slots=True)
class Preview:
    """Какво съдържа качената справка."""

    upload_id: str
    filename: str
    firms: int
    persons: int
    participations: int
    skipped_lines: int
    state_trees: list[StateTree]


class OpgClient:
    """Клиент към API-то."""

    def __init__(self, base_url: str | None = None, timeout: int = 120) -> None:
        self.base_url = (base_url or settings.api_url).rstrip('/')
        self.prefix = settings.api_prefix
        self.timeout = timeout
        self.session = requests.Session()

    # ── Основа ───────────────────────────────────────────────────────────────
    def _url(self, path: str) -> str:
        return f'{self.base_url}{self.prefix}{path}'

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = self.session.request(
                method, self._url(path), timeout=self.timeout, **kwargs
            )
        except requests.RequestException as exc:
            raise ApiError(f'Няма връзка с API-то на {self.base_url}: {exc}') from exc

        if response.status_code >= 400:
            try:
                detail = response.json().get('detail', response.text)
            except ValueError:
                detail = response.text
            raise ApiError(f'HTTP {response.status_code}: {detail}')

        return response.json() if response.content else None

    # ── Служебни ─────────────────────────────────────────────────────────────
    def health(self) -> dict:
        try:
            response = self.session.get(f'{self.base_url}/health', timeout=10)
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            raise ApiError(f'API-то не отговаря на {self.base_url}: {exc}') from exc

    # ── Проучвания ───────────────────────────────────────────────────────────
    def list_projects(self) -> list[dict]:
        return self._request('GET', '/projects')

    def create_project(
        self,
        name: str,
        source_depth: int | None = None,
        scope_notes: str | None = None,
    ) -> dict:
        return self._request('POST', '/projects', json={
            'name': name,
            'source_depth': source_depth,
            'scope_notes': scope_notes,
        })

    def project_status(self, slug: str) -> dict:
        return self._request('GET', f'/projects/{slug}/status')

    # ── Справки ──────────────────────────────────────────────────────────────
    def upload_spravka(self, path: Path) -> Preview:
        """Качва справка и връща какво е разчетено в нея."""
        with path.open('rb') as handle:
            payload = self._request(
                'POST',
                '/uploads/spravka',
                files={'file': (path.name, handle, 'application/octet-stream')},
            )
        return Preview(
            upload_id=payload['upload_id'],
            filename=payload['filename'],
            firms=payload['firms'],
            persons=payload['persons'],
            participations=payload['participations'],
            skipped_lines=payload['skipped_lines'],
            state_trees=[StateTree(**tree) for tree in payload['state_trees']],
        )

    def ingest(self, slug: str, upload_id: str, include_state_eiks: list[str]) -> dict:
        return self._request('POST', f'/projects/{slug}/ingest', json={
            'upload_id': upload_id,
            'include_state_eiks': include_state_eiks,
        })

    # ── НАП ──────────────────────────────────────────────────────────────────
    def capabilities(self) -> dict:
        """Кои действия са налични в тази инсталация."""
        return self._request('GET', '/capabilities')

    def upload_nap(self, path: Path) -> dict:
        with path.open('rb') as handle:
            return self._request(
                'POST',
                '/nap/lists',
                files={'file': (path.name, handle, 'text/plain')},
            )

    def sync_nap(self, force: bool = False) -> dict:
        """Проверява справочното API за нова публикация на списъка."""
        return self._request('POST', '/nap/sync', params={'force': force})

    # ── Задачи ───────────────────────────────────────────────────────────────
    def job_by_task(self, celery_id: str) -> dict | None:
        try:
            return self._request('GET', f'/jobs/by-task/{celery_id}')
        except ApiError:
            return None

    def list_jobs(self, slug: str | None = None, limit: int = 12) -> list[dict]:
        query = f'?limit={limit}'
        if slug:
            query += f'&project_slug={slug}'
        return self._request('GET', f'/jobs{query}')

    def cancel_job(self, job_id: int) -> dict:
        """Прекратява текуща задача. Свършеното остава в базата."""
        return self._request('POST', f'/jobs/{job_id}/cancel')

    def delete_job(self, job_id: int, force: bool = False) -> None:
        """Изтрива записа на приключила задача. Събраните данни остават."""
        self._request('DELETE', f'/jobs/{job_id}?force={"true" if force else "false"}')

    def purge_jobs(self, slug: str | None = None) -> dict:
        """Изчиства записите на всички приключили задачи."""
        query = f'?project_slug={slug}' if slug else ''
        return self._request('DELETE', f'/jobs{query}')

    # ── Конвейер ─────────────────────────────────────────────────────────────
    def collect_gestapo(
        self,
        slug: str,
        depth: int = 0,
        force: bool = False,
        limit: int | None = None,
    ) -> dict:
        return self._request('POST', f'/projects/{slug}/collect/gestapo', json={
            'depth': depth, 'force': force, 'limit': limit,
        })

    def collect_sigma(
        self,
        slug: str,
        force: bool = False,
        limit: int | None = None,
    ) -> dict:
        return self._request('POST', f'/projects/{slug}/collect/sigma', json={
            'force': force, 'limit': limit,
        })

    def collect_registry(
        self,
        slug: str,
        force: bool = False,
        limit: int | None = None,
        collect_nested: bool = True,
    ) -> dict:
        return self._request('POST', f'/projects/{slug}/collect/registry', json={
            'force': force, 'limit': limit, 'collect_nested': collect_nested,
        })

    def collect_sebra(
        self,
        slug: str,
        force: bool = False,
        limit: int | None = None,
    ) -> dict:
        return self._request('POST', f'/projects/{slug}/collect/sebra', json={
            'force': force, 'limit': limit,
        })

    def build_network(
        self,
        slug: str,
        min_firms: int | None = None,
        min_shared: int | None = None,
        export: bool = True,
    ) -> dict:
        return self._request('POST', f'/projects/{slug}/network', json={
            'min_firms': min_firms,
            'min_shared': min_shared,
            'nap_list_id': None,
            'export': export,
        })

    # ── Анализи и файлове ────────────────────────────────────────────────────
    def list_runs(self, slug: str) -> list[dict]:
        return self._request('GET', f'/projects/{slug}/runs')

    def list_files(self, slug: str, run_id: int) -> list[dict]:
        return self._request('GET', f'/projects/{slug}/runs/{run_id}/files')

    def export_run(self, slug: str, run_id: int) -> dict:
        return self._request('POST', f'/projects/{slug}/runs/{run_id}/export')

    def download_file(self, slug: str, run_id: int, kind: str, target: Path) -> Path:
        """Изтегля изнесен файл на диска.

        ВНИМАНИЕ: изнесените файлове съдържат ЕГН. Записвай ги само на място,
        което не се синхронизира навън и не влиза в хранилището.
        """
        url = self._url(f'/projects/{slug}/runs/{run_id}/files/{kind}')
        try:
            with self.session.get(url, timeout=self.timeout, stream=True) as response:
                if response.status_code >= 400:
                    raise ApiError(f'HTTP {response.status_code}: {response.text[:200]}')
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open('wb') as handle:
                    for chunk in response.iter_content(chunk_size=1 << 20):
                        handle.write(chunk)
        except requests.RequestException as exc:
            raise ApiError(f'Изтеглянето се провали: {exc}') from exc
        return target

    def close(self) -> None:
        self.session.close()
