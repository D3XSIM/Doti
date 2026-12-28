import subprocess
import xml.etree.ElementTree as ElementTree
from datetime import datetime
from types import SimpleNamespace

import pytest
from fakes import FakeApprover, FakeProvider, calls, says

from doti.app import manage
from doti.core import schedule
from doti.core.agent import Agent
from doti.core.config import PermissionRules
from doti.core.events import Answer, ToolFinished
from doti.core.language import use
from doti.core.messages import ToolCall
from doti.core.permissions import Mode, PermissionEngine
from doti.core.program import job_command
from doti.core.schedule import REPEATS, ScheduleError, describe_job, first_run, task_xml
from doti.core.store import Job, Store, StoreError
from doti.core.undo import UndoStore
from doti.providers import keys
from doti.tools.base import ToolContext, ToolRegistry
from doti.tools.schedule import create_job, delete_job, schedule_set

NOW = datetime(2027, 1, 6, 12, 0)  # çarşamba
NS = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "doti.db")


@pytest.fixture
def windows(monkeypatch):
    """Gerçek Görev Zamanlayıcı'ya dokunmaz."""
    known = {}
    monkeypatch.setattr(schedule, "register", lambda job, **_: known.__setitem__(job.number, job))
    monkeypatch.setattr(schedule, "unregister", lambda number: known.pop(number, None))
    return known


@pytest.mark.parametrize(
    ("clock", "repeat", "day", "on", "expected"),
    [
        ("13:00", "bir kez", "", "", datetime(2027, 1, 6, 13)),
        ("09.30", "bir kez", "", "", datetime(2027, 1, 7, 9, 30)),
        ("09:30", "bir kez", "cuma", "", datetime(2027, 1, 8, 9, 30)),
        ("09:30", "bir kez", "", "2027-02-01", datetime(2027, 2, 1, 9, 30)),
        ("12:00", "her gün", "", "", datetime(2027, 1, 7, 12)),
        ("09:00", "her hafta", "çarşamba", "", datetime(2027, 1, 13, 9)),
        ("13:00", "hafta içi", "", "2027-01-09", datetime(2027, 1, 11, 13)),
        ("09:30", "her gün", "", "2024-12-31", datetime(2027, 1, 7, 9, 30)),
        ("09:30", "her hafta", "", "2024-12-31", datetime(2027, 1, 12, 9, 30)),  # o gün salıydı
    ],
)
def test_first_run(clock, repeat, day, on, expected):
    assert first_run(clock, repeat, day, on, NOW) == expected


@pytest.mark.parametrize(
    ("clock", "repeat", "day", "on"),
    [
        ("25:00", "bir kez", "", ""),
        ("dokuz", "bir kez", "", ""),
        ("09:00", "bir kez", "", "2027-01-05"),
        ("09:00", "her hafta", "", ""),
        ("09:00", "her ay", "", ""),
        ("09:00", "her hafta", "monday", ""),
    ],
)
def test_wrong_times(clock, repeat, day, on):
    with pytest.raises(ScheduleError):
        first_run(clock, repeat, day, on, NOW)


def job(tmp_path, repeat="bir kez", **kw):
    return Job('çay & "süt" <al>', tmp_path, "normal", "yerel", "m", datetime(2099, 1, 5, 9), repeat, **kw)


@pytest.mark.parametrize("repeat", REPEATS)
def test_windows_accepts_the_task(tmp_path, repeat):
    """Yalnızca denetletir, görev kurmaz."""
    schedule.register(job(tmp_path, repeat, number=7), only_validate=True)


def test_task_runs_doti_with_the_users_own_rights(tmp_path):
    root = ElementTree.fromstring(task_xml(job(tmp_path, number=7)))
    text = {element.tag.removeprefix(NS): element.text for element in root.iter()}
    assert text["RunLevel"] == "LeastPrivilege" and text["LogonType"] == "InteractiveToken"
    assert text["Command"].endswith("pythonw.exe")
    assert text["Arguments"].startswith("-I -m doti.cli.main gorev calistir 7 --veri ")
    assert "çay" not in "".join(filter(None, text.values()))  # istek yalnızca kayıt dosyasında


def test_the_command_windows_starts_really_runs_doti(tmp_path):
    """Aynı komut, görevi çalıştırmak yerine listeler: model yüklenmez, ekrana pencere gelmez."""
    Store().add_job(job(tmp_path))
    *program, _run, _number = job_command(1)
    done = subprocess.run([*program, "liste"], capture_output=True, encoding="utf-8", timeout=60, check=False)
    assert (done.returncode, done.stderr) == (0, "")
    assert 'çay & "süt" <al>' in done.stdout


