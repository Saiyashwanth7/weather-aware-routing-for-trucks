import logging
import time

import requests

from .. import conf
from ..errors import RateLimitError, ServiceError

log = logging.getLogger(__name__)

# shared session
_session = requests.Session()
_session.headers["User-Agent"] = conf.USER_AGENT

_RETRY_STATUSES = (429, 500, 502, 503, 504)


def _reason(resp):
    try:
        body = resp.json()
        if isinstance(body, dict):
            return str(
                body.get("reason")
                or body.get("message")
                or body.get("error")
                or resp.status_code
            )
    except ValueError:
        pass
    return f"HTTP {resp.status_code}"


def get_json(
    url,
    params=None,
    what="Service",
    accept=(200,),
    retries=2,
    retry_rate_limit=True,
    timeout=None,
):
    """GET a URL and return its JSON. Temporary errors are retried.

    retry_rate_limit=False gives up on the first 429. Use it when the limit lasts a minute or more,
    because retrying a second later only adds more refused requests.
    """
    error = ServiceError(f"{what} did not respond")
    for attempt in range(retries + 1):
        try:
            resp = _session.get(url, params=params, timeout=timeout or conf.HTTP_TIMEOUT)
        except requests.RequestException as exc:
            error = ServiceError(f"{what} is unreachable ({exc.__class__.__name__})")
        else:
            if resp.status_code in accept:
                try:
                    return resp.json()
                except ValueError:
                    error = ServiceError(f"{what} returned an invalid response")
            elif resp.status_code in _RETRY_STATUSES:
                # The user gets a short message, the log keeps the real reason.
                log.warning(
                    "%s returned HTTP %s: %s", what, resp.status_code, _reason(resp)
                )
                limited = resp.status_code == 429
                error = (RateLimitError if limited else ServiceError)(
                    f"{what} is busy right now (HTTP {resp.status_code}). Try again in a moment."
                )
                if limited and not retry_rate_limit:
                    raise error
            else:
                raise ServiceError(f"{what} rejected the request: {_reason(resp)}", 502)
        if attempt < retries:
            time.sleep(0.6 * (attempt + 1))
    raise error
