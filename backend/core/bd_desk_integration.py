"""
BD Desk External Web Training integration helpers.

Security guarantees:
- Separate secrets:
  * BD_DESK_LAUNCH_SIGNING_KEY (LMS-only) for signing/verifying launch tokens.
  * BD_DESK_WEBHOOK_PUBLIC_KEY pins the Worker signing identity.
  * BD_DESK_WEBHOOK_SECRET enables HMAC mode when no public key is configured.
- Missing secrets fail closed.
- Launch tokens and secrets are NEVER logged.
- Per-(learner, module) launch sequences increment monotonically using PostgreSQL row locks
  with nested savepoint/retry for simultaneous first-time launches.
"""
import base64
import binascii
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, Q

from core.models import ExternalLaunchCounter, TrainingFile, TrainingFileMapping

BD_DESK_PASSING_RATIO = 0.8
BD_DESK_TOTAL_QUESTIONS = 10
BD_DESK_MIN_PASS_SCORE = 8


def is_bd_desk_module(module_id) -> bool:
    """Return True if *module_id* is mapped to an approved BD Desk EXTERNAL_URL."""
    if not module_id:
        return False
    return TrainingFileMapping.objects.filter(
        Q(module_id=module_id) | Q(submodule__module_id=module_id),
        training_file__external_url__in=TrainingFile.ALLOWED_EXTERNAL_URLS,
    ).exists()


def get_bd_desk_module_ids(module_ids=None) -> set:
    """Return the set of module IDs mapped to an approved BD Desk EXTERNAL_URL."""
    qs = TrainingFileMapping.objects.filter(
        training_file__external_url__in=TrainingFile.ALLOWED_EXTERNAL_URLS,
    )
    if module_ids is not None:
        qs = qs.filter(Q(module_id__in=module_ids) | Q(submodule__module_id__in=module_ids))
    ids = set()
    for mod_id, sub_mod_id in qs.values_list("module_id", "submodule__module_id"):
        if mod_id:
            ids.add(mod_id)
        if sub_mod_id:
            ids.add(sub_mod_id)
    return ids


def get_module_passing_ratio(module_id, bd_desk_module_ids=None) -> float:
    """Return 0.8 for verified BD Desk modules and 0.5 for all regular LMS modules."""
    if bd_desk_module_ids is not None:
        return BD_DESK_PASSING_RATIO if module_id in bd_desk_module_ids else 0.5
    return BD_DESK_PASSING_RATIO if is_bd_desk_module(module_id) else 0.5


