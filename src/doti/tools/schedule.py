"""Zamanlanmış görev araçları: ``zamanli`` seti."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field

from doti.core import schedule
from doti.core.language import date_text, later, t
from doti.core.schedule import ScheduleError
from doti.core.store import Job, Store, StoreError
from doti.providers.cloud import PROVIDER_NAMES
from doti.tools.base import Action, ActionKind, Tool, ToolContext, ToolError, ToolResult, ToolSet

_GUIDE = later("""Zamanlanmış görev araçları açıldı: gorev_zamanla, gorev_listele, gorev_sil.
Görev, saati gelince yeni bir sohbette çalışır ve bu konuşmayı görmez: istek alanına işi ayrıntısıyla \
yaz. O sırada kullanıcıya soru sorulamaz; izin isteyen işler reddedilir. Sonuç küçük bir pencerede \
gösterilir, bu yüzden hatırlatma için dosya gerekmez: istek alanına hatırlatılacak şeyi yaz.""")
_RISK = later("Bu iş sen başında yokken, sormadan kendiliğinden çalışacak. İstek metnini ve saatini oku.")


class ScheduleArgs(BaseModel):
    istek: str = Field(min_length=3, max_length=1000, description="O saatte yapılacak iş, bütün ayrıntısıyla")
    saat: str = Field("", description='Saat, "09:30" biçiminde')
    dakika_sonra: int = Field(0, ge=0, le=60 * 24 * 7, description="saat yerine: şu andan kaç dakika sonra")
    tekrar: Literal["bir kez", "her gün", "hafta içi", "her hafta"] = "bir kez"
    gun: Literal["", "pazartesi", "salı", "çarşamba", "perşembe", "cuma", "cumartesi", "pazar"] = Field(
        "", description="Haftanın günü; her hafta için gerekli"
    )
    tarih: str = Field("", description="Belirli bir gün için, 2026-12-31 biçiminde")
    dosya_yazabilir: bool = Field(
        False, description="Görev dosya oluşturacak ya da değiştirecekse true; yoksa dosya yazması reddedilir"
    )


class NoArgs(BaseModel):
    pass


class NumberArgs(BaseModel):
    no: int = Field(description="gorev_listele'nin gösterdiği görev numarası")


class _JobTool[A: BaseModel](Tool[A]):
    def __init__(self, store: Store, model: Callable[[], tuple[str, str]]) -> None:
        self._store = store
        self._model = model  # görevin kullanacağı sağlayıcı ve model: sohbettekiler


class ScheduleTool(_JobTool[ScheduleArgs]):
    name = "gorev_zamanla"
    description = "İleri bir saatte bir kez ya da düzenli olarak kendiliğinden yapılacak bir iş kurar."
    args_model = ScheduleArgs

    def describe(self, args: ScheduleArgs, ctx: ToolContext) -> list[Action]:
        job = self._job(args, ctx)
        rights = (
            t("Dosya yazabilir: Masaüstü, Belgeler, İndirilenler ve çalışma klasöründe sormadan")
            if args.dosya_yazabilir
            else t("Yalnızca okuyabilir ve internette arayabilir")
        )
        # "dakika_sonra" ile verilen an, onay beklerken ilerler; onaylanan işin kendisi değişmiş sayılmaz.
        when = (
            t("{count} dakika sonra", count=args.dakika_sonra)
            if args.dakika_sonra
            else schedule.describe_job(job)
        )
        detail = t(
            "Ne zaman: {when}\n{rights}\nModel: {model} ({provider})\nKlasör: {folder}",
            when=when,
            rights=rights,
            model=job.model,
            provider=t(PROVIDER_NAMES.get(job.provider, job.provider)),
            folder=job.folder,
        )
        summary = t("Görev zamanla: {when}", when=when)
        return [Action(ActionKind.TASK, args.istek, summary, detail, risk=t(_RISK), grave=True)]

    async def run(self, args: ScheduleArgs, ctx: ToolContext) -> ToolResult:
        try:
            job = await asyncio.to_thread(create_job, self._store, self._job(args, ctx))
        except (StoreError, ScheduleError) as error:
            raise ToolError(str(error)) from None
        return ToolResult(
            t(
                "Görev {number} kuruldu: {job}. İptali: gorev_sil.",
                number=job.number,
                job=schedule.describe_job(job),
            )
        )

    def _job(self, args: ScheduleArgs, ctx: ToolContext) -> Job:
        repeat = args.tekrar
        if args.dakika_sonra and repeat != schedule.ONCE:
            raise ToolError(t("dakika_sonra yalnızca bir kez çalışacak görev içindir. Tekrar için saat ver."))
        if ctx.holds_local_only():
            raise ToolError(
                t(
                    'Bu sohbette "yalnızca yerel" bir klasörün içeriği var; başka bir sohbete '
                    "taşınmasın diye buradan görev kurulmaz. Kullanıcı yeni bir sohbette "
                    "isteyebilir."
                )
            )
        if args.dakika_sonra:
            start = datetime.now().replace(microsecond=0) + timedelta(minutes=args.dakika_sonra)
        elif args.saat:
            try:
                start = schedule.first_run(args.saat, repeat, args.gun, args.tarih)
            except ScheduleError as error:
                raise ToolError(str(error)) from None
        else:
            raise ToolError(t("saat ya da dakika_sonra ver."))
        mode = "düzenleme" if args.dosya_yazabilir else "normal"
        return Job(args.istek.strip(), ctx.cwd, mode, *self._model(), start, repeat)


class ListJobsTool(_JobTool[NoArgs]):
    name = "gorev_listele"
    description = "Kurulu zamanlanmış görevleri numaralarıyla listeler."
    args_model = NoArgs

    def describe(self, args: NoArgs, ctx: ToolContext) -> list[Action]:
        return []

    async def run(self, args: NoArgs, ctx: ToolContext) -> ToolResult:
        jobs = _read(self._store.jobs)
        # Sonuçlar başka sohbetlerin cevabıdır: başkasının yazdığı ya da buluta gitmeyecek metin taşıyabilir.
        lines = [job_line(replace(job, last_run=None)) for job in jobs]
        return ToolResult("\n".join(lines) or t("Zamanlanmış görev yok."), quoted=True)


class DeleteJobTool(_JobTool[NumberArgs]):
    name = "gorev_sil"
    description = "Zamanlanmış görevi iptal eder."
    args_model = NumberArgs

    def describe(self, args: NumberArgs, ctx: ToolContext) -> list[Action]:
        job = _read(lambda: self._store.job(args.no))
        summary = t("Görevi iptal et: {job}", job=schedule.describe_job(job))
        return [
            Action(ActionKind.TASK, job.request, summary, risk=t("Görev bir daha çalışmayacak."), grave=True)
        ]

    async def run(self, args: NumberArgs, ctx: ToolContext) -> ToolResult:
        try:
            await asyncio.to_thread(delete_job, self._store, args.no)
        except (StoreError, ScheduleError) as error:
            raise ToolError(str(error)) from None
        return ToolResult(t("Görev {no} iptal edildi.", no=args.no))


def create_job(store: Store, job: Job) -> Job:
    """Kaydeder ve Windows'a bildirir; Windows kabul etmezse kayıt da kalmaz."""
    job = replace(job, number=store.add_job(job))
    try:
        schedule.register(job)
    except BaseException:
        with suppress(StoreError):
            store.delete_job(job.number)
        raise
    return job


def delete_job(store: Store, number: int) -> None:
    store.job(number)  # yoksa hata
    schedule.unregister(number)
    store.delete_job(number)


def job_line(job: Job) -> str:
    done = (
        t(
            " Son çalışma {date} {clock}: {outcome}",
            date=date_text(job.last_run),
            clock=f"{job.last_run:%H:%M}",
            outcome=job.outcome,
        )
        if job.last_run
        else ""
    )
    return f"{job.number}. {schedule.describe_job(job)}: {job.request}{done}"


def _read[T](work: Callable[[], T]) -> T:
    try:
        return work()
    except StoreError as error:
        raise ToolError(str(error)) from None


def schedule_set(store: Store, model: Callable[[], tuple[str, str]]) -> ToolSet:
    tools = [tool(store, model) for tool in (ScheduleTool, ListJobsTool, DeleteJobTool)]
    purpose = t("ileri bir saatte ya da düzenli olarak kendiliğinden yapılacak iş, hatırlatma")
    return ToolSet("zamanli", t(_GUIDE), tools, purpose=purpose)
