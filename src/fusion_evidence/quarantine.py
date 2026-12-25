# Quarantine: malformed or diverging lines are preserved verbatim with a
# reason, never silently dropped. The import cursor never advances past a
# quarantined line; a human resolves and restarts the import.

import json
import logging
import os
import time

from .journal import canonical

logger = logging.getLogger(__name__)


class Quarantine:
    def __init__(self, directory):
        self.directory = str(directory)
        os.makedirs(self.directory, exist_ok=True)

    def quarantine(self, journal_path, line_no, raw_line, reason):
        entry = {
            "journal": os.path.abspath(journal_path),
            "line_no": line_no,
            "reason": reason,
            "raw": raw_line,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        name = f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-line{line_no}.json"
        path = os.path.join(self.directory, name)
        with open(path, "x", encoding="utf-8") as f:
            f.write(canonical(entry) + "\n")
            f.flush()
            os.fsync(f.fileno())
        logger.warning("quarantined journal line %s: %s", line_no, reason)
        return path

    def entries(self):
        for name in sorted(os.listdir(self.directory)):
            if not name.endswith(".json"):
                continue
            with open(os.path.join(self.directory, name), "r", encoding="utf-8") as f:
                for raw in f:
                    if raw.strip():
                        yield json.loads(raw)