def next_launch_sequence(learner, module) -> int:
    """
    Atomically allocate the next monotonically increasing launch_seq for (learner, module).
    Handles simultaneous first-time counter creation safely via nested atomic savepoint + retry.
    """
    with transaction.atomic():
        counter = (
            ExternalLaunchCounter.objects.order_by()
            .select_for_update(of=("self",))
            .filter(learner=learner, module=module)
            .first()
        )
        if counter is None:
            try:
                with transaction.atomic():
                    counter = ExternalLaunchCounter.objects.create(
                        learner=learner,
                        module=module,
                        last_seq=1,
                    )
                    return counter.last_seq
            except IntegrityError:
                counter = (
                    ExternalLaunchCounter.objects.order_by()
                    .select_for_update(of=("self",))
                    .get(learner=learner, module=module)
                )

        ExternalLaunchCounter.objects.filter(pk=counter.pk).update(last_seq=F("last_seq") + 1)
        counter.refresh_from_db(fields=["last_seq"])
        return counter.last_seq


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def sign_launch_token(learner_id: int, module_id: int, launch_seq: int) -> tuple[str, int]:
    """
    Create an HMAC-SHA256 signed launch token using BD_DESK_LAUNCH_SIGNING_KEY (LMS-only).
    Returns (token_str, ttl_seconds). Raises RuntimeError if signing key is unset.
    """
    key = getattr(settings, "BD_DESK_LAUNCH_SIGNING_KEY", "")
    if not key:
        raise RuntimeError("BD_DESK_LAUNCH_SIGNING_KEY is not configured.")

    ttl = int(getattr(settings, "BD_DESK_LAUNCH_TOKEN_TTL_SECONDS", 28800))
    now = int(time.time())
    payload = {
        "learner_id": int(learner_id),
        "module_id": int(module_id),
        "launch_seq": int(launch_seq),
        "iat": now,
        "exp": now + ttl,
    }
    payload_bytes = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    payload_b64 = _b64url_encode(payload_bytes)
    sig = hmac.new(key.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    sig_b64 = _b64url_encode(sig)
    return f"{payload_b64}.{sig_b64}", ttl


def verify_launch_token(token: str) -> dict:
    """
    Verify an LMS-issued launch token using BD_DESK_LAUNCH_SIGNING_KEY.
    Returns decoded payload dict {learner_id, module_id, launch_seq, iat, exp}.
    Raises ValueError on invalid/tampered/expired token, RuntimeError if key unset.
    """
    key = getattr(settings, "BD_DESK_LAUNCH_SIGNING_KEY", "")
    if not key:
        raise RuntimeError("BD_DESK_LAUNCH_SIGNING_KEY is not configured.")

    if not token or not isinstance(token, str) or "." not in token:
        raise ValueError("Invalid launch token format.")

    parts = token.split(".")
    if len(parts) != 2:
        raise ValueError("Invalid launch token format.")

    payload_b64, sig_b64 = parts
    expected_sig = hmac.new(key.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    try:
        provided_sig = _b64url_decode(sig_b64)
    except Exception:
        raise ValueError("Invalid launch token signature encoding.")

    if not hmac.compare_digest(expected_sig, provided_sig):
        raise ValueError("Invalid launch token signature.")

    try:
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except Exception:
        raise ValueError("Malformed launch token payload.")

    now = int(time.time())
    exp = payload.get("exp")
    if not isinstance(exp, int) or now > exp:
        raise ValueError("Launch token has expired.")

    for required_int in ("learner_id", "module_id", "launch_seq"):
        if not isinstance(payload.get(required_int), int) or payload[required_int] <= 0:
            raise ValueError(f"Launch token missing valid {required_int}.")

    return payload


def build_bd_desk_launch_url(token: str) -> str:
    base_url = TrainingFile.ALLOWED_EXTERNAL_URLS[0]
    return f"{base_url}?{urlencode({'launch_token': token})}"


def verify_webhook_signature(raw_body: bytes, timestamp_header: str, signature_header: str) -> None:
    """
    Verify timestamp freshness and the signed raw body. Pinning an Ed25519
    public key disables the shared-secret fallback.
    Raises RuntimeError if secret unset; PermissionError on bad signature; ValueError on bad/expired timestamp.
    """
    secret = getattr(settings, "BD_DESK_WEBHOOK_SECRET", "")
    public_key = getattr(settings, "BD_DESK_WEBHOOK_PUBLIC_KEY", "")
    if not public_key and not secret:
        raise RuntimeError("BD Desk webhook signature verification is not configured.")

    if not timestamp_header or not signature_header:
        raise PermissionError("Missing webhook authentication headers.")

    try:
        ts = int(str(timestamp_header).strip())
    except (ValueError, TypeError):
        raise ValueError("Invalid X-BD-Desk-Timestamp header.")

    tolerance = int(getattr(settings, "BD_DESK_WEBHOOK_TIMESTAMP_TOLERANCE_SECONDS", 300))
    now = int(time.time())
    if abs(now - ts) > tolerance:
        raise ValueError("Webhook timestamp is outside the permitted window.")

    signed_payload = f"{ts}.".encode("utf-8") + raw_body
    if public_key:
        try:
            verifier = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True))
        except (ValueError, binascii.Error) as exc:
            raise RuntimeError("Invalid BD Desk webhook public key configuration.") from exc
        if not signature_header.startswith("ed25519="):
            raise PermissionError("An Ed25519 signature is required.")
        try:
            signature = base64.b64decode(signature_header[8:], validate=True)
            verifier.verify(signature, signed_payload)
        except (ValueError, binascii.Error, InvalidSignature) as exc:
            raise PermissionError("Invalid webhook signature.") from exc
        return
    expected_hex = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    provided_sig = str(signature_header).strip()
    if provided_sig.startswith("sha256="):
        provided_sig = provided_sig[len("sha256="):]

    if not hmac.compare_digest(expected_hex, provided_sig):
        raise PermissionError("Invalid webhook signature.")
