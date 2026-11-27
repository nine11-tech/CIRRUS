# Neutron network and Glance image module

This S02-16 module creates a private tenant network, one `/24` subnet, a security
group with default rules removed and only restricted TCP/22 ingress, and a private,
protected Glance image. Authentication comes from a named `clouds.yaml` entry;
Terraform source and variables contain no endpoint or credential.

The operator downloads the dated Ubuntu 24.04 minimal amd64 qcow2 separately and
verifies its signed upstream checksum. Terraform checks the local bytes against the
supplied lowercase SHA-256 before upload. Never commit the image, `clouds.yaml`,
state or plan files.

`make network-image-plan` runs the deterministic fixture plan, including invalid
network, public-SSH and checksum failures. Terraform 1.17.1 generated the committed
multi-platform OpenStack provider 3.4.0 lock and successfully ran `terraform
validate` on the Ubuntu VM. No live plan or apply is claimed here; S02-18 performs
those operations after the real six-service DevStack bootstrap.
