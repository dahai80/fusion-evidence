# Foreign-journal adapters: read journals written by other producers into
# the evidence importer contract. Adapters are strictly read-only; the
# original journal is never modified by fusion-evidence.

import json
import logging
import os

logger = logging.getLogger(__name__)


class ConsolePilotJournal:
    # fusion-console pilot journal (events.jsonl, Go PilotEvent lines:
    # event_id / kind / source / tenant_id / occurred_at / facts). The
    # console already derives event_id (source + kind + stable fact keys,
    # 12-byte hex), so lines are consumed as-is and divergence is detected
    # on the event content via checkpoint.event_hash.

    def __init__(self, path):
        self.path = str(path)

    def lines(self):
        # Yields (line_no, raw_line, record); malformed JSON yields
        # record=None so the importer quarantines it. Blank lines skipped.
        if not os.path.exists(self.path):
            logger.warning("console journal %s does not exist", self.path)
            return
        with open(self.path, "r", encoding="utf-8") as f:
            for i, raw in enumerate(f, start=1):
                if not raw.strip():
                    continue
                try:
                    yield i, raw.rstrip("\n"), json.loads(raw)
                except json.JSONDecodeError:
                    yield i, raw.rstrip("\n"), None
