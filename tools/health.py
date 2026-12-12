import json
import sys
import urllib.error
import urllib.request

from local_env import load_env

env = load_env()
failed = False
for name, port in (
    ("app", env.get("APP_PORT", "8000")),
    ("nimbusdesk", env.get("NIMBUS_PORT", "8001")),
):
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/health/ready", timeout=15
        ) as response:
            result = json.load(response)
    except urllib.error.HTTPError as error:
        failed = True
        result = json.load(error)
    except (OSError, ValueError):
        failed = True
        result = {"status": "unavailable"}
    print(f"{name}: {json.dumps(result, ensure_ascii=False)}")
sys.exit(1 if failed else 0)
