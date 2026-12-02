
# =========================================================
# USANEX - CHAT PUSH NOTIFICATION SERVICE
# backend/services/push_service.py
# =========================================================

import logging

import firebase_admin
from firebase_admin import messaging


logger = logging.getLogger(__name__)

ANDROID_CHANNEL_ID = "chat_messages"


# =========================================================
# SEND CHAT PUSH NOTIFICATION
# =========================================================

def send_chat_push_notification(
    receiver_fcm_token: str,
    sender_name: str,
    message_text: str,
    chat_type: str = "chat",
    sender_id: str = None,
    peer_id: str = None,
):

    """
    Send Firebase push notification.

    chat_type:
        chat
        couple

    This function is for native device tokens.
    Do not call it for web tokens if the web notification
    is already being sent through send_push_to_user().
    """

    if not receiver_fcm_token:
        logger.warning(
            "[chat-push] Missing receiver token"
        )
        return None

    if not firebase_admin._apps:
        logger.error(
            "[chat-push] Firebase is not initialized"
        )
        return None

    try:

        # ==============================================
        # PREPARE NOTIFICATION
        # ==============================================

        title = sender_name or "USANEX"

        body = (
            message_text[:100]
            if message_text
            else "You have a new message."
        )

        data_payload = {
            "type": str(chat_type),
            "title": str(title),
            "body": str(body),
            "sender_id": (
                str(sender_id)
                if sender_id is not None
                else ""
            ),
            "peer_id": (
                str(peer_id)
                if peer_id is not None
                else ""
            ),
        }

        # ==============================================
        # FIREBASE MESSAGE
        # ==============================================

        message = messaging.Message(

            notification=messaging.Notification(
                title=title,
                body=body,
            ),

            data=data_payload,

            token=receiver_fcm_token,

            android=messaging.AndroidConfig(
                priority="high",

                notification=messaging.AndroidNotification(
                    sound="default",
                    channel_id=ANDROID_CHANNEL_ID,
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
                    ),
                ),
            ),
        )

        # ==============================================
        # SEND NOTIFICATION
        # ==============================================

        response = messaging.send(message)

        logger.info(
            "[chat-push] Notification sent successfully: %s",
            response,
        )

        return response

    except Exception:

        logger.exception(
            "[chat-push] Notification sending failed"
        )

        return None
