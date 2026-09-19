# Workspace design

The interface follows an Apple-inspired desktop aesthetic: a compact system-font hierarchy, soft silver chrome, blue selection and action controls, and a dark stage for molecular content. Ångström Atelier keeps its own wordmark and scientific identity.

Shared color, spacing, type, and surface rules live in `app/globals.css`. The font stack uses the platform system font, including San Francisco on macOS. Small scientific metadata stays at 12 px or above, and primary controls use 14 px text with visible keyboard focus.

The desktop workspace has a protein library, molecular stage with playback controls, and an independently scrollable site inspector. The tablet and mobile layouts stack the inspector without hiding the simulation launch action, budget, measurements, or export controls. Target and representation selections expose their pressed state. Dialogs contain keyboard focus, close on Escape, and restore focus to the opening control.

The protein uses pale blue-white lighting. Amber marks measured cavity geometry, while a blue label identifies the selected cavity. Decorative glow does not change geometry, frame identities, measurements, or exports.

## Verification — September 14, 2026

- TypeScript checking, all seven frontend contract checks, and the production build passed.
- Inspected the desktop layout at 1440 × 960; tablet at 768 × 1024 and mobile at 390 × 844 had no horizontal document overflow.
- Mobile retained visible launch and export controls; inspected text sizes were at least 12 px.
- Loaded the labeled ubiquitin development trajectory, selected cavity P04 at frame 40 / 20 ps, and successfully exported its design package.
- Confirmed dialog initial focus, backwards tab wrapping, Escape dismissal, and focus restoration.
- This interface validation used stored data and did not launch paid cloud computation.

## Dynamic molecular surface — September 15, 2026

A fourth representation, **Molecular surface**, adds a continuous, shaded protein envelope. **Solid** shows its exterior, **See-through** reveals enclosed measured sites, and **Cutaway** clips the camera-facing portion of the protein envelope. The depth slider controls the cut. Clipping never modifies pocket geometry or design exports.

The display uses a Gaussian atom-density isosurface: each heavy atom contributes `exp(2 - 2*d²/r²)`, truncated at `2.2*r`, with isovalue 1. An isolated atom therefore has its nominal van der Waals radius. A padded 72³ grid and a 60,000-triangle cap bound memory. Normals come from density gradients; three outward density probes supply approximate display shading. This is a visual envelope, **not a solvent-excluded or solvent-accessible surface**. Smoothing and grid resolution affect narrow openings, so neither apparent entrances nor display-mesh volumes are scientific measurements.

Surface calculation runs in a browser worker with reusable buffers and at most one request in flight. Playback requests coalesce to the latest pose with a 20 Hz ceiling. Coordinates may interpolate only between consecutive compatible frames for presentation; the surface timestamp labels this explicitly. Camera rendering continues independently. Pausing or selecting a site regenerates the envelope from the exact stored frame, and different trajectories, segments, future results, and inexact paused results are rejected. The exact/interpolated request identity retains full time precision.

In surface mode, opaque depth-tested fpocket alpha spheres show the measured geometric extent without accumulating translucent interior layers. Other representations retain the lighter glow overlays. Selecting a cavity synchronizes its inspector, surface, and export source. The existing detector and analysis cadence are unchanged.

Validation includes finite vertices and outward normals for an isolated atom, radius and translation checks in Å, stale-result rejection, all three target structures fitting the bounded mesh, and the existing exact-frame/pocket contracts. On the local reference Mac, a saved ubiquitin production trajectory rendered at 116 fps while its surface refreshed at approximately 18 Hz (sampled worker time 19.2 ms). These are local observations, not cross-device performance guarantees. Selecting P439 produced surface and cavity frame 9720 at 4860 ps. No paid simulation was launched for this change.

## Candidate gallery and cavity walls — September 18, 2026

The workspace opens available starter/saved motion automatically. Selecting a measured site shows saved candidate results for the same run, segment, topology and tracked pocket, preferring exact-frame results. Related observations explicitly show their own source time. Clicking a preview reloads its immutable source frame; **Resume protein motion** returns to the preceding exploration. Candidate docking is never presented as an MD simulation of a bound complex.

The side gallery renders actual stored candidate coordinates. One shared offscreen WebGL renderer copies images into ordinary card canvases; visible cards redraw on resize, and a hovered/focused card rotates its view at up to 20 fps. The original Å coordinates are never normalized in place. Failed filters and missed-site results remain visible.

**Studio** combines the existing pale molecular palette with a continuous shaded envelope. Cavity displays now use surface-wall patches and contour lines instead of filled alpha-sphere bulbs or glow sprites. An independent worker constructs the protein envelope from the exact analyzed frame. A spatially indexed alpha-sphere union mask selects nearby wall vertices, with a 1.4 Å presentation falloff. Contours interpolate the mask at 0.5 across triangle interiors. The wall patches remain fixed between analyzed frames, with their source timestamp shown, while the surrounding protein display can interpolate. These patches and contours are approximate display geometry; they do not change measured radii, volumes or exports.

Selecting a site defaults to **Solid**. Previewing a binder or ligand enables **Focused cutaway**, a camera-facing cylindrical aperture ending at the measured pocket center. Hiding the candidate returns to Solid; the surface controls still allow a manual choice. Its radius is bounded to 3.5–9 Å using the measured volume. This is an explicit viewing cut, not evidence of an accessible entrance. The same clipping applies to the wall mesh and contour. Solid, see-through, and global depth cutaway controls remain available. Surface-wall clicks and accessible site labels both select the measured site.

Validation covers identity matching (including distinguishing the full-file checksum from the scientific topology hash), contour interpolation, sphere radii/overlap/negative coordinates, safe filtered job discovery, type checking and production build. Browser checks use saved public-target results; no new paid calculation is required for this interface change.

The September 18 surface renderer uses a bounded 96³ field and 100,000-triangle cap, with gentler density shading to keep close cavity views smooth. These supersede the earlier 72³/60,000 display settings.\n
Dense conformations automatically retry at a coarser grid (down to 40³) within that same triangle budget. Both the moving envelope and measured-wall worker use this fallback. Regression checks decode the bundled MD frames 380 and 399 for all three starter proteins and verify finite, bounded meshes.\n

## Seamless cavity highlights and motion — September 18, 2026

The current renderer supersedes the separate fixed wall patches above. Cavity tint is now a continuous per-fragment blend on the protein's own surface triangles, using the same normals and lighting. The 1.8 Å mask falloff removes the cropped triangle edges, offset shells, and contour seams while preserving the pale blue / amber palette. Ribbon and stick modes use that same envelope with a softly fading patch mask.

Between detector samples, each alpha-sphere center and site label follows the weighted displacement of up to four nearby lining atoms. The attachments are cached per measurement and are rebuilt at the next analysis frame. This is display-only motion tracking, not newly measured cavity geometry or a new pocket-volume estimate. Mesh, tint, and labels are published together for the same display timestamp; stale results from another measurement, selection, run, or segment are rejected. Selecting a site still restores its exact measured conformation for inspection, candidate display, and export. A successful empty analysis clears the highlights.
