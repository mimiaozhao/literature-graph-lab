from __future__ import annotations
import json, os
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = {"host":"127.0.0.1","port":8765,"providers":{},"download":{"timeout":35,"oa_recovery":True},"expansion":{"backward_depth":3,"forward_depth":1,"max_nodes":300,"max_requests":200,"max_seconds":300,"download_limit":10}}
def load_config(root: Path = ROOT):
    result = json.loads(json.dumps(DEFAULTS))
    path = root / "config.local.json"
    if path.exists():
        custom = json.loads(path.read_text(encoding="utf-8-sig"))
        for key, value in custom.items():
            if isinstance(value,dict) and isinstance(result.get(key),dict):
                result[key].update(value)
            else:
                result[key] = value
    for env,key in [("SEMANTIC_SCHOLAR_API_KEY","semantic_scholar_api_key"),("OPENALEX_API_KEY","openalex_api_key"),("CROSSREF_MAILTO","crossref_mailto")]:
        if os.getenv(env): result["providers"][key] = os.environ[env]
    if os.getenv("SCANSCI_PDF_PROXY"): result["download"]["proxy"] = os.environ["SCANSCI_PDF_PROXY"]
    return result
