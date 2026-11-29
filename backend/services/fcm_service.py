# backend/services/fcm_service.py
import logging
from typing import List
from firebase_admin import messaging
from sqlalchemy.orm import Session
from ..database.models import UserDeviceToken

logger = logging.getLogger(__name__)

async def send_push_to_user(
    db: Session,
    user_id: int,
    title: str,
    body: str,
    data: dict = None
):
    """
    Ek user ke saare registered devices par push notification bhejta hai.
    """
    tokens = db.query(UserDeviceToken.fcm_token).filter(
        UserDeviceToken.user_id == user_id
    ).all()
    
    if not tokens:
        logger.info(f"No FCM tokens found for user {user_id}")
        return

    token_list = [t[0] for t in tokens]
    
    # Har token ke liye alag message banayein
    messages = [
        messaging.Message(
            notification=messaging.Notification(title=title, body=body),
            data=data or {},
            token=token
        )
        for token in token_list
    ]

    try:
        # send_each_async use karein (firebase-admin >= 6.9.0)
        from firebase_admin import messaging
        response = await messaging.send_each_async(messages)
        
        logger.info(f"FCM sent to {user_id}: {response.success_count} success, {response.failure_count} failure")
        
        # Failed tokens ko clean up karein
        if response.failure_count > 0:
            _cleanup_failed_tokens(db, token_list, response.responses)
            
    except Exception as e:
        logger.error(f"FCM send error for user {user_id}: {e}")

def _cleanup_failed_tokens(db: Session, tokens: List[str], responses):
    """
    Jo tokens invalid ho gaye hain (Unregistered), unhe DB se hata dein.
    """
    from firebase_admin import messaging
    for token, resp in zip(tokens, responses):
        if not resp.success:
            # Unregistered token ko delete karein
            if isinstance(resp.exception, messaging.UnregisteredError):
                db.query(UserDeviceToken).filter(
                    UserDeviceToken.fcm_token == token
                ).delete()
                logger.info(f"Removed unregistered FCM token: {token[:10]}...")
    db.commit()