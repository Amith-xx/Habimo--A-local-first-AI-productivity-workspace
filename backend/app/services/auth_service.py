import hashlib
import secrets
import uuid
from datetime import datetime, timedelta

import bcrypt as _bcrypt
import jwt
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.refresh_token import RefreshToken

# passlib 1.7.4 is incompatible with bcrypt >=4.x (its wrap-bug detection
# hashes a >72-byte secret which bcrypt 4+ rejects outright). We use bcrypt
# directly instead — same algorithm, cost factor 12, no passlib dependency.
# SHA-256 pre-hashing keeps us below bcrypt's 72-byte input limit and avoids
# password-length oracle attacks.

_BCRYPT_ROUNDS = 12


# ---------------------------------------------------------------------------
# Password helpers  (DEC-07: bcrypt, cost 12)
# ---------------------------------------------------------------------------

def hash_password(plain: str) -> str:
    pre = hashlib.sha256(plain.encode("utf-8")).digest()  # 32 bytes, safe for bcrypt
    return _bcrypt.hashpw(pre, _bcrypt.gensalt(rounds=_BCRYPT_ROUNDS)).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    pre = hashlib.sha256(plain.encode("utf-8")).digest()
    return _bcrypt.checkpw(pre, hashed.encode("utf-8"))


# ---------------------------------------------------------------------------
# JWT helpers
# ---------------------------------------------------------------------------

def create_access_token(user_id: str) -> str:
    payload = {
        "sub": str(user_id),
        "exp": datetime.utcnow() + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES),
        "type": "access",
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def create_refresh_token(user_id: str) -> str:
    payload = {
        "sub": str(user_id),
        "exp": datetime.utcnow() + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
        "type": "refresh",
        "jti": secrets.token_hex(16),  # unique per token so same-second calls never collide
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def decode_token(token: str) -> dict:
    """Decode and validate a JWT. Raises 401 on any failure."""
    try:
        return jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except jwt.PyJWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
            headers={"WWW-Authenticate": "Bearer"},
        )


# ---------------------------------------------------------------------------
# Refresh token persistence (DEC-12)
# ---------------------------------------------------------------------------

def _hash_token(raw_token: str) -> str:
    """SHA-256 hash of the raw JWT string stored in the DB."""
    return hashlib.sha256(raw_token.encode()).hexdigest()


async def store_refresh_token(
    db: AsyncSession,
    user_id: str,
    raw_token: str,
) -> None:
    """Insert a new refresh token row (hashed). Commits the session."""
    expires_at = datetime.utcnow() + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    token_obj = RefreshToken(
        user_id=uuid.UUID(user_id),
        token_hash=_hash_token(raw_token),
        expires_at=expires_at,
    )
    db.add(token_obj)
    await db.commit()


async def rotate_refresh_token(
    db: AsyncSession,
    old_raw_token: str,
) -> tuple[str, str]:
    """
    Validate old token against the DB, revoke it, issue a new one.
    Returns (new_raw_token, user_id_str).
    Raises 401 if the token is unknown, revoked, or expired.
    """
    old_hash = _hash_token(old_raw_token)
    result = await db.execute(
        select(RefreshToken).where(RefreshToken.token_hash == old_hash)
    )
    token_obj = result.scalar_one_or_none()

    if (
        token_obj is None
        or token_obj.revoked
        or token_obj.expires_at < datetime.utcnow()
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token",
        )

    user_id = str(token_obj.user_id)

    # Revoke old token
    token_obj.revoked = True

    # Create new refresh token and derive expires_at from its own payload so
    # the DB record is always consistent with the JWT (avoids sub-second drift
    # when datetime.utcnow() is called twice across a second boundary).
    new_raw_token = create_refresh_token(user_id)
    new_payload = jwt.decode(
        new_raw_token, settings.SECRET_KEY, algorithms=[settings.JWT_ALGORITHM]
    )
    new_expires_at = datetime.utcfromtimestamp(new_payload["exp"])

    new_token_obj = RefreshToken(
        user_id=uuid.UUID(user_id),
        token_hash=_hash_token(new_raw_token),
        expires_at=new_expires_at,
    )
    db.add(new_token_obj)
    await db.commit()

    return new_raw_token, user_id


async def revoke_refresh_token(db: AsyncSession, raw_token: str) -> None:
    """Mark a refresh token as revoked. No-op if token not found."""
    token_hash = _hash_token(raw_token)
    result = await db.execute(
        select(RefreshToken).where(RefreshToken.token_hash == token_hash)
    )
    token_obj = result.scalar_one_or_none()
    if token_obj and not token_obj.revoked:
        token_obj.revoked = True
        await db.commit()
