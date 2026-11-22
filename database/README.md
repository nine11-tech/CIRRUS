# S01-09 — SQL PostgreSQL

- [ERD, tables, intégrité, frontières et décisions en attente](../docs/architecture/postgresql-schema.md).
- [Ordre des migrations et tests locaux isolés](../docs/operations/postgresql.md).
- [Manifeste psql pour une base neuve](apply.sql).

Migrations numérotées et transactionnelles par service. Aucun service de
production, aucune donnée réelle, aucune écriture interservices. Les fixtures
synthétiques sont réservées aux tests ; les détails des validations réellement
exécutées figurent dans le rapport S01-09.
