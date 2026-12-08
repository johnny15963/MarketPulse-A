from .core import ZONE, phase


def minute_slot(moment):
    return moment.astimezone(ZONE).replace(second=0, microsecond=0)


def milliseconds_to_next_minute(moment):
    remaining = 60_000_000 - (moment.second * 1_000_000 + moment.microsecond)
    return (remaining + 999) // 1000


def live_due(moment, last_minute):
    """Automatic collection only runs on a Beijing-time minute boundary."""
    moment = moment.astimezone(ZONE)
    if moment.second != 0 or minute_slot(moment) == last_minute:
        return False
    closing = moment.weekday() < 5 and '15:00' <= moment.strftime('%H:%M') <= '15:05'
    return phase(moment) == '盘中' or closing


def history_due(moment, last, monotonic, incomplete, resumed=False):
    if resumed or last is None:
        return True
    return monotonic - last >= 900 and (incomplete or phase(moment) == '已收盘')
