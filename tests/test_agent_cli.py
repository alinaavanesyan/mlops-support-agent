import json
import runpy
from pathlib import Path
from uuid import uuid4

import pytest

from nimbusdesk.domain.api import digest


def test_confirmation_snapshot_cannot_silently_change_reviewed_text(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    cli = runpy.run_path("tools/agent.py")
    content = {
        "service_id": "upload",
        "subject": "Проверенный текст",
        "description": "Медленная загрузка",
        "priority": "P2",
    }
    proposal = {
        "proposal_id": str(uuid4()),
        "version": 1,
        "content": content,
        "content_sha256": digest(content),
    }
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps({"proposal": proposal}))
    assert cli["snapshot"](path) == proposal
    proposal["content"]["subject"] = "Другой текст в локальном файле"
    path.write_text(json.dumps({"proposal": proposal}))
    with pytest.raises(ValueError, match="snapshot content was changed"):
        cli["snapshot"](path)
