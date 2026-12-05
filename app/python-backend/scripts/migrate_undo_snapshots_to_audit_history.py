"""Migrate any legacy undo_snapshots documents into audit_history and drop undo_snapshots.

Usage:
    python scripts/migrate_undo_snapshots_to_audit_history.py
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from bson import ObjectId
from pymongo import MongoClient

from app.core.config import settings


def _json_default(obj):
    if isinstance(obj, ObjectId):
        return str(obj)
    if isinstance(obj, datetime):
        return obj.isoformat()
    return str(obj)


def migrate_undo_snapshots(*, db=None, backup_dir: Path | None = None) -> dict:
    """Back up MongoDB collections, migrate missing Undo records to audit_history, and drop undo_snapshots."""
    if db is None:
        client = MongoClient(settings.MONGODB_URI, serverSelectionTimeoutMS=5000)
        db = client[settings.MONGODB_DATABASE]

    existing_collections = db.list_collection_names()
    if "undo_snapshots" not in existing_collections:
        return {
            "database": db.name,
            "undo_snapshots_existed": False,
            "migrated": 0,
            "skipped_duplicates": 0,
            "dropped": False,
            "backup_path": None,
        }

    undo_col = db["undo_snapshots"]
    audit_col = db["audit_history"]

    undo_docs = list(undo_col.find({}))
    audit_docs = list(audit_col.find({}))

    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    target_dir = backup_dir or (BACKEND_ROOT / "backups")
    target_dir.mkdir(parents=True, exist_ok=True)
    backup_path = target_dir / f"mongo_undo_backup_{ts}.json"
    backup_path.write_text(
        json.dumps(
            {
                "database": db.name,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "undo_snapshots": undo_docs,
                "audit_history": audit_docs,
            },
            default=_json_default,
            indent=2,
        ),
        encoding="utf-8",
    )

    migrated = 0
    skipped_duplicates = 0

    for doc in undo_docs:
        doc_id = doc.get("_id")
        proposal_id = doc.get("proposal_id")
        already = audit_col.find_one({"_id": doc_id}) if doc_id is not None else None
        if not already and proposal_id:
            already = audit_col.find_one(
                {"record_type": "product_undo", "proposal_id": str(proposal_id)}
            )
        if already:
            skipped_duplicates += 1
            continue

        migrated_doc = dict(doc)
        migrated_doc.setdefault("record_type", "product_undo")
        migrated_doc["migrated_from_undo_snapshots_at"] = datetime.now(timezone.utc)
        audit_col.insert_one(migrated_doc)
        migrated += 1

    # Verify all undo_snapshots records now exist in audit_history before dropping
    for doc in undo_docs:
        doc_id = doc.get("_id")
        proposal_id = doc.get("proposal_id")
        found = audit_col.find_one({"_id": doc_id}) if doc_id is not None else None
        if not found and proposal_id:
            found = audit_col.find_one(
                {"record_type": "product_undo", "proposal_id": str(proposal_id)}
            )
        if not found:
            raise RuntimeError(
                f"Migration verification failed for undo_snapshots record {doc_id}; aborting drop."
            )

    db.drop_collection("undo_snapshots")
    return {
        "database": db.name,
        "undo_snapshots_existed": True,
        "migrated": migrated,
        "skipped_duplicates": skipped_duplicates,
        "dropped": "undo_snapshots" not in db.list_collection_names(),
        "backup_path": str(backup_path),
    }


if __name__ == "__main__":
    summary = migrate_undo_snapshots()
    print(json.dumps(summary, indent=2))
