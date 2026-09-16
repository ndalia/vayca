"""Password and revocable-cookie authentication for the private Lab only."""

from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import HTTPException, Request
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from vayca_agent.db.lab_accounts import (
    LabLoginAttempt,
    LabLoginSession,
    LabMember,
    LabPasswordChallenge,
    LabWorkspace,
)

WORKSPACE_ID = UUID("00000000-0000-0000-0000-00000000a003")
COOKIE = "vayca_lab_session"
SESSION_SECONDS = 12 * 60 * 60
type SessionFactory = async_sessionmaker[AsyncSession] | Callable[[], AsyncSession]


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def configured_models(settings: Any) -> tuple[str, ...]:
    """Return the deduplicated provider/model IDs used by every Lab surface."""

    raw = getattr(settings, "agent_lab_allowed_models", "")
    values = raw.split(",") if isinstance(raw, str) else raw or ()
    models: list[str] = []
    for value in values:
        model = str(value).strip()
        if model and model not in models:
            models.append(model)
    return tuple(models)


def _secret_text(value: object) -> str:
    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    if callable(getter):
        value = getter()
    return str(value or "")


def secret_is_set(value: object) -> bool:
    """Check secret presence without ever including its value in a response."""

    return bool(_secret_text(value).strip())


def normalize_email(value: str) -> str:
    value = value.strip().lower()
    if len(value) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
        raise HTTPException(422, "Enter a valid email address")
    return value


def hash_password(password: str, salt: str | None = None) -> str:
    if not 12 <= len(password) <= 128:
        raise HTTPException(422, "Use a password between 12 and 128 characters")
    salt = salt or secrets.token_hex(16)
    derived = hashlib.scrypt(
        password.encode(), salt=bytes.fromhex(salt), n=2**15, r=8, p=1, maxmem=64 * 1024**2
    )
    return f"scrypt-v1${salt}${derived.hex()}"


def verify_password(password: str, encoded: str | None) -> bool:
    valid_length = 12 <= len(password) <= 128
    if not valid_length:
        password = "invalid-password"
    candidate = encoded or f"scrypt-v1${'00' * 16}${'00' * 64}"
    try:
        version, salt, _ = candidate.split("$")
        matches = version == "scrypt-v1" and secrets.compare_digest(
            hash_password(password, salt), candidate
        )
        return valid_length and matches
    except (ValueError, HTTPException):
        return False


def member_view(member: LabMember) -> dict[str, object]:
    return {
        "id": str(member.id),
        "email": member.email,
        "role": member.role,
        "active": member.active,
        "workspace_id": str(member.workspace_id),
        "password_set": bool(member.password_hash),
    }


def require_origin(request: Request, settings: Any) -> None:
    origin = request.headers.get("origin")
    expected = str(getattr(settings, "agent_lab_base_url", "") or request.base_url).rstrip("/")
    if origin and origin.rstrip("/") != expected:
        raise HTTPException(403, "Invalid request origin")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Invalid request origin")


