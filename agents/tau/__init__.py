"""The τ²-bench agent under test (SPEC-tau-adapter.md). Like `inbox_triage`, it never imports
`tripwire.assertions` or `tripwire.judge` (ADR-0004), and it never imports `tau2`: it sees the
benchmark only through `tripwire.bench.protocol`."""
