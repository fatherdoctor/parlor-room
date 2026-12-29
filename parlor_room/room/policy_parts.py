from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


class Window:
    """The active days and hours, in the zone that the window names.

    A window is a list of spans, one for each of its days: from the first instant at which the clock of the zone
    reads `start` on that date to the first instant at which it reads `end`. So on the night the clocks go back
    an hour that the clock shows twice is in the window once, and on the night they go forward a time that the
    clock never shows stands for the instant of the change. Idea only, no code taken: OpenClaw,
    `form-schedule.ts` (planned windows): use the room's zone and test both daylight-saving changes.
    """

    @staticmethod
    def zone(name):
        # UTC needs no time zone data (`site_config.valid_time_zone`).
        return timezone.utc if name == "UTC" else ZoneInfo(name)

    @staticmethod
    def minutes(text):
        return int(text[:2]) * 60 + int(text[3:])

    @staticmethod
    def instant(zone, day, minutes):
        """The first instant at which the clock of the zone reads this many minutes after midnight of `day`."""
        wall = datetime(day.year, day.month, day.day) + timedelta(minutes=minutes)
        # `fold` 0 is the first of two instants with the same reading.
        first = int(wall.replace(tzinfo=zone).timestamp())
        if datetime.fromtimestamp(first, zone).replace(tzinfo=None) == wall:
            return first
        # The clock never reads this time: it jumped over it. The two readings of the date lie on the two sides
        # of the change, so the instant of the change is found between them.
        low, high = sorted((first, int(wall.replace(tzinfo=zone, fold=1).timestamp())))
        after = datetime.fromtimestamp(high, zone).utcoffset()
        while high - low > 1:
            middle = (low + high) // 2
            if datetime.fromtimestamp(middle, zone).utcoffset() == after:
                high = middle
            else:
                low = middle
        return high

    @classmethod
    def spans(cls, window, now):
        """The spans of the window from the day before `now` to eight days after it, as `(start, end)`."""
        zone = cls.zone(window["zone"])
        today = datetime.fromtimestamp(now, zone).date()
        start, end = cls.minutes(window["start"]), cls.minutes(window["end"])
        if end <= start:
            end += 24 * 60
        found = []
        for offset in range(-1, 9):
            day = today + timedelta(days=offset)
            if day.weekday() in window["days"]:
                found.append((cls.instant(zone, day, start), cls.instant(zone, day, end)))
        return found

    @classmethod
    def open(cls, window, now):
        return any(start <= now < end for start, end in cls.spans(window, now))

    @classmethod
    def opens(cls, window, now):
        """The next instant after `now` at which the window opens, or None."""
        return min((start for start, end in cls.spans(window, now) if start > now and end > start), default=None)

    @classmethod
    def wait(cls, windows, now):
        """Seconds until every one of these windows is open: 0 when they are open now, None when no such time is
        found in the days ahead."""
        moment = now
        for _ in range(64):
            closed = [window for window in windows if not cls.open(window, moment)]
            if not closed:
                return moment - now
            moment = cls.opens(closed[0], moment)
            if moment is None:
                return None
        return None
