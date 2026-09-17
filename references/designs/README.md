# Public-target design validation examples

These compact outputs come from real cloud jobs on the bundled public starter trajectories. `manifest.json` records source frame identities, hashes, options, timings and file mappings. They are reproducibility examples, not prevalidated binders or clinical candidates.

- **T4 lysozyme L99A:** frame 380, cavity P2, 190 ps. Twelve screened fragments returned 31 retained Vina poses. The representative toluene SDF contains its three retained poses. Six screened molecules came from the seed library and six from bounded BRICS enumeration. Docking scores are empirical screening values, not experimental affinities.
- **IL-2:** frame 380, cavity P42, 190 ps. BoltzGen produced one 60-residue trial. It **failed computational filters**, missed the selected site by 16.28 Å, and produced six clashes against the exact original conformation. Its binder, aligned predicted complex, sequence and metrics are retained as a negative validation example. It is not a validated IL-2 binder.

Both source frames are present in `references/library`. The full immutable exact-frame and candidate ZIP packages remain in the local workspace. See `docs/binder-design.md` and `docs/validation/design-validation.md` for methods and audits. Dependency and source-structure notices in `third_party/README.md` continue to apply.
