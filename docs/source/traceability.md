# Requirements and evidence
Source authority: requirements.docx and extracted requirements.txt. The official 81-issue CIRRUS_Roadmap.html is mirrored in repository roadmap.html and backlog.json.

| Requirement | Planned evidence |
| --- | --- |
| Teacher photo upload, roster comparison, reviewed P/A export | S01-02, S03 flow, S04-07 |
| Authenticated CSV export scoped to the trusted session module | S01-02 BR-08; export authorization scenarios and tests; S01-08 API contract, real Keystone enforcement remains future work |
| Reject malformed recognition results before P/A finalization | S01-02 negative cases: duplicate detection IDs, invalid/missing outcome or assessment, invalid detection structure and unchanged state |
| Five services, REST, web | S01-08 contracts, S03 implementation |
| Keystone, Nova, Neutron, Glance, Swift, Heat | S01-05, S02-17, S02-18, S04-10, S04-18 |
| PostgreSQL only for structured data, object references | S03 database and S04-05 restore |
| Swift ACL, encryption, retention | S04-04 audit, S04-10 |
| Kafka decoupling and load absorption | S03 pipeline, S04-03 disruptions |
| Hugging Face recognition model | S01-04 feasibility, S04-09 benchmark |
| Docker/Kubernetes, elasticity, HA | S03-13, S03-19 through S03-24, S04-02; single-host HA limits explicit |
| IAM, secrets, TLS/at-rest protection, biometric privacy | S01-03, S03-16, S03-17, S03-22, S04-04, S04-08 |
| Logs, metrics, traces, alerts | S03 observability, S04 evidence |
| CI/CD build/test/deploy | Foundation CI now; S04-01 release/deploy later |
| Terraform object containers and actual AI prompt appendix | S02-02, S04-14 |
| Cost/resources, IaaS/PaaS/SaaS rationale | S04-06 |
| Technical report, architecture diagram, usage guide | S04-10, S04-11, [S04-16 teacher guide](../guides/enseignant.md), S04-17 |
| PowerPoint, 10-minute video, live functional tests | S04-12, [S04-13 demo script](../demo/ten-minute-script.md), S04-19, S04-15, S04-18 |
| Five-person group names supplied to course coordinator | R1-reported submission and professor acknowledgment in [S01-15](../sprints/S01-15-registration-and-calendar.md#registration-evidence) |

All application/cloud evidence is NOT RUN at initialization. The specification requires retaining actual AI prompts
used for deployment and Terraform Swift container creation. Record verbatim prompts and reviewed outputs in the report;
no deployment or Terraform execution prompt is claimed by this initialization.

S01-02 now has a [V1 attendance specification](../domain/attendance-rules.md),
[Given/When/Then scenarios](../../tests/acceptance/S01-02-attendance.feature) and
[local synthetic acceptance checks](../../tests/test_attendance_acceptance.py).
These compare a reviewed export with a fixed expected CSV, require authentication
and export permission on the trusted session module, and reject unreviewed final
export. Synthetic contexts, forged caller assertions, cross-module access and
missing/insufficient/revoked access are exercised in the export tests. Negative
recognition cases cover duplicate detection IDs and invalid/missing/type-incorrect
outcomes and assessments, without silently converting them to attendance decisions.
The original 16 scenarios and 23 test methods are preserved; additional cases are
mapped to executable tests in the feature file. Fixtures and the golden CSV remain
unchanged. These provide local specification evidence only; R1/R4 approval,
real service integration and deployment evidence remain pending.
