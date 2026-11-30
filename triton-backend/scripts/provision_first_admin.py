"""Provision the first production local administrator from the app container."""

import argparse
from getpass import getpass

from pydantic import ValidationError
from sqlalchemy import text

from app.core import installation_policy
from app.db.database import session_factory
from app.repositories import users
from app.schemas import BootstrapRegisterRequest
from app.services.auth.bootstrap import create_first_admin
from app.services.oidc.config import get_settings


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    args = parser.parse_args()
    if installation_policy.mode() != "production":
        parser.exit(1, "This command requires production mode.\n")
    with session_factory() as session:
        if get_settings(session).oidc_enabled:
            parser.exit(1, "Local login is disabled while OIDC is enabled.\n")
        password = getpass("Password: ")
        if password != getpass("Confirm password: "):
            parser.exit(1, "Passwords differ.\n")
        try:
            request = BootstrapRegisterRequest(email=args.email, password=password)
        except ValidationError as exc:
            parser.exit(1, " ".join(error["msg"] for error in exc.errors()) + "\n")
        if session.get_bind().dialect.name == "postgresql":
            session.execute(text("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE"))
        elif session.get_bind().dialect.name == "sqlite":
            session.execute(text("UPDATE users SET id = id WHERE 0"))
        if users.has_active_local_admin_login(session) or users.find_by_email(session, request.email):
            parser.exit(1, "A local administrator or an account with this email already exists.\n")
        create_first_admin(request, session)
    print("Local administrator created.")


if __name__ == "__main__":
    main()
