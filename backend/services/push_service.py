"""
Synchronous single-token push helper.

This is the *legacy* path — every in-app flow currently uses
`fcm_service.send_push_to_user` (which fans out to all devices of a
user and prunes dead tokens). Kept for any external caller that still
imports it; consider removing if grep shows no usage.
"""

from __future__ import annotations

import logging
from typing import Optional

from firebase_admin import messaging

logger = logging.getLogger(__name__)

ANDROID_CHANNEL_ID = "usanex_default_v2"


def send_chat_push_notification(
    receiver_fcm_token: str,
    sender_name: str,
    message_text: str,
    chat_type: str = "chat",
    sender_id: Optional[str] = None,
    peer_id: Optional[str] = None,
) -> Optional[str]:
    """
    Send one FCM message to a single device token.

    Returns the FCM message ID on success, None on any failure (including
    "no token"). Never raises.
    """
    if not receiver_fcm_token:
        return None

    try:
        title = sender_name
        body = message_text[:100]

        data_payload = {
            "type": chat_type,
            "sender_id": str(sender_id) if sender_id else "",
            "peer_id": str(peer_id) if peer_id else "",
            "title": title,
            "body": body,
            "notification_id": f"{chat_type}-{sender_id}-{peer_id}",
            "url": "/",
        }

        message = messaging.Message(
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
                payload=messaging.APNSPayload(
                    aps=messaging.Aps(sound="default", badge=1)
                ),
            ),
        )

        response = messaging.send(message)
        logger.info("FCM push sent: %s", response)
        return response

    except Exception as exc:
        logger.error("FCM push failed: %s", exc)
        return None
