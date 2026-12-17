"""Copy a single local demo profile token through a pipe, never print the .env file."""

import argparse
import json
import sys

from local_env import load_env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=["alice", "anton", "olga", "boris"])
    args = parser.parse_args()
    if sys.stdout.isatty():
        parser.error(
            "Pipe the output to a clipboard, e.g. python3 tools/web_token.py alice | pbcopy"
        )
    token = json.loads(load_env().get("NIMBUS_AUTH_TOKENS", "{}")).get(args.profile)
    if not token:
        parser.error("Profile not configured. Run make env in the deployment directory.")
    sys.stdout.write(token)


if __name__ == "__main__":
    main()
