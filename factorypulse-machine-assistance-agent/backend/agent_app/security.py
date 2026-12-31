from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, HTTPException, status

from .config import api_keys


@dataclass(frozen=True)
class Principal:
    role: str


def current_principal(authorization: Annotated[str | None, Header()] = None) -> Principal:
    configured = api_keys()
    if not configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="API authentication is not configured. Set AGENT_API_KEYS_JSON before using protected endpoints.",
        )
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="A bearer token is required.")
    token = authorization.removeprefix("Bearer ").strip()
    role = configured.get(token)
    if role is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="The bearer token is invalid.")
    return Principal(role=role)


def require_roles(*allowed: str):
    def dependency(principal: Annotated[Principal, Depends(current_principal)]) -> Principal:
        if principal.role not in allowed:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Your role cannot perform this action.")
        return principal

    return dependency


AnyAuthenticated = Annotated[Principal, Depends(current_principal)]
CanAnalyze = Annotated[Principal, Depends(require_roles("operator", "maintenance", "supervisor", "admin"))]
CanApprove = Annotated[Principal, Depends(require_roles("maintenance", "supervisor", "admin"))]
CanManage = Annotated[Principal, Depends(require_roles("supervisor", "admin"))]
AdminOnly = Annotated[Principal, Depends(require_roles("admin"))]
