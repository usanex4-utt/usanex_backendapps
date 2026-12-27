# backend/scripts/seed_knowledge.py
"""
One-time import of legacy JSONL knowledge into pgvector.
Run once from the project root:

    python -m backend.scripts.seed_knowledge

Then delete backend/ml/data/*.jsonl and *.json.
"""

import asyncio
import json
from pathlib import Path

from backend.database.database import SessionLocal
from backend.services.rag import RAGAgent

DATA_DIR = Path(__file__).resolve().parents[1] / "ml" / "data"

LEGACY_FILES = [
    "nexa_dataset.jsonl",
    "train.jsonl",
    "usanex_knowledge.jsonl",
]


async def main():
    agent = RAGAgent()

    # We only need the embedder here; skip loader/generator.
    session = SessionLocal()
    try:
        for fname in LEGACY_FILES:
            path = DATA_DIR / fname
            if not path.exists():
                print(f"[seed] skipped (missing): {fname}")
                continue

            qa_pairs: list[str] = []
            with path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    q = str(item.get("question", "")).strip()
                    a = str(item.get("answer", "")).strip()
                    if q and a:
                        qa_pairs.append(f"Q: {q}\nA: {a}")

            if not qa_pairs:
                print(f"[seed] no rows: {fname}")
                continue

            embeddings = await agent.embedder.embed_texts(qa_pairs)

            from backend.services.rag import vector_store

            n = vector_store.add_documents(
                session, qa_pairs, embeddings, source_name=f"legacy/{fname}"
            )
            print(f"[seed] {n} chunks from {fname}")

    finally:
        session.close()


if __name__ == "__main__":
    asyncio.run(main())
