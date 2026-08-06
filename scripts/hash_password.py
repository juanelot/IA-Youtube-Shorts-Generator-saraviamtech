"""Generate SHORTS_PASSWORD_HASH for the deployment.

Run it locally, paste the output into Portainer. The plain password then never
appears in a compose file, in the Portainer UI, or in container logs:

    python scripts/hash_password.py
    python scripts/hash_password.py --secret     # also make a SHORTS_SECRET_KEY
"""
import argparse
import getpass
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from web.auth import hash_password  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate deployment secrets")
    parser.add_argument("--secret", action="store_true",
                        help="also print a fresh SHORTS_SECRET_KEY")
    parser.add_argument("--password", default=None,
                        help="password (omit to be prompted without echo)")
    args = parser.parse_args()

    password = args.password
    if not password:
        password = getpass.getpass("Password: ")
        if password != getpass.getpass("Repeat:   "):
            print("The passwords do not match.", file=sys.stderr)
            return 1

    if len(password) < 8:
        print("Use at least 8 characters — this will be reachable from the internet.",
              file=sys.stderr)
        return 1

    print("\n# Paste into your Portainer stack environment:")
    print(f"SHORTS_PASSWORD_HASH={hash_password(password)}")
    if args.secret:
        print(f"SHORTS_SECRET_KEY={secrets.token_urlsafe(48)}")
    print("\n# Keep SHORTS_SECRET_KEY stable — changing it logs everyone out.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
