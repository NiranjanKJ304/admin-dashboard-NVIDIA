from __future__ import annotations

import argparse
import getpass
import sys

from sqlalchemy import select

from app.config import get_settings
from app.database import get_session_factory, init_engine
from app.models import User
from app.services.audit import record_audit
from app.services.keycloak_admin import KeycloakAdminClient, KeycloakAdminError


def create_user_cmd(
    *,
    username: str,
    full_name: str,
    email: str | None,
    password: str,
    role: str,
    temporary_password: bool,
) -> int:
    settings = get_settings()
    init_engine(settings.database_url)
    kc = KeycloakAdminClient(settings)

    try:
        kc_user = kc.create_user(
            username=username,
            full_name=full_name,
            email=email,
            password=password,
            role=role,
            temporary_password=temporary_password,
        )
    except KeycloakAdminError as exc:
        print(f"Keycloak error: {exc.message}", file=sys.stderr)
        return 1

    with get_session_factory()() as db:
        existing = db.scalar(select(User).where(User.username == username))
        if existing is None:
            user = User(
                keycloak_sub=kc_user.keycloak_sub,
                username=kc_user.username,
                email=kc_user.email,
                full_name=kc_user.full_name,
                role=role,
                is_enabled=True,
                must_change_password=temporary_password,
            )
            db.add(user)
            db.flush()
            record_audit(
                db,
                action="student_created" if role == "student" else "admin_created",
                target_type="user",
                target_id=user.id,
                target_label=user.username,
                actor_username="cli-bootstrap",
                details={"keycloak_sub": user.keycloak_sub, "role": role},
            )
            db.commit()
            print(f"Created {role} '{username}' (Keycloak ID: {kc_user.keycloak_sub}).")
        else:
            existing.keycloak_sub = kc_user.keycloak_sub
            existing.role = role
            db.commit()
            print(f"Updated {role} '{username}' (Keycloak ID: {kc_user.keycloak_sub}).")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Campus GPU Lab management CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    for cmd_name, default_role in (("create-admin", "admin"), ("create-student", "student")):
        p = sub.add_parser(cmd_name, help=f"Create a {default_role} account in Keycloak and DB")
        p.add_argument("--username", required=True)
        p.add_argument("--full-name", required=True)
        p.add_argument("--email", default=None)
        p.add_argument("--password", default=None, help="If omitted, prompts securely")
        p.add_argument(
            "--permanent",
            action="store_true",
            help="Do not require password change on first login (default requires change for students)",
        )
        p.set_defaults(role=default_role)

    args = parser.parse_args()
    password = args.password or getpass.getpass(f"Password for {args.username}: ")
    if len(password) < 8:
        print("Password must be at least 8 characters.", file=sys.stderr)
        return 1

    # By default, admins can sign in directly while students must change temp password on first login
    temporary = False if (args.role == "admin" or args.permanent) else True
    return create_user_cmd(
        username=args.username,
        full_name=args.full_name,
        email=args.email,
        password=password,
        role=args.role,
        temporary_password=temporary,
    )


if __name__ == "__main__":
    raise SystemExit(main())
