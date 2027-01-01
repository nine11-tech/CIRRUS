# Integration checkpoint 2: release objects and values (January 3, 2027)

This is the order for the release inputs of [#61](https://github.com/nine11-tech/CIRRUS/issues/61):
the Kafka certificate, the Keystone service map, every Secret and ConfigMap in namespace `cirrus`,
and the release values. It stops after `helm install` and the gateway objects. The acceptance
run after it is in the [S04-18 runbook (#158)](https://github.com/nine11-tech/CIRRUS/pull/158),
not repeated here. The host and node fixes the cluster needs first are in
[k3s-bootstrap.md](k3s-bootstrap.md#host-and-node-fixes-found-on-the-s03-devstack).

Every step runs on the designated integration PC, from a clean clone of the deployed commit.
Keep every input in one private folder outside the clone, for example `$PRIVATE`
(`mkdir -m 700`). Nothing in it is ever committed or copied to a client. The tools are tested
offline with synthetic inputs only (see "What is proved"). None of them has run against the real
cluster or real values yet.

## Inputs and who gives them

| Input | From | Used in |
| --- | --- | --- |
| The CIRRUS project ID: every service's project, and the Keystone service project of all four (Auth, Students, Attendance, Recognition API) too, one CIRRUS project in DevStack (decision on #209, to confirm by @khalidfaqir) | @khalidfaqir, privately | step 2 (`ids.json`), step 4 (values) |
| Keystone user IDs of the Attendance and Recognition service users | @khalidfaqir, privately | step 2 |
| Keystone user IDs of the Swift upload and read users (the owners of those two application credentials) | @khalidfaqir, privately | step 3 (Swift ACLs) |
| Application credentials (validation, Swift uploader and reader, Recognition service user) | @khalidfaqir, privately | step 3 |
| Swift project, storage URL, container; DevStack CA bundle | @khalidfaqir, privately | steps 3 and 4 |
| Floating IP (#57), and the gateway certificate from it (#200) | @khalidfaqir; certificate by @oubellaismail | steps 3 and 4 |
| Image digests (#208 publish, teacher-web, migrations), pinned in candidate Y | @oubellaismail | step 4 |
| Photo retention | @nine11-tech | step 4 |

The similarity threshold is decided: `0.5`, set in the template by @nine11-tech's decision on #61.
It is uncalibrated and only sets which candidate similarities Recognition reports. It never
determines attendance: the teacher enters P/A. Seven `cirrus-*` GHCR packages are public, so no
image pull Secret is needed: the five services plus `cirrus-migrations` and `cirrus-teacher-web`
(decision 2 on #61). They hold the project images only, with no credentials or private data in
any layer.

## The deployed commit

The images are built from candidate X, a commit on the temporary branch
`integration/s03-checkpoint-2027-01-03` that includes the reviewed heads of #153 and #179.
Candidate Y is X plus the pin change and docs only, confirmed by @nine11-tech on #61 (decision
4). The only files Y may change are the three the pin step writes, `infrastructure/versions.toml`,
`infrastructure/kubernetes/fixtures/values-fixture.yaml` (the render fixture) and
`infrastructure/kubernetes/values-release.example.yaml`, plus evidence and runbook documentation
(`.md`, `.json` or `.jsonl` files under `docs/evidence/`, with no dot file or `..` in the path,
and `docs/operations/*.md`). Every file Y adds or changes must be a regular file: no symlink and
no executable bit. The pin change is what two tools write, and nothing
else: the publish of #208 pins the digests built from X in `infrastructure/versions.toml`
(target, current, status "candidate", placeholder removed) and in the render fixture; then
`make release-values-pin` rewrites the image lines of
`infrastructure/kubernetes/values-release.example.yaml` to those same pins. Without that second
step `make pins` fails on Y: the template would still name placeholders that versions.toml no
longer lists.

Release images come only from GHCR: `make pins`, and step 4's check through
`k8s_render.py --release`, refuse any pinned `cirrus-*` image that is not exactly
`ghcr.io/nine11-tech/cirrus-<name>[:tag]@sha256:<64 hex>`
([scripts/checks/release_registry.py](../../scripts/checks/release_registry.py)). So a Y pinned
from the publish dry run's local registry fails. Never set `CIRRUS_LOCAL_RELEASE_REGISTRY`, the
dry run's opt-in ([infrastructure/kubernetes/README.md](../../infrastructure/kubernetes/README.md#why-it-is-built-this-way)),
while you build or check X or Y. `make pins` prints a `NOTE:` line whenever it is set. On a tree
without this check, confirm by hand that every pinned `cirrus-*` image in
`infrastructure/versions.toml` and in the filled values starts with `ghcr.io/nine11-tech/`.

Before committing Y, run `make pins` in its clone. Once Y is committed, and before any image is
deployed from it, review the X-to-Y diff. The check refuses Y unless it descends from X and
changes only those files, and it lists every other file Y changes:

```bash
git diff --stat <X> <Y>
python3 -B scripts/checks/release_values.py --y-diff <X> <Y>
```

Any file it refuses is reviewed, and an unrelated source change sends Y back. The values check
of Y is step 4, `make release-values-check VALUES="$PRIVATE/values-release.yaml"` on the filled
private copy. Run on the committed template (`make release-values-check` without `VALUES`) it
only runs the self-test: the template keeps its `PENDING(...)` inputs, so it is never itself
the release values. The chart, the runner checkout (the "clean clone of the deployed commit"
below) and the provenance `commitSha` all use Y. Until Y exists the image digests stay
placeholders, and step 4 cannot pass.

## 1. Kafka CA and broker keystore

```bash
mkdir -m 700 "$PRIVATE/kafka-ca" "$PRIVATE/kafka-out"
sh scripts/tls/kafka-cert.sh ca "$PRIVATE/kafka-ca"
CIRRUS_CERT_DAYS=14 sh scripts/tls/kafka-cert.sh issue "$PRIVATE/kafka-ca" "$PRIVATE/kafka-out"
```

`kafka-out/keystore.pem` becomes the Secret `cirrus-kafka-tls` and `kafka-out/ca.pem` the
ConfigMap `cirrus-kafka-ca`. `kafka-ca/ca.key` stays where it is: it is never copied into the
input folder. Issue it on January 2 or 3 with `CIRRUS_CERT_DAYS=14` (the script's default is 7,
at most 30): issued on January 2, a 7-day certificate ends on January 9, inside the run window.
The CA lasts 30 days. Issue the gateway pair (`gateway-cert.sh`, #200) with
`CIRRUS_CERT_DAYS=14` too: its default is also 7. Step 3 refuses any certificate, these two or a
CA, that ends before the end of the run window.
[scripts/tls/README.md](../../scripts/tls/README.md#the-kafka-broker-certificate-kafka-certsh)
explains the names and the CA's name constraints.

## 2. Module scopes and service map

Write `$PRIVATE/ids.json` from @khalidfaqir's IDs (the format is in
[service_scopes.py](../../scripts/kubernetes/service_scopes.py)), then:

```bash
mkdir -m 700 "$PRIVATE/scopes"
python3 -B scripts/kubernetes/service_scopes.py "$PRIVATE/ids.json" "$PRIVATE/scopes" \
    --students-project <CIRRUS project ID>
```

It writes `module-scopes.json` and `service-identities.json`, with Attendance holding
`students.roster.read` and `recognition.read` and Recognition holding `attendance.read`, and
reads both back with the services' own parsers.

## 3. Every Secret and ConfigMap

List what the release needs. The list comes from the chart's `values.yaml` and the gateway
manifests, not from a list kept by hand:

```bash
python3 -B scripts/kubernetes/deploy_objects.py --list
```

Fill `$PRIVATE/input/secret/<name>/<key>` and `$PRIVATE/input/configmap/<name>/<key>` with one
file per key, mode 0600, folders mode 0700. The DSNs (`dsn`) are one line each for the login
`databaseRoles.logins` gives that Secret, on `cirrus-postgres`, database `cirrus`, with a
16–128 character password of letters, digits, `_` and `-` (for example `openssl rand -hex 24`).
Write the PostgreSQL superuser `password` with `printf '%s'` (no newline). Copy in the step 1
and 2 files and the gateway pair (`tls.crt`, `tls.key`) from `gateway-cert.sh`. Then check
it, which creates nothing and prints no value. `--valid-until` is the end of the run window in
UTC: every certificate in the folder must still be valid then. The end is
`2027-01-09T23:59:59Z`, confirmed by @nine11-tech on #61 (decision 5,
[comment](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8130821510)): it covers
the January 3 checkpoint and the second run in #158. Certificates issued on January 2 for 14
days end on January 16, after it.

```bash
python3 -B scripts/kubernetes/deploy_objects.py "$PRIVATE/input" --gateway-ip <floating IP> \
    --valid-until 2027-01-09T23:59:59Z
```

When it passes, create the namespace if needed and apply, with the same floating IP: `--apply`
checks the folder again before it creates anything, and refuses to run without `--gateway-ip`,
so the gateway pair it applies is the one verified for that address.

```bash
kubectl --context <context> create namespace cirrus
python3 -B scripts/kubernetes/deploy_objects.py "$PRIVATE/input" --gateway-ip <floating IP> \
    --apply --context <context> --valid-until 2027-01-09T23:59:59Z
```

Keystone runs on DevStack, outside the cluster, so the gateway reaches it through an
ExternalName Service that the deployer creates (the
[gateway README](../../infrastructure/kubernetes/gateway/README.md#what-the-other-pieces-must-provide)).
The host must be a name in Keystone's certificate, the one `cirrus-keystone-ca` verifies:

```bash
kubectl --context <context> -n cirrus create service externalname cirrus-keystone \
    --external-name <Keystone host> --tcp=443:443
```

KEDA comes before the TriggerAuthentication: `TriggerAuthentication` is a KEDA resource, and the
API server refuses it until KEDA's CRDs are installed. Install the pinned KEDA (`kubernetes.keda`
in `infrastructure/versions.toml`: the release manifest checked by its SHA-256, its three images
rewritten to the digests under `images.keda*`, as
[keda_live_check.sh](../../scripts/kubernetes/keda_live_check.sh) does), wait until its
Deployments in the `keda` namespace are Available, then:

```bash
kubectl --context <context> apply -n cirrus \
    -f infrastructure/kubernetes/autoscaling/recognition-kafka-triggerauthentication.yaml
```

KEDA has not yet been installed on the real k3s
([S03-13 evidence](../evidence/sprint-3/S03-13.md)); this step is its first install there.

The recognition model claim is filled as the chart README describes ("The recognition model").

### Swift container ACLs on `cirrus-photos`

Attendance writes each photo with the uploader credential, and the Recognition worker reads it
with the reader credential. DevStack's Swift has `operator_roles = admin,member`, so the roles
`cirrus-swift-uploader` and `cirrus-swift-reader` give no access by themselves. They reach the
container only through its ACLs (the Identities table in
[checkpoint1.md](checkpoint1.md#identities)). A new container has both ACLs empty, and the first
upload then gets `403` on `PUT`. That happened in the January 1 run of candidate Y, where the
ACLs were then set by hand and @nine11-tech accepted it as a deviation
([#61](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8269769303),
[fix](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8269897082),
[decision 3](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8280219312)).

Set them on `cirrus-photos` only, with no other container, user or role changed. The entries use
the S02-02 form (`infrastructure/terraform/swift-containers/variables.tf`): compact Keystone IDs,
never names, and never a `.r:` or `.rlistings` entry.

| Header | Value |
| --- | --- |
| `X-Container-Write` | `<project>:<upload user>` |
| `X-Container-Read` | `<project>:<upload user>,<project>:<read user>` |

`<project>` is the CIRRUS project ID. `<upload user>` and `<read user>` are the IDs of the users
that own the uploader and reader application credentials from step 3. The read ACL names the
upload user too, because the uploader reads each write back with `HEAD`. A Swift write ACL also
allows `DELETE`, as checkpoint1.md notes.

Only a Swift account owner (`admin` or `member` on the CIRRUS project) can set ACLs. If the cloud
admin has no role there, it gets `member` for this step only, and loses it as soon as the check
passes. The change is audited like every other Keystone change of the run: a `PLANNED` entry for
`swift.container.set_acl` before the role is added, and a `SUCCESS` (or failure) entry after it
is removed, in the same audit log as the January 1 fix. The token goes in a header file in
`$PRIVATE`, never on a command line, and is revoked before the file is removed. No ID is posted:

```bash
# P, UP and RD: the project, upload user and read user IDs, read from $PRIVATE (inputs table)
# S: the Swift storage URL from the inputs table (.../v1/AUTH_<project>); CA: the DevStack CA bundle
# K: the Keystone v3 URL (ends in /v3)
# audit: write the PLANNED entry for swift.container.set_acl now
openstack role add --user <cloud admin> --project "$P" member
H="$PRIVATE/swift-owner.hdr"; (umask 077; printf 'X-Auth-Token: %s\n' \
    "$(openstack --os-project-id "$P" token issue -f value -c id)" > "$H")
curl -sS --cacert "$CA" -o /dev/null -w 'POST %{http_code}\n' -X POST -H @"$H" \
    -H "X-Container-Write: $P:$UP" -H "X-Container-Read: $P:$UP,$P:$RD" "$S/cirrus-photos"
curl -sS --cacert "$CA" -I -H @"$H" "$S/cirrus-photos" | grep -i '^x-container-\(read\|write\):' \
    | sed "s/$P/<project>/g; s/$UP/<upload user>/g; s/$RD/<read user>/g"
curl -sS --cacert "$CA" -o /dev/null -w 'anonymous GET %{http_code}\n' "$S/cirrus-photos"
# Revoke the owner token: it authenticates itself and names itself as the subject
(umask 077; sed 's/^X-Auth-Token:/X-Subject-Token:/' "$H" > "$H.subject")
curl -sS --cacert "$CA" -o /dev/null -w 'token revoke %{http_code}\n' -X DELETE -H @"$H" \
    -H @"$H.subject" "$K/auth/tokens"
rm -f -- "$H" "$H.subject"
openstack role remove --user <cloud admin> --project "$P" member
openstack role assignment list --user <cloud admin> --project "$P" -f value | wc -l
# audit: write the SUCCESS entry for swift.container.set_acl now (or the failure, with the output)
```

Expected: `POST 204`; the `HEAD` shows exactly the two headers of the table, with the IDs masked;
`anonymous GET 401` (or `403`); `token revoke 204`; and `0` role assignments at the end. Anything
else stops the deployment: remove the temporary role, and post the output with the IDs masked. A
failed revoke alone is not a stop: the token then expires at its normal time, and the output says
so.

## 4. Release values

```bash
cp infrastructure/kubernetes/values-release.example.yaml "$PRIVATE/values-release.yaml"
# replace every PENDING(...) and placeholder image
make release-values-check VALUES="$PRIVATE/values-release.yaml"
```

The check names every input that is still pending and fails. `gateway.floatingIp` is one of
them: the chart (#205) builds every service-to-service URL from it, so no URL is filled in by
hand. With nothing pending, it refuses values the services would refuse at start:
- the Swift project of Attendance and of Recognition must be the CIRRUS project, exactly 32
  lowercase hex characters (the Swift adapter's own check; a Keystone project ID is that form,
  never a UUID with dashes);
- Students' and the Recognition API's project must be Attendance's: Students refuses
  Attendance's roster token for another project, and Attendance refuses the Recognition API's;
- each of the four `CIRRUS_KEYSTONE_SERVICE_PROJECT_ID` values must be the CIRRUS project too, 32
  lowercase hex (decision on #209: one CIRRUS project for every service, to confirm by
  @khalidfaqir; the rule relaxes if DevStack has a separate service project);
- each service must run its own image (the Students image for Auth is refused);
- each Swift storage URL must be `.../v1/AUTH_<that project>`;
- Recognition's Swift values must equal Attendance's;
- the finalizer image must equal the attendance image.

Then it renders the chart with the file and applies `k8s_render.py --release`, so each image
must be a published digest pinned in `infrastructure/versions.toml`. Run it from the clone of
candidate Y.

## 5. Install

As the chart README says: no `--wait`, no `--atomic`, a long timeout.

```bash
helm --kube-context <context> install cirrus infrastructure/kubernetes/charts/cirrus \
    --namespace cirrus -f "$PRIVATE/values-release.yaml" --timeout 20m
```

### The gateway objects

The chart doesn't render the gateway: `services.*.ingress` is `enabled: false`, so
`helm install` creates no route, TLS store or middleware. Apply the five files of
[`infrastructure/kubernetes/gateway/`](../../infrastructure/kubernetes/gateway/README.md)
unchanged, from the same clone, right after the install. Step 3 already created what they use:
the Secret `cirrus-gateway-tls`, the ConfigMap `cirrus-keystone-ca` and the ExternalName
`cirrus-keystone`. The four files in `cirrus` come first. The `HelmChartConfig` in `kube-system`
comes last, because it restarts Traefik once. This step was missing for candidate Y: the same
files were applied by hand on December 31 and recorded as a deviation
([#58](https://github.com/nine11-tech/CIRRUS/issues/58#issuecomment-8267962866),
[output](https://github.com/nine11-tech/CIRRUS/issues/58#issuecomment-8268081753)).

```bash
K="kubectl --context <context>"; G=infrastructure/kubernetes/gateway
make gateway-config
$K apply --dry-run=server -f $G/middlewares.yaml -f $G/tlsstore.yaml -f $G/ingressroutes.yaml \
    -f $G/ingress.yaml -f $G/traefik-config.yaml
$K -n kube-system get deploy traefik -o jsonpath='{.spec.template.spec.containers[0].image}{"\n"}'
$K apply -f $G/middlewares.yaml && $K apply -f $G/tlsstore.yaml && $K apply -f $G/ingressroutes.yaml \
    && $K apply -f $G/ingress.yaml && $K apply -f $G/traefik-config.yaml
$K -n kube-system rollout status deploy/traefik --timeout=300s
$K -n kube-system get deploy traefik -o jsonpath='{.spec.template.spec.containers[0].image}{"\n"}'
$K -n kube-system get svc traefik -o jsonpath='{range .spec.ports[*]}{.name}:{.port} {end}{"\n"}'
$K -n cirrus get tlsstores,serverstransports,middlewares,ingressroutes,ingress
$K -n kube-system logs deploy/traefik --since=3m | grep -iE 'level=error|"level":"error"|ERR '
```

Expected:
- `make gateway-config` and the server dry run pass.
- The same Traefik image before and after.
- The Service has only `websecure:443`.
- 1 TLSStore, 2 ServersTransports, 2 Middlewares, 3 IngressRoutes and 2 Ingresses.
- No error line from Traefik. A line about `cirrus-keystone`, or about a missing Secret or
  ConfigMap, is a stop.

Then, from the runner, with the gateway CA:
- TLS verifies with the CA and the floating IP (`openssl s_client -CAfile … -verify_ip …
  -verify_return_error` gives `Verify return code: 0 (ok)`).
- `/` gives 200, `/api/v1/recognition/healthz` and an unknown path give 404, and an empty
  `POST` to `/identity/v3/auth/tokens` gives Keystone's own 400 (not 500, 502 or 503).
- Plain HTTP on port 80 has no listener.

**Known gap:** the chart's Services don't carry the `api-transport` annotation
(`traefik.ingress.kubernetes.io/service.serverstransport`, an open S03-11 item). So the API
routes use Traefik's default backend timeouts, not the 5 s dial and 30 s response timeouts.
Don't annotate the Helm-owned Services by hand: the live objects would then differ from the
release.

**Rollback:** `kubectl delete -f` the five files in reverse order. Deleting the `HelmChartConfig`
restores the default k3s Traefik.

Before the acceptance run, restart the broker once and check that the topics survive. The chart
sets `KAFKA_LOG_DIRS` to `/var/lib/kafka/kraft`, on the broker's claim
([#210](https://github.com/nine11-tech/CIRRUS/pull/210), on dev). Before #210, Kafka wrote its
logs to a container-scoped volume and lost every topic at each restart (found by the #58
rehearsal). This step proves the deployed commit keeps them.

The lists hold only the partition folders and `meta.properties`. The checkpoint files are left
out: Kafka rewrites them at shutdown and start, so they are no evidence either way.

```bash
LIST='cd /var/lib/kafka/kraft && for f in *; do if [ -d "$f" ] || [ "$f" = meta.properties ]; then echo "$f"; fi; done'
kubectl --context <context> -n cirrus exec cirrus-kafka-0 -- sh -c "$LIST" > "$PRIVATE/kafka-before.txt"
kubectl --context <context> -n cirrus delete pod cirrus-kafka-0
kubectl --context <context> -n cirrus wait --for=condition=Ready pod/cirrus-kafka-0 --timeout=10m
kubectl --context <context> -n cirrus exec cirrus-kafka-0 -- sh -c "$LIST" > "$PRIVATE/kafka-after.txt"
diff "$PRIVATE/kafka-before.txt" "$PRIVATE/kafka-after.txt" && echo "topics survived the restart"
```

Both lists must hold `meta.properties` and one folder per topic partition of the catalogue, and
the diff must be empty. If not, stop: the run does not start.

The client path (decisions 1 and 3 on #61): there is no client VM. The existing runner is the
browser, roster-import and burst client, and HTTPS 443 to the gateway is allowed only from the
runner's exact observed `/32` for the run window. If the runner cannot reach the gateway
floating IP, the run stays blocked; the rule is never widened. For the pod-to-floating-IP path,
@khalidfaqir adds exactly one TCP 443 source rule for the `/32` observed from the approved
general-pool pod, then at once runs the CA- and IP-verified HTTPS probe. If the probe fails the
rule is removed, and no broader pod or subnet access is kept.

Then follow [#158](https://github.com/nine11-tech/CIRRUS/pull/158) for the acceptance run. If
the deployed commit, the pod-to-floating-IP path, the gateway certificate, the teacher login or
the roster is not ready at 19:30, the run does not start (the checklist on #61).

## 6. After the run

Once the evidence is attached to #61, delete the private folder: it holds the Kafka CA key, the
broker and gateway keys, every DSN and application credential, and the filled values copy.

```bash
rm -rf -- "$PRIVATE"
```

## What is proved

Offline, with synthetic inputs and the pinned images:

- `make kafka-cert-check`: the pinned Kafka broker starts with the chart's own rendered settings
  and the `kafka-cert.sh` keystore. A librdkafka client trusting `ca.pem` connects by each of the
  three names. A client trusting a rogue CA is rejected, a name outside the certificate is
  rejected and plaintext is refused. An impostor that serves a rogue CA's certificate for the
  same names is rejected. The names equal the rendered chart's client addresses.
- `make deploy-objects-check`: the objects equal what the rendered chart mounts. The dry run is
  valid for kubeconform against the core schemas of the pinned k3s and holds no value. With
  `K3S=1`, `--apply` creates and then updates every object on a local, empty, pinned k3s, the
  stored values equal the inputs, and no kubectl argv holds a value.
- `make release-values-check`: the template refuses every pending input. Filled with
  synthetic values, it passes the release render. With a CIRRUS image moved to
  `localhost/nine11-tech` it fails, and it passes only with the dry run's opt-in.
- `make test`: every validation rule of `deploy_objects.py` and `service_scopes.py` has a
  failing case (tests/test_deploy_objects.py). The service map is read by the Students,
  Attendance and Recognition validators themselves.

The Swift ACL step has no offline test. On January 1 the ACLs were set by hand with the same
headers and checks, from the operator's own script, not from this text
([#61](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8269897082)).

Not proved: the real cluster, the real IDs and credentials, the published digests, the floating
IP and its certificate, the retention, the public GHCR packages and the uncalibrated threshold.
