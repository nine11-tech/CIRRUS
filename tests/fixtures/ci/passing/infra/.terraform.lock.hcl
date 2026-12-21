# Fixture lock. The zh: values are the registry's published SHA-256 checksums of the
# provider 3.4.0 zips (linux/darwin, amd64/arm64), fetched 2026-11-25. h1: hashes are not
# included because they are computed from the unpacked zips by terraform init.
provider "registry.terraform.io/terraform-provider-openstack/openstack" {
  version     = "3.4.0"
  constraints = "3.4.0"
  hashes = [
    "zh:11b3c88e24197a29b13cf5ab41771944bd16707b561645323e8cbb4f1da00b7b",
    "zh:7b68bf81891a0445c543629d4d160226a6f2d5e8e5ee4baf21e0221412437d17",
    "zh:8f117b8b17280598a92c6202b183a77168fe573397cfb597b9c2028da281846d",
    "zh:c012cbda058aa7b76b718074fd73829ecd4009ad98e3dafe496e5f26099625c0",
  ]
}
