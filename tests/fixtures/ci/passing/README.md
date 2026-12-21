# CI gate fixture: passing

A tiny synthetic project that passes every S01-11 check: locks (pip and a Terraform provider), lint, secrets and tests.
`make ci-fixtures` copies it into a temporary Git repository, runs the gate on it, then
applies each case in [`../cases.json`](../cases.json) to a fresh copy and expects exactly
the named check to fail. Nothing here is imported or run by the main test suite.