def test_descriptions(tmp_path):
    shown = [describe_job(job(tmp_path, repeat)) for repeat in REPEATS]
    assert shown == ["05.01.2099 pazartesi 09:00", "her gün 09:00", "hafta içi 09:00", "her pazartesi 09:00"]


def test_refused_task_leaves_no_record(tmp_path, store, monkeypatch):
    def refuse(_job):
        raise ScheduleError("olmaz")

    monkeypatch.setattr(schedule, "register", refuse)
    with pytest.raises(ScheduleError):
        create_job(store, job(tmp_path))
    assert store.jobs() == []


def test_unknown_job_is_not_deleted(store, windows):
    with pytest.raises(StoreError):
        delete_job(store, 5)


def make(tmp_path, store, script, *answers, mode=Mode.NORMAL):
    registry = ToolRegistry()
    registry.add_set(schedule_set(store, lambda: ("yerel", "sahte")))
    registry.open_set("zamanli")
    engine = PermissionEngine(PermissionRules(), tmp_path, mode)
    context = ToolContext(tmp_path, UndoStore(tmp_path / "undo"), "t")
    approver = FakeApprover(*answers)
    return Agent(FakeProvider(script), registry, engine, context, approver), approver


async def results(agent, text="yarın sabah hatırlat"):
    return [e.result async for e in agent.run(text) if isinstance(e, ToolFinished)]


@pytest.mark.parametrize("mode", [Mode.NORMAL, Mode.EDITS, Mode.BYPASS])
async def test_new_job_is_asked_in_every_mode(tmp_path, store, windows, mode):
    add = calls(ToolCall("gorev_zamanla", {"istek": "Çöpü çıkar", "saat": "09:00", "tekrar": "her gün"}))
    agent, approver = make(tmp_path, store, [add, says("kuruldu")], Answer.ONCE, mode=mode)
    [result] = await results(agent)
    assert "kuruldu" in result.text and windows[1].request == "Çöpü çıkar"
    [request] = approver.requests
    assert "her gün 09:00" in request.actions[0].summary and "sormadan" in request.actions[0].risk
    assert request.rules == []


async def test_plan_mode_sets_up_nothing(tmp_path, store, windows):
    add = calls(ToolCall("gorev_zamanla", {"istek": "Çöpü çıkar", "dakika_sonra": 5}))
    agent, _ = make(tmp_path, store, [add, says("plan")], mode=Mode.PLAN)
    assert (await results(agent))[0].is_error and not windows


async def test_job_keeps_the_model_and_rights_it_was_made_with(tmp_path, store, windows):
    args = {"istek": "Rapor yaz", "dakika_sonra": 5, "dosya_yazabilir": True}
    agent, approver = make(tmp_path, store, [calls(ToolCall("gorev_zamanla", args)), says("ok")], Answer.ONCE)
    await results(agent)
    assert (windows[1].mode, windows[1].provider, windows[1].model) == ("düzenleme", "yerel", "sahte")
    assert "Dosya yazabilir" in approver.requests[0].actions[0].detail


@pytest.mark.parametrize("mode", [Mode.NORMAL, Mode.BYPASS])
async def test_deleting_a_job_is_asked_in_every_mode(tmp_path, store, windows, mode):
    create_job(store, job(tmp_path))
    script = [calls(ToolCall("gorev_sil", {"no": 1})), says("olmadı")]
    agent, approver = make(tmp_path, store, script, Answer.DENY, mode=mode)
    assert (await results(agent))[0].is_error and len(approver.requests) == 1 and store.jobs()


async def test_minutes_and_repeating_do_not_go_together(tmp_path, store, windows):
    """Onayda "5 dakika sonra" yazıp her gün çalışan görev kurulmasın."""
    args = {"istek": "Çöpü çıkar", "dakika_sonra": 5, "tekrar": "her gün"}
    agent, approver = make(tmp_path, store, [calls(ToolCall("gorev_zamanla", args)), says("olmadı")])
    assert (await results(agent))[0].is_error and not approver.requests


async def test_private_content_does_not_leave_in_a_job(tmp_path, store, windows):
    add = calls(ToolCall("gorev_zamanla", {"istek": "Maaşım 100", "dakika_sonra": 5}))
    agent, approver = make(tmp_path, store, [add, says("olmadı")], mode=Mode.BYPASS)
    agent.permissions.touched_local_only = True
    [result] = await results(agent)
    assert "yalnızca yerel" in result.text and not approver.requests and not windows


