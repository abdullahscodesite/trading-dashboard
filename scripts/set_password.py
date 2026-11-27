"""Sets or resets the dashboard password (not your eToro password).

    .venv\\Scripts\\python -m scripts.set_password
"""
from getpass import getpass

from app import security, store


def main() -> None:
    first, again = getpass("New dashboard password (8+ characters): "), getpass("Again: ")
    if first != again:
        raise SystemExit("The two passwords do not match.")
    try:
        security.set_password(store.connect(), first)
    except ValueError as e:
        raise SystemExit(str(e))
    print("Password saved.")


if __name__ == "__main__":
    main()