class LabAuth:
    def __init__(self, factory: SessionFactory, settings: Any):
        self.factory = factory
        self.settings = settings

    async def throttle(self, identity: str, limit: int = 8) -> None:
        identity_hash = digest(identity)
        async with self.factory() as db, db.begin():
            if db.get_bind().dialect.name == "postgresql":
                await db.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                    {"key": "lab-auth:" + identity_hash},
                )
            count = await db.scalar(
                select(func.count())
                .select_from(LabLoginAttempt)
                .where(
                    LabLoginAttempt.identity_hash == identity_hash,
                    LabLoginAttempt.created_at > datetime.now(UTC) - timedelta(minutes=15),
                )
            )
            if int(count or 0) >= limit:
                raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")
            db.add(LabLoginAttempt(identity_hash=identity_hash))

    async def login(self, email: str, password: str) -> tuple[str, dict[str, object]]:
        email = normalize_email(email)
        await self.throttle("login:" + email)
        async with self.factory() as db:
            member = await db.scalar(
                select(LabMember).where(
                    LabMember.workspace_id == WORKSPACE_ID, LabMember.email == email
                )
            )
        valid = await asyncio.to_thread(
            verify_password, password, member.password_hash if member else None
        )
        if not valid or member is None or not member.active:
            raise HTTPException(401, "Email or password is incorrect")
        return await self.new_session(member)

    async def new_session(self, member: LabMember) -> tuple[str, dict[str, object]]:
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_hex(32)
        async with self.factory() as db, db.begin():
            # Revocation can race password verification: recheck inside the write transaction.
            current = await db.get(LabMember, member.id, with_for_update=True)
            if (
                current is None
                or not current.active
                or current.password_hash != member.password_hash
            ):
                raise HTTPException(401, "Account changed; sign in again")
            db.add(
                LabLoginSession(
                    member_id=member.id,
                    token_hash=digest(token),
                    csrf_token=csrf,
                    expires_at=datetime.now(UTC) + timedelta(seconds=SESSION_SECONDS),
                )
            )
        return token, {"member": member_view(member), "csrf_token": csrf}

    async def resolve(self, request: Request) -> tuple[LabMember, LabLoginSession]:
        token = request.cookies.get(COOKIE, "")
        if not token or len(token) > 200:
            raise HTTPException(401, "Sign in to VAYCA Lab")
        async with self.factory() as db:
            row = (
                await db.execute(
                    select(LabLoginSession, LabMember)
                    .join(LabMember, LabMember.id == LabLoginSession.member_id)
                    .where(
                        LabLoginSession.token_hash == digest(token),
                        LabLoginSession.revoked_at.is_(None),
                        LabLoginSession.expires_at > datetime.now(UTC),
                        LabMember.workspace_id == WORKSPACE_ID,
                        LabMember.active.is_(True),
                    )
                )
            ).first()
        if row is None:
            raise HTTPException(401, "Session expired; sign in again")
        session, member = row
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            require_origin(request, self.settings)
            if not secrets.compare_digest(
                request.headers.get("x-csrf-token", ""), session.csrf_token
            ):
                raise HTTPException(403, "Invalid request token; reload the page")
        return member, session

    async def logout(self, session: LabLoginSession) -> None:
        async with self.factory() as db, db.begin():
            await db.execute(
                update(LabLoginSession)
                .where(LabLoginSession.id == session.id)
                .values(revoked_at=datetime.now(UTC))
            )

    async def bootstrap(
        self, email: str, password: str, admin_password: str
    ) -> tuple[str, dict[str, object]]:
        email = normalize_email(email)
        configured = str(getattr(self.settings, "agent_lab_owner_email", "") or "").strip().lower()
        await self.throttle("bootstrap", 5)
        secret = _secret_text(getattr(self.settings, "admin_password", None))
        if (
            not configured
            or email != configured
            or not secret
            or not secrets.compare_digest(admin_password, secret)
        ):
            raise HTTPException(403, "Owner setup is unavailable or credentials are incorrect")
        encoded = await asyncio.to_thread(hash_password, password)
        async with self.factory() as db, db.begin():
            if db.get_bind().dialect.name == "postgresql":
                await db.execute(text("SELECT pg_advisory_xact_lock(hashtext('lab-owner-setup'))"))
            if await db.scalar(
                select(func.count())
                .select_from(LabMember)
                .where(LabMember.workspace_id == WORKSPACE_ID)
            ):
                raise HTTPException(409, "Workspace already has an owner; sign in")
            workspace = await db.get(LabWorkspace, WORKSPACE_ID)
            if workspace is None:
                models = configured_models(self.settings)
                db.add(
                    LabWorkspace(
                        id=WORKSPACE_ID,
                        name="VAYCA Lab",
                        model=models[0] if models else self.settings.model_for("fast"),
                    )
                )
                await db.flush()
            member = LabMember(
                workspace_id=WORKSPACE_ID,
                email=email,
                role="owner",
                password_hash=encoded,
                active=True,
            )
            db.add(member)
            await db.flush()
        return await self.new_session(member)

    def email_available(self) -> bool:
        return (
            secret_is_set(getattr(self.settings, "resend_api_key", None))
            and bool(str(getattr(self.settings, "resend_from_email", "") or "").strip())
            and bool(str(getattr(self.settings, "agent_lab_base_url", "") or "").strip())
        )

    async def send_challenge(self, member: LabMember) -> None:
        if not self.email_available():
            raise HTTPException(503, "Lab invitation email is not configured")
        from vayca_agent.channels.resend import ResendChannelAdapter
        from vayca_agent.domain.enums import Channel
        from vayca_agent.domain.messages import OutboundMessage
        from vayca_agent.services.agent_lab import LAB_TENANT_ID

        token = secrets.token_urlsafe(32)
        async with self.factory() as db, db.begin():
            await db.execute(
                update(LabPasswordChallenge)
                .where(
                    LabPasswordChallenge.member_id == member.id,
                    LabPasswordChallenge.consumed_at.is_(None),
                )
                .values(consumed_at=datetime.now(UTC))
            )
            challenge = LabPasswordChallenge(
                member_id=member.id,
                token_hash=digest(token),
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
            db.add(challenge)
            await db.flush()
            challenge_id = challenge.id
        base_url = str(self.settings.agent_lab_base_url).strip().rstrip("/")
        link = base_url + "/admin/lab/login#setup=" + token
        adapter = ResendChannelAdapter(
            self.settings.resend_api_key, self.settings.resend_from_email
        )
        try:
            await adapter.send(
                OutboundMessage(
                    tenant_id=LAB_TENANT_ID,
                    channel=Channel.EMAIL,
                    recipient=member.email,
                    text=f"Set your VAYCA Lab password: {link}\nThis link expires in one hour.",
                    metadata={
                        "subject": "Your VAYCA Lab account",
                        "idempotency_key": f"lab-account-{challenge_id}",
                    },
                )
            )
        except Exception as exc:
            async with self.factory() as db, db.begin():
                await db.execute(
                    update(LabPasswordChallenge)
                    .where(LabPasswordChallenge.id == challenge_id)
                    .values(consumed_at=datetime.now(UTC))
                )
            raise HTTPException(
                503, "Invitation email could not be delivered; retry later"
            ) from exc

    async def setup(self, token: str, password: str) -> tuple[str, dict[str, object]]:
        await self.throttle("setup:" + digest(token), 5)
        encoded = await asyncio.to_thread(hash_password, password)
        async with self.factory() as db, db.begin():
            challenge = await db.scalar(
                select(LabPasswordChallenge)
                .where(
                    LabPasswordChallenge.token_hash == digest(token),
                    LabPasswordChallenge.consumed_at.is_(None),
                    LabPasswordChallenge.expires_at > datetime.now(UTC),
                )
                .with_for_update()
            )
            if challenge is None:
                raise HTTPException(400, "This setup link is invalid or expired")
            member = await db.get(LabMember, challenge.member_id, with_for_update=True)
            if member is None or not member.active:
                raise HTTPException(400, "This setup link is invalid or expired")
            member.password_hash = encoded
            challenge.consumed_at = datetime.now(UTC)
            await db.execute(
                update(LabLoginSession)
                .where(LabLoginSession.member_id == member.id)
                .values(revoked_at=datetime.now(UTC))
            )
        return await self.new_session(member)
