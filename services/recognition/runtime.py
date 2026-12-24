"""Concrete S02-19 Swift reader and pinned CPU model composition."""

import os
from pathlib import Path

from infrastructure.swift.http_adapter import SwiftObjectAdapter
from services.recognition.baseline import CPUBaseline


def _required(name):
    value = os.environ.get(name)
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be configured")
    return value


def build(*, max_photo_bytes):
    project_id = _required("CIRRUS_SWIFT_PROJECT_ID")
    storage_url = _required("CIRRUS_SWIFT_STORAGE_URL")
    reader = SwiftObjectAdapter.from_credential_file(
        _required("CIRRUS_SWIFT_CREDENTIAL_FILE"),
        container=_required("CIRRUS_SWIFT_CONTAINER"),
        actor="recognition-worker",
        max_photo_bytes=max_photo_bytes,
        storage_url=storage_url,
        project_id=project_id,
        cafile=_required("CIRRUS_SWIFT_CA_FILE"),
        allow_tempauth=os.environ.get("CIRRUS_SAIO_REHEARSAL") == "1",
    )
    model = CPUBaseline(
        Path(_required("CIRRUS_RECOGNITION_MODEL_CACHE")),
        similarity_threshold=float(_required("CIRRUS_RECOGNITION_SIMILARITY_THRESHOLD")),
    )

    def recognize(frame):
        # S02-19 records job completion only. Embeddings and candidate identity
        # never leave this process; later review/finalization remains human-owned.
        result = model.infer(frame)
        if os.environ.get("CIRRUS_RECOGNITION_PERSIST_RESULTS") == "1":
            from services.recognition.worker import RecognitionOutput
            # No enrolled identity backend is configured here. Detect real faces
            # but do not invent identity matches or produce automatic absences.
            detections = [{"detection_id": f"face-{i}", "assessment": "unknown", "candidates": []}
                          for i, _face in enumerate(result.faces)]
            return RecognitionOutput("completed" if result.faces else "incomplete", detections)
        return "completed" if result.faces else "incomplete"

    return reader, recognize
