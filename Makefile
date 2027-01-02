.PHONY: postgresql-restore-check ha-postgresql ha-attendance ha-kafka ha-postgres-live setup preflight heat-template architecture-plan devstack-config lint pins swift-contract \
	network-image-plan swift-container-plan test test-postgresql validate ci ci-fixtures sample-repro kafka-check \
	notifications-check devstack-bootstrap-check devstack-bootstrap storage-kafka-ai-check kafka-reliability-check failure-injection-check k8s-render release-rehearsal gateway-check gateway-tls-check gateway-config \
	checkpoint1 checkpoint1-swift checkpoint1-real checkpoint1-devstack clean up-data up-events up-full down smoke-data \
	smoke-events smoke-full check-kafka-host autoscaling-check keda-live-check burst-check tls-check observability-check \
	web-image-config web-image web-image-release service-images-config service-images publish-service-images \
	release-service-images kafka-cert-check deploy-objects-check release-values-check release-values-pin
setup:
	bash scripts/bootstrap/setup.sh
preflight:
	python3 scripts/checks/preflight.py
heat-template:
	python3 -B scripts/checks/heat_template.py
architecture-plan:
	python3 -B scripts/checks/architecture_plan.py
devstack-config:
	python3 scripts/checks/devstack_config.py
lint:
	python3 -m compileall -q scripts tests
pins:
	python3 -B scripts/checks/pins.py
swift-contract:
	python3 -B scripts/checks/swift_contract.py
network-image-plan:
	python3 -B scripts/checks/network_image_plan.py
swift-container-plan:
	python3 -B scripts/checks/swift_container_plan.py
devstack-bootstrap-check:
	python3 scripts/bootstrap/devstack.py --check
devstack-bootstrap:
	python3 scripts/bootstrap/devstack.py
gateway-config:
	python3 -B scripts/gateway/manifests.py
web-image-config:
	python3 -B scripts/checks/web_image.py --config
service-images-config:
	python3 -B scripts/checks/service_images.py --config
validate: lint pins heat-template architecture-plan swift-contract devstack-config network-image-plan swift-container-plan \
	gateway-config web-image-config service-images-config
	python3 scripts/checks/validate.py
	python3 scripts/checks/contracts.py
	python3 scripts/kafka/events.py
test:
	python3 -m unittest discover -s tests -v
test-postgresql:
	python3 -B scripts/checks/postgresql.py
postgresql-restore-check:
	python3 -B -m scripts.checks.postgresql_restore
ha-postgresql:
	python3 -B scripts/checks/ha_postgresql.py
ha-attendance:
	python3 -B -m scripts.checks.s03_23_attendance_rehearsal
ha-kafka:
	python3 -B scripts/checks/ha_kafka.py
ha-postgres-live:
	python3 -B scripts/checks/ha_postgres_live.py
ci:
	python3 scripts/checks/ci_gate.py
ci-fixtures:
	python3 scripts/checks/ci_fixtures.py
kafka-check:
	python3 scripts/kafka/broker_check.py --start-broker
notifications-check:
	python3 services/notifications/broker_check.py
storage-kafka-ai-check:
	python3 tests/integration/storage_kafka_ai.py
kafka-reliability-check:
	python3 tests/integration/kafka_reliability.py
.PHONY: attendance-recognition-check
attendance-recognition-check:
	CIRRUS_POSTGRES_TESTS=1 python3 -m tests.integration.attendance_recognition_broker
failure-injection-check:
	python3 tests/integration/failure_injection.py
gateway-check:
	python3 scripts/gateway/gateway_check.py
# S03-17: the gateway certificate on the pinned Traefik (default TLSStore, IP-only CA, :80 closed).
gateway-tls-check:
	python3 -B scripts/gateway/gateway_tls_check.py
autoscaling-check:
	python3 -B scripts/checks/recognition_autoscaling.py --schema
keda-live-check:
	bash scripts/kubernetes/keda_live_check.sh
.PHONY: replica-recovery-check replica-recovery-live
replica-recovery-check:
	python3 -B scripts/checks/replica_recovery.py --schema
replica-recovery-live:
	python3 -B scripts/kubernetes/replica_recovery_live.py
burst-check:
	python3 -B scripts/checks/burst_evidence.py
# Run as root (sudo). PYTHON names the interpreter with the Kafka client (e.g. .venv/bin/python);
# -I -S: no PYTHONPATH, user site or .pth files; the launcher checks every file before root runs it.
PYTHON ?= python3
checkpoint1:
	$(PYTHON) -I -S -B tests/integration/checkpoint1_launch.py
checkpoint1-swift:
	$(PYTHON) -I -S -B tests/integration/checkpoint1_launch.py --config tests/integration/checkpoint1.saio.json
checkpoint1-real:
	$(PYTHON) -I -S -B tests/integration/checkpoint1_launch.py --config tests/integration/checkpoint1.saio-real.json
checkpoint1-devstack:
	$(if $(CREDENTIALS),,$(error CREDENTIALS=<delivered credentials folder> is required))
	$(if $(VALIDATOR),,$(error VALIDATOR=<folder holding only validator.json> is required))
	$(PYTHON) -I -S -B tests/integration/checkpoint1_launch.py --config tests/integration/checkpoint1.devstack.json --credentials "$(CREDENTIALS)" --validator "$(VALIDATOR)"
tls-check:
	python3 -B scripts/tls/tls_check.py
