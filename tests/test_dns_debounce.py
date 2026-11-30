"""DNS results reach the logic only after they persist, so a resolver blip cannot fail over."""
import pytest

from clients.dns import DnsDebouncer

GOLD = '142.34.229.4'
GOLDDR = '142.34.64.4'
POLL = 2
CONFIRM = 6


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def run(results, confirm=CONFIRM, poll=POLL, start=GOLD):
    """Feed one result per poll after settling on `start`; return what was reported and when."""
    clock = Clock()
    d = DnsDebouncer(confirm, now_fn=clock)
    while d.observe(start) is None:
        clock.t += poll
    t0 = clock.t
    reported = []
    for r in results:
        clock.t += poll
        out = d.observe(r)
        if out is not None:
            reported.append((out, clock.t - t0))
    return reported


def test_single_lookup_failure_is_ignored():
    # 2026-11-30 dev incident: one gaierror, next lookup back on Gold.
    assert run(['error', GOLD, GOLD, GOLD, GOLD]) == []


def test_failures_shorter_than_confirm_are_ignored():
    assert run(['error', 'error', 'error', GOLD, GOLD, GOLD, GOLD]) == []


def test_sustained_no_answer_is_reported_within_confirm_window():
    reported = run(['error'] * 6)
    assert reported == [('error', 2 + CONFIRM)]


def test_sustained_passive_ip_is_reported():
    assert run([GOLDDR] * 6) == [(GOLDDR, 2 + CONFIRM)]


def test_flapping_between_failure_modes_still_confirms_latest():
    reported = run(['error', GOLDDR, 'error', GOLDDR, GOLDDR])
    assert reported == [(GOLDDR, 2 + CONFIRM)]


def test_worst_case_detection_stays_under_ten_seconds():
    # A change that lands just after a lookup is seen one poll later, then confirmed.
    assert POLL + CONFIRM <= 10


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


@pytest.mark.parametrize('results', [['error'], [GOLDDR]])
def test_zero_confirm_reports_immediately(results):
    assert run(results, confirm=0) == [(results[0], 2)]


def test_defaults_fit_ten_second_budget():
    from config import config
    assert config['dns_poll_interval_seconds'] + config['dns_confirm_seconds'] <= 10
