# Heat guest topology and lifecycle

`cirrus-cluster.yaml` is a JSON-form Heat template so the offline validator needs
no YAML dependency. It creates only three Nova servers and consumes the image,
network and bootstrap security-group identifiers owned by Terraform.

Run `make heat-template` and `python3 -m unittest tests.test_heat_template -v`.
The fixture supplies every per-host parameter and expects the network ID, three
server IDs and three allocated addresses. No address, image, flavor, network,
security group, keypair or name prefix is hard-coded.

The offline lifecycle sequence is `CREATE`, repeated identical `NOOP`, changed
`UPDATE`, `DELETE`, and repeated absent-stack `NOOP`. This proves deterministic
intent calculation, not live Heat idempotence. S03-20 will exercise the real stack.
