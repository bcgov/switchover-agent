import socket
import asyncio
import logging
import math
import threading
import time
import requests
from prometheus_client import Counter
from config import config

logger = logging.getLogger(__name__)

COUNTER = Counter('switchover_dns', 'Switchover DNS results', ['ip'])

# How each DNS change ended: 'initial' (first result after start),
# 'confirmed' (a change that lasted and was sent to the logic) or
# 'recovered' (a change that went back before it was confirmed, e.g. a
# resolver blip). `result` is the changed-to value: an IP or 'error'.
DEBOUNCE = Counter('switchover_dns_debounce', 'Switchover DNS changes by outcome',
                   ['outcome', 'result'])


def detection_bound_seconds(poll_seconds: float, confirm_seconds: float,
                            lookup_seconds: float) -> float:
    """Worst case from a sustained GSLB change to the logic seeing it.

    Lookups are spaced poll + lookup time apart. The change is first seen
    on the next lookup (up to one step), then confirmed on the first lookup
    at least confirm_seconds later, which is a whole number of steps.
    """
    step = poll_seconds + lookup_seconds
    if confirm_seconds <= 0:
        return step
    return step * (1 + math.ceil(confirm_seconds / step))


class DnsDebouncer:
    """Reports a DNS change only once it has lasted confirm_seconds.

    In active-passive both sites run the health-api, so when Gold fails its
    health check the GSLB answers with the passive IP. The logic on the
    active site still treats a failed lookup as "not Gold", so a single
    resolver hiccup must not reach it.

    The clock runs from the first lookup that differs from the reported
    result and resets only when the reported result comes back, so an outage
    that flaps between "no answer" and the passive IP still confirms. Once
    the window has passed, a result is reported only if the previous lookup
    returned it too, so a value seen on a single lookup is never reported,
    even when it lands on the lookup that closes the window (at startup or
    right after a confirmed change).
    """

    def __init__(self, confirm_seconds: float, now_fn=time.monotonic):
        self.confirm_seconds = confirm_seconds
        self._now_fn = now_fn
        self.reported = None
        self.changed_since = None
        self.last_seen = None

    def observe(self, result: str):
        """Return the result to report, or None while it is unconfirmed."""
        now = self._now_fn()
        previous = self.last_seen
        self.last_seen = result

        if result == self.reported:
            if self.changed_since is not None:
                logger.warning("DNS %s did not persist (%.1fs), staying on %s",
                               previous, now - self.changed_since, self.reported)
                DEBOUNCE.labels(outcome='recovered', result=previous).inc()
            self.changed_since = None
            return None

        if self.confirm_seconds <= 0:
            return self._report(result, now, now)

        if self.changed_since is None:
            self.changed_since = now
            logger.warning("DNS changed %s -> %s, confirming for %ss",
                           self.reported, result, self.confirm_seconds)
        elif result != previous:
            logger.warning("DNS changed again %s -> %s while confirming",
                           previous, result)

        if now - self.changed_since >= self.confirm_seconds and result == previous:
            return self._report(result, now, self.changed_since)
        return None

    def _report(self, result: str, now: float, since: float):
        outcome = 'initial' if self.reported is None else 'confirmed'
        if outcome == 'confirmed':
            logger.warning("DNS change confirmed %s -> %s after %.1fs",
                           self.reported, result, now - since)
        DEBOUNCE.labels(outcome=outcome, result=result).inc()
        self.reported = result
        self.changed_since = None
        return result


def getaddrinfo_with_timeout(domain_name: str, timeout_seconds: float):
    """socket.getaddrinfo with an upper bound on how long it can take.

    getaddrinfo has no timeout of its own; it waits for the resolver's
    (5s per attempt by default; on 2026-11-30 the cluster DNS took 6s to
    return SERVFAIL). The lookup runs in a daemon thread that is abandoned
    on timeout and ends when the resolver gives up.
    """
    outcome = {}

    def work():
        try:
            outcome['addrs'] = socket.getaddrinfo(domain_name, 0)
        except Exception as ex:
            outcome['error'] = ex

    worker = threading.Thread(target=work, name='dns-lookup', daemon=True)
    worker.start()
    worker.join(timeout_seconds)
    if worker.is_alive():
        raise socket.gaierror('DNS lookup timed out after %ss' % timeout_seconds)
    if 'error' in outcome:
        raise outcome['error']
    return outcome['addrs']


def lookup_once(dns_service_url: str, domain_name: str, timeout_seconds: float) -> str:
    """Resolve the GSLB domain once: its first IP, or 'error' if there is none."""
    try:
        if dns_service_url == '':
            lookup = getaddrinfo_with_timeout(domain_name, timeout_seconds)
        else:
            lookup = requests.get(dns_service_url, timeout=timeout_seconds).json()
            if len(lookup) == 0:
                raise socket.gaierror('Simulated no DNS response')

        logger.debug("DNS %s", lookup)
        if len(lookup) > 0:
            ip = lookup[0][4][0]
            logger.debug("IP => %s" % ip)
            return ip
        return 'none'

    except OSError as ex:
        # socket.gaierror and other resolver/socket errors. Anything else
        # escaping here would end the dns_watch task without a trace.
        logger.error("No DNS response (%s)", ex)
        return 'error'


def dns_watch(mechanism, domain_name: str, logic_q):

    new_loop = asyncio.new_event_loop()
    asyncio.set_event_loop(new_loop)
    new_loop.create_task(dns_lookup(mechanism, domain_name, logic_q))
    new_loop.run_forever()


async def dns_lookup(dns_service_url: str, domain_name: str, logic_q):
    poll_seconds = config['dns_poll_interval_seconds']
    timeout_seconds = config['dns_lookup_timeout_seconds']
    debouncer = DnsDebouncer(config['dns_confirm_seconds'])
    logger.info("DNS Inspection %s (poll %ss, confirm %ss, lookup timeout %ss): "
                "a sustained change reaches the logic within %ss, or %ss if lookups time out",
                domain_name, poll_seconds, debouncer.confirm_seconds, timeout_seconds,
                detection_bound_seconds(poll_seconds, debouncer.confirm_seconds, 0),
                detection_bound_seconds(poll_seconds, debouncer.confirm_seconds, timeout_seconds))
    while True:
        result = lookup_once(dns_service_url, domain_name, timeout_seconds)

        COUNTER.labels(ip=result).inc()
        confirmed = debouncer.observe(result)
        if confirmed is not None:
            logic_q.put(
                {'event': 'dns', 'result': confirmed, 'message': 'IP CHANGE %s' % confirmed})
        time.sleep(poll_seconds)
