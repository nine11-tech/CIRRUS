"""Attendance-owned photo metadata retention, independent of S03-01 runtime."""
from services.retention import ATTENDANCE, RetentionWorker


def worker(connect, swift, validator, **settings):
    return RetentionWorker(ATTENDANCE, connect, swift, validator, **settings)
