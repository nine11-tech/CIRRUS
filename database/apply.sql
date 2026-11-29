\set ON_ERROR_STOP on
-- Bootstrap only, on a NEW disposable database. Paths are relative to this file.
-- For separately owned databases, execute each service migration independently.
\ir migrations/students/001_initial.sql
\ir migrations/students/002_mutation_receipts.sql
\ir migrations/attendance/001_initial.sql
