"""Print one JSON line per installed distribution: name, version, license evidence.

Runs inside the edition-litellm image with `python -I`.
"""

import json
from importlib import metadata

rows = []
for dist in metadata.distributions():
    md = dist.metadata
    classifiers = md.get_all("Classifier") or []
    rows.append({
        "name": md["Name"],
        "version": md["Version"],
        "license_expression": md.get("License-Expression"),
        "license": (md.get("License") or "")[:200],
        "classifiers": [c for c in classifiers if c.startswith("License ::")],
    })
print(json.dumps(sorted(rows, key=lambda r: r["name"].lower())))
