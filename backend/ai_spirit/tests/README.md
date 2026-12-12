Add integration tests before production:
- unauthenticated API requests return 401
- learning without consent returns 403
- learning indexes only messages authored by the owner
- retrieval for owner A never returns owner B memories
- non-connected visitors cannot chat with a Spirit
- disabled Spirit cannot be queried
- AI replies are marked sender_type=ai_spirit
- owner can revoke consent and disable access
