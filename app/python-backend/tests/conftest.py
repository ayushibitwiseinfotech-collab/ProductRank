import os

# Prevent PyMongo from attempting SRV DNS lookups against Atlas in offline/sandbox environments
os.environ["MONGODB_URI"] = "mongodb://127.0.0.1:27017/test_db"

try:
    from app.core.config import settings
    if "mongodb+srv" in str(getattr(settings, "MONGODB_URI", "")):
        settings.MONGODB_URI = "mongodb://127.0.0.1:27017/test_db"
except Exception:
    pass

