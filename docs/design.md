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
