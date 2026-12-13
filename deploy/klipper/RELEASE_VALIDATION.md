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
- On the V0 Benchy print, heating averaged 28.2 FPS and Prism entered the
  solid printing scene at the print-start handoff. The first three minutes of
  extrusion showed no new stalls, MCU retransmits, invalid bytes, or lighting
  faults. A later log check found one stall around a virtual-SD resume at the
  same file position, with no new MCU transport errors. The solid printing
  scene did not exercise sustained animation load.

## Before the beta

1. On a fresh test checkout, follow the [managed install guide](README.md).
   Exercise preflight, install, a restart and a host reboot. Verify that
   Klipper starts and exactly one writer owns the selected chains. Update to
   another commit, roll back, and uninstall. Confirm that the original
   standalone service state and unrelated printer configuration survive.
   Record the result of using Mainsail to fetch code separately from staging
   the managed native snapshot.
2. Print the same known-good G-code twice on the V0. Use the original solid
   printing scene for the baseline. In the second run, use a temporary
   `printing` pulse for the daylight zone and set `animation_fps: 30`.
   Keep material, profile, ambient conditions, and LED layout the same.
   Restore the profile after the run. Watch both jobs from before homing
   through completion, including one matched pause/resume if practical.
3. Repeat on a second setup, such as the Voron 2.4 with RGBW or multiple
   chains. Exercise its normal homing and QGL or bed meshing with the Prism
   wrapper configured. If that setup uses CAN, record the transport counters
   for each CAN-connected MCU. Verify that unaffected lighting devices retain
   their existing controls.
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
