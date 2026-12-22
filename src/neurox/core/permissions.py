"""İzin motoru: her araç çağrısından önce "yap / sor / reddet" kararını verir."""

from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from neurox.core.command_guard import ProtectedPaths, is_compound, segments, why_blocked
from neurox.core.config import PermissionRules, home_dir
from neurox.core.paths import display_path, resolve_path
from neurox.tools.base import Action, ActionKind, ToolError


class Mode(StrEnum):
    PLAN = "plan"
    NORMAL = "normal"
    EDITS = "düzenleme"
    BYPASS = "atla"

    @property
    def label(self) -> str:
        return {
            Mode.PLAN: "Plan",
            Mode.NORMAL: "Normal",
            Mode.EDITS: "Düzenlemeleri kabul et",
            Mode.BYPASS: "İzinleri atla",
        }[self]


class Verdict(StrEnum):
    ALLOW = "izin"
    ASK = "sor"
    DENY = "ret"


@dataclass(frozen=True, slots=True)
class Decision:
    verdict: Verdict
    reason: str = ""


_ALLOW = Decision(Verdict.ALLOW)
_ASK = Decision(Verdict.ASK)
_FILE_KINDS = {ActionKind.READ, ActionKind.WRITE, ActionKind.DELETE}
_RULE = re.compile(r"^\s*(\w+)\s*\((.*)\)\s*$", re.DOTALL)
SECRET_NAMES = re.compile(
    r"^(\.env(\..+)?|.*\.(pem|key|pfx|p12|kdbx|ppk)|id_(rsa|dsa|ecdsa|ed25519)|\.netrc|\.npmrc|\.pypirc"
    r"|\.git-credentials|login data|cookies|key4\.db|logins\.json)$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Rule:
    kind: ActionKind
    pattern: str

    @classmethod
    def parse(cls, text: str) -> Rule:
        match = _RULE.match(text)
        kinds = {os.path.normcase(k.value): k for k in ActionKind}
        if not match or os.path.normcase(match[1]) not in kinds or not match[2].strip():
            raise ValueError(f"Geçersiz izin kuralı: {text!r}. Örnek: Yaz(Masaüstü/**)")
        return cls(kinds[os.path.normcase(match[1])], match[2].strip())

    def __str__(self) -> str:
        return f"{self.kind.value}({self.pattern})"

    def may_match_under(self, folder: str, cwd: Path) -> bool:
        """Kural, ``folder`` içindeki bir öğeyi hedefliyor olabilir mi? Emin olunamazsa evet."""
        pattern = self.pattern.replace("/", "\\")
        head = re.split(r"[*?]", pattern, maxsplit=1)[0]
        base = pattern if head == pattern else head.rpartition("\\")[0]
        try:
            root = os.path.normcase(str(resolve_path(base, cwd) if base else cwd))
        except ToolError:
            return False
        top = os.path.normcase(folder).rstrip("\\") + "\\"
        return root.startswith(top) or ("**" in pattern and top.startswith(root.rstrip("\\") + "\\"))

    def matches_path(self, target: str, cwd: Path) -> bool:
        if self.pattern in ("*", "**"):
            return True
        pattern = self.pattern.replace("/", "\\")
        path = os.path.normcase(target)
        try:
            if "*" not in pattern and "?" not in pattern:
                return path == os.path.normcase(str(resolve_path(pattern, cwd)))
            head = re.split(r"[*?]", pattern, maxsplit=1)[0]
            folder, _, _ = head.rpartition("\\")
            root = os.path.normcase(str(resolve_path(folder, cwd))) if folder else os.path.normcase(str(cwd))
        except ToolError:
            return False
        rest = pattern[len(folder) + 1 :] if folder else pattern
        if rest == "**":
            return path == root or path.startswith(root.rstrip("\\") + "\\")
        # Tek yıldız klasör sınırını geçmez.
        regex = re.escape(root.rstrip("\\") + "\\") + "".join(
            {"**": ".*", "*": r"[^\\]*", "?": r"[^\\]"}.get(p, re.escape(os.path.normcase(p)))
            for p in re.split(r"(\*\*|\*|\?)", rest)
        )
        return re.fullmatch(regex, path) is not None


def _command_allowed_by(rule: Rule, command: str) -> bool:
    command = command.strip()
    if rule.pattern == command:
        return True
    if "*" not in rule.pattern or is_compound(command):
        return False
    pattern = rule.pattern.casefold()
    text = command.casefold()
    return fnmatch.fnmatchcase(text, pattern) or (pattern.endswith(" *") and text == pattern[:-2])


def _command_denied_by(rule: Rule, command: str) -> bool:
    pattern = rule.pattern.casefold()
    if "*" not in pattern:
        pattern += "*"
    parts = [command.strip(), *segments(command)]
    return any(fnmatch.fnmatchcase(p.casefold(), pattern) for p in parts)


class PermissionEngine:
    def __init__(
        self,
        rules: PermissionRules,
        cwd: Path,
        mode: Mode = Mode.NORMAL,
        local_only_dirs: Sequence[str] = (),
    ) -> None:
        self.mode = mode
        self.cwd = cwd
        self.tainted = False  # oturuma web içeriği girdi
        self.touched_local_only = False  # "yalnızca yerel" içerik okundu
        self._deny = [Rule.parse(r) for r in rules.deny]
        self._ask = [Rule.parse(r) for r in rules.ask]
        self._allow = [Rule.parse(r) for r in rules.allow]
        self._session: list[Rule] = []
        home = Path.home()
        self._main_dirs = [resolve_path(n, cwd) for n in ("Masaüstü", "Belgeler", "İndirilenler")]
        others = [resolve_path(n, cwd) for n in ("Resimler", "Müzik", "Videolar")]
        self.protected = ProtectedPaths(home_dir(), [*self._main_dirs, *others])
        self._local_only = [resolve_path(d, cwd) for d in local_only_dirs]
        self._secret_dirs = [
            home / ".ssh", home / ".aws", home / ".azure", home / ".gnupg", home / ".kube", home / ".docker",
            *(home / "AppData" / "Local" / p for p in (
                r"Google\Chrome\User Data", r"Microsoft\Edge\User Data", r"BraveSoftware",
                r"Microsoft\Credentials", r"Microsoft\Vault",
            )),
            *(home / "AppData" / "Roaming" / p for p in (
                r"Mozilla\Firefox", "Opera Software", r"Microsoft\Credentials", r"Microsoft\Protect",
                r"Microsoft\Vault", r"gcloud", "Bitwarden",
            )),
        ]  # fmt: skip
        # Buraya yazılan dosya sonradan kendiliğinden çalışır; "düzenlemeleri kabul et" yetmez.
        self._autorun_dirs = [
            home / "AppData" / "Roaming" / r"Microsoft\Windows\Start Menu",
            Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu",
            *(self._main_dirs[1] / n for n in ("WindowsPowerShell", "PowerShell")),
        ]

    # --- karar ------------------------------------------------------------------------------

    def decide(self, actions: Sequence[Action], *, cloud: bool = False) -> Decision:
        if not actions:
            return _ALLOW
        decisions = [self._decide_one(a, cloud) for a in actions]
        for verdict in (Verdict.DENY, Verdict.ASK):
            for decision in decisions:
                if decision.verdict is verdict:
                    return decision
        return _ALLOW

    def may_read(self, path: Path, *, cloud: bool = False) -> bool:
        """Arama gibi toplu işler her öğeyi buradan geçirir; sorulması gereken de okunmaz."""
        return self._decide_one(Action(ActionKind.READ, str(path), ""), cloud).verdict is Verdict.ALLOW

    def _decide_one(self, action: Action, cloud: bool) -> Decision:
        if why := self._hard_block(action):
            return Decision(Verdict.DENY, f"NeuroX bunu hiçbir modda yapmaz: {why}.")
        if cloud and self._is_local_only(action, cloud=True):
            return Decision(Verdict.DENY, '"Yalnızca yerel" işaretli klasör bulut modeline açılamaz.')
        if any(self._matches(r, action, deny=True) for r in self._deny):
            return Decision(Verdict.DENY, "Kullanıcının reddetme kuralı bunu engelliyor.")
        safe = action.kind in (ActionKind.READ, ActionKind.SEARCH)
        if self.mode is Mode.PLAN and not safe:
            return Decision(
                Verdict.DENY, "Plan modunda hiçbir şey değiştirilmez. Ne yapacağını plan olarak yaz."
            )
        if self.mode is Mode.BYPASS:
            return _ALLOW
        if any(self._matches(r, action, deny=True) for r in self._ask):
            return Decision(Verdict.ASK, "Sorma kuralı")
        if any(self._matches(r, action) for r in [*self._allow, *self._session]):
            if action.kind is ActionKind.COMMAND and self.tainted:
                return Decision(Verdict.ASK, "Sohbete internetten içerik girdi, komutlar yeniden soruluyor.")
            return _ALLOW
        return self._default(action)

    def _default(self, action: Action) -> Decision:
        if action.kind is ActionKind.SEARCH:
            return _ALLOW
        if action.kind is ActionKind.READ:
            if self._is_secret(action.target):
                return Decision(Verdict.ASK, "Parola veya anahtar içerebilecek bir dosya.")
            return _ALLOW
        if self.mode is Mode.EDITS:
            if action.kind is ActionKind.APP:
                # Adresin içine veri konup dışarı sızdırılabilir.
                if self.tainted and action.target.casefold().startswith(("http:", "https:")):
                    return Decision(Verdict.ASK, "Sohbete internetten içerik girdi, adresler soruluyor.")
                return _ALLOW
            if action.kind is ActionKind.WRITE and self._is_editable(action.target):
                return _ALLOW
        return _ASK

    def _hard_block(self, action: Action) -> str | None:
        if action.kind is ActionKind.COMMAND:
            return why_blocked(action.target, action.cwd or self.cwd, self.protected)
        if action.kind is ActionKind.DELETE:
            return self.protected.why_not_delete(action.target)
        if action.kind is ActionKind.WRITE:
            return self.protected.why_not_write(action.target)
        return None

    # --- yol sınıfları ----------------------------------------------------------------------

    @staticmethod
    def _inside(target: str, folders: Sequence[Path]) -> bool:
        path = os.path.normcase(target)
        roots = (os.path.normcase(str(f)).rstrip("\\") for f in folders)
        return any(path == r or path.startswith(r + "\\") for r in roots)

    def _is_secret(self, target: str) -> bool:
        return self._inside(target, self._secret_dirs) or bool(SECRET_NAMES.match(Path(target).name))

    def _is_editable(self, target: str) -> bool:
        if self._is_secret(target) or self._inside(target, self._autorun_dirs):
            return False
        if ".git" in (p.casefold() for p in Path(target).parts):
            return False
        return self._inside(target, [self.cwd, *self._main_dirs])

    def _is_local_only(self, action: Action, *, cloud: bool = False) -> bool:
        if action.kind in _FILE_KINDS or action.kind is ActionKind.APP:
            root = [Path(action.target)]
            # Bulutta eleme yapan araç o klasörlere hiç girmez; yerelde girer.
            enters = action.recursive and not (cloud and action.filtered)
            covers = enters and any(self._inside(str(d), root) for d in self._local_only)
            return covers or self._inside(action.target, self._local_only)
        if action.kind is ActionKind.COMMAND and self._local_only:
            text = os.path.normcase(action.target.replace("/", "\\"))
            here = self._inside(str(action.cwd or self.cwd), self._local_only)
            return here or any(os.path.normcase(d.name) in text for d in self._local_only)
        return False

    def note_executed(self, actions: Sequence[Action], *, cloud: bool = False) -> None:
        if any(self._is_local_only(a, cloud=cloud) for a in actions):
            self.touched_local_only = True

    # --- kurallar ---------------------------------------------------------------------------

    def _matches(self, rule: Rule, action: Action, *, deny: bool = False) -> bool:
        if rule.kind is not action.kind:
            return False
        if action.kind in _FILE_KINDS:
            if (
                deny
                and action.recursive
                and not action.filtered
                and rule.may_match_under(action.target, self.cwd)
            ):
                return True
            return rule.matches_path(action.target, self.cwd)
        if action.kind is ActionKind.COMMAND:
            return (_command_denied_by if deny else _command_allowed_by)(rule, action.target)
        return fnmatch.fnmatchcase(action.target.casefold(), rule.pattern.casefold())

    def suggest_rules(self, actions: Sequence[Action]) -> list[Rule]:
        """ "Hep izin ver" seçilirse eklenecek kurallar; genellenemiyorsa boş."""
        rules = []
        for action in actions:
            if action.kind in (ActionKind.DELETE, ActionKind.INPUT):
                return []
            if action.kind in _FILE_KINDS:
                if self._is_secret(action.target) or self._inside(action.target, self._autorun_dirs):
                    return []
                folder = display_path(Path(action.target).parent).replace("\\", "/")
                rules.append(Rule(action.kind, f"{folder.rstrip('/')}/**"))
            elif "*" in action.target:
                return []  # yıldız kuralda joker sayılırdı
            else:
                rules.append(Rule(action.kind, action.target.strip()))
        return rules

    def allow_for_session(self, rules: Sequence[Rule]) -> None:
        self._session.extend(r for r in rules if r not in self._session)

    def allow_always(self, rules: Sequence[Rule]) -> None:
        self._allow.extend(r for r in rules if r not in self._allow)

    @property
    def session_rules(self) -> list[Rule]:
        return list(self._session)
