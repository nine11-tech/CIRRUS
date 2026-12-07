"""Configuration regression tests; real middleware execution is separate."""
from pathlib import Path
import unittest

from scripts.checks.encryption_at_rest import EncryptionError, validate_swift_config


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
            ("/etc/swift/keymaster.conf", "/tmp/keymaster.conf"),
        ]:
            with self.subTest(change=new), self.assertRaises(EncryptionError):
                validate_swift_config(self.config.replace(old, new))

    def test_inline_key_and_malformed_configuration_are_rejected(self):
        for content in [self.config.replace("[filter:keymaster]", "[filter:keymaster]\nencryption_root_secret = synthetic"),
                        "", "not ini", self.config + "\n[filter:keymaster]\n"]:
            with self.subTest(), self.assertRaises(EncryptionError):
                validate_swift_config(content)


if __name__ == "__main__":
    unittest.main()
