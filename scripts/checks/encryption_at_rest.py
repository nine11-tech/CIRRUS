"""S03-16 isolated encryption checks; never changes live service configuration."""
import argparse
import base64
import configparser
import hashlib
from importlib.metadata import version
import json
import os


class EncryptionError(ValueError):
    """Safe diagnostic without key material or object contents."""


def validate_swift_config(text):
    config = configparser.ConfigParser(interpolation=None, strict=True)
    try:
        config.read_string(text)
        pipeline = config.get("pipeline:main", "pipeline").split()
        if pipeline[-4:] != ["keymaster", "encryption", "proxy-logging", "proxy-server"]:
            raise EncryptionError("proxy pipeline must end in keymaster encryption proxy-logging proxy-server")
        if pipeline.count("keymaster") != 1 or pipeline.count("encryption") != 1:
            raise EncryptionError("encryption filters must occur exactly once")
        if config.get("filter:keymaster", "use") != "egg:swift#keymaster":
            raise EncryptionError("Swift keymaster middleware is required")
        if config.get("filter:encryption", "use") != "egg:swift#encryption":
            raise EncryptionError("Swift encryption middleware is required")
        if config.getboolean("filter:encryption", "disable_encryption", fallback=False):
            raise EncryptionError("encryption must not be disabled")
        if config.has_option("filter:keymaster", "encryption_root_secret"):
            raise EncryptionError("keep the root secret in a separate protected keymaster file")
        if config.get("filter:keymaster", "keymaster_config_path") != "/etc/swift/keymaster.conf":
            raise EncryptionError("protected keymaster configuration path is required")
    except (configparser.Error, IndexError, ValueError) as error:
        if isinstance(error, EncryptionError):
            raise
        raise EncryptionError("invalid Swift encryption configuration") from None
    return {"pipeline": "validated", "root_key_in_proxy_config": False}


def swift_roundtrip():
    """Use Swift's actual crypto middleware and a disposable WSGI receiver.

    The receiver replaces storage nodes only, not encryption. No Swift network
    listener, account, container, object server or live proxy is used.
    """
    from swift.common.middleware import crypto
    from swift.common.middleware.crypto.keymaster import KeyMaster
    from swift.common.swob import Request, Response

    class Receiver:
        body = None
        headers = None

        def __call__(self, environ, start_response):
            request = Request(environ)
            if request.method == "PUT":
                self.body = request.body
                self.headers = dict(request.headers.items())
                footers = {}
                callback = environ.get("swift.callback.update_footers")
                if callback:
                    callback(footers)
                self.headers.update(footers)
                self.headers["Etag"] = hashlib.md5(self.body, usedforsecurity=False).hexdigest()
                response = Response(status=201, headers={"Etag": self.headers["Etag"]})
            elif request.method == "GET" and self.body is not None:
                response = Response(status=200, body=self.body, headers=self.headers)
            else:
                response = Response(status=404)
            return response(environ, start_response)

    receiver = Receiver()
    ephemeral_material = base64.b64encode(os.urandom(32)).decode("ascii")
    conf = {"encryption_root_secret": ephemeral_material}
    application = KeyMaster(crypto.filter_factory({})(receiver), conf)
    path = "/v1/AUTH_synthetic/fixture-container/fixture-object"
    plaintext = b"CIRRUS disposable synthetic object for encryption verification"
    put = Request.blank(path, method="PUT", body=plaintext).get_response(application)
    if put.status_int != 201 or receiver.body == plaintext or plaintext in receiver.body:
        raise EncryptionError("Swift middleware did not store ciphertext")
    get = Request.blank(path, method="GET").get_response(application)
    if get.status_int != 200 or get.body != plaintext:
        raise EncryptionError("Swift middleware plaintext round trip failed")
    try:
        KeyMaster(crypto.filter_factory({})(Receiver()), {})
    except (ValueError, KeyError):
        missing_key_rejected = True
    else:
        missing_key_rejected = False
    if not missing_key_rejected:
        raise EncryptionError("Swift keymaster accepted missing key configuration")
    return {"middleware": "Swift keymaster + encryption", "swift_version": version("swift"), "ciphertext_at_receiver": True,
            "api_plaintext_matches": True, "missing_key_rejected": True,
            "scope": "isolated middleware with disposable WSGI storage receiver; not a deployed object-server disk"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--swift", action="store_true")
    args = parser.parse_args()
    if not args.swift:
        parser.error("select --swift; no live services are modified")
    try:
        result = swift_roundtrip()
    except ImportError:
        parser.exit(2, "Swift crypto dependencies must be provided by an isolated pinned runtime\n")
    except Exception:
        parser.exit(1, "isolated Swift encryption check failed; inspect locally without exposing keys\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
