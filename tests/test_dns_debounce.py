"""DNS results reach the logic only after they persist, so a resolver blip cannot fail over."""
import socket
import time

import pytest

from clients import dns
from clients.dns import DnsDebouncer, detection_bound_seconds

GOLD = '142.34.229.4'
GOLDDR = '142.34.64.4'
POLL = 2
CONFIRM = 6
LOOKUP_TIMEOUT = 3


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def run(results, confirm=CONFIRM, poll=POLL, start=GOLD, lookup=0):
    """Feed one result per lookup after settling on `start`; return what was reported and when.

    Lookups are `poll + lookup` seconds apart, as in dns_lookup(), where the
    debouncer reads the clock after the (possibly slow) lookup returns.
    """
    step = poll + lookup
    clock = Clock()
    d = DnsDebouncer(confirm, now_fn=clock)
    while d.observe(start) is None:
        clock.t += step
    t0 = clock.t
    reported = []
    for r in results:
        clock.t += step
        out = d.observe(r)
        if out is not None:
            reported.append((out, clock.t - t0))
    return reported


def debounce_count(outcome, result):
    return dns.DEBOUNCE.labels(outcome=outcome, result=result)._value.get()


def test_single_lookup_failure_is_ignored():
    # 2026-11-30 and 2026-12-01 dev incidents: one failed lookup, the next back on Gold.
    assert run(['error', GOLD, GOLD, GOLD, GOLD]) == []


def test_failures_shorter_than_confirm_are_ignored():
    assert run(['error', 'error', 'error', GOLD, GOLD, GOLD, GOLD]) == []


def test_sustained_no_answer_is_reported_within_confirm_window():
    reported = run(['error'] * 6)
    assert reported == [('error', 2 + CONFIRM)]


def test_sustained_passive_ip_is_reported():
    assert run([GOLDDR] * 6) == [(GOLDDR, 2 + CONFIRM)]


def test_flapping_between_failure_modes_still_confirms():
    # The window keeps running while the answer flaps; once it has passed,
    # the first result seen twice in a row is reported.
    reported = run(['error', GOLDDR, 'error', GOLDDR, GOLDDR])
    assert reported == [(GOLDDR, 10)]


def test_recovery_is_also_confirmed():
    reported = run(['error'] * 4 + [GOLD] * 4)
    assert reported == [('error', 2 + CONFIRM), (GOLD, 8 + 2 + CONFIRM)]


def test_first_result_is_reported_after_confirm():
    clock = Clock()
    d = DnsDebouncer(CONFIRM, now_fn=clock)
    seen = []
    for _ in range(5):
        seen.append(d.observe(GOLD))
        clock.t += POLL
    assert seen == [None, None, None, GOLD, None]


def test_blip_on_confirming_lookup_at_startup_is_not_reported():
    # Pre-review F1: a value seen once on the lookup that closes the window
    # used to be reported. At startup the window opens on the first lookup.
    clock = Clock()
    d = DnsDebouncer(CONFIRM, now_fn=clock)
    seen = []
    for r in [GOLD, GOLD, GOLD, 'error', GOLD, GOLD]:
        seen.append(d.observe(r))
        clock.t += POLL
    assert seen == [None, None, None, None, None, GOLD]


def test_blip_on_confirming_lookup_after_a_change_is_not_reported():
    # After failback the agent has GOLDDR reported, so returning to Gold
    # opens a window; a blip on its closing lookup must not be reported.
    assert run([GOLD, GOLD, GOLD, 'error', GOLD, GOLD, GOLD], start=GOLDDR) == [(GOLD, 12)]


@pytest.mark.parametrize('results', [['error'], [GOLDDR]])
def test_zero_confirm_reports_immediately(results):
    assert run(results, confirm=0) == [(results[0], 2)]


def test_slow_failed_lookups_take_whole_steps_to_confirm():
    # Each failed lookup takes the full lookup timeout, so lookups are
    # poll + timeout apart and confirmation needs whole steps.
    reported = run(['error'] * 4, lookup=LOOKUP_TIMEOUT)
    assert reported == [('error', 15)]
    assert detection_bound_seconds(POLL, CONFIRM, LOOKUP_TIMEOUT) == 15


@pytest.mark.parametrize('lookup', [0, 1, LOOKUP_TIMEOUT])
@pytest.mark.parametrize('confirm', [0, 6, 30])
def test_detection_bound_covers_a_change_landing_just_after_a_lookup(lookup, confirm):
    # The change is first seen one step later, then confirmed; the bound
    # counts from the lookup before the change.
    step = POLL + lookup
    reported = run(['error'] * 20, confirm=confirm, lookup=lookup)
    assert reported, 'sustained failure was never reported'
    assert reported[0][1] <= detection_bound_seconds(POLL, confirm, lookup)
    assert reported[0][1] > detection_bound_seconds(POLL, confirm, lookup) - step


def test_default_bounds():
    from config import config
    poll = config['dns_poll_interval_seconds']
    confirm = config['dns_confirm_seconds']
    timeout = config['dns_lookup_timeout_seconds']
    assert detection_bound_seconds(poll, confirm, 0) == 8
    assert detection_bound_seconds(poll, confirm, timeout) == 15


def test_metric_counts_recovered_blips():
    before = debounce_count('recovered', 'error')
    run(['error', GOLD])
    assert debounce_count('recovered', 'error') == before + 1


def test_metric_counts_confirmed_changes_separately_from_startup():
    initial = debounce_count('initial', GOLD)
    confirmed = debounce_count('confirmed', 'error')
    run(['error'] * 6)
    assert debounce_count('initial', GOLD) == initial + 1
    assert debounce_count('confirmed', 'error') == confirmed + 1


def test_lookup_timeout_returns_error(monkeypatch):
    def slow_getaddrinfo(*args, **kwargs):
        time.sleep(2)
        return [(None, None, None, None, (GOLD, 0))]

    monkeypatch.setattr(dns.socket, 'getaddrinfo', slow_getaddrinfo)
    started = time.monotonic()
    assert dns.lookup_once('', 'example.invalid', 0.2) == 'error'
    assert time.monotonic() - started < 1


def test_lookup_returns_first_ip(monkeypatch):
    monkeypatch.setattr(dns.socket, 'getaddrinfo',
                        lambda *a, **k: [(None, None, None, None, (GOLD, 0))])
    assert dns.lookup_once('', 'example.invalid', 1) == GOLD


@pytest.mark.parametrize('exc', [socket.gaierror('no answer'), OSError('network unreachable')])
def test_lookup_failure_returns_error(monkeypatch, exc):
    def failing(*args, **kwargs):
        raise exc

    monkeypatch.setattr(dns.socket, 'getaddrinfo', failing)
    assert dns.lookup_once('', 'example.invalid', 1) == 'error'
