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
