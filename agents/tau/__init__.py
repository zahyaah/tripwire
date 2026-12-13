"""The τ²-bench agent under test. It never imports what scores it
(ADR-0004) and never imports `tau2`: it sees the benchmark only through `tripwire.bench.protocol`.
"""
