---
title: "Standard operating procedure: e-beam lithography with easyEBL"
---

# Standard operating procedure: e-beam lithography with easyEBL

[Tutorial home](index.md) · Stuck? [Troubleshooting](troubleshooting.md)

This starts **after the sample is loaded and the chamber is under vacuum**. Sample loading, high voltage and emergency procedures are in your lab's own SOP for the microscope. New users: do the [tutorial](index.md) first.

## Rules

1. **Know your clearance.** Before raising the sample or changing to a smaller field size, check that nothing can touch the lens. A run moves Z to the field size's height by itself.
2. **Imaging is exposing.** Blank the beam (**Stop**) whenever you are not looking. Never scan the area you are going to write.
3. **Measure the beam current in every session**, and again after any change to the beam.
4. **Esc stops everything**: stage, scan and writing.

## Before you start

- [ ] Design checked: units, layers, markers, and field layout (one cell per write field).
- [ ] Dose known from a [dose test](3-dose-test.md) on the **same** resist, thickness, substrate and voltage.
- [ ] Features near the chip's edge or a scratch available for focusing, away from the pattern.

## 1. Check the instrument

- [ ] All status lights at the bottom right are green. If one is not, use the **Hardware** menu to reconnect it.
- [ ] High voltage is on and at the voltage used for your dose test. Let the beam settle.
- [ ] The **Calibration Position** and **Faraday Cup** positions are right for this holder: press **Goto** and look. If the holder was remounted, correct them with **Set**.
- [ ] **Never run with a position that was never set.** It counts as (0, 0), the stage drives there, and every finished run ends at the Faraday cup.

## 2. Set the beam

- [ ] Recall a preset: **Column → Beam Preset… → Recall**. Small current for fine features, large current for big areas.
- [ ] Run **AGA** (auto gun alignment) if your lab uses it, before any calibration.
- [ ] On the calibration grid, focus and correct the stigmator at ×10k or higher.
- [ ] Save the stigmator: **Beam Preset… → Update from SEM**. A run recalls the preset and would undo your correction.

## 3. Focus on the chip

- [ ] Set the stage **Z to the field size's height**: 1000 × its nominal WD. For a 27 mm field size, Z = 27000 µm. **Check clearance first.**
- [ ] Go to your chip. Focus on a marker, dust or a scratch, away from the pattern.
- [ ] Press **Stop**.

## 4. Build the schedule (Lithography tab)

- [ ] **Field setting:** choose the field size.
  - Beam setting: your preset.
  - Beam calibration: **Measure**. *Use stored* only if the beam and focus have not changed since it was measured.
  - Beam current: **Measure at centre**. Type the expected current as the typed value.
- [ ] **Chip:** set the **Origin**. Save the focus:
  - **Single height → Set** for a small area;
  - **Height map → Record here** at three or more well-separated points for a large or tilted chip.
- [ ] **Exposure:** press **Ctrl+I** and choose the GDS. Set the top cell, **layers**, dose and point step.
- [ ] **Alignment**, if needed: 2 to 4 global markers in one field, and local markers for fields that need it. Set the **Marker view** wide enough.
- [ ] Read the number of fields and the beam time under the plot. Do they make sense?
- [ ] Use **Color by Dose** and **Simulate write** to look for mistakes.
- [ ] **F7** to validate. Read every warning. **Ctrl+S** to save.

## 5. Run

- [ ] Press **Run** and read the confirmation.
- [ ] **Focus prompt:** focus and stigmate on the grid, then **Continue**. Expect two to four rounds. *Do not move Z.*
- [ ] **Beam calibration:** check the fit rms, the residual, and that scale and shear are similar to last time. **Accept**; or **Discard**, which ends the run, fix the cause and start again.
- [ ] **Beam current:** check **Last measured**. If it is not what you expect, **Abort** and find out why.
- [ ] **Markers:** **Single** at a slow speed, click, refine, **Confirm**.
- [ ] Stay for the first field. Check the progress and the Messages box.

**During the write:** do not touch the stage, the column or the table. **Pause** waits for the field being written to finish. To stop now, press **Abort** or **Esc**; what is already written stays written.

## 6. Afterwards

- [ ] The run ends with the stage at the Faraday cup and the beam blanked.
- [ ] For long writes, measure the current again: select the Field setting and press **Ctrl+K**. A large change means the last fields have a different dose. (Ctrl+K also runs the beam calibration unless that is set to *Use stored*.)
- [ ] Save the schedule and note the date, sample, preset, measured current, dose, fit rms and alignment rms.
- [ ] Unload and shut down as in your lab's microscope SOP.

## Run again without repeating everything

| You want to | Do this |
|---|---|
| Only calibrate and measure the current | Select the Field setting, press **Ctrl+K** |
| Continue from one chip or exposure | Select it, press **Run from selected**. It uses the last measured current and the stored calibration **without checking them again** |
| Change only the dose | Edit the exposure, then **Run from selected** on it |

## When to measure again

| You changed | Beam calibration | Beam current | Focus |
|---|---|---|---|
| Beam preset, condenser, aperture or voltage | Yes | Yes | Yes |
| Field size | Yes | Yes | Yes |
| Auto gun alignment | Yes | Yes | Check |
| Sample or holder | Yes, if the focus differs | Once per session | Yes |
| Nothing, but hours have passed | Check | Yes | Check |