k8s-render:
	python3 -B scripts/checks/k8s_render.py --self-test
# S03-24 (#61) deploy kit, all offline with synthetic inputs (docs/operations/checkpoint2-deploy.md).
# kafka-cert-check: kafka-cert.sh's keystore on the pinned broker as the chart runs it. PROBE_IMAGE
# names a local image with confluent-kafka; without it the probe installs it from the hashed lock.
kafka-cert-check:
	python3 -B scripts/tls/kafka_cert_check.py $(if $(PROBE_IMAGE),--probe-image "$(PROBE_IMAGE)")
# deploy-objects-check: deploy_objects.py against the rendered chart and kubeconform; K3S=1 also
# applies to a local pinned k3s (a privileged container).
deploy-objects-check:
	python3 -B scripts/kubernetes/deploy_objects_check.py $(if $(K3S),--k3s)
# release-values-check: VALUES=<filled copy, outside the repo>; without VALUES, the template's self-test.
release-values-check:
	$(if $(VALUES),python3 -B scripts/checks/release_values.py --values "$(VALUES)",python3 -B scripts/checks/release_values.py --self-test)
# release-values-pin: on candidate Y, after the publish pins versions.toml, rewrite the template's
# placeholder images to those pins (scripts/checks/pins.py refuses a placeholder no longer listed).
release-values-pin:
	python3 -B scripts/checks/release_values.py --pin-images
# S03-24: build the teacher-web image (linux/amd64, linux/arm64) with the pinned BuildKit and check it.
# VITE_KEYSTONE_PROJECT_ID=<id> fixes the Keystone project in the image (browser-visible, not a
# secret, never committed). web-image may leave it empty; web-image-release stops without it.
# It reaches the script through the environment, never through the shell command line.
# web-image-release also rebuilds without cache and, when everything passes, writes
# .local/teacher-web/build.json (commit, clean tree, project ID), which the publish step requires.
web-image web-image-release publish-service-images release-service-images: export VITE_KEYSTONE_PROJECT_ID := $(VITE_KEYSTONE_PROJECT_ID)
web-image:
	python3 -B scripts/checks/web_image.py --build
web-image-release:
	$(if $(VITE_KEYSTONE_PROJECT_ID),,$(error VITE_KEYSTONE_PROJECT_ID=<Keystone project ID> is required for a release build))
	python3 -B scripts/checks/web_image.py --build --release --rebuild
# S03: build the five service images (linux/amd64, linux/arm64) with the pinned BuildKit, rebuild
# each without cache and compare the digests, then check every image (scripts/checks/service_images.py).
# ALSO="migrations teacher-web" (either or both, opt-in) adds those images: service-images builds
# the migrations image in the same run and record; release-service-images also runs the teacher-web
# release build (VITE_KEYSTONE_PROJECT_ID required); the publish pushes and pins them with the five.
ALSO_UNKNOWN = $(filter-out migrations teacher-web,$(ALSO))
ALSO_NEEDS_PROJECT = $(if $(VITE_KEYSTONE_PROJECT_ID),,$(error ALSO=teacher-web needs VITE_KEYSTONE_PROJECT_ID=<Keystone project ID>))
ALSO_CHECK = $(if $(ALSO_UNKNOWN),$(error ALSO may name migrations and teacher-web only, not $(ALSO_UNKNOWN)))$(if $(filter teacher-web,$(ALSO)),$(ALSO_NEEDS_PROJECT))
service-images:
	$(ALSO_CHECK)python3 -B scripts/checks/service_images.py --build --rebuild$(if $(filter migrations,$(ALSO)), --also migrations)
# S03 (#61): push the checked archives of `make service-images` to ghcr.io/nine11-tech, read each
# digest back and pin it in infrastructure/versions.toml (scripts/build/publish_service_images.py).
# COMMIT must be the full HEAD of a clean tree. Credentials: CIRRUS_REGISTRY_USER and
# CIRRUS_REGISTRY_PASSWORD in the environment, or docker login. release-service-images checks the
# source first, then builds, checks and publishes: build day in one command.
publish-service-images:
	$(ALSO_CHECK)python3 -B scripts/build/publish_service_images.py --commit "$(COMMIT)"$(foreach image,$(ALSO), --also $(image))
release-service-images:
	$(ALSO_CHECK)python3 -B scripts/build/publish_service_images.py --commit "$(COMMIT)" --check-source
	python3 -B scripts/checks/service_images.py --build --rebuild$(if $(filter migrations,$(ALSO)), --also migrations)
	$(if $(filter teacher-web,$(ALSO)),python3 -B scripts/checks/web_image.py --build --release --rebuild,@true)
	python3 -B scripts/build/publish_service_images.py --commit "$(COMMIT)"$(foreach image,$(ALSO), --also $(image))
observability-check:
	python3 -B -m scripts.observability.rehearsal
release-rehearsal:
	python3 -B scripts/release/rehearse.py
sample-repro:
	bash scripts/build/reproducible-sample.sh
up-data up-events up-full:
	bash scripts/compose/profile.sh up $(@:up-%=%)
down:
	bash scripts/compose/profile.sh down
smoke-data smoke-events smoke-full:
	bash scripts/compose/profile.sh smoke $(@:smoke-%=%)
check-kafka-host:
	bash scripts/compose/profile.sh check-kafka-host
clean:
	find scripts tests -type d -name __pycache__ -exec rm -rf {} +
