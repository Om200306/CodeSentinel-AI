"""CodeSentinel AI administrative CLI.

Usage:
    python -m app.cli create-superadmin --email admin@example.com [--username ...] [--sync-email]
    python -m app.cli initiate-admin-recovery --email admin@example.com [--revoke-all-keys] [--sync-email]
    python -m app.cli revoke-admin-sessions --email admin@example.com
    python -m app.cli enroll-existing-admins [--sync-email]
"""

from __future__ import annotations

import argparse
import sys

from sqlalchemy import func, select

from app.config import settings
from app.database.session import SessionLocal
from app.models import User
from app.services.admin_auth_service import admin_auth_service
from app.services.auth_service import auth_service


def _cmd_create_superadmin(args: argparse.Namespace) -> int:
    # Fail securely if ADMIN_VERIFICATION_EMAIL_ID is missing or invalid.
    approver_email = settings.effective_admin_verification_email
    dispatch_mode = "sync" if args.sync_email else "celery"
    with SessionLocal() as db:
        user, req, enrollment_secret = admin_auth_service.create_super_admin_bootstrap(
            db,
            email=args.email,
            username=args.username,
            request_ip="cli",
            dispatch_mode=dispatch_mode,
        )
    print("Pending Super Admin account created.")
    print(f"  User ID:             {user.id}")
    print(f"  Target Email:        {user.email}")
    print(f"  Request ID:          {req.id}")
    print(f"  Approval Sent To:    {approver_email} (status: {req.email_delivery_status})")
    print(f"  Expires At (UTC):    {req.expires_at.isoformat()}")
    print()
    print("ONE-TIME ENROLLMENT SECRET (deliver out-of-band; NEVER email or log):")
    print(f"  {enrollment_secret}")
    return 0


def _cmd_initiate_recovery(args: argparse.Namespace) -> int:
    approver_email = settings.effective_admin_verification_email
    dispatch_mode = "sync" if args.sync_email else "celery"
    with SessionLocal() as db:
        user, req, recovery_secret = admin_auth_service.initiate_recovery_cli(
            db,
            email=args.email,
            revoke_all_keys=bool(args.revoke_all_keys),
            dispatch_mode=dispatch_mode,
        )
    print("Operator-assisted Admin recovery initiated (all active sessions revoked).")
    print(f"  User ID:             {user.id}")
    print(f"  Target Email:        {user.email}")
    print(f"  Request ID:          {req.id}")
    print(f"  Keys Revoked:        {bool(args.revoke_all_keys)}")
    print(f"  Approval Sent To:    {approver_email} (status: {req.email_delivery_status})")
    print(f"  Expires At (UTC):    {req.expires_at.isoformat()}")
    print()
    print("ONE-TIME RECOVERY SECRET (deliver out-of-band after identity verification):")
    print(f"  {recovery_secret}")
    return 0


def _cmd_revoke_sessions(args: argparse.Namespace) -> int:
    norm_email = args.email.strip().lower()
    with SessionLocal() as db:
        user = db.scalar(select(User).where(func.lower(User.email) == norm_email))
        if user is None:
            print(f"Error: no user found for {norm_email}", file=sys.stderr)
            return 1
        auth_service.revoke_all_user_sessions(db=db, user_id=user.id)
    print(f"All active sessions revoked for user_id={user.id} ({norm_email}).")
    return 0


def _cmd_enroll_existing_admins(args: argparse.Namespace) -> int:
    approver_email = settings.effective_admin_verification_email
    dispatch_mode = "sync" if args.sync_email else "celery"
    with SessionLocal() as db:
        results = admin_auth_service.enroll_existing_admins_cli(
            db,
            dispatch_mode=dispatch_mode,
        )
    if not results:
        print("No legacy github_oauth Admin accounts require enrollment.")
        return 0
    print(f"Created {len(results)} enrollment request(s); approvals sent to {approver_email}:")
    for user, req, secret in results:
        print(f"  - user_id={user.id} email={user.email} request_id={req.id} delivery={req.email_delivery_status}")
        print(f"    ONE-TIME ENROLLMENT SECRET: {secret}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description="CodeSentinel AI administrative management CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_sa = sub.add_parser("create-superadmin", help="Bootstrap a pending Super Admin account.")
    p_sa.add_argument("--email", required=True, help="Target Super Admin email address.")
    p_sa.add_argument("--username", default=None, help="Optional display username.")
    p_sa.add_argument("--sync-email", action="store_true", help="Send approval email synchronously via SMTP.")
    p_sa.set_defaults(func=_cmd_create_superadmin)

    p_rec = sub.add_parser("initiate-admin-recovery", help="Initiate operator-assisted passkey recovery.")
    p_rec.add_argument("--email", required=True, help="Target Admin email address.")
    p_rec.add_argument("--revoke-all-keys", action="store_true", help="Revoke all active passkeys immediately.")
    p_rec.add_argument("--sync-email", action="store_true", help="Send approval email synchronously via SMTP.")
    p_rec.set_defaults(func=_cmd_initiate_recovery)

    p_rev = sub.add_parser("revoke-admin-sessions", help="Revoke all active sessions for an Admin.")
    p_rev.add_argument("--email", required=True, help="Target Admin email address.")
    p_rev.set_defaults(func=_cmd_revoke_sessions)

    p_mig = sub.add_parser("enroll-existing-admins", help="Create enrollment requests for legacy OAuth Admins.")
    p_mig.add_argument("--sync-email", action="store_true", help="Send approval emails synchronously via SMTP.")
    p_mig.set_defaults(func=_cmd_enroll_existing_admins)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:  # noqa: BLE001
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
