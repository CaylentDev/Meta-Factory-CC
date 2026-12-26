"""What every gate returns."""
from dataclasses import asdict, dataclass, field


@dataclass
class Verdict:
    gate: str
    problems: list[str] = field(default_factory=list)
    # Whether another build attempt could help. If not, the run halts for a person.
    fixable: bool = False
    details: dict = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return not self.problems

    def as_dict(self) -> dict:
        return {**asdict(self), "result": "pass" if self.passed else "fail"}
