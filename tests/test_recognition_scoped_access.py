"""Exercise least-privilege reader behavior through the adapter the consumer uses."""
from hashlib import md5
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from infrastructure.swift.errors import ServiceAuthenticationRequired
from infrastructure.swift.http_adapter import SwiftObjectAdapter
from scripts.kafka import events
from services.recognition.worker import PHOTO_TOPIC, RecognitionWorker, process_message
from tests.test_recognition_worker import Broker, Message, photo_event
from tests.test_swift_http_adapter import AUTH, CONTENT, PROJECT, STORAGE, Opener, Response


class RecognitionScopedAccessTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.credential_file = Path(self.temporary.name) / "reader.json"
        credential_fields = ("auth_type", "auth_url", "application_credential_id",
                             "application_credential_secret")
        credential_values = ("v3applicationcredential", AUTH,
                             "synthetic-reader-" + "id", "synthetic-reader-" + "secret")
        self.credential_file.write_text(json.dumps(dict(zip(credential_fields, credential_values))))
        self.credential_file.chmod(0o600)

    @staticmethod
    def token_response():
        return Response(201, {"X-Subject-Token": "synthetic-token"}, json.dumps({
            "token": {"project": {"id": PROJECT},
                      "methods": ["application_credential"],
                      "roles": [{"name": "cirrus-swift-reader"}]},
        }).encode())

    def adapter(self, *responses):
        return SwiftObjectAdapter.from_credential_file(
            self.credential_file, container="cirrus-photos", actor="recognition-worker",
            max_photo_bytes=1024, storage_url=STORAGE, project_id=PROJECT,
            cafile=None, opener=Opener(*responses),
        )

    @staticmethod
    def message():
        event = photo_event()
        event["payload"]["object_ref"] = {
            "container": "cirrus-photos", "object_id": "synthetic-photo",
            "etag": md5(CONTENT, usedforsecurity=False).hexdigest(),
        }
        key, value = events.encode(PHOTO_TOPIC, event)
        return Message(key, value)

    def test_runtime_adapter_403_stops_worker_without_dlq_or_commit(self):
        adapter = self.adapter(self.token_response(), Response(403))
        worker = RecognitionWorker(adapter, lambda _image: "completed", decoder=lambda body: body)
        broker = Broker()
        with self.assertRaises(ServiceAuthenticationRequired):
            process_message(worker, broker, self.message())
        self.assertEqual(broker.published, [])
        self.assertEqual(broker.committed, [])
        self.assertEqual(len(adapter.provider.opener.requests), 2)

    def test_runtime_adapter_retries_transient_transport_before_commit(self):
        etag = md5(CONTENT, usedforsecurity=False).hexdigest()
        adapter = self.adapter(self.token_response(), TimeoutError("synthetic timeout"),
                               Response(200, {"ETag": etag}, CONTENT))
        worker = RecognitionWorker(adapter, lambda _image: "completed", decoder=lambda body: body,
                                   retry_delays=(0.25,))
        broker = Broker()
        with patch("services.recognition.worker.sleep") as pause:
            decision = process_message(worker, broker, self.message())
        self.assertEqual(decision.kind, "completed")
        self.assertEqual(len(adapter.provider.opener.requests), 3)
        pause.assert_called_once_with(0.25)
        self.assertEqual(len(broker.published), 1)
        self.assertEqual(len(broker.committed), 1)

    def test_second_401_after_one_reauthentication_stops_without_publish_or_commit(self):
        adapter = self.adapter(self.token_response(), Response(401),
                               self.token_response(), Response(401))
        worker = RecognitionWorker(adapter, lambda _image: "completed", decoder=lambda body: body)
        broker = Broker()

        with self.assertRaises(ServiceAuthenticationRequired):
            process_message(worker, broker, self.message())

        requests = adapter.provider.opener.requests
        self.assertEqual([request.get_method() for request, _timeout in requests],
                         ["POST", "GET", "POST", "GET"])
        self.assertEqual([request.full_url for request, _timeout in requests],
                         [AUTH + "/auth/tokens", STORAGE + "/cirrus-photos/synthetic-photo",
                          AUTH + "/auth/tokens", STORAGE + "/cirrus-photos/synthetic-photo"])
        self.assertEqual(broker.published, [])
        self.assertEqual(broker.committed, [])


if __name__ == "__main__":
    unittest.main()
