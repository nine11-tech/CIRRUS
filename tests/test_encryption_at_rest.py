"""Configuration regression tests; real middleware execution is separate."""
from pathlib import Path
import unittest
import subprocess
from unittest.mock import Mock

from scripts.checks.encryption_at_rest import EncryptionError, validate_swift_config
from scripts.checks.postgres_luks_probe import verify_key_rejection


class SwiftEncryptionConfigTests(unittest.TestCase):
    def setUp(self):
        self.config = (Path(__file__).resolve().parents[1] /
                       "infrastructure/swift/proxy-encryption.conf.example").read_text()

    def test_valid_separate_keymaster_configuration(self):
        self.assertFalse(validate_swift_config(self.config)["root_key_in_proxy_config"])

    def test_disabled_missing_duplicate_and_reordered_filters_are_rejected(self):
        for old, new in [
            ("disable_encryption = false", "disable_encryption = true"),
            ("keymaster encryption proxy-logging", "encryption keymaster proxy-logging"),
            ("keymaster encryption proxy-logging", "keymaster keymaster encryption proxy-logging"),
            ("keymaster encryption proxy-logging", "keymaster proxy-logging"),
            ("egg:swift#encryption", "egg:swift#healthcheck"),
            ("egg:swift#keymaster", "egg:swift#healthcheck"),
            ("/etc/swift/keymaster.conf", "/tmp/keymaster.conf"),
        ]:
            with self.subTest(change=new), self.assertRaises(EncryptionError):
                validate_swift_config(self.config.replace(old, new))

    def test_inline_key_and_malformed_configuration_are_rejected(self):
        for content in [self.config.replace("[filter:keymaster]", "[filter:keymaster]\nencryption_root_secret = synthetic"),
                        "", "not ini", self.config + "\n[filter:keymaster]\n"]:
            with self.subTest(), self.assertRaises(EncryptionError):
                validate_swift_config(content)


class LuksKeyRejectionTests(unittest.TestCase):
    def test_correct_key_success_and_wrong_key_exit_two_are_required(self):
        runner = Mock(side_effect=[subprocess.CompletedProcess([], code) for code in (0, 2)])
        verify_key_rejection(runner, "image", "correct.key", "wrong.key")
        self.assertIn("wrong.key", runner.call_args_list[1].args[0])

    def test_file_errors_plain_image_and_unexpected_success_do_not_pass(self):
        for correct, wrong in ((0, 1), (0, 0), (0, 4), (1, 2), (2, 2)):
            runner = Mock(side_effect=[subprocess.CompletedProcess([], code) for code in (correct, wrong)])
            with self.subTest(correct=correct, wrong=wrong), self.assertRaises(ValueError):
                verify_key_rejection(runner, "image", "correct.key", "wrong.key")


if __name__ == "__main__":
    unittest.main()
