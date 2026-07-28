"""Настолен клиент за целия конвейер (Tkinter).

Работи еднакво на Linux, Windows и macOS. Различията, които чупеха стария
import_data.py извън Windows, са премахнати:

  • няма твърдо зададени пътища и шрифтове
  • дългите операции вървят в отделна нишка, за да не замръзва прозорецът
  • разчитането, обхождането и анализът стават в API-то, не тук

Прозорецът само поставя задачи и следи напредъка им. Затова работната станция
няма нужда нито от достъп до Postgres, нито от инсталиран Chrome, нито от
паролите за тях.

Пуска се с:  opg gui      (или python -m opg.gui)
"""
from __future__ import annotations

import queue
import sys
import threading
import traceback
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

from opg.config import settings
from opg.gui.client import ApiError, OpgClient, Preview

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
except ImportError:  # pragma: no cover — липсващ системен пакет
    print(
        'Липсва Tkinter. Инсталирай го със системния пакетен мениджър:\n'
        '  Debian/Ubuntu : sudo apt install python3-tk\n'
        '  Fedora        : sudo dnf install python3-tkinter\n'
        '  Arch          : sudo pacman -S tk',
        file=sys.stderr,
    )
    raise

SPRAVKA_FILETYPES = [
    ('Справки', '*.rtf *.txt *.docx'),
    ('RTF', '*.rtf'),
    ('Текстови', '*.txt'),
    ('Word', '*.docx'),
    ('Всички файлове', '*'),
]

PADDING = 10

# През колко да се опреснява списъкът със задачи (милисекунди).
POLL_ACTIVE_MS = 3000
POLL_IDLE_MS = 12000
ACTIVE_STATES = frozenset({'pending', 'running', 'rate_limited'})

# Знаци в последната колона на таблицата със задачите. Treeview не поддържа
# вградени бутони, затова щракване върху знака върши работата им.
CANCEL_GLYPH = '⏹'
DELETE_GLYPH = '✕'

STATE_LABELS = {
    'pending': 'чака',
    'running': 'работи',
    'rate_limited': 'блокирани сме — чака',
    'done': 'готово',
    'failed': 'провалена',
    'cancelled': 'спряна',
}

KIND_LABELS = {
    'ingest': 'внасяне на справка',
    'import_nap': 'внасяне на НАП',
    'sync_nap': 'проверка за нов списък на НАП',
    'collect_gestapo': 'обхождане gestapo',
    'collect_sigma': 'обществени поръчки',
    'collect_registry': 'регистър (справочно API)',
    'collect_sebra': 'плащания по СЕБРА',
    'build_network': 'изграждане на мрежата',
    'export': 'износ на файловете',
    'run_full': 'целият конвейер',
}


INVALID_VALUE_TITLE = 'Невалидна стойност'

# Подсказките до бутона за списъка на НАП — по една на всеки източник.
NAP_HINT_FILE = 'Справките носят обхвата; списъкът на НАП определя актуалността му.'
NAP_HINT_API = 'Списъкът идва от справочното API. Тегли се само нова публикация.'
NAP_HINT_API_SCHEDULED = (
    'Списъкът идва от справочното API. Проверява се сам в {hours} ч.; '
    'тегли се само нова публикация.'
)


class StateTreeDialog(tk.Toplevel):
    """Избор кои дружества с ЕИК 000... да влязат в анализа.

    Общини, министерства, партии и НПО свързват всички с всички. Ако влязат
    без преценка, мрежата се превръща в звезда около общината и не показва
    нищо. Затова по подразбиране не е избрано нито едно.
    """

    def __init__(self, parent: tk.Misc, trees: list) -> None:
        super().__init__(parent)
        self.title('Дружества с ЕИК 000…')
        self.transient(parent)
        self.grab_set()
        self.result: list[str] | None = None
        self._vars: dict[str, tk.BooleanVar] = {}

        explanation = (
            'Тези дружества са държавни структури, общини, партии или НПО.\n'
            'Не влизат автоматично: едно такова дружество свързва всички с\n'
            'всички и прави мрежата безсмислена. Избери само тези, които са\n'
            'наистина относими към проучването.'
        )
        ttk.Label(self, text=explanation, justify='left').pack(
            anchor='w', padx=PADDING, pady=(PADDING, 6)
        )

        container = ttk.Frame(self)
        container.pack(fill='both', expand=True, padx=PADDING)

        canvas = tk.Canvas(container, height=320, highlightthickness=0)
        scrollbar = ttk.Scrollbar(container, orient='vertical', command=canvas.yview)
        inner = ttk.Frame(canvas)
        inner.bind('<Configure>', lambda _e: canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.create_window((0, 0), window=inner, anchor='nw')
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side='left', fill='both', expand=True)
        scrollbar.pack(side='right', fill='y')

        for tree in trees:
            variable = tk.BooleanVar(value=False)
            self._vars[tree.eik] = variable
            label = f'{tree.name}  ({tree.eik})  — {tree.children} записа'
            ttk.Checkbutton(inner, text=label, variable=variable).pack(anchor='w')

        buttons = ttk.Frame(self)
        buttons.pack(fill='x', padx=PADDING, pady=PADDING)
        ttk.Button(buttons, text='Пропусни всички', command=self._skip_all).pack(side='left')
        ttk.Button(buttons, text='Отказ', command=self._cancel).pack(side='right')
        ttk.Button(buttons, text='Внеси избраните', command=self._confirm).pack(
            side='right', padx=(0, 6)
        )

        self.protocol('WM_DELETE_WINDOW', self._cancel)
        self.wait_window(self)

    def _confirm(self) -> None:
        self.result = [eik for eik, var in self._vars.items() if var.get()]
        self.destroy()

    def _skip_all(self) -> None:
        self.result = []
        self.destroy()

    def _cancel(self) -> None:
        self.result = None
        self.destroy()


