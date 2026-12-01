"""Verify the RS256 ID tokens used by Tickspan's OpenAI sign-in flow."""

from base64 import b64decode, urlsafe_b64encode
from hashlib import sha256
import json
import re
from secrets import compare_digest
from time import time


_BASE64URL = re.compile(r"[A-Za-z0-9_-]+")
# DER DigestInfo prefix for SHA-256 (RFC 8017, section 9.2).
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")
_LEEWAY = 30
_LATEST_DATE = 253402300799


def _decode_segment(value: str, limit: int) -> bytes:
    if not isinstance(value, str) or len(value) > limit or not _BASE64URL.fullmatch(value):
        raise ValueError("Invalid base64url encoding.")
    data = b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    if urlsafe_b64encode(data).rstrip(b"=").decode("ascii") != value:
        raise ValueError("Noncanonical base64url encoding.")
    return data


def _object_pairs(items):
    result = {}
    for name, value in items:
        if name in result:
            raise ValueError("Duplicate JSON member.")
        result[name] = value
    return result


def _invalid_number(value):
    raise ValueError("Invalid JSON number.")


def _decode_object(value: str, limit: int) -> dict:
    try:
        result = json.loads(_decode_segment(value, limit).decode("utf-8"), object_pairs_hook=_object_pairs,
                            parse_constant=_invalid_number)
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("Invalid JWT JSON.") from exc
    if not isinstance(result, dict):
        raise ValueError("Expected a JSON object.")
    return result


def _opaque(value, limit: int) -> bool:
    return (isinstance(value, str) and 1 <= len(value) <= limit and value.isascii() and value.isprintable()
            and " " not in value)


def _key(keys: object, kid: str) -> tuple[int, int]:
    if not isinstance(keys, list) or not 1 <= len(keys) <= 64:
        raise ValueError("Invalid signing key set.")
    key, = [item for item in keys if isinstance(item, dict) and item.get("kid") == kid]
    if key.get("kty") != "RSA" or key.get("alg", "RS256") != "RS256" or key.get("use", "sig") != "sig":
        raise ValueError("Unexpected signing key type.")
    if "key_ops" in key and key["key_ops"] != ["verify"]:
        raise ValueError("Unexpected signing key operations.")
    modulus_data = _decode_segment(key.get("n"), 1366)
    exponent_data = _decode_segment(key.get("e"), 6)
    if not modulus_data or not modulus_data[0] or not exponent_data or not exponent_data[0]:
        raise ValueError("Invalid RSA public key encoding.")
    modulus = int.from_bytes(modulus_data, "big")
    exponent = int.from_bytes(exponent_data, "big")
    if not (2048 <= modulus.bit_length() <= 8192 and modulus % 2 and 3 <= exponent <= 0x7fffffff and exponent % 2):
        raise ValueError("Invalid RSA public key parameters.")
    return modulus, exponent


def _verify_rs256(signing_input: bytes, signature: bytes, modulus: int, exponent: int) -> None:
    length = (modulus.bit_length() + 7) // 8
    representative = int.from_bytes(signature, "big")
    if len(signature) != length or representative >= modulus:
        raise ValueError("Invalid RSA signature representative.")
    actual = pow(representative, exponent, modulus).to_bytes(length, "big")
    digest_info = _SHA256_DIGEST_INFO + sha256(signing_input).digest()
    expected = b"\0\x01" + b"\xff" * (length - len(digest_info) - 3) + b"\0" + digest_info
    if not compare_digest(actual, expected):
        raise ValueError("Invalid RSA signature.")


def _numeric_date(claims: dict, name: str) -> int | float:
    value = claims.get(name)
    if type(value) not in (int, float) or not 0 <= value <= _LATEST_DATE:
        raise ValueError("Invalid JWT timestamp.")
    return value


def _verify_claims(claims: dict, issuer: str, audience: str, nonce: str, access_token: str, now: float) -> None:
    if claims.get("iss") != issuer or claims.get("aud") not in (audience, [audience]):
        raise ValueError("Unexpected ID token issuer or audience.")
    if "azp" in claims and claims["azp"] != audience:
        raise ValueError("Unexpected ID token authorized party.")
    if not _opaque(claims.get("sub"), 512):
        raise ValueError("Invalid ID token subject.")
    token_nonce = claims.get("nonce")
    if not _opaque(token_nonce, 512) or not compare_digest(token_nonce, nonce):
        raise ValueError("Unexpected ID token nonce.")
    expires = _numeric_date(claims, "exp")
    issued = _numeric_date(claims, "iat")
    not_before = _numeric_date(claims, "nbf") if "nbf" in claims else issued
    if expires <= now - _LEEWAY or max(issued, not_before) > min(expires, now + _LEEWAY):
        raise ValueError("ID token is outside its valid time range.")
    if "at_hash" in claims:
        actual = claims["at_hash"]
        digest = sha256(access_token.encode("ascii")).digest()
        expected = urlsafe_b64encode(digest[:16]).rstrip(b"=").decode("ascii")
        if not _opaque(actual, 64) or not compare_digest(actual, expected):
            raise ValueError("Invalid ID token access-token binding.")


def verify_identity_token(token: str, keys: object, *, issuer: str, audience: str, nonce: str,
                          access_token: str, now: float | None = None) -> dict:
    """Return verified OIDC claims, or raise ValueError.

    The caller supplies keys fetched from the configured issuer's JWKS URL.
    Token headers cannot select a key source or signature algorithm.
    """
    if not _opaque(token, 65_536) or not _opaque(access_token, 65_536) or not _opaque(nonce, 512):
        raise ValueError("Invalid ID token or authorization values.")
    header_part, payload_part, signature_part = token.split(".")
    header = _decode_object(header_part, 4096)
    kid = header.get("kid")
    if (header.get("alg") != "RS256" or not _opaque(kid, 256)
            or header.keys() & {"crit", "b64", "jku", "jwk", "x5u", "x5c"}):
        raise ValueError("Unsupported JWT header.")
    modulus, exponent = _key(keys, kid)
    signature = _decode_segment(signature_part, 1366)
    _verify_rs256(f"{header_part}.{payload_part}".encode("ascii"), signature, modulus, exponent)
    claims = _decode_object(payload_part, 60_000)
    _verify_claims(claims, issuer, audience, nonce, access_token, time() if now is None else now)
    return claims
