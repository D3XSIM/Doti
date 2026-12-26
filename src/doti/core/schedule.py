"""Zamanlanmış görev: saati gelince Doti'yi Windows Görev Zamanlayıcı başlatır.

Arka planda bekleyen bir Doti yoktur. Görev, kullanıcı oturumu açıkken ve onun yetkileriyle çalışır.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import subprocess
from ctypes import wintypes
from datetime import date, datetime, timedelta
from xml.sax.saxutils import escape

from doti.core.config import home_dir
from doti.core.program import job_command
from doti.core.store import Job

ONCE, DAILY, WORKDAYS, WEEKLY = REPEATS = ("bir kez", "her gün", "hafta içi", "her hafta")
DAYS = ("pazartesi", "salı", "çarşamba", "perşembe", "cuma", "cumartesi", "pazar")
_XML_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_FOLDER = "Doti"
_CREATE_OR_UPDATE, _VALIDATE_ONLY = 6, 1
_INTERACTIVE_TOKEN = 3
_CURRENT_SESSION, _ICON_INFORMATION = 0xFFFFFFFF, 0x40


class ScheduleError(Exception):
    """Kullanıcıya gösterilebilir Türkçe mesaj taşır."""


def first_run(clock: str, repeat: str, day: str = "", on: str = "", now: datetime | None = None) -> datetime:
    """İlk çalışma anı. ``clock``: "09:30", ``day``: haftanın günü, ``on``: "2026-12-31"."""
    now = now or datetime.now()
    try:
        hour, minute = map(int, clock.replace(".", ":").split(":"))
        wanted = date.fromisoformat(on) if on else now.date()
        start = datetime(wanted.year, wanted.month, wanted.day, hour, minute)
    except ValueError:
        raise ScheduleError('Saat "09:30", tarih "2026-12-31" biçiminde olmalı.') from None
    if repeat not in REPEATS:
        raise ScheduleError(f"Tekrar şunlardan biri olmalı: {', '.join(REPEATS)}")
    if day and day not in DAYS:
        raise ScheduleError(f"Gün şunlardan biri olmalı: {', '.join(DAYS)}")
    if repeat == WEEKLY and not (day or on):
        raise ScheduleError("Her hafta için haftanın gününü de ver.")
    if repeat == ONCE and on:
        if start <= now:
            raise ScheduleError(f"{describe_time(start)} geçmişte kaldı.")
        return start
    weekday = DAYS.index(day) if day else start.weekday() if repeat == WEEKLY else None
    start = max(start, datetime.combine(now.date(), start.time()))

    def fits(moment: datetime) -> bool:
        if moment <= now or (repeat == WORKDAYS and moment.weekday() > 4):
            return False
        return repeat not in (ONCE, WEEKLY) or weekday in (None, moment.weekday())

    return next(moment for n in range(9) if fits(moment := start + timedelta(days=n)))


def describe_time(moment: datetime) -> str:
    return f"{moment:%d.%m.%Y} {DAYS[moment.weekday()]} {moment:%H:%M}"


def describe_job(job: Job) -> str:
    when = describe_time(job.start)
    match job.repeat:
        case "her gün" | "hafta içi":
            when = f"{job.repeat} {job.start:%H:%M}"
        case "her hafta":
            when = f"her {DAYS[job.start.weekday()]} {job.start:%H:%M}"
    return when


def task_xml(job: Job) -> str:
    start = f"<StartBoundary>{job.start:%Y-%m-%dT%H:%M:%S}</StartBoundary>"
    if job.repeat == ONCE:
        # Bitiş, Windows'un yapılmış görevi kendiliğinden silmesi için; o arada kaçırılan görev yine çalışır.
        end = f"<EndBoundary>{job.start + timedelta(days=30):%Y-%m-%dT%H:%M:%S}</EndBoundary>"
        trigger = f"<TimeTrigger>{start}{end}</TimeTrigger>"
    elif job.repeat == DAILY:
        every_day = "<ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>"
        trigger = f"<CalendarTrigger>{start}{every_day}</CalendarTrigger>"
    else:
        names = _XML_DAYS[:5] if job.repeat == WORKDAYS else [_XML_DAYS[job.start.weekday()]]
        days = "".join(f"<{name} />" for name in names)
        trigger = (
            f"<CalendarTrigger>{start}<ScheduleByWeek><DaysOfWeek>{days}</DaysOfWeek>"
            "<WeeksInterval>1</WeeksInterval></ScheduleByWeek></CalendarTrigger>"
        )
    program, *arguments = run_command(job.number)
    return (
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">'
        f"<RegistrationInfo><Description>Doti görevi {job.number}</Description></RegistrationInfo>"
        f"<Triggers>{trigger}</Triggers>"
        '<Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType>'
        "<RunLevel>LeastPrivilege</RunLevel></Principal></Principals>"
        "<Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>"
        "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>"
        "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>"
        "<StartWhenAvailable>true</StartWhenAvailable>"  # bilgisayar o saatte kapalıysa açılınca çalışır
        f"{'<DeleteExpiredTaskAfter>P1D</DeleteExpiredTaskAfter>' if job.repeat == ONCE else ''}"
        "<ExecutionTimeLimit>PT1H</ExecutionTimeLimit></Settings>"
        f'<Actions Context="Author"><Exec><Command>{escape(program)}</Command>'
        f"<Arguments>{escape(subprocess.list2cmdline(arguments))}</Arguments></Exec></Actions></Task>"
    )


def run_command(number: int) -> list[str]:
    command = job_command(number)
    return [*command, "--veri", str(home_dir())] if os.environ.get("DOTI_HOME") else command


def register(job: Job, *, only_validate: bool = False) -> None:
    flags = _VALIDATE_ONLY if only_validate else _CREATE_OR_UPDATE

    def add(root) -> None:
        folder = root if only_validate else _our_folder(root, create=True)
        folder.RegisterTask(_task_name(job.number), task_xml(job), flags, None, None, _INTERACTIVE_TOKEN)

    _with_scheduler(add)


def unregister(number: int) -> None:
    """Görev zaten yoksa sessizce geçer."""

    def remove(root) -> None:
        folder = _our_folder(root, create=False)
        if folder is not None and any(task.Name == _task_name(number) for task in folder.GetTasks(1)):
            folder.DeleteTask(_task_name(number), 0)

    _with_scheduler(remove)


def unregister_all() -> None:
    """Bu veri klasörünün Windows'taki bütün görevlerini siler; kayıtları okunamasa bile."""
    ours = _task_name(0).rpartition("-")[2]

    def remove(root) -> None:
        folder = _our_folder(root, create=False)
        if folder is None:
            return
        for name in [task.Name for task in folder.GetTasks(1)]:
            if name.endswith(f"-{ours}"):
                folder.DeleteTask(name, 0)
        if not folder.GetTasks(1).Count and not folder.GetFolders(0).Count:
            root.DeleteFolder(_FOLDER, 0)

    _with_scheduler(remove)


