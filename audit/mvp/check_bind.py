import json
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

root = "http://127.0.0.1:8765"
for _ in range(100):
    try:
        with urlopen(root + "/api/health", timeout=0.5) as response:
            assert json.load(response)["restart_allowed"] is False
        break
    except URLError:
        time.sleep(0.1)
else:
    raise TimeoutError("server startup")
try:
    urlopen(Request(root + "/api/system/restart", method="POST"))
except HTTPError as error:
    assert error.code == 403
    print(
        "actual --host 0.0.0.0 in network-isolated container: restart_allowed=false HTTP=403"
    )
else:
    raise AssertionError("restart unexpectedly allowed")
