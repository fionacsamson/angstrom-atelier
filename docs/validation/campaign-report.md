# Pilot campaign execution

The campaign CLI exited with an error. This is a partial report; completion is not claimed.

Outcome: **failed**. CLI exit code: 2.

# Ångström Atelier feasibility report

Generated 2026-09-11T03:27:09.848820+00:00

Fresh production recorded: **5.000 ns**, with **1/9** initial 5 ns replicas complete.

Production cohort: campaign.json run IDs.

Historical implicit-solvent fixture playback is excluded from all experimental results.

Startup median: 29.097 s. Throughput median: 440.325 ns/day.

Compute commitment: $3.0625 of $40; calibration commitment: $2.3542 of $5.

| Target | Run | Status | ns | Analyzed frames | Tracked sites |
| --- | --- | --- | ---: | ---: | ---: |
| 1UBQ | c99fd857-c1f4-43e3-945b-56b585beb276 | needs_attention | 0.000 | 0 | 0 |
| 1UBQ | 9910647f-9f6c-400b-9f66-e95da4a34499 | completed | 5.000 | 417 | 385 |
| 1UBQ | 86ec92f4-d5d4-4a23-9863-5229e698b592 | cancelled | 0.071 | 8 | 11 |
| 1M47 | e466c52c-5cd9-4240-a708-ae5cff87e245 | pending_review | 0.000 | 0 | 0 |
| 1UBQ | c14df761-60a5-431b-ac6b-1c5cba8e973a | completed | 0.500 | 51 | 57 |
| 1UBQ | 0f34799a-8f7a-4331-8cdb-f24cfa9ec7ec | completed | 0.500 | 1 | 3 |
| 1UBQ | 26f8ce1a-162a-4e1e-8d08-ed3dd9beff0a | completed | 0.100 | 11 | 20 |
| 1UBQ | ce1b093a-1083-446d-8d53-f42692e822c3 | completed | 0.000 | 0 | 0 |
| 3DMV | 4716e224-ab97-4537-b1b1-b70443bb5677 | pending_review | 0.000 | 0 | 0 |
| 1UBQ | 0ba8f2e0-205e-47ba-b28d-82a621e5bf01 | completed | 0.100 | 0 | 0 |
| 1UBQ | 7b9ed408-339a-43ea-82fb-3fff8f27978d | completed | 0.100 | 11 | 20 |
| 1PY2 | 2f36009c-aa9f-4f9b-be1c-32476ca7662a | pending_review | 0.000 | 0 | 0 |
| 3DMX | 334c8598-001e-4233-9a63-28b46259d830 | pending_review | 0.000 | 0 | 0 |
| 1UBQ | 10eca7eb-693a-445b-835c-386617094ae1 | pending_review | 0.000 | 0 | 0 |

These historical calibration analysis jobs were charged to the production ledger. Audit records are retained unchanged; new catch-up allocations inherit their parent's ledger phase. Identifiers: ce1b093a-1083-446d-8d53-f42692e822c3.

## Measured cavity observations

Counts describe sampled cavity geometry. Detailed per-site measurements and reference overlap are retained in the accompanying JSON.

| Target | Seed | Coordinate frames | Analysis: successful / failed / pending | Persistent pocket observations | Preparation-sensitive observations |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1UBQ | 42 | 10001 | 417 / 0 / 84 | 1204 | 0 |

## Unresolved measurements

- Not measured; requires browser benchmark on a documented reference laptop.
- Worker-process first-use/reuse is recorded where available; physical CUDA cold/warm state remains unmeasured.
- Paired MD-only versus reporting benchmark, verified cost/ns, and structural/pocket interpretation remain pending unless separately recorded.
- Infrastructure success and pocket-discovery success require separate assessments. No opening observed is an informative result.

Ledger commitments are conservative reservations, not authoritative Modal billing. Capture overhead is not the paired baseline experiment.
