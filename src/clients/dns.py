import socket
import asyncio
import logging
import time
import requests
from prometheus_client import Counter
from config import config

logger = logging.getLogger(__name__)

COUNTER = Counter('switchover_dns', 'Switchover DNS results', ['ip'])


class DnsDebouncer:
    """Reports a DNS change only once it has lasted confirm_seconds.

    A failed lookup is a real failover signal (in active-passive the GSLB
    has no healthy member once Gold's health check fails, so it stops
    answering), but a single resolver hiccup must not trigger one.

    The clock runs from the first lookup that differs from the reported
    result and resets only when the reported result comes back, so an outage
    that flaps between "no answer" and the passive IP still confirms. The
    latest result is the one reported.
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

        if result == self.reported:
            if self.changed_since is not None:
                logger.warning("DNS %s did not persist (%.1fs), staying on %s",
                               self.last_seen, now - self.changed_since, self.reported)
            self.changed_since = None
            self.last_seen = result
            return None

        if self.changed_since is None:
            self.changed_since = now
            if self.confirm_seconds > 0:
                logger.warning("DNS changed %s -> %s, confirming for %ss",
                               self.reported, result, self.confirm_seconds)
        elif result != self.last_seen:
            logger.warning("DNS changed again %s -> %s while confirming",
                           self.last_seen, result)
        self.last_seen = result

        if now - self.changed_since >= self.confirm_seconds:
            self.reported = result
            self.changed_since = None
            return result
        return None


def dns_watch(mechanism, domain_name: str, logic_q):

    new_loop = asyncio.new_event_loop()
    asyncio.set_event_loop(new_loop)
    new_loop.create_task(dns_lookup(mechanism, domain_name, logic_q))
    new_loop.run_forever()


async def dns_lookup(dns_service_url: str, domain_name: str, logic_q):
    poll_seconds = config['dns_poll_interval_seconds']
    debouncer = DnsDebouncer(config['dns_confirm_seconds'])
    logger.info("DNS Inspection %s (poll %ss, confirm %ss)" % (
        domain_name, poll_seconds, debouncer.confirm_seconds))
    while True:
        result = 'none'
        try:
            if dns_service_url == '':
              lookup = socket.getaddrinfo(domain_name, 0)
            else:
              lookup = requests.get(dns_service_url).json()
              if len(lookup) == 0:
                raise socket.gaierror('Simulated no DNS response')
              
            logger.debug("DNS %s", lookup)
            if len(lookup) > 0:
                ip = lookup[0][4][0]
                logger.debug("IP => %s" % ip)
                result = ip

        except socket.gaierror:
            logger.error("No DNS response")
            result = 'error'

        COUNTER.labels(ip=result).inc()
        confirmed = debouncer.observe(result)
        if confirmed is not None:
            logic_q.put(
                {'event': 'dns', 'result': confirmed, 'message': 'IP CHANGE %s' % confirmed})
        time.sleep(poll_seconds)