def show_message(title: str, text: str) -> None:
    """Ekranda küçük bir pencere açar ve kapatılmasını beklemez."""
    answer = wintypes.DWORD()
    ctypes.windll.wtsapi32.WTSSendMessageW(
        None,
        wintypes.DWORD(_CURRENT_SESSION),
        title,
        len(title) * 2,
        text,
        len(text) * 2,
        _ICON_INFORMATION,
        0,
        ctypes.byref(answer),
        False,
    )


def _task_name(number: int) -> str:
    """Birden çok veri klasörü (geliştirme, kurulu sürüm) birbirinin görevini ezmesin."""
    owner = hashlib.sha256(os.path.normcase(str(home_dir())).encode()).hexdigest()[:6]
    return f"gorev-{number}-{owner}"


def _with_scheduler(work) -> None:
    import comtypes
    import comtypes.client

    comtypes.CoInitialize()
    try:
        service = comtypes.client.CreateObject("Schedule.Service", dynamic=True)
        service.Connect()
        work(service.GetFolder("\\"))
    except (comtypes.COMError, OSError) as error:
        detail = getattr(error, "text", "") or str(error)
        raise ScheduleError(f"Windows Görev Zamanlayıcı kabul etmedi: {detail}") from None
    finally:
        comtypes.CoUninitialize()


def _our_folder(root, *, create: bool):
    import comtypes

    try:
        return root.GetFolder(_FOLDER)
    except (comtypes.COMError, OSError):
        return root.CreateFolder(_FOLDER) if create else None