async def test_model_does_not_see_what_a_job_answered(tmp_path, store, windows):
    number = create_job(store, job(tmp_path, "her gün")).number
    store.finish_job(number, "Maaşın 100")
    agent, _ = make(tmp_path, store, [calls(ToolCall("gorev_listele", {})), says("ok")])
    [listed] = await results(agent)
    assert "her gün" in listed.text and "Maaş" not in listed.text


async def test_list_and_delete(tmp_path, store, windows):
    create_job(store, job(tmp_path))
    script = [
        calls(ToolCall("gorev_listele", {})),
        calls(ToolCall("gorev_sil", {"no": 1})),
        calls(ToolCall("gorev_sil", {"no": 1})),
        says("ok"),
    ]
    agent, _ = make(tmp_path, store, script, Answer.ONCE)
    listed, deleted, again = await results(agent)
    assert "1. 05.01.2099" in listed.text and "iptal edildi" in deleted.text and again.is_error
    assert store.jobs() == [] and not windows


class FakeFolder:
    """Görev Zamanlayıcı'daki bir klasör."""

    def __init__(self, *names, folders=()):
        self.names, self.folders = list(names), dict(folders)

    def GetTasks(self, _):
        return Counted(SimpleNamespace(Name=name) for name in self.names)

    def GetFolders(self, _):
        return Counted(self.folders)

    def GetFolder(self, name):
        if name not in self.folders:
            raise OSError(name)
        return self.folders[name]

    def DeleteTask(self, name, _):
        self.names.remove(name)

    def DeleteFolder(self, name, _):
        del self.folders[name]


class Counted(list):
    Count = property(len)


def test_uninstall_removes_only_the_tasks_of_this_data(tmp_path, monkeypatch):
    ours = [schedule._task_name(1), schedule._task_name(12)]
    other = "gorev-1-abcdef"  # başka bir veri klasörünün (geliştirme sürümünün) görevi
    root = FakeFolder(folders={"Doti": FakeFolder(*ours, other)})
    monkeypatch.setattr(schedule, "_with_scheduler", lambda work: work(root))
    schedule.unregister_all()
    assert root.folders["Doti"].names == [other]
    root.folders["Doti"].names = list(ours)
    schedule.unregister_all()
    assert not root.folders  # boş klasör de kalmaz
    schedule.unregister_all()


@pytest.mark.parametrize("with_keys", [True, False])
def test_uninstall_forgets_jobs_and_keys(tmp_path, monkeypatch, with_keys):
    monkeypatch.setenv("DOTI_HOME", str(tmp_path))
    monkeypatch.setattr(schedule, "unregister_all", lambda: None)
    monkeypatch.setattr(keys, "saved_names", lambda: ["mcp:eski", "openai"])
    deleted = []
    monkeypatch.setattr(keys, "delete_key", deleted.append)
    manage.forget_windows_records(with_keys=with_keys)
    assert not any(tmp_path.iterdir())  # hiç açılmamış Doti'yi kaldırmak veri klasörü oluşturmaz
    store = Store()
    store.add_job(job(tmp_path))
    manage.forget_windows_records(with_keys=with_keys)
    # veriler kalıp Doti yeniden kurulunca çalışmayacak görev görünmesin; silineceklerse fark etmez
    assert bool(store.jobs()) is with_keys
    assert deleted == (["mcp:eski", "openai"] * 2 if with_keys else [])


def test_uninstall_deletes_keys_even_if_the_rest_fails(tmp_path, monkeypatch):
    def refuse(*_):
        raise schedule.ScheduleError("erişim yok")

    deleted = []
    monkeypatch.setenv("DOTI_HOME", str(tmp_path))
    (tmp_path / "doti.db").write_bytes(b"bozuk" * 200)
    monkeypatch.setattr(schedule, "unregister_all", refuse)
    monkeypatch.setattr(keys, "saved_names", lambda: ["ilk", "openai"])
    monkeypatch.setattr(keys, "delete_key", lambda name: refuse() if name == "ilk" else deleted.append(name))
    with pytest.raises(ExceptionGroup) as failed:
        manage.forget_windows_records(with_keys=True)
    assert deleted == ["openai"] and len(failed.value.exceptions) == 2


def test_time_is_written_as_the_language_writes_it() -> None:
    shown = {}
    for language in ("tr", "en", "de", "zh"):
        use(language)
        shown[language] = schedule.describe_time(datetime(2026, 12, 29, 9, 30))
    assert shown == {
        "tr": "29.12.2026 salı 09:30",
        "en": "Tuesday, 2026-12-29, 09:30",
        "de": "Dienstag, 29.12.2026, 09:30",
        "zh": "2026-12-29 周二 09:30",
    }
