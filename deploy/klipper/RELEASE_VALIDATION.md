# Native Prism beta validation

Record the Prism commit, Klipper commit and Python version, printer model, MCU
connections, LED chain names and lengths, and the animation target for each
run. Use the production configuration for the printer being tested.

## Results so far

- Voron V0, 20 RGB NeoPixels, Klipper `v0.13.0-650-gca8230d50-dirty`.
  The native API changed one pixel and restored all 20 original RGBW values.
- At a 30 FPS target, dry travels averaged 27.6 changed frames per second,
  repeated homing averaged 25.9, and stationary heating averaged 28.2. The
  dry-motion and homing checks showed no new stalls, MCU retransmits, or
  invalid bytes.
- The recorded V0 solid-lighting Benchy completed. Native Prism averaged
  28.2 FPS during homing and 28.1 FPS during heating. The full run recorded
  no new stalls, MCU errors, or Prism faults. An earlier run recorded one
  stall around a virtual-SD resume, without new MCU transport errors.
- Voron 2.4, Klipper `v0.14.0-7-ge6c3e65f`, with three GRBW toolhead pixels
  and 36 GRB chamber pixels. The native API verified the toolhead's dedicated
  white channel and restored all 39 LED values after the idle trial.
- The 2.4's design cube completed. During observed startup, native Prism
  averaged 29.4 FPS during QGL and 29.5 FPS during heating and the observed
  homing moves. All 39 pixels switched to steady white at the handoff. The
  first three minutes included one stall at virtual-SD resume and no new
  MCU retransmits, invalid bytes, or Prism faults.
- The paired V0 run with a sustained printing pulse was canceled before
  printing to retain the solid-white printing profile. Sustained animation
  during extrusion remains outside the verified hardware coverage.
- On the idle Voron 2.4, the native manager passed preflight and installed
  from a fresh checkout at `a8845a7`. Through Moonraker it restarted Klipper
  for install, activated a second committed snapshot, rolled back to
  `a8845a7`, and uninstalled. The pre-install config was restored byte for
  byte. This trial used a host without the standalone Prism service.
- An isolated Moonraker instance on the 2.4 updated a clean checkout
  through the same client-update API used by Mainsail. The native updater
  registered no managed services, so fetching code is independent of
  activating a native snapshot.

## Before the beta

1. On a printer with the standalone Prism service enabled, repeat the
   [managed install lifecycle](README.md) using service takeover. Reboot
   after activation and confirm exactly one writer owns the selected
   chains. Verify uninstall restores the original service state and
   unrelated printer config. Exercise the fetch-only Moonraker entry
   from Mainsail against the actual release checkout.
2. For beta configurations that include an animation during extrusion,
   print the same known-good G-code twice on the V0. Use the recorded solid
   printing scene as the baseline if the conditions match. In the second
   run, use a temporary `printing` pulse for the daylight zone and set
   `animation_fps: 30`.
   Keep material, profile, ambient conditions, and LED layout the same.
   Restore the profile after the run. Watch both jobs from before homing
   through completion, including one matched pause/resume if practical.
3. On the Voron 2.4, repeat the print using a fresh managed installation.
   Record each CAN MCU counter through the end of the job and verify that
   unaffected lighting devices retain their existing controls.
4. Have a tester follow the install and recovery instructions from a fresh
   checkout. Resolve confusing steps before tagging the beta. Publish the
   validated Klipper revisions, printer setups, and known limitations. Keep
   the 30 FPS setting opt-in.

For each paired print, capture the initial and final `print_stall` values,
each MCU's `bytes_retransmit` and `bytes_invalid` counters, native
`prism_led.fault` and `frames_sent`, print duration, and any visible quality
differences. Calculate the frame rate from the change in `frames_sent`
divided by elapsed time while the effect remains in the same state. Klipper
refreshes its status query more slowly than the animation. Counting distinct
colors in query responses underestimates the send rate.

A failed homing/probing operation, new repeatable stalls or transport errors
relative to the baseline, a native output fault, or a failed
install/update/rollback blocks the beta for that setup.
