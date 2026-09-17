# Local and cloud setup

## Local workspace

Use macOS or Linux with Node 22.13+ and Python 3.13. Run `npm run atelier` from this checkout. On the first start it creates `.venv` and installs `requirements-local.lock.txt` plus `package-lock.json` dependencies. Stop both processes with Ctrl-C.

If your default `python3` is a different release, create the environment explicitly first:

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements-local.lock.txt
npm ci
npm run atelier
```

`ANGSTROM_PYTHON` selects an existing environment. `ANGSTROM_DATA_DIR` relocates the local SQLite ledger and artifacts; its default is `.atelier/` in the project. `NEXT_PUBLIC_API_URL` can change the browser's API base during development. Ports are fixed to 5173 and 8765 in the standard launcher; other origins require an intentional API CORS configuration change.

The session endpoint issues a local token. Mutating API calls require `X-Atelier-Token`, and the WebSocket requires the same token in its subprotocol header. The API checks loopback origins and hosts. No token is bundled into the JavaScript or committed. Do not expose this local development server on a public interface.

## Modal account and deployment

```sh
.venv/bin/python -m modal setup
.venv/bin/python -m backend.cli setup
```

In [Modal Usage & Billing](https://modal.com/settings), add a payment method if required, open **Usage limit**, and set the workspace's billing-cycle limit to **no more than $50**. Verify the saved value. The local confirmation command records this fact; it does not configure Modal remotely. For this pilot, the new account permits $42.50 initial total usage, so an explicit **$40 total-usage cap** and **$20 cash-spend guard** were saved. The $30 included credits are separate from the cash-spend limit. This is a stricter external guard than the originally authorized maximum.

Check the current [Modal resource rates](https://modal.com/pricing). Set a conservative combined ceiling covering one L4, its 2 CPU cores/8 GiB, the independent 2-core/4-GiB analysis worker, startup and idle overhead. The pilot's initial planning ceiling is $1.25/hour; reassess it if the rates or resource definitions change.

```sh
.venv/bin/python -m backend.cli budget --confirm-workspace-cap 40 --hourly-rate 1.25
.venv/bin/python -m backend.cli deploy
```

Deployment builds the checksum-pinned scientific images and creates private functions, two Volumes, and a Queue. No public HTTP endpoint is created. Workers have a maximum of one container each and scale to zero. The local SDK downloads checksummed artifacts; the laptop needs no inbound network connection. Modal credentials remain in its authenticated SDK profile.

## Preparation and detector calibration

```sh
.venv/bin/python -m backend.cli prepare 1UBQ
.venv/bin/python -m backend.cli prepare 3DMV
.venv/bin/python -m backend.cli prepare 1M47
```

Each command prints a durable run ID and a local `preparation.json` path. A preparation that reaches its deadline remains explicitly incomplete. Continue its original run with `continue-preparation RUN_ID`; this adds a recorded budget reservation and resumes the saved schedule. Do not rerun `prepare` as a substitute for recovery.

Run `review-preparation PATH_TO_PREPARATION_JSON` for each completed preparation. The command verifies checksums, protocol completion, finite diagnostics, final temperature, volume drift, complete residue count, bond geometry and required disulfides. It records either a rejection or approval tied to the preparation hash. Inspect the saved diagnostics and repaired regions as part of scientific review; these engineering checks do not establish thermodynamic convergence.

```sh
.venv/bin/python -m backend.cli review-preparation .atelier/preparations/1UBQ/HASH/preparation.json
.venv/bin/python -m backend.cli calibrate 3DMX 1PY2
```

Replace the example path with the command's actual output. Calibration removes the known organic ligand and measures fpocket's overlap with its reference location. A miss is recorded as a detector limitation. The report never treats coverage as affinity evidence.

## Run and inspect

After approval, **Start fresh MD** becomes available for that target in the interface. Or run a bounded job from the CLI:

```sh
.venv/bin/python -m backend.cli run 1UBQ --seed 42 --duration-ns 5 --wall-seconds 1800
.venv/bin/python -m backend.cli campaign --initial-only
.venv/bin/python -m backend.cli campaign --max-ns 50
.venv/bin/python -m backend.cli report --output .atelier/reports/feasibility-report.md
```

The campaign persists its original nine replica identities. Repeating the campaign command resumes that schedule. It stops for budget exhaustion, an unresolved run, or the invocation limit. The generated report excludes the historical development fixture, exposes incomplete replicas and uses null values for unmeasured metrics. A fresh preparation's first production frame starts at 0 ps; simulated time excludes equilibration.

For the paired reporting benchmark, run the same prepared target/seed and duration with `run --calibration --profile baseline`, then `run --calibration --profile streaming`. Compare measured wall time and throughput; instrumentation time alone is not the paired benchmark. Run small pilot calibration jobs before reserving the full campaign.

## Budget and recovery

The cumulative local ledger reserves integer microdollars transactionally **before** a cloud dispatch. Compute commitments cannot exceed $40; preparation and calibration have a $5 sublimit. The other $5 services allowance and $5 margin are held outside compute. Provider billing and local commitments differ: when authoritative all-resource cost is unavailable, the full reservation stays committed rather than inventing a refund.

Do not delete or switch `.atelier/` to restart the allowance. Back it up with the private cloud Volumes. The billing-cycle cap is a second guard; it does not reset the cumulative pilot allowance.

Every remote invocation keeps its original deadline. Continuation reserves a new explicit segment and preserves trajectory identity. The UI never interpolates across segment boundaries. Reconnection reconciles committed Volume manifests even when Queue notifications were lost. CPU analysis uses durable frame ordering. Pausing playback affects only the viewer.

For an uncertain launch or a disconnected CLI, use `recover RUN_ID`. Inspect the saved status before starting another job. `analyze-run RUN_ID --wall-seconds 120` reserves a separate bounded CPU allowance to finish pending 10 ps samples after the original GPU deadline. The campaign uses this catch-up path before advancing; these auxiliary jobs are excluded from replica counts. **Stop simulation** requests graceful cancellation; a forced cancellation is available after the grace interval. Forced cancellation can recover only the last committed checkpoint. A checkpoint older than already committed frames is rejected for same-trajectory continuation, preventing overlapping physical time from being silently appended.

## Exact-frame exports

An export ZIP contains `protein.pdb`, `coordinates.f32`, `frame.json`, `topology.json`, `pocket.json`, `residue-mapping.csv`, `provenance.json`, and `design-brief.md`. The PDB uses its standard three-decimal formatting; the Float32 file preserves the stored coordinates byte-for-byte. Residue identities include chain and insertion code. Pocket geometry belongs to the selected analyzed frame, with detector settings and repaired-region flags.

The default brief requests small-molecule/fragment exploration. Protein-binder intent is available for accessible surface sites. This site-only package contains no generated candidates. The separate **Binder design** workflow produces candidate packages with docked poses or predicted protein structures while preserving the original source ZIP. [Set up both design workers and read their limits](binder-design.md).

## Full bounded campaign and final report

To run the approved nine-replica schedule and all permitted extensions in one local process:

```sh
.venv/bin/python scripts/run-pilot.py --publish-report
```

This uses the existing `.atelier` budget ledger and approved preparations. It may run for many hours. Each GPU invocation still has a 30-minute maximum; the coordinator starts explicit continuations and stops at the cumulative allowance, unresolved work, or its invocation limit. Keep the Mac and network available for the local coordinator. On macOS, prefix the command with `caffeinate -i` to prevent idle sleep while it runs. Ctrl-C requests graceful cleanup through the CLI.

Progress snapshots are written to `.atelier/reports/campaign.md` and `.json` after each segment and analysis catch-up. Detailed logs are under `.atelier/logs/`. On exit, the runner writes `docs/validation/campaign-report.md` and `.json`, explicitly marking complete, stopped, interrupted, or failed execution. A budget-limited partial allocation is not labeled as all replicas reaching 50 ns.

The optional `--publish-report` flag commits only those two generated reports and pushes them to `fionacsamson/angstrom-atelier` on `main`. It refuses publication if the branch, repository destination, starting commit, or report ownership changed while the campaign ran. Unrelated staged work is preserved. Omit the flag to retain the measured report locally. The current [campaign snapshot](validation/campaign-report.md) and [engineering feasibility report](feasibility-report.md) serve different purposes: execution progress and interpreted calibration evidence.

## Imported proteins and starter replays

The **Add a protein** dialog accepts PDB IDs, UniProt/AlphaFold accessions, and PDB/mmCIF uploads. Select one chain and review its preparation notes. Eligible imports expose **Prepare for simulation**. Completed preparations are automatically subjected to the same protocol checks used by the pilot CLI; **Start live simulation** appears after approval. A deadline-limited preparation exposes **Continue preparation**, preserving its prior seed and equilibration schedule. This does not automatically start production.

Fresh imports, drafts and previews are stored privately below `.atelier/targets/` and in SQLite. Gemmi 0.7.5 handles mmCIF. The launcher updates pinned Python dependencies when the lockfile changes. Do not commit imported structures or copy a local API onto a public host.

Every installation includes the three measured starter replays. Choose a pilot target and **Explore starter** to play the exact archived MD without Modal. The legacy heuristic recording remains separate in settings. [Supported structures and release behavior](product-release.md).