class OpgApp(tk.Tk):
    """Главният прозорец."""

    def __init__(self) -> None:
        super().__init__()
        self.title('Мрежов анализ на фирмени взаимосвързаности')
        self.geometry('1040x820')
        self.minsize(900, 680)

        self.client = OpgClient()
        self.projects: list[dict] = []
        self.runs: list[dict] = []
        self._events: queue.Queue[tuple[str, Any, bool]] = queue.Queue()
        self._busy = 0
        # Състоянието на всяка показана задача — определя дали редът се
        # прекратява или се трие и позволява да засечем смяна на състоянието.
        self._job_states: dict[str, str] = {}

        self._build_ui()
        self.after(100, self._drain_events)
        self.after(1500, self._poll_jobs)
        self._run_async(self._load_projects, 'Свързване с API-то…')
        # Тихо, защото до отговора вече се показва работещият вариант.
        self._run_async(self._load_capabilities, '', quiet=True)

    # ══════════════════════════════════════════════════════════════════════════
    # ИЗГЛЕД
    # ══════════════════════════════════════════════════════════════════════════
    def _build_ui(self) -> None:
        # Тъмната тема на някои десктопи прави ttk нечетим — държим се на clam.
        style = ttk.Style(self)
        if 'clam' in style.theme_names():
            style.theme_use('clam')

        self._build_header()
        self._build_data_section()
        self._build_collect_section()
        self._build_analysis_section()
        self._build_jobs_section()
        self._build_log_section()
        self._build_statusbar()

    def _build_header(self) -> None:
        top = ttk.Frame(self, padding=(PADDING, PADDING, PADDING, 4))
        top.pack(fill='x')

        ttk.Label(top, text='API:').grid(row=0, column=0, sticky='w')
        self.api_var = tk.StringVar(value=settings.api_url)
        ttk.Entry(top, textvariable=self.api_var, width=36).grid(row=0, column=1, sticky='we')
        ttk.Button(top, text='Провери', command=self._check_api).grid(row=0, column=2, padx=6)

        ttk.Label(top, text='Проучване:').grid(row=1, column=0, sticky='w', pady=(8, 0))
        self.project_var = tk.StringVar()
        self.project_box = ttk.Combobox(
            top, textvariable=self.project_var, state='readonly', width=34
        )
        self.project_box.grid(row=1, column=1, sticky='we', pady=(8, 0))
        self.project_box.bind('<<ComboboxSelected>>', lambda _e: self._on_project_changed())
        ttk.Button(top, text='Ново…', command=self._create_project).grid(
            row=1, column=2, padx=6, pady=(8, 0)
        )
        ttk.Button(top, text='Обнови състоянието', command=self._refresh_status).grid(
            row=1, column=3, pady=(8, 0)
        )
        top.columnconfigure(1, weight=1)

    def _build_data_section(self) -> None:
        frame = ttk.LabelFrame(self, text='1. Данни', padding=8)
        frame.pack(fill='x', padx=PADDING, pady=4)

        ttk.Button(frame, text='Внеси справка…', command=self._import_spravka).pack(side='left')

        # Списъкът на НАП идва или от качен файл, или от справочното API.
        # Показва се само единият: два източника с различна давност биха
        # показали погасен дълг като текущ. Кой — казва GET /nap/source.
        # Двата бутона живеят в общ контейнер, за да не се разместват
        # съседните при смяна.
        self.nap_buttons = ttk.Frame(frame)
        self.nap_buttons.pack(side='left', padx=6)
        self.nap_upload_button = ttk.Button(
            self.nap_buttons, text='Внеси списък на НАП…', command=self._import_nap
        )
        self.nap_sync_button = ttk.Button(
            self.nap_buttons, text='Обнови списъка на НАП', command=self._sync_nap
        )
        # До отговора показваме качването: то работи при всяка настройка.
        self.nap_upload_button.pack(side='left')

        self.nap_hint = ttk.Label(frame, text=NAP_HINT_FILE, foreground='#666')
        self.nap_hint.pack(side='left', padx=(12, 0))

    def _build_collect_section(self) -> None:
        frame = ttk.LabelFrame(self, text='2. Обхождане на източниците', padding=8)
        frame.pack(fill='x', padx=PADDING, pady=4)

        row = ttk.Frame(frame)
        row.pack(fill='x')

        ttk.Label(row, text='Ниво:').pack(side='left')
        self.depth_var = tk.StringVar(value='0')
        ttk.Radiobutton(row, text='от справката', variable=self.depth_var, value='0').pack(
            side='left', padx=(4, 0)
        )
        ttk.Radiobutton(row, text='вложените (шапка)', variable=self.depth_var, value='1').pack(
            side='left', padx=(4, 0)
        )
        ttk.Radiobutton(row, text='и двете', variable=self.depth_var, value='both').pack(
            side='left', padx=(4, 12)
        )

        ttk.Label(row, text='Лимит:').pack(side='left')
        self.limit_var = tk.StringVar(value='')
        ttk.Entry(row, textvariable=self.limit_var, width=7).pack(side='left', padx=(4, 2))
        ttk.Label(row, text='(празно = всички)', foreground='#666').pack(side='left')

        self.force_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(row, text='и вече проверените', variable=self.force_var).pack(
            side='left', padx=12
        )

        buttons = ttk.Frame(frame)
        buttons.pack(fill='x', pady=(8, 0))
        ttk.Button(buttons, text='Пусни gestapo.bg', command=self._collect_gestapo).pack(
            side='left'
        )
        ttk.Button(
            buttons, text='Пусни обществени поръчки (sigma)', command=self._collect_sigma
        ).pack(side='left', padx=6)
        ttk.Label(
            buttons,
            text='Обхождането трае часове — при първо пускане сложи лимит.',
            foreground='#666',
        ).pack(side='left', padx=(12, 0))

        # Редът за справочното API се показва само ако то е настроено — виж
        # _apply_capabilities. Дотогава стои скрит, за да не предлага действие,
        # което ще бъде отказано.
        self.companyinfo_row = ttk.Frame(frame)
        ttk.Button(
            self.companyinfo_row,
            text='Пусни регистър (справочно API)',
            command=self._collect_registry,
        ).pack(side='left')
        ttk.Button(
            self.companyinfo_row,
            text='Пусни плащания по СЕБРА',
            command=self._collect_sebra,
        ).pack(side='left', padx=6)
        ttk.Label(
            self.companyinfo_row,
            text='Групови заявки към наш софтуер — минути, не часове.',
            foreground='#666',
        ).pack(side='left', padx=(12, 0))

    def _build_analysis_section(self) -> None:
        frame = ttk.LabelFrame(self, text='3. Анализ и файлове', padding=8)
        frame.pack(fill='x', padx=PADDING, pady=4)

        row = ttk.Frame(frame)
        row.pack(fill='x')

        ttk.Label(row, text='MIN_FIRMS:').pack(side='left')
        self.min_firms_var = tk.StringVar(value=str(settings.min_firms))
        ttk.Entry(row, textvariable=self.min_firms_var, width=5).pack(side='left', padx=(4, 12))

        ttk.Label(row, text='MIN_SHARED:').pack(side='left')
        self.min_shared_var = tk.StringVar(value=str(settings.min_shared))
        ttk.Entry(row, textvariable=self.min_shared_var, width=5).pack(side='left', padx=(4, 12))

        ttk.Button(row, text='Изгради мрежата', command=self._build_network).pack(side='left')
        ttk.Label(
            row,
            text='Праговете се записват до анализа — посочвай ги в публикуван материал.',
            foreground='#666',
        ).pack(side='left', padx=(12, 0))

        run_row = ttk.Frame(frame)
        run_row.pack(fill='x', pady=(8, 0))

        ttk.Label(run_row, text='Анализ:').pack(side='left')
        self.run_var = tk.StringVar()
        self.run_box = ttk.Combobox(run_row, textvariable=self.run_var, state='readonly', width=44)
        self.run_box.pack(side='left', padx=(4, 6))
        ttk.Button(run_row, text='Отвори доклада', command=self._open_report).pack(side='left')
        ttk.Button(run_row, text='Изтегли файловете…', command=self._download_files).pack(
            side='left', padx=6
        )
        ttk.Button(run_row, text='Обнови', command=self._refresh_runs).pack(side='left')

    def _build_jobs_section(self) -> None:
        frame = ttk.LabelFrame(self, text='Задачи', padding=6)
        frame.pack(fill='both', padx=PADDING, pady=4)

        table = ttk.Frame(frame)
        table.pack(fill='both', expand=True)

        # Treeview не поддържа вградени бутони в клетките, затова последната
        # колона е знак, който реагира на щракване: ✕ трие приключила задача,
        # ⏹ прекратява текуща. Същото има и в контекстното меню, и като бутони
        # отдолу — за да не е скрито само в един жест.
        columns = ('kind', 'state', 'progress', 'message', 'action')
        self.jobs_tree = ttk.Treeview(table, columns=columns, show='headings', height=6)
        for column, title, width, anchor in (
            ('kind', 'Задача', 180, 'w'),
            ('state', 'Състояние', 145, 'w'),
            ('progress', 'Напредък', 100, 'w'),
            ('message', 'Съобщение', 400, 'w'),
            ('action', '', 34, 'center'),
        ):
            self.jobs_tree.heading(column, text=title)
            self.jobs_tree.column(column, width=width, anchor=anchor, stretch=column == 'message')

        scroll = ttk.Scrollbar(table, orient='vertical', command=self.jobs_tree.yview)
        self.jobs_tree.configure(yscrollcommand=scroll.set)
        self.jobs_tree.pack(side='left', fill='both', expand=True)
        scroll.pack(side='right', fill='y')

        self.jobs_tree.tag_configure('failed', foreground='#b00000')
        self.jobs_tree.tag_configure('running', foreground='#0057b8')
        self.jobs_tree.tag_configure('rate_limited', foreground='#b06000')
        self.jobs_tree.tag_configure('cancelled', foreground='#777777')

        self.jobs_tree.bind('<Button-1>', self._on_jobs_click)
        self.jobs_tree.bind('<Button-3>', self._on_jobs_menu)
        self.jobs_tree.bind('<Delete>', lambda _e: self._delete_selected_job())

        self.jobs_menu = tk.Menu(self, tearoff=0)
        self.jobs_menu.add_command(label='Прекрати', command=self._cancel_selected_job)
        self.jobs_menu.add_command(label='Изтрий записа', command=self._delete_selected_job)
        self.jobs_menu.add_separator()
        self.jobs_menu.add_command(label='Изчисти приключилите', command=self._purge_jobs)

        buttons = ttk.Frame(frame)
        buttons.pack(fill='x', pady=(6, 0))
        ttk.Button(buttons, text='Прекрати', command=self._cancel_selected_job).pack(side='left')
        ttk.Button(buttons, text='Изтрий записа', command=self._delete_selected_job).pack(
            side='left', padx=6
        )
        ttk.Button(buttons, text='Изчисти приключилите', command=self._purge_jobs).pack(side='left')
        ttk.Label(
            buttons,
            text='Изтриването маха само реда от дневника — събраните данни остават.',
            foreground='#666',
        ).pack(side='left', padx=(12, 0))

    def _build_log_section(self) -> None:
        frame = ttk.LabelFrame(self, text='Дневник', padding=6)
        frame.pack(fill='both', expand=True, padx=PADDING, pady=4)

        self.log_text = tk.Text(frame, wrap='word', height=10, state='disabled')
        scroll = ttk.Scrollbar(frame, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.pack(side='left', fill='both', expand=True)
        scroll.pack(side='right', fill='y')

    def _build_statusbar(self) -> None:
        self.status_var = tk.StringVar(value='Готово.')
        ttk.Label(self, textvariable=self.status_var, anchor='w').pack(fill='x', padx=PADDING)
        self.progress = ttk.Progressbar(self, mode='indeterminate')
        self.progress.pack(fill='x', padx=PADDING, pady=(2, PADDING))

    # ══════════════════════════════════════════════════════════════════════════
    # ИНФРАСТРУКТУРА
    # ══════════════════════════════════════════════════════════════════════════
    def log(self, message: str) -> None:
        self.log_text.configure(state='normal')
        self.log_text.insert('end', message + '\n')
        self.log_text.see('end')
        self.log_text.configure(state='disabled')

    def _run_async(
        self,
        work: Callable[[], Any],
        busy_message: str,
        quiet: bool = False,
    ) -> None:
        """Изпълнява бавна операция в нишка, за да не замръзва прозорецът.

        quiet=True е за автоматичното опресняване — то не бива да мига с
        лентата за напредък, нито да заглушава съобщението на текущото
        действие на потребителя.

        ВАЖНО: Tk не е безопасен за нишки. Всяко четене на tk.StringVar трябва
        да стане ТУК, в главната нишка, преди work() да тръгне. Четене отвътре
        хвърля „main thread is not in main loop" или, по-лошо, минава тихо и
        поврежда състоянието на Tcl интерпретатора.
        """
        self._sync_client()

        if not quiet:
            self._busy += 1
            self.status_var.set(busy_message)
            self.progress.start(12)

        def runner() -> None:
            try:
                self._events.put(('done', work(), quiet))
            except Exception as exc:
                # Прихващаме всичко: каквото и да се счупи в нишката, трябва да
                # стигне до потребителя, вместо да умре тихо.
                self._events.put(('error', exc, quiet))

        threading.Thread(target=runner, daemon=True).start()

    def _drain_events(self) -> None:
        """Прехвърля резултатите от нишките към главния цикъл на Tk."""
        try:
            while True:
                kind, payload, quiet = self._events.get_nowait()
                if not quiet:
                    self._busy = max(0, self._busy - 1)
                    if self._busy == 0:
                        self.progress.stop()

                if kind == 'error':
                    if quiet:
                        # Тихите проверки не безпокоят потребителя с диалог.
                        self.status_var.set(f'Няма връзка с API-то: {payload}')
                    else:
                        self._show_error(payload)
                else:
                    if not quiet and self._busy == 0:
                        self.status_var.set('Готово.')
                    if callable(payload):
                        payload()
        except queue.Empty:
            pass
        self.after(120, self._drain_events)

    def _show_error(self, exc: Exception) -> None:
        self.status_var.set('Грешка.')
        if isinstance(exc, ApiError):
            message = str(exc)
        else:
            # Изключението идва от работна нишка, затова се форматира изрично.
            # traceback.format_exc() тук би върнало „NoneType: None", защото в
            # главната нишка няма активно изключение.
            message = ''.join(
                traceback.format_exception(type(exc), exc, exc.__traceback__)
            ).strip()
        self.log(f'ГРЕШКА: {message}')
        messagebox.showerror('Грешка', f'{type(exc).__name__}: {exc}')

    def _sync_client(self) -> None:
        self.client.base_url = self.api_var.get().rstrip('/')

    def _current_slug(self) -> str | None:
        label = self.project_var.get()
        for project in self.projects:
            if f'{project["name"]} ({project["slug"]})' == label:
                return project['slug']
        return None

    def _require_project(self) -> str | None:
        slug = self._current_slug()
        if slug is None:
            messagebox.showwarning('Няма избрано проучване', 'Избери или създай проучване.')
        return slug

    def _current_run_id(self) -> int | None:
        label = self.run_var.get()
        for run in self.runs:
            if self._run_label(run) == label:
                return run['id']
        return None

    @staticmethod
    def _run_label(run: dict) -> str:
        created = (run.get('created_at') or '')[:16].replace('T', ' ')
        return (
            f'#{run["id"]} · {created} · MIN_FIRMS={run["min_firms"]} '
            f'MIN_SHARED={run["min_shared"]} · {run["node_count"]} лица / {run["edge_count"]} връзки'
        )

    def _int_or_none(self, variable: tk.StringVar, field: str) -> int | None:
        """Чете число от поле; празното поле значи „без ограничение"."""
        raw = variable.get().strip()
        if not raw:
            return None
        try:
            value = int(raw)
        except ValueError as exc:
            raise ValueError(f'{field}: „{raw}" не е число') from exc
        if value < 1:
            raise ValueError(f'{field} трябва да е поне 1')
        return value

    # ══════════════════════════════════════════════════════════════════════════
    # ПРОУЧВАНИЯ
    # ══════════════════════════════════════════════════════════════════════════
    def _check_api(self) -> None:

        def work() -> Callable[[], None]:
            health = self.client.health()
            # Адресът може да е сменен от прозореца, а различна инсталация може
            # да има различен източник на списъка — питаме наново.
            try:
                caps: dict | None = self.client.capabilities()
            except ApiError:
                caps = None

            def apply() -> None:
                self.log(
                    f'API {health["version"]}: {health["status"]} '
                    f'· база {health["database"]} · брокер {health["broker"]}'
                )
                if caps is not None:
                    self._apply_capabilities(caps)

            return apply

        self._run_async(work, 'Проверка на API-то…')

    def _load_projects(self) -> Callable[[], None]:
        projects = self.client.list_projects()

        def apply() -> None:
            self.projects = projects
            labels = [f'{p["name"]} ({p["slug"]})' for p in projects]
            self.project_box['values'] = labels
            if labels and not self.project_var.get():
                self.project_var.set(labels[0])
                self._on_project_changed()
            self.log(f'Заредени {len(projects)} проучвания.')

        return apply

    def _on_project_changed(self) -> None:
        self._refresh_runs()
        self._refresh_status()

    def _create_project(self) -> None:
        dialog = tk.Toplevel(self)
        dialog.title('Ново проучване')
        dialog.transient(self)
        dialog.grab_set()

        ttk.Label(dialog, text='Заглавие:').grid(row=0, column=0, sticky='w', padx=8, pady=6)
        name_var = tk.StringVar()
        ttk.Entry(dialog, textvariable=name_var, width=44).grid(row=0, column=1, padx=8)

        ttk.Label(dialog, text='Дълбочина на справките:').grid(
            row=1, column=0, sticky='w', padx=8, pady=6
        )
        depth_var = tk.StringVar(value='2')
        ttk.Combobox(
            dialog, textvariable=depth_var, values=['2', '4'], state='readonly', width=6
        ).grid(row=1, column=1, sticky='w', padx=8)

        ttk.Label(dialog, text='Обосновка на обхвата:').grid(
            row=2, column=0, sticky='nw', padx=8, pady=6
        )
        notes = tk.Text(dialog, width=44, height=6, wrap='word')
        notes.grid(row=2, column=1, padx=8, pady=6)

        def submit() -> None:
            name = name_var.get().strip()
            if len(name) < 2:
                messagebox.showwarning('Липсва заглавие', 'Въведи заглавие на проучването.')
                return
            depth = int(depth_var.get())
            scope_notes = notes.get('1.0', 'end').strip() or None
            dialog.destroy()

            def work() -> Callable[[], None]:
                created = self.client.create_project(name, depth, scope_notes)
                apply_projects = self._load_projects()

                def apply() -> None:
                    apply_projects()
                    self.project_var.set(f'{created["name"]} ({created["slug"]})')
                    self.log(f'Създадено проучване: {created["slug"]}')
                    self._on_project_changed()

                return apply

            self._run_async(work, 'Създаване на проучване…')

        ttk.Button(dialog, text='Създай', command=submit).grid(
            row=3, column=1, sticky='e', padx=8, pady=(0, 10)
        )

    def _refresh_status(self) -> None:
        slug = self._current_slug()
        if slug is None:
            return

        def work() -> Callable[[], None]:
            status = self.client.project_status(slug)

            def apply() -> None:
                self.log(
                    f'[{slug}] дружества: {status["firms_total"]} '
                    f'(справка {status["firms_depth0"]} / шапка {status["firms_depth1"]}) · '
                    f'непроверени в gestapo: {status["firms_gestapo_pending"]} · '
                    f'в sigma: {status["firms_sigma_pending"]} · '
                    f'лица: {status["persons"]} · анализи: {status["network_runs"]}'
                )
                if status['nap_list']:
                    self.log(f'    списък на НАП: {status["nap_list"]}')
                else:
                    self.log('    ВНИМАНИЕ: няма внесен списък на НАП.')

            return apply

        self._run_async(work, 'Проверка на състоянието…')

    # ══════════════════════════════════════════════════════════════════════════
    # 1. ДАННИ
    # ══════════════════════════════════════════════════════════════════════════
    def _import_spravka(self) -> None:
        slug = self._require_project()
        if slug is None:
            return
        filename = filedialog.askopenfilename(
            title='Избери справка за фирмени взаимосвързаности',
            filetypes=SPRAVKA_FILETYPES,
        )
        if not filename:
            return
        path = Path(filename)

        def work() -> Callable[[], None]:
            preview = self.client.upload_spravka(path)
            return lambda: self._after_preview(slug, preview)

        self._run_async(work, f'Разчитане на {path.name}…')

    def _after_preview(self, slug: str, preview: Preview) -> None:
        """Показва какво е намерено и пита за 000-дружествата."""
        self.log(
            f'{preview.filename}: {preview.firms} фирми · {preview.persons} лица · '
            f'{preview.participations} участия · {preview.skipped_lines} пропуснати реда'
        )

        include: list[str] = []
        if preview.state_trees:
            dialog = StateTreeDialog(self, preview.state_trees)
            if dialog.result is None:
                self.log('Внасянето е отказано.')
                return
            include = dialog.result
            self.log(f'Избрани {len(include)} от {len(preview.state_trees)} 000-дружества.')

        def work() -> Callable[[], None]:
            accepted = self.client.ingest(slug, preview.upload_id, include)
            return lambda: self._task_started(accepted)

        self._run_async(work, 'Внасяне…')

    def _load_capabilities(self) -> Callable[[], None]:
        """Пита API-то какво може тази инсталация."""
        caps = self.client.capabilities()
        return lambda: self._apply_capabilities(caps)

    def _apply_capabilities(self, caps: dict) -> None:
        """Показва само действащите бутони.

        Изпълнява се В ГЛАВНАТА НИШКА през _drain_events — pack/pack_forget
        пипат Tcl интерпретатора и нямат работа в работната нишка.
        """
        if caps.get('nap_sync_enabled'):
            self.nap_upload_button.pack_forget()
            self.nap_sync_button.pack(side='left')
            hours = caps.get('nap_sync_hours') or []
            self.nap_hint.config(
                text=NAP_HINT_API_SCHEDULED.format(
                    hours=', '.join(f'{hour:02d}' for hour in hours)
                ) if hours else NAP_HINT_API
            )
        else:
            self.nap_sync_button.pack_forget()
            self.nap_upload_button.pack(side='left')
            self.nap_hint.config(text=NAP_HINT_FILE)

        if caps.get('companyinfo_enabled'):
            self.companyinfo_row.pack(fill='x', pady=(6, 0))
        else:
            self.companyinfo_row.pack_forget()

    def _sync_nap(self) -> None:
        def work() -> Callable[[], None]:
            accepted = self.client.sync_nap()

            def apply() -> None:
                self._task_started(accepted)
                self.log(
                    '    Тегли се само нова публикация — при непроменен списък '
                    'задачата не внася нищо.'
                )

            return apply

        self._run_async(work, 'Проверка за нов списък…')

    def _import_nap(self) -> None:
        filename = filedialog.askopenfilename(
            title='Избери списъка на длъжниците (dlazhnici.txt)',
            filetypes=[('Текстови файлове', '*.txt'), ('Всички файлове', '*')],
        )
        if not filename:
            return
        path = Path(filename)

        def work() -> Callable[[], None]:
            accepted = self.client.upload_nap(path)

            def apply() -> None:
                self._task_started(accepted)
                self.log(
                    '    Актуалността на списъка определя актуалността на целия анализ.'
                )

            return apply

        self._run_async(work, f'Качване на {path.name}…')

    # ══════════════════════════════════════════════════════════════════════════
    # 2. ОБХОЖДАНЕ
    # ══════════════════════════════════════════════════════════════════════════
    def _collect_gestapo(self) -> None:
        slug = self._require_project()
        if slug is None:
            return
        try:
            limit = self._int_or_none(self.limit_var, 'Лимит')
        except ValueError as exc:
            messagebox.showwarning(INVALID_VALUE_TITLE, str(exc))
            return

        depth_choice = self.depth_var.get()
        force = self.force_var.get()

        if limit is None and not messagebox.askyesno(
            'Пълно обхождане',
            'Без лимит обхождането минава през всички непроверени дружества и '
            'може да трае часове.\n\nЗадачата е възобновима и продължава след '
            'прекъсване, но първия път е по-разумно да сложиш лимит.\n\nДа продължа?',
        ):
            return

        depths = [0, 1] if depth_choice == 'both' else [int(depth_choice)]

        def work() -> Callable[[], None]:
            accepted = [
                self.client.collect_gestapo(slug, depth=depth, force=force, limit=limit)
                for depth in depths
            ]

            def apply() -> None:
                for depth, response in zip(depths, accepted, strict=True):
                    self.log(
                        f'Обхождане на ниво {depth} е пуснато '
                        f'(задача {response["task_id"][:8]}…).'
                    )
                self._poll_jobs()

            return apply

        self._run_async(work, 'Пускане на обхождането…')

    def _collect_sigma(self) -> None:
        slug = self._require_project()
        if slug is None:
            return
        try:
            limit = self._int_or_none(self.limit_var, 'Лимит')
        except ValueError as exc:
            messagebox.showwarning(INVALID_VALUE_TITLE, str(exc))
            return

        # Стойностите се четат тук, в главната нишка — Tk не е безопасен за нишки.
        force = self.force_var.get()

        def work() -> Callable[[], None]:
            accepted = self.client.collect_sigma(slug, force=force, limit=limit)

            def apply() -> None:
                self._task_started(accepted)
                self.log('    Иска работеща услуга selenium — виж docker compose ps.')

            return apply

        self._run_async(work, 'Пускане на проверката за поръчки…')

    def _collect_registry(self) -> None:
        self._run_companyinfo_collect(
            self.client.collect_registry,
            'Пускане на справката в регистъра…',
            '    Допълва gestapo, не го заменя — сумите по финансиранията идват оттам.',
        )

    def _collect_sebra(self) -> None:
        self._run_companyinfo_collect(
            self.client.collect_sebra,
            'Пускане на проверката за плащания…',
            '    Свързването е по наименование — виж начина на съвпадение при съмнение.',
        )

    def _run_companyinfo_collect(
        self,
        call: Callable[..., dict],
        busy_message: str,
        note: str,
    ) -> None:
        """Общото за двете справки през справочното API."""
        slug = self._require_project()
        if slug is None:
            return
        try:
            limit = self._int_or_none(self.limit_var, 'Лимит')
        except ValueError as exc:
            messagebox.showwarning(INVALID_VALUE_TITLE, str(exc))
            return

        # Стойностите се четат тук, в главната нишка — Tk не е безопасен за нишки.
        force = self.force_var.get()

        def work() -> Callable[[], None]:
            accepted = call(slug, force=force, limit=limit)

            def apply() -> None:
                self._task_started(accepted)
                self.log(note)

            return apply

        self._run_async(work, busy_message)

    # ══════════════════════════════════════════════════════════════════════════
    # 3. АНАЛИЗ
    # ══════════════════════════════════════════════════════════════════════════
    def _build_network(self) -> None:
        slug = self._require_project()
        if slug is None:
            return
        try:
            min_firms = self._int_or_none(self.min_firms_var, 'MIN_FIRMS')
            min_shared = self._int_or_none(self.min_shared_var, 'MIN_SHARED')
        except ValueError as exc:
            messagebox.showwarning(INVALID_VALUE_TITLE, str(exc))
            return

        def work() -> Callable[[], None]:
            accepted = self.client.build_network(slug, min_firms, min_shared)

            def apply() -> None:
                self._task_started(accepted)
                self.log(
                    f'    Прагове: MIN_FIRMS={min_firms or settings.min_firms}, '
                    f'MIN_SHARED={min_shared or settings.min_shared} — '
                    f'посочвай ги в публикуван материал.'
                )

            return apply

        self._run_async(work, 'Изграждане на мрежата…')

    def _refresh_runs(self) -> None:
        slug = self._current_slug()
        if slug is None:
            return

        def work() -> Callable[[], None]:
            runs = self.client.list_runs(slug)

            def apply() -> None:
                self.runs = runs
                labels = [self._run_label(run) for run in runs]
                self.run_box['values'] = labels
                if labels:
                    self.run_var.set(labels[0])
                else:
                    self.run_var.set('')

            return apply

        self._run_async(work, 'Зареждане на анализите…', quiet=True)

    def _open_report(self) -> None:
        """Изтегля HTML доклада във временна папка и го отваря в браузър."""
        slug = self._require_project()
        run_id = self._current_run_id()
        if slug is None:
            return
        if run_id is None:
            messagebox.showinfo('Няма анализ', 'Първо изгради мрежата.')
            return

        target = settings.cache_dir / f'{slug}-run-{run_id:05d}' / 'opg_report.html'

        def work() -> Callable[[], None]:
            self.client.download_file(slug, run_id, 'report_html', target)

            def apply() -> None:
                webbrowser.open(target.resolve().as_uri())
                self.log(f'Докладът е отворен: {target}')
                self.log(
                    '    ВНИМАНИЕ: докладът показва ЕГН. Работен инструмент, '
                    'не материал за публикуване.'
                )

            return apply

        self._run_async(work, 'Изтегляне на доклада…')

    def _download_files(self) -> None:
        slug = self._require_project()
        run_id = self._current_run_id()
        if slug is None:
            return
        if run_id is None:
            messagebox.showinfo('Няма анализ', 'Първо изгради мрежата.')
            return

        directory = filedialog.askdirectory(title='Къде да запиша файловете')
        if not directory:
            return
        target_dir = Path(directory) / f'{slug}-run-{run_id:05d}'

        if not messagebox.askyesno(
            'Лични данни',
            f'Файловете съдържат ЕГН и се ползват със засилена защита по GDPR.\n\n'
            f'Ще бъдат записани в:\n{target_dir}\n\n'
            f'Записвай ги само на място, което не се синхронизира навън.\n\nДа продължа?',
        ):
            return

        def work() -> Callable[[], None]:
            files = self.client.list_files(slug, run_id)
            saved = [
                self.client.download_file(
                    slug, run_id, entry['kind'], target_dir / entry['filename']
                )
                for entry in files
            ]

            def apply() -> None:
                if not saved:
                    self.log('Няма изнесени файлове — пусни износа за този анализ.')
                    return
                self.log(f'Изтеглени {len(saved)} файла в {target_dir}:')
                for path in saved:
                    self.log(f'    {path.name}  ({path.stat().st_size:,} B)')

            return apply

        self._run_async(work, 'Изтегляне на файловете…')

    # ══════════════════════════════════════════════════════════════════════════
    # ЗАДАЧИ
    # ══════════════════════════════════════════════════════════════════════════
    def _task_started(self, accepted: dict) -> None:
        label = KIND_LABELS.get(accepted['kind'], accepted['kind'])
        self.log(f'Пуснато: {label} (задача {accepted["task_id"][:8]}…)')
        self._poll_jobs()

    def _poll_jobs(self) -> None:
        """Опреснява списъка със задачи и сам определя кога да го направи пак."""
        slug = self._current_slug()
        if slug is None:
            self.after(POLL_IDLE_MS, self._poll_jobs)
            return

        def work() -> Callable[[], None]:
            jobs = self.client.list_jobs(slug, limit=12)
            return lambda: self._render_jobs(jobs)

        self._run_async(work, '', quiet=True)

    def _render_jobs(self, jobs: list[dict]) -> None:
        previous = dict(self._job_states)
        self.jobs_tree.delete(*self.jobs_tree.get_children())
        self._job_states.clear()

        for job in jobs:
            self._insert_job_row(job)
            self._announce_state_change(job, previous.get(str(job['id'])))

        active = any(job['state'] in ACTIVE_STATES for job in jobs)
        self.after(POLL_ACTIVE_MS if active else POLL_IDLE_MS, self._poll_jobs)

    def _insert_job_row(self, job: dict) -> None:
        """Добавя един ред в таблицата със задачите."""
        state = job['state']
        job_id = str(job['id'])
        self._job_states[job_id] = state

        if job['total']:
            progress = f'{job["processed"]}/{job["total"]}'
        elif state in ACTIVE_STATES:
            progress = '—'
        else:
            progress = 'готово'
        message = job.get('message') or self._result_summary(job)
        tag = state if state in ('failed', 'running', 'rate_limited', 'cancelled') else ''

        self.jobs_tree.insert(
            '', 'end',
            iid=job_id,
            values=(
                KIND_LABELS.get(job['kind'], job['kind']),
                STATE_LABELS.get(state, state),
                progress,
                (message or '')[:160],
                CANCEL_GLYPH if state in ACTIVE_STATES else DELETE_GLYPH,
            ),
            tags=(tag,) if tag else (),
        )

    def _announce_state_change(self, job: dict, previous_state: str | None) -> None:
        """Пише в дневника само когато състоянието наистина се е сменило."""
        state = job['state']
        if previous_state is None or previous_state == state:
            return

        label = KIND_LABELS.get(job['kind'], job['kind'])
        message = job.get('message') or self._result_summary(job)
        self.log(f'Задача „{label}" → {STATE_LABELS.get(state, state)}. {message or ""}')
        if state == 'done' and job['kind'] == 'build_network':
            self._refresh_runs()

    # ── Действия върху задача ────────────────────────────────────────────────
    def _selected_job(self) -> tuple[str, str] | None:
        """Идентификаторът и състоянието на избрания ред."""
        selection = self.jobs_tree.selection()
        if not selection:
            messagebox.showinfo('Няма избрана задача', 'Избери ред от таблицата.')
            return None
        job_id = selection[0]
        return job_id, self._job_states.get(job_id, '')

    def _on_jobs_click(self, event: tk.Event) -> None:
        """Щракване върху последната колона действа върху съответния ред."""
        if self.jobs_tree.identify_region(event.x, event.y) != 'cell':
            return
        if self.jobs_tree.identify_column(event.x) != f'#{len(self.jobs_tree["columns"])}':
            return
        job_id = self.jobs_tree.identify_row(event.y)
        if not job_id:
            return
        self.jobs_tree.selection_set(job_id)
        state = self._job_states.get(job_id, '')
        if state in ACTIVE_STATES:
            self._cancel_job(job_id)
        else:
            self._delete_job(job_id)

    def _on_jobs_menu(self, event: tk.Event) -> None:
        job_id = self.jobs_tree.identify_row(event.y)
        if job_id:
            self.jobs_tree.selection_set(job_id)
        self.jobs_menu.tk_popup(event.x_root, event.y_root)

    def _cancel_selected_job(self) -> None:
        selected = self._selected_job()
        if selected is not None:
            self._cancel_job(selected[0])

    def _delete_selected_job(self) -> None:
        selected = self._selected_job()
        if selected is not None:
            self._delete_job(selected[0])

    def _cancel_job(self, job_id: str) -> None:
        state = self._job_states.get(job_id, '')
        if state not in ACTIVE_STATES:
            messagebox.showinfo(
                'Задачата е приключила',
                f'Състояние „{STATE_LABELS.get(state, state)}" — няма какво да се прекрати.',
            )
            return
        if not messagebox.askyesno(
            'Прекратяване',
            'Задачата ще бъде спряна.\n\nСвършеното не се губи — напредъкът е в '
            'базата и повторното пускане продължава оттам.\n\nДа продължа?',
        ):
            return

        def work() -> Callable[[], None]:
            self.client.cancel_job(int(job_id))

            def apply() -> None:
                self.log(f'Задача #{job_id} е прекратена.')
                self._poll_jobs()

            return apply

        self._run_async(work, 'Прекратяване…')

    def _delete_job(self, job_id: str) -> None:
        state = self._job_states.get(job_id, '')
        if state in ACTIVE_STATES and not messagebox.askyesno(
            'Задачата още работи',
            f'Състояние „{STATE_LABELS.get(state, state)}".\n\nИзтриването маха само '
            'реда от дневника — самата задача продължава да върви. По-разумно е '
            'първо да я прекратиш.\n\nДа изтрия въпреки това?',
        ):
            return

        def work() -> Callable[[], None]:
            self.client.delete_job(int(job_id), force=state in ACTIVE_STATES)

            def apply() -> None:
                self.log(f'Записът на задача #{job_id} е изтрит.')
                self._poll_jobs()

            return apply

        self._run_async(work, 'Изтриване…')

    def _purge_jobs(self) -> None:
        slug = self._require_project()
        if slug is None:
            return
        if not messagebox.askyesno(
            'Изчистване',
            'Изтрива записите на всички приключили задачи за това проучване.\n\n'
            'Събраните данни остават непокътнати.\n\nДа продължа?',
        ):
            return

        def work() -> Callable[[], None]:
            result = self.client.purge_jobs(slug)

            def apply() -> None:
                self.log(f'Изчистени {result["deleted"]} приключили задачи.')
                self._poll_jobs()

            return apply

        self._run_async(work, 'Изчистване на задачите…')

    @staticmethod
    def _result_summary(job: dict) -> str:
        """Кратко обобщение на резултата за таблицата."""
        result = job.get('result') or {}
        if not isinstance(result, dict):
            return ''
        if job['kind'] == 'ingest':
            return (
                f'{result.get("firms_seen", 0)} фирми · '
                f'{result.get("persons_seen", 0)} лица · '
                f'{result.get("participations_new", 0)} участия'
            )
        if job['kind'] == 'import_nap':
            return f'{result.get("imported", 0)} длъжници · {result.get("label", "")}'
        if job['kind'] == 'sync_nap':
            # Непроменен списък е нормалният изход, не липса на резултат.
            if not result.get('imported'):
                return f'без промяна · {result.get("reason", "няма нова публикация")}'
            return (
                f'{result.get("rows", 0)} длъжници · '
                f'публикация към {result.get("remote_date", "?")}'
            )
        if job['kind'] in ('collect_gestapo', 'collect_sigma', 'collect_registry'):
            return (
                f'{result.get("hits", 0)} намерени · '
                f'{result.get("misses", 0)} ненамерени · '
                f'{result.get("errors", 0)} грешки'
            )
        if job['kind'] == 'collect_sebra':
            return f'{result.get("hits", 0)} с плащания · {result.get("misses", 0)} без'
        if job['kind'] == 'build_network':
            return f'{result.get("nodes", 0)} лица · {result.get("edges", 0)} връзки'
        return ''

    def destroy(self) -> None:
        self.client.close()
        super().destroy()


def run() -> None:
    """Пуска прозореца."""
    settings.ensure_dirs()
    app = OpgApp()
    app.mainloop()


if __name__ == '__main__':
    run()
