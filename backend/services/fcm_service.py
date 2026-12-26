"""
Firebase Cloud Messaging — async delivery to every device of a user.

Message shape depends on `device_type`:

    android   data-only payload (no notification block) so the client's
              background handler fires — required for custom in-app UI.
    ios/web   full notification + data + platform configs.

Invalid tokens (UnregisteredError) are pruned from the DB after each
batch so we stop retrying dead devices.
"""

from __future__ import annotations

import logging
import os
from datetime import timedelta
from typing import Any, Dict, List, Optional

import firebase_admin
from firebase_admin import messaging
from firebase_admin._messaging_utils import UnregisteredError
from sqlalchemy.orm import Session

from ..database.database import SessionLocal
from ..database.models import UserDeviceToken

logger = logging.getLogger(__name__)

ANDROID_CHANNEL_ID = "usanex_default_v2"
FCM_BATCH_SIZE = 500

WEBPUSH_ICON = os.getenv("FCM_WEBPUSH_ICON")
WEBPUSH_BADGE = os.getenv("FCM_WEBPUSH_BADGE")
WEBPUSH_LINK = os.getenv("FCM_WEBPUSH_LINK")


# ---------------------------------------------------------------------------
# Token cleanup
# ---------------------------------------------------------------------------

def _cleanup_failed_tokens(db: Session, tokens: List[str]) -> None:
    """Delete invalid device tokens in one statement. Never raises."""
    if not tokens:
        return

    try:
        removed = (
            db.query(UserDeviceToken)
            .filter(UserDeviceToken.fcm_token.in_(tokens))
            .delete(synchronize_session=False)
        )
        db.commit()
        logger.info("[fcm] Removed %s invalid device tokens", removed)
    except Exception:
        db.rollback()
        logger.exception("[fcm] Token cleanup failed")


# ---------------------------------------------------------------------------
# Send
# ---------------------------------------------------------------------------

async def send_push_to_user(
    db: Optional[Session] = None,
    user_id: Optional[int] = None,
    title: str = "USANEX",
    body: str = "",
    data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Send one push to every registered device of `user_id`.

    Returns a result dict. All failure modes (no user_id, Firebase not
    initialised, no tokens, send errors) are reported in the dict rather
    than raised — callers treat FCM as best-effort.

    Opens its own DB session when `db` is None; closes it on exit.
    """
    if user_id is None:
        return {"success": False, "message": "Missing user_id"}

    if not firebase_admin._apps:
        logger.error("[fcm] Firebase is not initialized")
        return {"success": False, "message": "Firebase not initialized"}

    own_session = False
    if db is None:
        db = SessionLocal()
        own_session = True

    try:
        token_rows = (
            db.query(
                UserDeviceToken.fcm_token,
                UserDeviceToken.device_type,
            )
            .filter(
                UserDeviceToken.user_id == user_id,
                UserDeviceToken.fcm_token.isnot(None),
            )
            .all()
        )

        # Deduplicate by (token, device_type); a token registered for two
        # device types legitimately becomes two messages.
        token_devices = list(
            dict.fromkeys(
                (row[0], (row[1] or "web").lower())
                for row in token_rows
                if row[0]
            )
        )
        # "Stop ringing" is a silent Android-only control message; other
        # platforms would show it as an empty notification.
        # `android_only` is set when the user is also connected elsewhere.
        if (data or {}).get("type") == "call_cancelled" or (data or {}).get("android_only"):
            token_devices = [d for d in token_devices if d[1] == "android"]

        token_list = [token for token, _ in token_devices]

        if not token_list:
            logger.info("[fcm] No tokens registered for user=%s", user_id)
            return {
                "success": False,
                "message": "No registered device tokens",
                "success_count": 0,
                "failure_count": 0,
                "removed_tokens": 0,
            }

        # FCM data payload requires string values; drop Nones.
        safe_data = {
            str(k): str(v)
            for k, v in (data or {}).items()
            if v is not None
        }
        safe_data.setdefault("title", title)
        safe_data.setdefault("body", body)

        messages = [
            _build_message(token, device_type, title, body, safe_data)
            for token, device_type in token_devices
        ]

        total_success = 0
        total_failure = 0
        invalid_tokens: list[str] = []

        for start in range(0, len(messages), FCM_BATCH_SIZE):
            batch_messages = messages[start:start + FCM_BATCH_SIZE]
            batch_tokens = token_list[start:start + FCM_BATCH_SIZE]

            try:
                response = await messaging.send_each_async(batch_messages)

                total_success += response.success_count
                total_failure += response.failure_count

                for token, result in zip(batch_tokens, response.responses):
                    if result.success:
                        continue

                    error = result.exception
                    logger.warning(
                        "[fcm] Send failed for user=%s: %r", user_id, error
                    )
                    if isinstance(error, UnregisteredError):
                        invalid_tokens.append(token)

            except Exception:
                total_failure += len(batch_messages)
                logger.exception("[fcm] Batch send failed for user=%s", user_id)

        if invalid_tokens:
            _cleanup_failed_tokens(db, invalid_tokens)

        logger.info(
            "[fcm] Final user=%s success=%s failure=%s removed=%s",
            user_id,
            total_success,
            total_failure,
            len(invalid_tokens),
        )

        return {
            "success": total_success > 0,
            "success_count": total_success,
            "failure_count": total_failure,
            "removed_tokens": len(invalid_tokens),
        }

    except Exception as exc:
        db.rollback()
        logger.exception("[fcm] Notification service error")
        return {"success": False, "message": str(exc)}

    finally:
        if own_session:
            db.close()


def _build_message(
    token: str,
    device_type: str,
    title: str,
    body: str,
    safe_data: Dict[str, str],
) -> messaging.Message:
    """
    Build the platform-specific FCM message.

    Android is deliberately data-only so the client's JS handler owns
    presentation. iOS and Web keep a full notification block.
    """
    if device_type == "android":
        # A call push that arrives after the ring window is worse than none.
        is_call = safe_data.get("type") in ("incoming_call", "call_cancelled")
        return messaging.Message(
            data=safe_data,
            token=token,
            android=messaging.AndroidConfig(
                priority="high",
                ttl=timedelta(seconds=45) if is_call else None,
            ),
        )

    web_notification_args: Dict[str, Any] = {"title": title, "body": body}
    if WEBPUSH_ICON:
        web_notification_args["icon"] = WEBPUSH_ICON
    if WEBPUSH_BADGE:
        web_notification_args["badge"] = WEBPUSH_BADGE

    webpush_options: Dict[str, Any] = {}
    notification_link = safe_data.get("url") or WEBPUSH_LINK
    if notification_link:
        webpush_options["fcm_options"] = messaging.WebpushFCMOptions(
            link=notification_link
        )

    return messaging.Message(
        notification=messaging.Notification(title=title, body=body),
        data=safe_data,
        token=token,
        android=messaging.AndroidConfig(
            priority="high",
            notification=messaging.AndroidNotification(
                channel_id=ANDROID_CHANNEL_ID,
                sound="default",
            ),
        ),
        apns=messaging.APNSConfig(
            headers={"apns-priority": "10"},
            payload=messaging.APNSPayload(
                aps=messaging.Aps(sound="default", badge=1)
            ),
        ),
        webpush=messaging.WebpushConfig(
            headers={"Urgency": "high", "TTL": "86400"},
            notification=messaging.WebpushNotification(
                **web_notification_args
            ),
            **webpush_options,
        ),
    )