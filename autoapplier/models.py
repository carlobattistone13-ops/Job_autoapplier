from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Job:
    source: str            # workday | greenhouse | lever | ashby | smartrecruiters | generic
    company: str
    external_id: str
    title: str
    url: str
    location: str = ""
    description: str = ""  # plain text
    posted: str = ""
    remote: Optional[bool] = None
    extra: dict = field(default_factory=dict)

    @property
    def uid(self) -> str:
        return f"{self.source}:{self.company}:{self.external_id}"
