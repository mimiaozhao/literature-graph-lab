"""One deterministic publication-version ordering across all entry points."""
from datetime import datetime
def stamp(value):
    try:return datetime.fromisoformat(value or '').timestamp()
    except (ValueError,TypeError):return 0
def publication_key(record):
    return (stamp(record.get('created_at')),stamp(record.get('updated_at') or record.get('updated')),record.get('id',''))
