import logging
from firebase_admin import messaging

logger = logging.getLogger(__name__)

def send_chat_push_notification(
    receiver_fcm_token: str,
    sender_name: str,
    message_text: str,
    chat_type: str = "chat",  # "chat" or "couple"
    sender_id: str = None,
    peer_id: str = None,
):
    """
    Send push notification via Firebase Cloud Messaging.
    chat_type: "chat" (normal) or "couple" (couple chat)
    """
    if not receiver_fcm_token:
        return

    try:
        title = f"{sender_name}"
        body = message_text[:100]  # FCM body limit

        data_payload = {
            "type": chat_type,
            "sender_id": str(sender_id) if sender_id else "",
            "peer_id": str(peer_id) if peer_id else "",
        }

        data_payload.update({
    "title": title,
    "body": body,
    "notification_id": f"{chat_type}-{sender_id}-{peer_id}",
    "url": "/",
})

message = messaging.Message(
    data=data_payload,
    token=receiver_fcm_token,
            android=messaging.AndroidConfig(
                priority="high",
                notification=messaging.AndroidNotification(
                    sound="default",
                    channel_id="usanex_default_v2",
                ),
            ),
            apns=messaging.APNSConfig(
                payload=messaging.APNSPayload(
                    aps=messaging.Aps(
                        sound="default",
                        badge=1,
                    ),
                ),
            ),
        )

        response = messaging.send(message)
        logger.info(f"FCM push sent: {response}")
        return response

    except Exception as e:
        logger.error(f"FCM push failed: {e}")
        return None
