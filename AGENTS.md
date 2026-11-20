# CIRRUS engineering instructions
Work only within this repository. Read the official brief and canonical roadmap before changing scope.
Do not implement backlog items during foundation maintenance. Preserve issue IDs, criteria, dependencies and roles.
Use five services: auth, students, recognition, attendance, notifications. No direct cross-service database writes.
Use REST contracts and versioned Kafka envelopes; never put image bytes or embeddings in events.
Keystone owns identity and authorization; do not introduce a competing identity store.
Each developer tests owned issues independently with synthetic fixtures and local adapters. Integration checkpoints and the final DevStack deployment use one designated powerful PC.
Use portable paths, environment templates, immutable dependency locks and multi-architecture images verified on target CPUs.
Use synthetic fixtures; never commit credentials, student photographs, embeddings, model weights or Terraform state.
Require authorized use, data minimization and human review before attendance finalization.
Run make validate and make test for foundation changes. Add meaningful positive and failure tests for future behavior.
Update ADRs, contracts and runbooks when changing boundaries or provisioning.
Never fabricate implementations, compatibility claims, tests or deployment evidence.
