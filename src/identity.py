"""Fail closed if the token is not a delegated Azure SQL token for a user in our tenant."""
import jwt

SQL_AUDIENCES = {"https://database.windows.net", "https://database.windows.net/", "022907d3-0f1b-48f7-badc-1ba6abab6d66"}


def check_sql_token(token: str, tenant_id: str) -> str:
    """Return the user's object id. Claims checks only: Azure SQL validates the signature."""
    if not token:
        raise PermissionError("No token.")
    claims = jwt.decode(token, options={"verify_signature": False})
    if claims.get("aud") not in SQL_AUDIENCES:
        raise PermissionError("OBO did not run: token audience is not Azure SQL.")
    if claims.get("tid") != tenant_id:
        raise PermissionError("User is from another tenant.")
    if not claims.get("scp") or not claims.get("oid"):
        raise PermissionError("Token is not a delegated user token.")
    return claims["oid"]


def check_user_token(token: str, tenant_id: str, user_oid: str, audiences: set) -> str:
    """Check a downstream delegated token belongs to the same user and has the expected audience."""
    if not token:
        raise PermissionError("No token.")
    claims = jwt.decode(token, options={"verify_signature": False})
    if claims.get("aud") not in audiences:
        raise PermissionError("OBO did not run: unexpected token audience.")
    if claims.get("tid") != tenant_id or claims.get("oid") != user_oid or not claims.get("scp"):
        raise PermissionError("Token is not a delegated token for this user.")
    return token
