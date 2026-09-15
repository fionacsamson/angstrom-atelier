# Protein import and shared starter collection

This release generalizes the local workspace beyond the three fixed pilot proteins. It retains the React/Vinext/Three.js viewer, measured surface/cavity overlays, private Modal workers, exact-frame exports, and budget ledger.

## User flow

**Add a protein → inspect chains → save → prepare → start live simulation → select a cavity → export.**

Inputs are PDB accessions, UniProt accessions resolving an available AlphaFold model, and PDB/mmCIF uploads. Structure import is free of cloud compute. Preparation and production are separate explicit actions; passing engineering checks unlocks production. Raw sequence-to-structure prediction is not included.

The **Starter collection** contains measured replays for all three pilot proteins. **My proteins** is persistent installation-local data. No imported protein is automatically published or added to the shared collection.

## Data contract

- `POST /api/proteins/inspect`: bounded upload or provider lookup, source checksum, chain list and suitability. Drafts expire after one hour. Native atom/source fields remain on the server.
- `POST /api/targets`: selects a chain from a server-held draft; saves a content-addressed target, original source, normalized preparation source where representable, native coordinate preview, and provenance.
- `GET /api/targets`: combines immutable built-ins and private imported targets, with preparation status.
- `GET /api/targets/{id}/structure`: verified exact static source preview. No fabricated dynamics or cavities.
- `POST /api/targets/{id}/prepare`: reserves budget and dispatches explicit-solvent preparation. Duplicate requests return the existing active/uncertain/pending-review job. An incomplete preparation resumes its saved path, original seed, and schedule in a new explicit segment.
- `POST /api/runs`: accepts an imported target only after its exact preparation passes the diagnostic gates.
- `GET /api/library` and `GET /api/library/{id}/trajectory`: verified bundled replay manifests and exact measured frames, with no compute.
- Existing run status, cancellation, WebSocket, exact-frame and export endpoints remain unchanged.

Each imported target binds a normalized source checksum to an immutable definition. Original deposited coordinates and source text are retained. PDB normalization records its 0.001 Å precision; dynamic frame storage and exports preserve original Float32 bytes. Residue IDs, chains, insertion codes and original mappings remain explicit. Custom protein names cannot confer built-in reference-site annotations.

The local token, origin and host guards cover import, preparation and launch endpoints. Remote lookups accept accessions, never arbitrary URLs; redirects remain on approved structure-provider domains. Parser work is bounded to 4 MB/50,000 atoms, and automatic preparation to 600 residues/10,000 input atoms. Imported structures do not automatically receive the pilot's approvals.

## Preparation and recovery

Custom preparation retains the explicit-v1 protocol and all existing geometry, temperature, volume, completeness, disulfide, and identity checks. Preparation artifacts are downloaded through the authenticated local SDK, verified against the reserved target definition, and checked automatically. Approval is attached to the preparation hash; it does not establish convergence or pocket druggability.

Completed preparations are checked after a local restart. Recovery and duplicate detection are independent of the UI's most-recent-100-run history. One malformed preparation cannot stop other runs from synchronizing. Ambiguous launches retain their reservation and require reconciliation. Active jobs remain visible while browsing other proteins.

## Scope

Automatic water-solvated MD is a supported subset of protein import. A missing structure, unresolved backbone, essential cofactor, membrane system, large assembly, nonstandard force-field requirement, or unsupported author identifier is surfaced as an explicit limitation. Files remain viewable where parsing succeeds. Users must evaluate whether an isolated soluble chain models their biological question.

Hosted accounts and multi-user compute are not part of this local release. Every installation receives the same three public starter samples. Existing budget controls remain active; there is no new unlimited spending authorization.

## Measured verification

The starter fixtures contain 1,200 consecutive measured coordinate arrays and 60 complete fpocket results across three proteins; all were checked against their source runs and exact-frame exports. They are losslessly compressed to approximately 11.6 MB. Fresh-installation imports required no cloud access and took roughly 0.8–1.3 seconds per target on the development Mac. See [starter provenance](starter-library.md).

New contract tests cover private import persistence, source tampering, untrusted definitions/origins, missing-backbone and cofactor gates, author IDs and insertion codes, secondary structure, duplicate preparation, bounded continuation, immutable approval binding, restart recovery, and replay/export byte identity. A real CPU preparation smoke preserves a deliberately renumbered chain B with an insertion code. Paid verification results are recorded separately in [product validation](validation/product-validation.md).
