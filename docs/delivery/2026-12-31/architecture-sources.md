# Sources of the architecture diagram of Y

The diagram [latex/architecture.tex](latex/architecture.tex) shows the installed version Y,
commit `ae45818cf5fcca7cc5d3bc69c3498864c1ecdc1c`, on DevStack. The build makes
`CIRRUS-architecture.pdf` and `CIRRUS-architecture.svg`. Each box and arrow comes from a file of Y
or from a posted output:

- **Chart:** `infrastructure/kubernetes/charts/cirrus/` at Y
  ([values.yaml](https://github.com/nine11-tech/CIRRUS/blob/ae45818cf5fcca7cc5d3bc69c3498864c1ecdc1c/infrastructure/kubernetes/charts/cirrus/values.yaml)).
- **Gateway files:** `infrastructure/kubernetes/gateway/` at Y
  ([folder](https://github.com/nine11-tech/CIRRUS/tree/ae45818cf5fcca7cc5d3bc69c3498864c1ecdc1c/infrastructure/kubernetes/gateway)).
- **Outputs:** the comments of #57, #58 and #61 named below.

| Part of the diagram | Source |
| --- | --- |
| Three nodes, 4, 6 and 8 GiB; no application pod on the control node | [single-host-plan.json](https://github.com/nine11-tech/CIRRUS/blob/ae45818cf5fcca7cc5d3bc69c3498864c1ecdc1c/infrastructure/architecture/single-host-plan.json), `pools` in values.yaml, [nodes Ready](https://github.com/nine11-tech/CIRRUS/issues/58#issuecomment-8266503941) |
| k3s v1.35.10 | [versions.toml](https://github.com/nine11-tech/CIRRUS/blob/ae45818cf5fcca7cc5d3bc69c3498864c1ecdc1c/infrastructure/versions.toml), [nodes Ready](https://github.com/nine11-tech/CIRRUS/issues/58#issuecomment-8266503941) |
| The 10 pods and their nodes: web interface, Auth, Students, Attendance, finalizer, Recognition API, Notifications, PostgreSQL and Kafka on the general node, worker on the recognition node | [installation output](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8267816440) |
| Gateway: Traefik 3.7.15, HTTPS 443, TLS 1.3, IP-only certificate; gateway files applied unchanged | [health output](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8268424473) |
| Browser to the gateway (HTTPS) and sign-in through the gateway to Keystone | `ingressroutes.yaml` (`cirrus-identity`, `keystone-transport` with the DevStack CA), [health output](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8268424473) |
| Gateway to the web interface, Auth, Students, Attendance and Recognition API, plain HTTP in the cluster | `ingress.yaml`, `ingressroutes.yaml`, `middlewares.yaml` (`api-transport` has no TLS). **Files of Y only, not checked on the running cluster.** |
| Route for `/api/v1/notifications`, but no HTTP port in Notifications | `ingress.yaml`; `notifications` has no `port` in values.yaml. **Files of Y only, not checked on the running cluster.** |
| Attendance to Students and Recognition API, and Recognition API to Attendance, through the gateway over HTTPS | `gatewayEnv` of `attendance` and `recognition-api` in values.yaml; CA file `CIRRUS_ATTENDANCE_DEPENDENCY_CA_FILE` and `CIRRUS_ATTENDANCE_CA_FILE`; `services/attendance/clients.py` refuses a CA without `https` |
| Token checks by Auth, Students, Attendance and Recognition API, HTTPS with the DevStack CA | `CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE` and `CIRRUS_KEYSTONE_CA_FILE` in values.yaml; `services/auth/keystone.py` accepts only `https`. The sign-in is proven by the [health output](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8268424473); the token checks of each service: **Files of Y only, not checked on the running cluster.** |
| PostgreSQL 18.7, one instance, one login per service, links from Students, Attendance, finalizer, Notifications, Recognition API and worker | `postgres` and the `*_DSN_FILE` entries in values.yaml |
| PostgreSQL: no TLS; encryption at rest not enabled | [#53 check](https://github.com/nine11-tech/CIRRUS/issues/53#issuecomment-8287940994); the report, section 4 |
| Kafka: one broker, TLS listener; links from Attendance, finalizer, Notifications, worker | `templates/kafka.yaml` (`TLS://:9092`), `KAFKA_BOOTSTRAP_SERVERS` and `CIRRUS_KAFKA_CA_FILE` in values.yaml |
| Topics and who writes or reads them; 4 error queues | `services/attendance/README.md`, `services/attendance/finalization_outbox.py`, `services/recognition/worker.py`, `services/notifications/README.md`, [health output](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8268424473) |
| `recognition.completed` has no reader in Y | No consumer in Y; the reader of Attendance is in `dev` only (PR 230, #188) |
| Attendance upload: 1 at a time | `CIRRUS_UPLOAD_CONCURRENCY: "1"` in values.yaml |
| Swift: Attendance writes the photo, the worker reads it, HTTPS with the DevStack CA | `CIRRUS_SWIFT_*` entries of `attendance` and `recognition` in values.yaml; `services/recognition/bindings.py` accepts only `https` |
| Swift access lists set by hand | [#61](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8269897082) |
| KEDA reads the lag of `photo.stored` and scales the worker from 1 to 3 | [recognition-scaledobject.yaml](https://github.com/nine11-tech/CIRRUS/blob/ae45818cf5fcca7cc5d3bc69c3498864c1ecdc1c/infrastructure/kubernetes/autoscaling/recognition-scaledobject.yaml), [ScaledObject READY](https://github.com/nine11-tech/CIRRUS/issues/58#issuecomment-8269992135). Where KEDA itself runs (drawn outside the nodes): **Files of Y only, not checked on the running cluster.** |
| Nova, Neutron, Glance | single-host-plan.json; [cluster output](https://github.com/nine11-tech/CIRRUS/issues/57#issuecomment-8262681379); security group for 443 in the [health output](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8268424473) |

Four points come only from the files of Y and were not checked on the running cluster. They are marked **Files of Y only** in the table:

1. plain HTTP between the gateway and the services;
2. the route for `/api/v1/notifications` without a backend;
3. the token checks of each service (the sign-in itself is proven);
4. where KEDA runs.

The same diagram is the last page of the report, and a simpler version is the backup slide (`latex/figures/architecture-slide.tex`).

Not drawn:

- **Heat:** these sources do not show how the three virtual machines were created.
- **Preparation jobs** (database roles, migrations, Kafka topics): they finish before the services start.
- **Only in `dev`:** the legend lists what is not installed in Y.
