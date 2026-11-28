from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt
import jwt
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlmodel import Session, select

from app.config import settings
from app.db import get_session
from app.models import Role, Store, User
from app.schemas import LoginRequest, LoginResponse, MeResponse, StoreOut

router = APIRouter(tags=["auth"])

# auto_error=False so a missing header reaches get_current_user as None
# instead of FastAPI's HTTPBearer default of a 403 - we want every auth
# failure (missing, invalid, expired token) to consistently be a 401.
_security = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))


def create_access_token(user_id: int) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(hours=settings.JWT_EXPIRY_HOURS),
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def can_review(role: Role) -> bool:
    """Pure role check, kept separate from the FastAPI dependency so it's
    trivially unit-testable without a request/DB context."""
    return role == Role.SUPERVISOR


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_security),
    session: Session = Depends(get_session),
) -> User:
    if credentials is None:
        raise HTTPException(status_code=401, detail="not authenticated")

    try:
        payload = jwt.decode(credentials.credentials, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
        user_id = int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        raise HTTPException(status_code=401, detail="invalid or expired token")

    user = session.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="user not found")
    return user


def require_supervisor(current_user: User = Depends(get_current_user)) -> User:
    if not can_review(current_user.role):
        raise HTTPException(status_code=403, detail="supervisor role required")
    return current_user


@router.post("/api/auth/login", response_model=LoginResponse)
def login(body: LoginRequest, session: Session = Depends(get_session)) -> LoginResponse:
    user = session.exec(select(User).where(User.username == body.username)).first()
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="invalid username or password")

    store = session.get(Store, user.store_id)
    token = create_access_token(user.id)
    return LoginResponse(
        access_token=token,
        role=user.role,
        store=StoreOut(id=store.id, name=store.name, code=store.code),
    )


@router.get("/api/me", response_model=MeResponse)
def me(current_user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> MeResponse:
    store = session.get(Store, current_user.store_id)
    return MeResponse(
        id=current_user.id,
        username=current_user.username,
        role=current_user.role,
        store=StoreOut(id=store.id, name=store.name, code=store.code),
    )
