# USANEX AI Spirit backend module

This package is designed for the current USANEX FastAPI backend. It reuses:
- `backend.database.database.Base`, `get_db`
- existing `User`, `ChatMessage`, and `UserConnection` models
- existing `backend.routes.chat.get_current_user`
- existing `backend.services.rag.embedder.Embedder`
- existing Gemini settings and PostgreSQL/pgvector

## 1. Copy the folder

Copy `backend/ai_spirit/` from this package into the backend repository.

## 2. Register SQLAlchemy models

In `backend/main.py`, alongside the existing side-effect model imports, add:

```python
from .ai_spirit import models as ai_spirit_models  # noqa: F401
```

This is required so `Base.metadata.create_all()` sees the six new tables.

## 3. Register the router

In the routes import block in `backend/main.py`, add:

```python
from .ai_spirit.routes import spirit as ai_spirit
```

Then with the other `app.include_router(...)` calls add:

```python
app.include_router(ai_spirit.router)
```

No separate migration runner is required if your current startup calls
`Base.metadata.create_all(bind=engine)` after model imports. Your current
`run_migrations()` can remain unchanged. Verify all six tables are created
in the target database before enabling the feature.

## 4. Important database requirement

The current RAG embedder is configured for 768 dimensions. This module uses
`Vector(768)`. If `EMBEDDING_DIMENSIONS` is changed, update this model and
migrate the vector column together. Do not silently mix vector dimensions.

## 5. API flow

1. Authenticated user grants consent:
   `POST /api/ai-spirit/consent`
   ```json
   {"learning_enabled": true, "allow_connected_users": true}
   ```
2. Enable:
   `POST /api/ai-spirit/enable`
3. Index existing authored text messages:
   `POST /api/ai-spirit/learn`
   ```json
   {"limit": 50}
   ```
4. A connected user chats:
   `POST /api/ai-spirit/chat`
   ```json
   {"spirit_owner_id": 123, "message": "Hey, how are you?"}
   ```

All requests use the existing session cookie or Bearer token authentication.

## 6. Availability modes

- `offline_only` (default): available only if owner's `last_seen_at` is older
  than five minutes.
- `manual`: owner explicitly sets `manually_available`.
- `always`: available whenever enabled and consent allows it.

Change via `PUT /api/ai-spirit/settings`.

## 7. Privacy / production notes

- Learning queries only `chat_messages.sender_id == owner_id`.
- Vector retrieval always filters by `AiSpiritMemory.owner_id`.
- A visitor must have an accepted USANEX connection.
- The owner must explicitly allow connected users to chat.
- AI messages are stored with `sender_type="ai_spirit"` and returned with
  `ai_label="AI Spirit"`.
- This starter does not automatically learn every new message. Call
  `learn_own_messages()` from a durable background job after new messages
  are committed, or schedule periodic batches. Do not block chat sending on
  Gemini embedding calls.
- Add rate limiting, abuse reporting, retention controls, and moderation
  before public production rollout.
- Do not expose private message histories to the AI Spirit visitor. Only
  the owner's own consented message examples are retrieved.
- Review your deployment's `last_seen_at` update behavior before relying on
  offline-only availability as a hard real-time guarantee.
\nAdditional endpoints: `GET /api/ai-spirit/conversations` and `GET /api/ai-spirit/conversations/{id}/messages`. The learning job refreshes a non-sensitive style summary from the owner's own authored text examples.\n