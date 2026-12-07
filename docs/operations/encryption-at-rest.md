# S03-16: independent encryption-at-rest checks

These probes use disposable synthetic data and ephemeral keys. They do not
enable encryption on the deployed cloud. S03-22 (#59) owns activation on the powerful
PC; existing volumes must not be reformatted by these checks.

## Swift

Review `infrastructure/swift/proxy-encryption.conf.example` as a configuration
fragment, not a complete replacement proxy configuration. The pipeline ends in
`keymaster encryption proxy-logging proxy-server`. Keep root keys in a separate
`/etc/swift/keymaster.conf`, owned by the Swift service account, mode 0600,
under `[keymaster]`. Generate at least 32 random bytes and base64-encode them
using the deployment secret-management workflow. Never put keys in Git, shell
history, evidence or logs. Back up keys separately from encrypted objects.
Do not replace a key and discard the previous key: old objects still need it.
Rotation must retain prior key IDs and secrets until all affected data is
re-encrypted or expired and the recovery policy permits removal.
Do not rely on an HTTP error to detect a wrong root key: Ismail observed Swift
2.37.4 returning HTTP 200 with corrupted bytes when reading through a different
root key. Verify plaintext integrity and retain recoverable prior key material.

With the existing isolated Swift runtime, run:

```sh
python scripts/checks/encryption_at_rest.py --swift
python3 -m unittest tests.test_encryption_at_rest -v
```

The runtime must supply the actual Swift crypto dependencies. The probe uses
real keymaster/encryption middleware but a disposable WSGI storage receiver.
It proves ciphertext reaches that receiver, plaintext is recovered through the
middleware and missing key configuration fails. It does not prove production
object-server disks, every proxy replica or historical objects are encrypted.
Object names, sizes and some metadata remain visible. Encryption does not
replace ACLs, TLS, retention or authenticated access.

## PostgreSQL volume

The explicit root-only probe creates its own 192 MiB image, random key, mapper,
filesystem and private PostgreSQL socket. It accepts no existing block-device
argument. Supply reviewed `postgres`, `initdb`, `pg_ctl` and matching `psql`
binaries together in one directory, and an unprivileged Linux account:

```sh
sudo python3 scripts/checks/postgres_luks_probe.py \
  --postgres-bin /path/to/reviewed/postgresql/bin --account test-account
```

It initializes a disposable database, inserts synthetic text, checkpoints,
closes the encrypted filesystem, checks the closed backing image for that text,
verifies the correct key succeeds (exit 0) and a second existing random key is
cryptographically rejected (exit 2), then reopens and queries the persisted row.
File-open errors or a non-LUKS image cannot satisfy this check. Cleanup stops
only its own PostgreSQL process, unmounts only its own directory and closes only
its generated mapper. If cleanup fails, retain the directory and investigate;
never recursively delete a still-mounted filesystem.

The test deliberately uses a fast PBKDF for disposable random keys. This is not
a production passphrase-hardening recommendation. Mounted LUKS is transparent
to privileged processes: it protects offline storage, not a compromised host.
Production database storage, WAL, backups and key recovery all require review.
An isolated test with another PostgreSQL release does not qualify the pinned
application database version.

## Sources

- [Swift encryption architecture and key management](https://docs.openstack.org/swift/2026.1/overview_encryption.html)
- [PostgreSQL encryption options](https://www.postgresql.org/docs/current/encryption-options.html)

Deployment acceptance requires separate live evidence; never infer it from the
configuration unit tests alone.
