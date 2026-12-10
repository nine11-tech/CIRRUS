"""Attendance photo.stored outbox publisher with broker-confirmed retries."""

import logging
import math
from threading import Event
import time

from services.attendance import store


LOGGER = logging.getLogger(__name__)


def publish_once(producer, connect, *, timeout=10):
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) \
            or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("outbox flush timeout must be positive")
    rows = store.unpublished(connect)
    if not rows:
        return 0
    confirmed = []
    failed = []

    def callback(index):
        def delivered(error, _message):
            (failed if error is not None else confirmed).append(index)
        return delivered

    try:
        for index, row in enumerate(rows):
            producer.produce(row["topic"], key=bytes(row["record_key"]),
                             value=bytes(row["value"]), on_delivery=callback(index))
        pending = producer.flush(timeout)
    except Exception:
        return 0
    if pending:
        return 0
    sent = sorted(index for index in confirmed if index not in failed)
    event_ids = [rows[index]["event_id"] for index in sent]
    store.mark_published(connect, event_ids)
    return len(event_ids)


def run(producer, connect, stop, *, interval=1.0, timeout=10):
    if not isinstance(stop, Event):
        raise ValueError("outbox needs a thread-safe stop event")
    if (isinstance(interval, bool) or not isinstance(interval, (int, float))
            or not math.isfinite(interval) or interval <= 0):
        raise ValueError("outbox interval must be positive")
    while not stop.is_set():
        try:
            sent = publish_once(producer, connect, timeout=timeout)
            if sent:
                LOGGER.info("attendance photo outbox published %s event(s)", sent)
        except Exception:
            # Do not emit SQL details, event bytes, identifiers or Swift credentials.
            LOGGER.error("attendance photo outbox retry failed")
        stop.wait(interval)
