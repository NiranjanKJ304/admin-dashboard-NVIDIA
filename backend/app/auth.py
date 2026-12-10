from __future__ import annotations

import hmac
from dataclasses import dataclass
from typing import Any, Protocol

import jwt
from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWKClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.models import User

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class VerifiedToken:
    sub: str
    username: str
    email: str | None
    full_name: str
    roles: set[str]


class TokenVerifier(Protocol):
    def verify(self, token: str) -> VerifiedToken: ...


def extract_roles(claims: dict[str, Any]) -> set[str]:
    roles: set[str] = set()
    top_roles = claims.get("roles")
    if isinstance(top_roles, list):
        roles.update(str(r) for r in top_roles)
    realm_access = claims.get("realm_access")
    if isinstance(realm_access, dict):
        realm_roles = realm_access.get("roles")
        if isinstance(realm_roles, list):
            roles.update(str(r) for r in realm_roles)
    return roles


class KeycloakJWTTokenVerifier:
    def __init__(self, settings: Settings):
        self.settings = settings
        certs_url = (
            f"{settings.keycloak_internal_url.rstrip('/')}"
            f"/realms/{settings.keycloak_realm}/protocol/openid-connect/certs"
        )
        self.jwks_client = PyJWKClient(certs_url, cache_keys=True, lifespan=300)
        self.expected_issuers = {
            f"{settings.keycloak_public_url.rstrip('/')}/realms/{settings.keycloak_realm}",
            f"{settings.keycloak_internal_url.rstrip('/')}/realms/{settings.keycloak_realm}",
        }

    def verify(self, token: str) -> VerifiedToken:
        try:
            signing_key = self.jwks_client.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256", "RS384", "RS512", "ES256"],
                options={"verify_aud": False},
            )
        except jwt.PyJWTError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Invalid or expired authentication token: {exc}",
            ) from exc

        issuer = claims.get("iss")
        if issuer not in self.expected_issuers:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token issuer mismatch.",
            )

        sub = claims.get("sub")
        username = claims.get("preferred_username") or claims.get("username")
        if not sub or not username:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token missing required identity claims.",
            )

        full_name = claims.get("name") or username
        return VerifiedToken(
            sub=str(sub),
            username=str(username),
            email=claims.get("email"),
            full_name=str(full_name),
            roles=extract_roles(claims),
        )


_verifier_instance: TokenVerifier | None = None


def get_token_verifier(settings: Settings = Depends(get_settings)) -> TokenVerifier:
    global _verifier_instance
    if _verifier_instance is None:
        _verifier_instance = KeycloakJWTTokenVerifier(settings)
    return _verifier_instance


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    verifier: TokenVerifier = Depends(get_token_verifier),
    db: Session = Depends(get_db),
) -> User:
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    verified = verifier.verify(credentials.credentials)

    if "admin" in verified.roles:
        effective_role = "admin"
    elif "student" in verified.roles:
        effective_role = "student"
    else:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account lacks required Campus GPU Lab role.",
        )

    user = db.scalar(select(User).where(User.keycloak_sub == verified.sub))
    if user is None:
        existing_username = db.scalar(select(User).where(User.username == verified.username))
        if existing_username is not None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Identity mismatch for username.",
            )
        user = User(
            keycloak_sub=verified.sub,
            username=verified.username,
            email=verified.email,
            full_name=verified.full_name,
            role=effective_role,
            is_enabled=True,
            must_change_password=False,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
    else:
        if not user.is_enabled:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Your account has been disabled by an administrator.",
            )
        changed = False
        if user.must_change_password:
            user.must_change_password = False
            changed = True
        if user.role != effective_role:
            user.role = effective_role
            changed = True
        if changed:
            db.commit()
            db.refresh(user)

    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator role required.",
        )
    return user


def require_student(user: User = Depends(get_current_user)) -> User:
    if user.role != "student":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Student role required.",
        )
    return user


def verify_internal_launcher_secret(
    x_launcher_secret: str | None = Header(default=None, alias="X-Launcher-Secret"),
    settings: Settings = Depends(get_settings),
) -> None:
    if not x_launcher_secret or not hmac.compare_digest(
        x_launcher_secret, settings.internal_launcher_secret
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid internal launcher credentials.",
        )
