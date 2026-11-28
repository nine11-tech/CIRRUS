# Least-privilege Swift service access

Service-to-Swift access uses a Keystone application credential created while
scoped to the CIRRUS project, with only the service role it needs. The
OpenStackSDK supports the `v3applicationcredential` auth type and application
credential ID/secret fields; Keystone application credentials can delegate a
subset of the user's project roles. [OpenStackSDK configuration](https://docs.openstack.org/openstacksdk/latest/user/config/configuration.html),
[Keystone application credentials](https://docs.openstack.org/keystone/2026.2/user/application_credentials.html).

Keep the application credential secret in a runtime secret store and inject it
only when the service starts. Do not place the secret, token, password, or raw
HTTP authorization headers in source control, test fixtures, Terraform variables,
logs, or this evidence. The tested service role is `cirrus-swift-reader`: object
GET in its own project is allowed; object writes and cross-project reads are
denied. Swift containers must remain private, and unauthenticated GET must fail.
[Swift container ACL semantics](https://docs.openstack.org/swift/2026.2/overview_acl.html).

## Offline response-trace tests

```sh
python3 -B scripts/checks/least_privilege.py
python3 -m unittest tests.test_least_privilege -v
```

The fixtures contain only synthetic IDs and status metadata. They require a
successful scoped read, deny a write and cross-project read, and reject an
anonymous GET success. The checker rejects password-based profiles, admin roles,
missing secret-store references, raw credential fields, token material, and
incomplete or duplicated response cases. These checks validate the policy
contract, not a live Swift deployment. Record real Keystone/Swift outcomes under
the powerful-host integration task only after a real application credential has
been created and secured.
