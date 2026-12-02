
# =========================================================
# USANEX - FIREBASE CLOUD MESSAGING SERVICE
# backend/services/fcm_service.py
# =========================================================

import logging
from typing import Optional, List, Dict, Any

import firebase_admin
from firebase_admin import messaging
from firebase_admin._messaging_utils import UnregisteredError

from sqlalchemy.orm import Session

from ..database.models import UserDeviceToken
from ..database.database import SessionLocal


logger = logging.getLogger(__name__)

ANDROID_CHANNEL_ID = "usanex_default_v2"
FCM_BATCH_SIZE = 500


# =========================================================
# CLEAN INVALID TOKENS
# =========================================================

def _cleanup_failed_tokens(
    db: Session,
    tokens: List[str],
):
    if not tokens:
        return

    try:
        removed = (
            db.query(UserDeviceToken)
            .filter(UserDeviceToken.fcm_token.in_(tokens))
            .delete(synchronize_session=False)
        )

        db.commit()

        logger.info(
            "[fcm] Removed %s invalid device tokens",
            removed,
        )

    except Exception:
        db.rollback()
        logger.exception("[fcm] Token cleanup failed")


# =========================================================
# SEND PUSH NOTIFICATION
# =========================================================

async def send_push_to_user(
    db: Optional[Session] = None,
    user_id: Optional[int] = None,
    title: str = "USANEX",
    body: str = "",
    data: Optional[Dict[str, Any]] = None,
):

    if user_id is None:
        return {
            "success": False,
            "message": "Missing user_id",
        }

    if not firebase_admin._apps:
        logger.error("[fcm] Firebase is not initialized")

        return {
            "success": False,
            "message": "Firebase not initialized",
        }

    own_session = False

    if db is None:
        db = SessionLocal()
        own_session = True

    try:

        # ==============================================
        # GET USER TOKENS
        # ==============================================

        token_rows = (
            db.query(UserDeviceToken.fcm_token)
            .filter(
                UserDeviceToken.user_id == user_id,
                UserDeviceToken.fcm_token.isnot(None),
            )
            .all()
        )

        token_list = list(dict.fromkeys(
            row[0] for row in token_rows if row[0]
        ))

        if not token_list:
            logger.info(
                "[fcm] No tokens registered for user=%s",
                user_id,
            )

            return {
                "success": False,
                "message": "No registered device tokens",
                "success_count": 0,
                "failure_count": 0,
                "removed_tokens": 0,
            }

        # ==============================================
        # PREPARE DATA PAYLOAD
        # ==============================================

        safe_data = {
            str(key): str(value)
            for key, value in (data or {}).items()
            if value is not None
        }

        safe_data.setdefault("title", title)
        safe_data.setdefault("body", body)

        # ==============================================
        # CREATE FIREBASE MESSAGES
        # ==============================================

        messages = []

        for token in token_list:

            # Android and iOS receive native notification.
            # Web receives data-only notification.
            #
            # NOTE:
            # This implementation assumes web tokens are
            # handled by a separate web-specific sender.
            message = messaging.Message(
                notification=messaging.Notification(
                    title=title,
                    body=body,
                ),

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
                    headers={
                        "apns-priority": "10",
                    },
                    payload=messaging.APNSPayload(
                        aps=messaging.Aps(
                            alert=messaging.ApsAlert(
                                title=title,
                                body=body,
                            ),
                            sound="default",
                            badge=1,
                        )
                    ),
                ),
            )

            messages.append(message)

        # ==============================================
        # SEND IN BATCHES
        # ==============================================

        total_success = 0
        total_failure = 0
        invalid_tokens = []

        for start in range(
            0,
            len(messages),
            FCM_BATCH_SIZE,
        ):

            batch_messages = messages[
                start:start + FCM_BATCH_SIZE
            ]

            batch_tokens = token_list[
                start:start + FCM_BATCH_SIZE
            ]

            try:

                response = await messaging.send_each_async(
                    batch_messages
                )

                total_success += response.success_count
                total_failure += response.failure_count

                for token, result in zip(
                    batch_tokens,
                    response.responses,
                ):

                    if result.success:
                        continue

                    error = result.exception

                    logger.warning(
                        "[fcm] Send failed for user=%s: %r",
                        user_id,
                        error,
                    )

                    if isinstance(error, UnregisteredError):
                        invalid_tokens.append(token)

            except Exception:

                total_failure += len(batch_messages)

                logger.exception(
                    "[fcm] Batch send failed for user=%s",
                    user_id,
                )

        # ==============================================
        # CLEAN INVALID TOKENS
        # ==============================================

        if invalid_tokens:
            _cleanup_failed_tokens(
                db,
                invalid_tokens,
            )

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

    except Exception as error:

        db.rollback()

        logger.exception(
            "[fcm] Notification service error"
        )

        return {
            "success": False,
            "message": str(error),
        }

    finally:

        if own_session:
            db.close()
