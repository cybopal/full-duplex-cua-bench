"""Wait until the application of this container answers an HTTP request (shared by the hooks)."""
import http.client
import socket
import time
from urllib.parse import urlsplit


def listening(port, host="127.0.0.1", timeout=2):
    with socket.socket() as s:
        s.settimeout(timeout)
        return s.connect_ex((host, port)) == 0


def status_of(port, path, public_url=None, timeout=5):
    """The status of ``GET path`` on this container's port, None when there is no answer. Redirects are not
    followed. The request names the application's public host, as a browser's would."""
    headers = {"Host": urlsplit(public_url).netloc} if public_url else {}
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request("GET", path, headers=headers)
        return connection.getresponse().status
    except (OSError, http.client.HTTPException):
        return None
    finally:
        connection.close()


def wait_http(port, path, statuses, timeout, public_url=None, poll=0.3):
    deadline = time.monotonic() + timeout
    while status_of(port, path, public_url) not in statuses:
        if time.monotonic() > deadline:
            raise TimeoutError("GET %s on port %d did not answer with %s within %g s"
                               % (path, port, " or ".join(map(str, statuses)), timeout))
        time.sleep(poll)
