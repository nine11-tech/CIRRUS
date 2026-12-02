# Single-host DevStack bootstrap specification

S01-13 defines an offline-testable configuration bundle; it does not claim a successful clean
installation. The real designated-host deployment and service evidence belong to S02-17.

The bundle pins DevStack and Heat to full commits from `stable/2026.1` in
`infrastructure/devstack/revisions.env`. The template explicitly enables Keystone, Nova, Neutron,
Glance and Swift. The pinned Heat plugin enables Heat API, CFN API and engine services. Swift uses one
replica because this is a resource-constrained single-host teaching cloud.

First validate the committed secret-free template and immutable revisions:

```sh
python3 scripts/checks/devstack_config.py
```

The validator intentionally checks `infrastructure/devstack/local.conf.example`; it does not read or
validate a populated local file. After that check passes, prepare the ignored local configuration:

```sh
cp infrastructure/devstack/local.conf.example local.conf
# Edit only the ignored local.conf and replace both REPLACE_WITH_* values.
```

Clone DevStack, check out the exact `DEVSTACK_REVISION`, and place the populated ignored `local.conf`
in that checkout before running `stack.sh`. Verify the revision with `git rev-parse HEAD`; a branch
name alone is not reproducible. The Heat plugin line already carries its immutable commit.

The template validator intentionally works without OpenStack, network access or secrets. It mirrors
the pinned DevStack rules: `disable_service` records a persistent explicit disable, so a later
`enable_service` cannot restore it; `disable_all_services` clears the enabled set without adding
explicit disables; and Heat services are applied later when plugin settings are sourced after
`localrc`. Its tests remove or disable required services and settings to prove that incomplete
configurations fail. A passing offline validator means the committed specification is complete, not
that a populated local configuration is safe or that DevStack was installed.

The validator reads the template as bytes and accepts only printable ASCII plus LF line breaks.
It rejects CR, tabs, control characters, and Unicode separators rather than allowing Python's
Unicode-aware line splitting or whitespace rules to differ from DevStack's `awk`/Bash behavior.
Blank lines and comments (optionally preceded by ASCII spaces) are supported. The specification
then accepts only the syntax used by the committed template: one exact `[[local|localrc]]` section
at column 0, uppercase `NAME=value` assignments with a
single-token literal value or plain `$NAME`
references, service commands with lowercase service names, `disable_all_services`, and the pinned
Heat plugin command. It rejects service-list assignments, negated/comma-separated/expanded service
tokens, shell control operators, command/brace expansion, `eval`, `unset`, exports and other shell
forms. Those forms can escape the offline model and silently remove a required service; do not add
new shell syntax without extending the model and its negative tests first.
