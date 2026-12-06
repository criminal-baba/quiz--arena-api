import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI

from app.auth.sessions import create_session
from app.core.resources import Resources
from app.models import SessionKind, User, UserRole
from tests.helpers import ApiClient


class Staff:
    def __init__(self, user_id: uuid.UUID, client: ApiClient) -> None:
        self.id = user_id
        self.client = client


@asynccontextmanager
async def staff_member(app: FastAPI, role: UserRole) -> AsyncIterator[Staff]:
    resources: Resources = app.state.resources
    async with resources.session_factory() as db:
        user = User(
            id=uuid.uuid4(),
            role=role,
            username=f"s{uuid.uuid4().hex[:12]}",
            display_name=role.value,
            password_hash="!",
            totp_secret_encrypted=resources.secret_box.seal("JBSWY3DPEHPK3PXP"),
            totp_enabled_at=datetime.now(UTC),
        )
        db.add(user)
        await db.flush()
        token = create_session(db, user, SessionKind.ADMIN, resources.settings, None, None)
        await db.commit()
        user_id = user.id
    async with ApiClient(app) as client:
        client.http.cookies.set("qa_admin_session", token, domain="api.test", path="/admin")
        yield Staff(user_id, client)
