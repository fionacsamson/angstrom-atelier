# Local API and artifact contracts

The service binds to loopback on port 8765. Obtain a session token from `GET /api/session`; supply it in `X-Atelier-Token` for all other API routes except health. Browser origins are restricted to the local interface. WebSocket connections send subprotocols `["atelier", token]`; the server selects `atelier`. This keeps credentials out of URLs and connection logs. The legacy `token` query parameter remains supported for local clients; header-based authentication is preferred.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/health` | Account, deployment, budget and preparation readiness |
| GET | `/api/targets` | Vetted target panel |
| GET | `/api/budget` | Cumulative pilot ledger |
| GET / POST | `/api/runs` | List runs or reserve and create one |
| GET | `/api/runs/{runId}` | Durable run status |
| GET | `/api/runs/{runId}/trajectory?after=-1&limit=400` | Topology and a bounded frame page |
| GET | `/api/runs/{runId}/frames/{seq}` | Retrieve an exact stored frame |
| POST | `/api/runs/{runId}/cancel` | Graceful stop, or `?force=true` for forced cancellation |
| GET | `/api/fixtures/1UBQ` | Import and return the explicitly labeled development fixture |
| POST | `/api/runs/{runId}/exports` | Create an exact-frame design package |
| GET | `/api/exports/{exportId}/download` | Download the ZIP |
| WebSocket | `/api/runs/{runId}/events?after=-1` | Coordinate batches and analysis/status updates |

Run creation accepts `targetId`, `seed`, `durationNs`, `wallSeconds`, and `phase`. The service supplies immutable run/segment IDs, preparation approval, rate ceiling, reservation and deadline. The ordinary UI requests 5 ns within a 30-minute invocation. A reservation or preparation rejection does not launch a worker.

Export creation accepts `frameSeq`, optional integer `pocketId`, and `modality` (`small-molecule`, `fragment`, or `protein-binder`). The stored frame, rather than any interpolated display position, supplies every exported coordinate. The response identifies a local download endpoint; exports remain in the ignored artifact directory.

## Stream framing

The server first sends a JSON `topology` event containing `runId` and the trajectory topology. For each frame it sends a JSON `frame` header followed immediately by a binary message. The header contains `frame`, `atomCount`, `encoding: float32-le`, and `byteLength`. Binary coordinates are atom-major `(atomCount, 3)` little-endian Float32 values in **angstroms**.

Each frame carries `runId`, `segmentId`, `seq`, `frameId`, `timePs`, topology/preparation identities and alignment metadata. Topology atom order is immutable. Residue IDs are `chain:resId:insertionCode`; an empty insertion code is retained. The API checks payload length, finiteness, atom order and topology identity before recording or exporting frames.

JSON `analysis` events can arrive later. They identify the exact frame, contain measured pocket alpha spheres/radii, lining residues, volume, detector settings, timestamp and tracking events. Missing analysis, detector failure and a successful zero-pocket observation are distinct states. JSON `status` and `heartbeat` events can interleave with frame pairs.

On reconnect, `after` is the latest received frame sequence. Duplicate/out-of-order batches are reconciled by stored sequence identity; analysis events can update older cached frames. The viewer holds at most 600 frames and retrieves earlier pages for replay. It visibly buffers when fresh frames run out. It only interpolates consecutive physical frames from the same run and segment.

## Durable cloud artifacts

Private `angstrom-runs` stores immutable topology/chunk/checkpoint files and a mutable run status pointer. Private `angstrom-analysis` stores per-frame results and ordered tracking state. The Queue announces committed artifacts; reconciliation also scans Volumes so lost notifications do not lose data. Local SQLite reservations and artifact checksums are authoritative for dispatch and downloaded results. See [the scientific worker contract](scientific-engine.md) for exact paths and restart semantics.
