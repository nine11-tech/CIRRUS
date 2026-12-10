"""Students-owned reference metadata retention; no Attendance database access."""
from services.retention import RetentionWorker, STUDENTS


def worker(connect, swift, validator, **settings):
    return RetentionWorker(STUDENTS, connect, swift, validator, **settings)
