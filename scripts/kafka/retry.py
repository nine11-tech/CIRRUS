"""S03-05 shared retry policy for Kafka consumers: bounded attempts, exponential backoff, jitter.

A consumer calls `attempt(operation, policy)` around the part of handling a record that can
fail for a transient reason (a dependency that is down, a database that is busy). The
operation receives the attempt number, so a DLQ event built on the last attempt carries the
real count. Anything the `transient` predicate does not accept is not retried: a poison
record goes to the DLQ at once, and a bug stops the consumer.

The policy follows the S01-08 proposal "up to 3 attempts, with backoff steps 1s, 5s and
25s", read as: the first delivery plus up to three retries, waiting about 1 s, 5 s and 25 s
before them. So the DLQ shows `attempt: 4` after exhaustion. Each wait is moved by up to
±20 % at random, so consumers that failed together do not retry together.

Time budget. While a consumer retries, it does not poll, and Kafka removes a consumer that
does not poll within `max.poll.interval.ms` (300 s by default) from its group. So a policy's
worst case is bounded: its waits, each at the top of its jitter, may total at most
MAX_WAIT_SECONDS, and `worst_case_seconds(operation_seconds)` adds the time every attempt may
block (a database or broker timeout). A consumer that runs several retried steps for one
record sets its `max.poll.interval.ms` from `poll_interval_ms`, which refuses a budget above
MAX_POLL_INTERVAL_MS instead of letting the group evict the consumer mid-retry.

The clock is not read here: `sleep` and `rand` are injected, so tests run without waiting.
"""
from dataclasses import dataclass
import math
import random
import time


MAX_WAIT_SECONDS = 120               # All waits of one policy, jitter at its maximum.
DEFAULT_POLL_INTERVAL_MS = 300_000   # Kafka's default max.poll.interval.ms.
MAX_POLL_INTERVAL_MS = 1_800_000     # 30 min: beyond this, a stuck consumer goes unnoticed too long.
POLL_MARGIN = 1.5                    # Headroom over the computed worst case.


class Transient(Exception):
    """An operation failed for a reason that can go away by itself. `failure_code` is the
    delivery.failed code to use if every attempt fails."""

    def __init__(self, message='transient failure', failure_code='dependency_unavailable'):
        super().__init__(message)
        self.failure_code = failure_code


def _number(value, name, *, low, high, low_open=False):
    if not isinstance(value, (int, float)) or isinstance(value, bool) \
            or (isinstance(value, float) and not math.isfinite(value)):
        raise ValueError(f'{name} must be a finite number')
    if value > high or value < low or (low_open and value == low):
        raise ValueError(f'{name} must be {"above" if low_open else "at least"} {low} and at most {high}')
    return value


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 4         # The first delivery counts as attempt 1.
    base_seconds: float = 1.0     # Wait before the first retry.
    factor: float = 5.0           # Each later wait is this many times the previous one ...
    max_seconds: float = 25.0     # ... up to this.
    jitter: float = 0.2           # Each wait is moved by up to this fraction, either way.

    def __post_init__(self):
        if not isinstance(self.max_attempts, int) or isinstance(self.max_attempts, bool) \
                or not 1 <= self.max_attempts <= 10:
            raise ValueError('max_attempts must be a whole number from 1 to 10')
        _number(self.base_seconds, 'base_seconds', low=0, high=30)
        _number(self.factor, 'factor', low=1, high=10)
        _number(self.max_seconds, 'max_seconds', low=self.base_seconds, high=30)
        _number(self.jitter, 'jitter', low=0, high=0.5)
        # Each setting can be in range while their combination is not: 10 attempts, 30 s waits
        # and 50 % jitter would sleep up to 405 s, past max.poll.interval.ms on its own.
        if self.worst_case_wait() > MAX_WAIT_SECONDS:
            raise ValueError(f'the waits can total {self.worst_case_wait():.1f} s with jitter; '
                             f'at most {MAX_WAIT_SECONDS} s is allowed')

    def worst_case_wait(self):
        """Seconds of waiting if every retry happens and every wait is at the top of its jitter."""
        return sum(min(self.base_seconds * self.factor ** (n - 1), self.max_seconds) * (1 + self.jitter)
                   for n in range(1, self.max_attempts))

    def worst_case_seconds(self, operation_seconds):
        """The longest one call of `attempt` can take when each attempt may block for up to
        `operation_seconds` (the operation's own timeout) before failing."""
        _number(operation_seconds, 'operation_seconds', low=0, high=600)
        return self.max_attempts * operation_seconds + self.worst_case_wait()

    def delay(self, failed_attempt, rand=random.random):
        """Seconds to wait after attempt `failed_attempt` (1-based) failed, before the next one."""
        if not 1 <= failed_attempt < self.max_attempts:
            raise ValueError(f'no retry follows attempt {failed_attempt} of {self.max_attempts}')
        step = min(self.base_seconds * self.factor ** (failed_attempt - 1), self.max_seconds)
        return step * (1 + self.jitter * (2 * rand() - 1))


DEFAULT = RetryPolicy()
NO_RETRY = RetryPolicy(max_attempts=1)


def poll_interval_ms(*steps, fixed_seconds=0):
    """`max.poll.interval.ms` for a consumer that, for one record, runs each (policy,
    operation_seconds) step in turn and may also spend `fixed_seconds` on work that is not
    retried. The worst case times POLL_MARGIN, and never below Kafka's default. Raises
    ValueError above MAX_POLL_INTERVAL_MS: such a policy must be shortened, not run."""
    _number(fixed_seconds, 'fixed_seconds', low=0, high=600)
    worst = sum(policy.worst_case_seconds(seconds) for policy, seconds in steps) + fixed_seconds
    interval = max(DEFAULT_POLL_INTERVAL_MS, math.ceil(worst * POLL_MARGIN * 1000))
    if interval > MAX_POLL_INTERVAL_MS:
        raise ValueError(f'one record can take up to {worst:.0f} s of retries and timeouts; with headroom '
                         f'that needs max.poll.interval.ms {interval}, above {MAX_POLL_INTERVAL_MS}')
    return interval


@dataclass(frozen=True)
class Done:
    value: object
    attempts: int


@dataclass(frozen=True)
class Exhausted:
    """Every attempt failed transiently. `failure_code` comes from the last failure."""
    attempts: int
    failure_code: str
    error: BaseException


def is_transient(error):
    return isinstance(error, Transient)


def attempt(operation, policy=DEFAULT, *, transient=is_transient, sleep=time.sleep, rand=random.random,
            on_retry=None):
    """Call operation(n) for n = 1, 2, ... until it returns, raises something not transient
    (re-raised as is), or the policy runs out (Exhausted). `on_retry(n, error, seconds)` is
    called before each wait, for logs and alerts."""
    for n in range(1, policy.max_attempts + 1):
        try:
            return Done(operation(n), n)
        except Exception as error:
            if not transient(error):
                raise
            if n == policy.max_attempts:
                return Exhausted(n, getattr(error, 'failure_code', 'dependency_unavailable'), error)
            seconds = policy.delay(n, rand)
            if on_retry is not None:
                on_retry(n, error, seconds)
            sleep(seconds)
    raise AssertionError('unreachable')  # pragma: no cover
