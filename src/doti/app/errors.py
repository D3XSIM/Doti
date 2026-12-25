from __future__ import annotations


class AppError(Exception):
    """Kullanıcının düzeltebileceği bir sorun; metni olduğu gibi gösterilir."""

    def __init__(self, text: str, in_terminal: str = "") -> None:
        super().__init__(f"{text} {in_terminal}".rstrip())
        self.text = text  # pencerede: yazılacak komut söylenmez, aynı işin orada bir yeri vardır
