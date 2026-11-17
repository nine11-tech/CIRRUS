# Requirements and evidence
Source authority: requirements.docx and extracted requirements.txt; roadmap.html preserves the supplied plan verbatim.

| Requirement | Planned evidence |
| --- | --- |
| Teacher photo upload, roster comparison, reviewed P/A export | S01-02, S03 flow, S04-07 |
| Five services, REST, web | S01-08 contracts, S03 implementation |
| Keystone, Nova, Neutron, Glance, Swift, Heat | S01-05, S02 local cloud, S04-10 |
| PostgreSQL only for structured data, object references | S03 database and S04-05 restore |
| Swift ACL, encryption, retention | S04-04 audit, S04-10 |
| Kafka decoupling and load absorption | S03 pipeline, S04-03 disruptions |
| Hugging Face recognition model | S01-04 feasibility, S04-09 benchmark |
| Docker/Kubernetes, elasticity, HA | S04-01, S04-02; single-node HA limits explicit |
| IAM, secrets, TLS/at-rest protection, biometric privacy | S01-03, S04-04, S04-08 |
| Logs, metrics, traces, alerts | S03 observability, S04 evidence |
| CI/CD build/test/deploy | Foundation CI now; S04-01 release/deploy later |
| Terraform object containers and actual AI prompt appendix | S02-02, S04-14 |
| Cost/resources, IaaS/PaaS/SaaS rationale | S04-06 |
| Technical report, architecture diagram, usage guide | S04-10, S04-11 |
| PowerPoint, 10-minute video, live functional tests | S04-12, S04-13, S04-15 |
| Five-person group names supplied to course coordinator | Team administrative action pending |

All application/cloud evidence is NOT RUN at initialization. The specification requires retaining actual AI prompts
used for deployment and Terraform Swift container creation. Record verbatim prompts and reviewed outputs in the report;
no deployment or Terraform execution prompt is claimed by this initialization.
