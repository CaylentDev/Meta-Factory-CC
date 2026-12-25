"""Classify a date by business-day type. Bands compare like with like: a holiday with a holiday, a Monday with a Monday."""
from datetime import date, timedelta
from pathlib import Path

import yaml

DAY_TYPES = ("holiday", "weekend", "month_end", "monday", "normal")


class Calendar:
    def __init__(self, path=Path(__file__).with_name("business_calendar.yaml")):
        data = yaml.safe_load(Path(path).read_text())
        self.version = data["version"]
        self.start, self.end = data["covers"]["from"], data["covers"]["to"]
        self.holidays = frozenset(data["holidays"])

    def is_business_day(self, day: date) -> bool:
        self._check(day)
        return day.weekday() < 5 and day not in self.holidays

    def day_type(self, day: date) -> str:
        """One type per date, the most specific first."""
        self._check(day)
        if day in self.holidays:
            return "holiday"
        if day.weekday() >= 5:
            return "weekend"
        if self._last_business_day(day):
            return "month_end"
        return "monday" if day.weekday() == 0 else "normal"

    def _last_business_day(self, day: date) -> bool:
        later = day + timedelta(days=1)
        while later.month == day.month:
            if later.weekday() < 5 and later not in self.holidays:
                return False
            later += timedelta(days=1)
        return True

    def _check(self, day: date):
        if not self.start <= day <= self.end:
            raise ValueError(f"{day} is outside calendar {self.version} ({self.start} to {self.end})")
