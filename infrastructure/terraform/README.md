# Terraform infrastructure

`network-image/` contains the S02-16 private Neutron network, restricted bootstrap
SSH group and checksum-gated Glance image module. It uses `filesha256` (lowercase
hexadecimal) and enforces canonical RFC1918 `/24` subnets plus `/24` through `/32`
admin CIDRs. It is schema-validated but has not been applied. Swift container
resources remain a separate S02-02 deliverable.
