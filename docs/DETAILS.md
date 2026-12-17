# easyEBL details (for AI agents)

Dense implementation reference for agents answering users' questions. People: start with the [tutorial](tutorial/README.md), the [SOP](tutorial/SOP.md) or [troubleshooting](tutorial/troubleshooting.md).

- **Provenance:** compiled by reading the source at commit `d706144` (2026-12). Derived from code, not from running it on an instrument. "Known bugs" are proven by reading, not reproduced, unless stated. The code wins over this file: check `git log` for later changes before relying on a bug entry.
- **Precedence:** where README.md or a UI text differs from the code, this file records the code and flags the difference.
- **References** are `file.py:symbol` under `easyebl/`. Quoted strings are literal, so search this file for a user's pasted message.
- **Units:** µm (stage, chip, field), mm (WD), mrad, pA/nA, µC/cm², s unless stated. 1 mm of WD = 1000 µm of stage Z.
- **Coordinates:** GDS → CCS (chip) → SCS (stage) → BCS (beam, true µm) → XCS (scan µm) → volts.

## Changes since 0.9.5

- **Beam calibration focus**: the first focus by auto focus (±1 mm) + auto stigmation; the iteration at the chips' WD by auto focus (±0.3 mm), with auto stigmation only when > 10 % less sharp than the first; by hand when they fail (`auto_focus`, default on, also for older files). It no longer fails after *Focus tries*: the user is asked. Default scan speed `Fast 2`. A. F. / A. Stig are free during the focus prompt and plot the sharpness. See [Focus by hand](#focus-by-hand).
- **Working distance and accelerating voltage**: the WD ↔ focus conversion now uses the voltage (before: right at 30 kV only; a WD of 10 mm at 20 kV was shown as 18 mm). See [Focus and working distance](#focus-and-working-distance-s3000focus_wdpy). **Chip focus values (WD) and the calibration sample's focus recorded below 30 kV by an older version are wrong: focus and *Set* them again.**

## Changes since `d706144`, in 0.9.5

The sections below describe `d706144`. Newer than that:

- **Beam delay** (*Calibration → Beam delay…*, `litho/beamdelay.py`): `litho.json:beam_delay_measured`; schedule settings `beam_delay` and `image_lag` = `off` / `calibrated` (default) / `typed`, with `beam_delay_us` / `image_lag_us`. Exposures: the blanker is sent later by whole samples; each line gets a blanked run-in (3 delays, out of the settle) and run-out (1 delay, out of the hold), shortened at the DAC range. `blanker_delay_s` is now `beam_delay_s`. Never calibrated: nothing is corrected and the log warns.
- **Magnification**: read from the SEM before every step, field and marking and right before the beam writes; set back with a log warning when it changed. A measurement during which it changed is refused, markers are asked for again.
- **Focus on the calibration sample**: the WD and Z are noted while the stage is within 3 mm of it (`litho.json:grid_focus`); a measured beam calibration starts at that WD, corrected for Z.
- **Center with stage / beam** (SEM): read the magnification, scan rotation and stage X / Y, then always move; the clicked point is scaled by field now / field of the clicked image (its label lags after a change on the SEM). Refused only when the reading fails. The stage move uses the field size at or closest to the magnification.
- **Garbage collection** runs on the Qt main thread only (`gui/maingc.py`): on a worker it could freeze the program.
- **S-3000 simulator**: the stage never stops farther from its target than it started.

## How to use this file

| Question is about | Section |
|---|---|
| Schedule, run, dose, dwell, alignment, calibration, GDS, `litho.json`, `*.ebls.json` | [Lithography](#lithography) |
| DAQ, blanker, scan, imaging, capture, autofocus, picoammeter, simulator physics | [HAL, core and imaging](#hal-core-and-imaging) |
| SEM or stage link, COM ports, WD/focus table, presets, main window, start-up, `system.json`, `microscope.json` | [Microscope, stage and application shell](#microscope-stage-and-application-shell) |
| X-ray spectra, DP5, maps, quantification, running the tests | [EDS, DP5 and tests](#eds-dp5-and-tests) |

**Ask the user for:** the exact text in *Messages*; the schedule file; the field size, Z and WD; the preset and its stig X / Y; *Last measured* current; real or simulated (status light colours: green = connected, blue = simulator, orange = needs attention).

**Safety rules for advice**

- Never suggest a Z move, a smaller field size or a shorter WD without telling the user to check the clearance to the lens first. Column setup moves Z to 1000 × the nominal WD, and that move is not limited by *Largest Z move*.
- A Faraday cup or calibration sample that was never set counts as stage (0, 0). Runs drive there, and each finished run parks at the cup.
- Imaging exposes resist. Dose per frame = I · dwell / pixel² (303 pA, 5 µs, 62.5 nm pixels: 39 µC/cm²).
- **Focusing and stigmating: tell users to turn the knobs of the SEM's manual controller** (FOCUS, STIGMATOR/ALIGNMENT X / Y), not to type values in Column → Advanced…. easyEBL polls the focus, so *Focus (WD)* follows within about a second; *Set*, *Record here* and *Continue* take the value read back, so wait for it. The stigmator is read only on demand (*Update from SEM*, *Read All*).
- Keep off the MAGNIFICATION knob during a run: it is set back with `WARNING the magnification was …: set back`.
- *Use typed value* sets the dose from a number nobody measured. Measured 300 pA with 100 pA typed = 3× overdose.
- *Run from selected* reuses the last measured current, whatever Field setting it came from.
- The app never adjusts the beam current; a preset's name is only a label.
- Do not tell users to run plain `pytest` on the instrument PC: it includes `tests/hardware` (set `EASYEBL_NO_HARDWARE_TESTS=1`).

**Answers asked for most often**

| Symptom | Short answer |
|---|---|
| Run refused: `no focus (WD) set` | A new chip has no WD (0.0000 mm) since 0.9.5: focus on the chip, *Set* |
| Grid not visible at the focus prompt | Out of focus, not the wrong place. Since 0.9.5 a run starts at the WD last used on the grid (`grid_focus`); without one: The run set Z to Z_cal and kept the WD if it was within 2 mm of nominal. The grid's WD at Z_cal = WD at another Z + (Z_cal − Z)/1000 |
| Stigmation lost after starting a run | *Recall a beam preset* sent the preset's stig X / Y. Use *Beam Preset… → Update from SEM* first |
| Asked to focus repeatedly | By design: Z' = Z_cal + (T − WD0)·1000 until the focus found is within the tolerance (fixed at 2 µm by a bug) of T, the chips' mean WD. After 0.9.5 automatic (*Use autofocus and auto stigmation*); by hand when that fails and after every *Focus tries* (6) rounds |
| Which focus the write uses | The chip's stored WD (single, or the height map's plane at the field centre), at Z_cal. Never the live WD, and no autofocus |
| A.F. / A. Stig greyed out | Locked during a run, except while the focus prompt waits (0.9.5: then too) |
| How to take the beam back after *Release Beam Blanker* | Start any scan, exposure or EDS job |
| Point step differs from the one typed | Dwell = a whole number of samples (at least 5 at 2 MS/s), and the step is rescaled so that the dose is exact |

### Tutorial simulator

`examples/tutorial/simulated_lab.py` starts the normal program (`EasyEBLApp`, `SystemConfig.simulators()`) with a custom sample under the simulated beam. Settings: `--folder` (default `~/easyEBL-tutorial`), through the `EASYEBL_*` environment variables. `--gds` gives the markers (corner-touching squares on layer 1). `--plain`: no markers. Menu *Tutorial*: *SEM manual controller* (the knobs), *Develop the chip* (`Lab.develop_all`), *New chip* (`Lab.reset`).

| Property | Value |
|---|---|
| Field at ×1 | 125 000 µm (500 µm at ×250); field size "500 µm": ×250, WD 27, Z_cal 27000 |
| Calibration / cup / nominal chip centre | (74000, 25600) / (73850, 31450) / (56000, 25600) |
| True chip placement | offset (+6.4, −4.7) µm, rotation 4 mrad |
| WD in focus at Z_cal | grid 27.420, chip 27.080 (tilt 4, −3 µm per mm), cup 27.300 mm |
| Best stigmator | X 2210, Y 1905; presets start at 2150 / 1960 |
| Scan distortion | sx 1.0035, sy 0.9972, shear 4.1 mrad, radial 0.35 µm at the corner, ripple about 12 nm |
| Knobs | `examples/tutorial/sem_panel.py:SEMPanel`, laid out like the S-3000N manual controller; they change the simulated SEM's own values (`instrument.sem`), never easyEBL. FOCUS: 2 FOCUS F counts per notch (1.4 µm of WD at 27 mm), × 16 turned fast, running over into FOCUS C; STIGMATOR 4 counts; MAGNIFICATION one table step; CONTRAST / BRIGHTNESS 12 counts; IMAGE SHIFT does nothing |
| Video level | yield · I/303 pA · e^((CONT − 2324)/227) + (BRT − 1717)/1500 |
| Beam delay | lag 1 µs (first order) and video delay 0.5 µs; the settings start with a stored calibration of 0.77 µs |
| Current | 303 pA · e^((coarse − 50)/9.6); read by the meter only with the beam inside the cup (radius 60 µm) |
| Patched at start | `SystemBackend._sim_beam_current`, `BackendHardware.SIMULATED_RATE` = 2e6; the DAQ simulator's sample, dose map and `volts_to_true_um` |
| Dose record | `Lab.written` in chip coordinates: `fine` ±270 µm at 0.1 µm, `wide` ±1300 at 1 µm, `corner` around (5085, 5085) |
| `Lab.develop` | threshold model on a double Gaussian (forward 0.15 µm, back 5 µm, η 0.6, clearing 150 µC/cm²): an illustration, not calibrated |
| Not modelled | beam size against current, drift, charging, stitching between stage moves beyond the ≤ 1 µm stop error |

## Lithography

Scope: `easyebl/litho/**`. `file.py:symbol` is relative to `easyebl/litho/`; `module/` = `easyebl/litho/module/`; other packages are named in full. GUI texts pass through `module/tabs.py:cap` (first letter of every sentence capitalised), so a pasted GUI message may differ from the strings below in capitalisation only. `{x}` marks a substituted value; `…` inside quoted strings is either literal or an obvious omission. "Step N" in every log and message is the 1-based index into `Schedule.operations`.

### Module map

| File | Content (key symbols) |
|---|---|
| `schedule.py` | Model, JSON, dry-run planner: `Schedule`, `FieldSetting`, `Chip`, `ColumnSetting`, `BeamCalibrationStep`, `BeamCurrentStep`, `Exposure`, `ScheduleSettings`, `PatternLibrary`, `PatternSpec`, `FieldDef`, `exposure_fields`, `assign_markers`, `_assign_local`, `clip_to_field`, `find_beamcal`, `plan`, `StepPlan`, `FieldPlan`, `written_point`, `step_problem` |
| `runner.py` | Execution, no Qt: `ScheduleRunner`, hardware interface `LithoHardware`, `SimulatedHardware`, `RunError`, `RunAborted`, `StageError`, `LinkProblem`, `MarkRequest`, `params_for_dose`, `params_for_dwell` |
| `coords.py` | `StageAxes`, `S3000_AXES`, `ChipTransform`, `fit_chip`, `stage_rotation`, `FieldMap`, `check_field`, `FieldCheck` |
| `beamcal.py` | Beam calibration (grid image → scale, shear, distortion): `BeamCalibration`, `BeamCalConfig`, `fit_grid`, `measure_beam_calibration`, `synthetic_grid` |
| `fieldcal.py` | Field calibration (stage ↔ beam rotation): `FieldCalConfig`, `FieldCalResult`, `Condition`, `phase_correlation`, `fit_robust`, `measure_field_calibration` |
| `faraday.py` | `find_cup_centre`, `FaradayCupError` |
| `currentmap.py` | `CurrentMap` (beam current across the field, dwell correction) |
| `height.py` | `ChipHeight`, `fit_plane`, `z_problem`, `Z_MATCH_UM = 1.0` |
| `dose.py` | Dose ↔ dwell arithmetic, `quantize_dwell`, `DoseCalculator` (dose utility; not used by a run) |
| `geometry.py` | `Polygon`, `Polyline`, `Dot`, `Pattern`, `Shapes` (packed arrays), `clip_pattern` |
| `gds.py` | gdstk import: `GdsFile`, `DOSE_SCALE = 1000`, `dose_summary`, `dose_warnings`, `write_gds` |
| `fracture.py` | `find_fields` (cell references / top cells → fields); `order_fields` (not used by a run) |
| `fill.py` | `raster_spans_arrays`, `line_points`, `SPAN_CHUNK = 250_000` |
| `writer.py` | `ExposureParameters`, `ORDERS`, `order_index`, `build_table`, `LithoWriter` |
| `compiler.py` | `VectorScanSettings`, `scan_settings`, `device_rate`, `RunTable`, `CompiledJob`, `VectorScanCompiler` |
| `parallel.py` | Process pool for compiling: `workers`, `pmap`, `warm`, `Unavailable` |
| `_jit.py` | numba loops `demod_accumulate`, `greedy_order`; `AVAILABLE` False without numba (numpy / Python fallback) |
| `settings.py` | `LithoSettings` (litho.json), `FieldSize`, `StagePosition`, `DEFAULT_FIELD_SIZES` |
| `demo.py` | `python -m easyebl.litho.demo [folder]` → `multifield_demo.gds`, `multifield_demo.ebls.json`, `dummy_demo.ebls.json` (default `examples/litho`) |
| `module/window.py` | `LithoWindow`: menus, run control, runner events, background GDS reading |
| `module/tabs.py` | `ScheduleTab` (tree, run buttons), `OpEditor`, `ChipEditor`, `PositionsHub` |
| `module/dialogs.py` | `FieldSizesDialog`, `BeamCalSettingsDialog`, `FieldCalSettingsDialog`, `StageAxesDialog` (Stage settings), `MoveFieldsDialog` (Move pattern), `MoveStageDialog`, `SampleStagesDialog`, `BeamDistortionDialog`, `CurrentMapDialog` |
| `module/hardware.py` | `BackendHardware` (real hardware glue), `GuiBridge` (runner thread → GUI thread), `FocusPrompt` |
| `module/view.py`, `module/raster.py`, `module/simulate.py` | Stage plot, marker snapping, Show dots; numpy frame buffer; Simulate write (all display only) |
| `module/beamcal_window.py`, `module/fieldcal_window.py` | Calibration progress / result windows (Accept, Use anyway, Discard, Abort) |

Structure: `Schedule` → `[FieldSetting]` → 4 fixed steps (`FIXED_STEPS`: ColumnSetting, BeamCalibrationStep, FieldCalibrationStep, BeamCurrentStep) + `[Chip]` → `[Exposure]`. `operations` = per Field setting its 4 steps, then its Exposures chip by chip. The first Exposure of the first Field setting is therefore **step 5** in messages, but number **1** in the tree (the tree numbers Exposures only).

### Coordinate chain

| Frame | Meaning |
|---|---|
| GDS | top-cell coordinates of the Exposure's file (µm) |
| CCS | chip coordinates: `ccs = gds + offset` (`Exposure.offset`, no rotation) |
| FCS | field coordinates: `fcs = ccs − c_f` (`c_f` = field centre) |
| SCS | stage coordinates (encoder read-back, µm) |
| BCS | true µm of the beam along the scan axes, from the field centre |
| XCS | nominal scan µm = volts ÷ (V/µm); +x right, +y **up** in the image |
| volts | `V = xcs · 2·V_fs / field_um` (`V_fs` ±10 V default); `field_um = K / magnification` (`easyebl/core/calibration.py:FieldCalibration`) |

Matrices and formulas (column vectors):

- Stage mirror `M = diag(±1, ±1)` (`StageAxes.matrix`, −1 = mirrored). `S3000_AXES`: mirror X **on**, mirror Y off → `M = diag(−1, 1)`. Set in Hardware → Configure… → Devices → Microscope; not in litho.json or the schedule; read when the Lithography window is built (reopen it after a change).
- Chip map `scs = G(ccs) = A_g·ccs + t_g` (`ChipTransform`). Nominal (`Chip.nominal`): `A_g = R(rotation)·Shear·Scale·M`, `t_g = origin`. Typed rotation positive = counter-clockwise. Displayed values are of `A_g·M` (`ChipTransform.correction`).
- Field target `s_f = G(c_f)`; `ŝ` = position the move ended at (else a fresh read).
- Stage → beam `B` (`stage_rotation`): measured `B_meas`, `C = B_meas·M` → rotation `R` by `atan2(C₁₀, C₁₁)`: the scan's X direction on the stage, which `L` (upper triangular) defines as BCS x → `B = R·M`. Not the nearest rotation (polar): that takes half of any shear error of `L`. Scale and shear of the field calibration are dropped; a map mirrored against `M` is forced to the nearest proper rotation. Nominal `B = M`.
- Field map (`FieldMap.make`): `bcs = B·(A_g·fcs + G(c_f) − ŝ + δ_f)`; `linear = B·A_g`, `shift = B·(G(c_f) − ŝ + δ_f)`; `δ_f` = Local marker shift in SCS (0 without one). The landing error `G(c_f) − ŝ` is always corrected by deflection.
- Beam calibration: `bcs = D(L·xcs)`, `L = [[sx, shear], [0, sy]]`, `D(q) = q + Q(q) + C(q)`.
  - `C(z) = c1·z·|z|² + c2·z̄·|z|² + c3·z³ + c4·z̄³`, `z = x + iy`; `cubic = (Re c1, Im c1, Re c2, Im c2, Re c3, Im c3, Re c4, Im c4)`, 1/µm². `Re c1 = k`: pincushion (+) / barrel (−); `Im c1` spiral; `c2`, `c3` 2-fold; `c4` 4-fold.
  - `Q = (e1·x² + e2·xy + e3·y², f1·x² + f2·xy + f3·y²)`; `quad = (e1, e2, e3, f1, f2, f3)`, 1/µm.
  - Writing direction: `xcs = L⁻¹·D⁻¹(bcs)`; fixed point `q ← b − Q(q) − C(q)` until the change < `_INVERSE_TOL_UM = 1e-7` µm, at most `_INVERSE_STEPS = 30`.
- Image motion: a stage move `Δs` moves the sample image by `−B·Δs`. Mirror X on: stage +X moves the image to **+x**; off: to −x.
- Marker picking runs the chain backwards: clicked XCS → BCS → `scs = ŝ + B⁻¹·bcs`; within one field `L` and `B` cancel between measuring and writing.
- Image pixel `(r, c)` → `x = (c − (nx−1)/2)·px`, `y = ((ny−1)/2 − r)·py`.

Which calibration determines what:

| | No alignment | Global Align |
|---|---|---|
| Position | chip origin (typed) | markers (+ Local marker per field) |
| Rotation | chip rotation typed; field calibration rotation | markers |
| Scale, shear | beam calibration | markers (2: rotation + uniform scale; 3–4: affine) |
| Distortion | beam calibration | beam calibration |
| Later fields' placement | field calibration | markers (through `G`) and field calibration |

### Field sizes, Z_cal, focus model

- Field size = name, magnification, nominal WD (4–60 mm), scan rotation (whole degrees −180 … 359, sent modulo 360; it turns the external X/Y scan too).
- Defaults (`DEFAULT_FIELD_SIZES`): `100 µm` ×1200 WD 7 mm; `250 µm` ×500 WD 11 mm; `500 µm` ×250 WD 24 mm; rotation 0. A new Field setting uses `500 µm` (`DEFAULT_FIELD_SIZE`).
- The name is only a label; the real field is `K / magnification` (column *Field (µm)* in Field sizes…).
- `Z_cal = 1000 × nominal WD` (µm): the stage Z for all steps of the Field setting. Z does not focus the chips; the objective focus (WD) does.
- Chip height (`ChipHeight`): `constant` = one WD; `map` = least-squares plane `WD = a + b·x + c·y` over ≥ 3 non-collinear CCS points, evaluated at each field centre. `z_um` = stage Z at recording; > 1 µm from `Z_cal` → warning in the chip editor only.
- In an Exposure, per field: X/Y move, then WD set to `round(wd, 4)` mm.
- Permitted magnifications (`MAGNIFICATIONS` = `easyebl/microscope/s3000/commands.py:ALLOWED_MAGNIFICATIONS`): 15, 18, 20, 25, 30, 35, 40, 45, 50, 60, 70, 80, 90, 100, 120, 150, 180, 200, 250, 300, 350, 400, 450, 500, 600, 700, 800, 900; from 1000 the same pattern up to 300000.

### Run sequence

Entry: `LithoWindow.run(start, confirm, stop)` on the GUI thread → thread `litho-run` → `ScheduleRunner.run(start, stop)`.

GUI checks before the thread starts, in this order:

1. `Schedule.run_start(start)`: one of a Field setting's 3 steps → its first step; an Exposure → itself.
2. `_confirm_column`: magnification differs or |Z − Z_cal| > 1 µm → box "The run sets field size …: … then focuses and stigmates on the calibration sample (you are asked if that fails).  Run?" (`auto_focus` off: `then asks you to focus by hand.`; nothing about the focus when the step does not measure); No → log `run cancelled: field size {name} not set`.
3. `run_problems`: any blocking reason → log `cannot run from step {n}: {why}`, box "Cannot run from step {n}:".
4. `validate`: warnings → box "{n} warning(s): … Run anyway?" (first 15 listed).

Start of the runner (`prepare` in `run`; an error offers Retry / Abort only):

1. Field size and calibration sample known; microscope links connected (`_need_link`).
2. `prepare_run`: SEM RUN mode on, Slow scan 2 (`SCAN` "2"); sent only when not already so; not restored afterwards. Log `SEM: RUN mode, Slow scan 2`.
3. Start at an Exposure: `_resume_column` (see *Run from selected*).

Per step: pause / abort check → disabled Exposure: state `skipped` ("disabled") → link check (Retry / Abort) → execute (Retry / Ignore / Abort).

#### Step 1 of a Field setting: field size and Beam setting (`_column`)

1. Beam preset recalled when *Recall a beam preset* is on and a preset is chosen (never HV).
2. Beam current and current map in force forgotten.
3. Magnification set when `int(round(mag))` differs.
4. Scan rotation set when it differs modulo 360 or is unknown.
5. Z moved to `Z_cal` when off by > max(stage tolerance, 1 µm); X/Y stay; **not** limited by *Largest Z move*.
6. WD set to the nominal only when > `WD_RANGE_MM = 2.0` mm away; otherwise kept.

#### Step 2: Beam calibration (`_beam_calibrate`)

| Mode (`BEAMCAL_MODES`) | Label | Action |
|---|---|---|
| `off` | Off (identity) | identity in force for this run, nothing stored, nothing done at the sample |
| `stored` | Use stored | `find_beamcal`: same field size name **and** magnification, newest first, any preset / WD; entries without a field size ignored |
| `measure` (default) | Measure | below |

1. Stage to the Calibration sample X/Y at `Z_cal`.
2. Focus at ×`focus_magnification` (10000): `_first_focus`, automatic or by hand (see *Focus by hand*); back to the step's magnification; WD read back = WD0.
3. Target `T` = mean over the Field setting's chips (≥ 1 enabled Exposure, usable height) of each chip's mean recorded WD. None → calibrated at WD0, Z_cal.
4. |T − WD0| ≥ tolerance → Z iteration (see *Focus by hand*).
5. Full-field grid image, fit, review window.
6. Stage back to `Z_cal` when Z was moved; WD set to `T`. The result replaces the stored one of the same condition and is saved at once.

#### Step 3: Field calibration (`_field_calibrate`)

| Mode (`FIELDCAL_MODES`) | Label | Action |
|---|---|---|
| `off` | Off (no rotation) | rotation 0 (the stage mirror only) in force for this run, nothing stored |
| `stored` (schedules without the step) | Use stored | the one of the field size's name and magnification; none: the plan refuses the Exposures |
| `measure` (a new Field setting in the program) | Measure | below |

1. Stage to `fieldcal_config.position` X/Y at `Z_cal`; the WD to where that position was in focus last (`litho.json:position_focus`, for the calibration sample `grid_focus`).
2. Faraday cup only (`_beside_cup`): a full-field image of 512 px, the hole's centre (`find_cup_centre`, else clicked) and radius (`cup_radius`). Hole centre nearer to the field centre than radius + half diagonal of the view at `focus_magnification` + margin (largest of 5 µm, 2 pixels, 10 % of the radius) → the stage moves it out that far; another image checks it (`clear_of_cup`), corrected once. Not clear, or no edge found → every focus by hand.
3. Focus and Z iteration as for the beam calibration (`_focus_pass`), same target `T`.
4. Stage to the position (the hole at the field's centre) at that Z; the images, the fit, the review window. Warning when the beam calibration in force is from a WD more than 0.1 mm away.
5. Stage back to `Z_cal`, WD set to `T`. The result replaces the field size's stored one and is saved at once.

A failure asks Retry / *Use the stored field calibration and continue* (Z back to `Z_cal`; only when one is stored) / Abort. Discard of a good one aborts the run.

#### Step 4: Beam current (`_beam_current`)

See *Beam current and map*. Z is not moved.

#### Exposure (`_exposure`)

1. GDS read if needed; fields listed; markers assigned (warnings logged, errors raised).
2. Chip height must be usable. `_ensure_z_cal`: Z off by > max(tolerance, 1 µm) → moved back, logged, information box *Stage Z*; the run goes on.
3. Field calibration valid (same name and magnification) and beam calibration in force, else error.
4. Rate and settings; dwell, samples, point step logged; step-off warning; current-map note.
5. Fields in order (see *Writing orders*). Per field:
   1. pause / abort check, link check;
   2. stage X/Y → `G(c_f)`, position checked, WD set; the X/Y motors stay on (`hw.hold_stage(True)`) until the field is done, skipped, ignored or aborted – also during prompts and Retry;
   3. Global Align when this is the Global Align field → new chip map `G`, used from here on;
   4. Local marker when assigned → `δ_f = measured − G(marker)`, for this field only;
   5. pattern built (same-field arrays clipped); every vertex checked against ±field/2 (`check_field`);
   6. compiled (before the DAQ is reserved), then streamed under an exclusive DAQ lease with the SEM on external scan; background microscope reads held.

#### End

- State `done` → `_park`: stage to the Faraday cup X/Y at `Z_cal`, focus stays; a failure offers Retry / Ignore. Also after Ctrl+K.
- State `failed` / `aborted`: stage stays.
- Magnification, WD, scan rotation and SEM scan mode stay as the run left them.

Stage move checks (`ScheduleRunner.move_stage`):

| Check | Limit |
|---|---|
| target Z < 0 | refused |
| Z change | ≤ `max_z_change_um` (2000), checked before moving; not for moves to / back to Z_cal by the column setting and nudge correction |
| X, Y after the move (each axis) | ≤ `stage_tolerance_um` (default **1.0** µm; Stage → Stage settings…) |
| Z after the move | ≤ max(tolerance, 1 µm) |

A move that fails, or ends beyond these X / Y / Z limits, first asks in the *Stage moving* dialog (`StageMoveDialog`): **Retry** (`StageControl.retry`: the same targets; a relative move to where it was to end) or **Abort**. Only Abort hands the error to the step, which then asks by itself (its own Retry / …). Not asked: STOP, a refused target, an aborted run. The failures and answers are in the run's log. After the step's stage moves during *Focus at the chips' WD*, back to Z_cal and back to the cup, the step's Retry repeats that move only.

`easyebl/microscope/stage.py:StageControl` itself waits until X/Y/Z read within 1 µm of the setpoint and steady, at most 30 s. `BackendHardware.stage_z` returns the microscope module's last reading, not a fresh one.

### Focus by hand

Symbols: `ScheduleRunner._ask_focus`, `_auto_focus`, `_first_focus`, `_focus_at_target`, `focus_tolerance_mm`; `module/hardware.py:FocusPrompt`.

- Window title *Lithography: focus and stigmate*; not modal, stays on top; Continue / Abort; Esc or closing = Abort → run aborted, "focus cancelled". The SEM window scans the full field live meanwhile; the scan is stopped after the answer.
- The prompts show only when the automatic focus fails or `auto_focus` is off.
- Prompt 1: `Step {n}: focus and stigmate on the calibration grid ({name}, ×10,000) – then Continue.` `Do not move the stage Z: the chip heights are WDs at this Z.`
- Prompt 2 (iteration): `Step {n}: focus and stigmate on the calibration grid again ({name}, Z {z} µm, try {k}) – the focus is at the chips' WD {T} mm and should be close – then Continue.` `Do not move the stage Z.`
- Z off Z_cal before prompt 1 → moved back + notice. Z moved during a prompt by > max(tolerance, 1 µm) → moved back, focus discarded, asked again: `The stage Z had moved to {a} µm: it is back at {b} µm and that focus is discarded – focus and stigmate again.` After `Z_NUDGE_TRIES = 3` prompts in a row the step fails.
- WD after the focus must be 4–60 mm; rounded to 4 decimals (mm).
- Iteration: `Z1 = Z_cal + (T − WD0)·1000`; for k = 1 … `focus_iterations` (6): move Z, set WD = T, focus → WD_k; |T − WD_k| < tol → done; else `Z += (T − WD_k)·1000`. Round `focus_iterations` + 1 is by hand, the prompt starting `The focus did not reach the chips' WD {T} mm within {N} tries (last …, tolerance …).  Continue goes on trying from this focus.`; then up to N more, and so on. Fails only when Z has moved more than *Largest Z move* from Z1 (`does the focus follow the stage Z?`).
- `auto_focus` (default true): the first focus by `LithoHardware.focus_far` → `AutoTuner.run_far`, the rounds' by `focus_near` → `AutoTuner.run_near`, at ×`focus_magnification` over the full field. The first one's best sharpness (`AutoTuneResult.sharpness`) is kept (`ScheduleRunner._sharpest`) and passed to `run_near` as *reference*; a focus by hand clears it, and the next automatic focus sets it. Not ok or an exception → log `WARNING auto focus / stigmation failed ({why}): asking for a focus by hand` (rounds: `auto focus failed`), the prompt starting `Auto focus / stigmation failed: {why}.` (`Auto focus failed: …`). The next round is automatic again. Its window's *Focus by hand* (Esc) cancels it, with the same effect; Abort cancels it and ends the run.
- `tol = max(FOCUS_TOL_FINE_STEPS (4) × fine-focus step, depth of focus / 4)`, at least `FOCUS_TOL_DEFAULT_MM = 0.002` mm (2 µm). It is larger at a long WD and at a low voltage (4 fine steps at WD 11: 0.9 µm at 30 kV, 2.2 µm at 5 kV).
- The iteration's Z moves obey *Largest Z move*: a chip WD > 2 mm from the grid's WD0 fails with "Z would move by …" at the default limit.

### Beam calibration: algorithm and acceptance

`BeamCalConfig`, one per field size (`FieldSize.beamcal_config`; *Field sizes… → Beam calibration setting…*; label):

| Key | Default | Label, GUI range |
|---|---|---|
| `pixels` | 5000 | Image, 200–20000 px across |
| `image_fraction` | 1.0 | Image width, 20–100 % of the field: the middle imaged, for a grid smaller than the field; the fit is extrapolated outside |
| `pitch_um` | 1.0 | Grid pitch |
| `frames` | 1 | Frames averaged, 1–64 |
| `max_rms_um` | 0.05 | Refuse a fit worse than (nm) |
| `filter_periods` | 3.0 | Low-pass (σ in periods) |
| `speed` | "Fast 2" | Scan speed: Fast 1 / Fast 2 / Slow 1 / Slow 2 / Slow 3 = 1 / 2 / 5 / 10 / 20 µs per pixel |
| `focus_magnification` | 10000 | Focus at |
| `focus_iterations` | 6 | Focus tries at the chips' WD, 1–20 |
| `auto_focus` | true | Use autofocus and auto stigmation (for *Save and measure*; a schedule's step has its own) |
| `skip_left_um` | 20.0 | Skip the left edge |
| `position` | "" | ignored by a run (the calibration sample is found by its role) |

Image time ≈ `frames·(n·(n·dwell + 20 µs + 40 µs) + 200 µs)` (`image_time_s`): 5000 px, Fast 2 ≈ 0.9 min; Slow 1 ≈ 2.1 min; Slow 3 ≈ 8.4 min. The image is narrowed when the waveform does not fit ±10 V at that speed.

`fit_grid`:

1. Image 2-D, finite, not constant; ≥ 3 px per grid period.
2. FFT of the central ≤ 2048 px (`_FFT_CROP`), Hann window; the two strongest peaks between 0.75 and 1.33 / pitch, ≥ 30° apart, each ≥ `_PEAK_SNR = 12` × the median.
3. Square lattice: period ratio within ±25 % (`_SQUARE_TOL`), angle within 0.08 rad (`_ORTHO_TOL`, 4.6°) of 90°.
4. Complex demodulation, Gaussian low-pass (σ = `filter_periods`), subsampling at 0.75 σ; 3 passes (1 + `_REFINE_PASSES` = 2).
5. Least squares (Levenberg–Marquardt) of θ, sx, sy, shear, 8 cubic, 6 quadratic, 2 offsets; outliers dropped and refitted up to 3×; points of low amplitude (< 0.3 × median) and the left `skip_left_um` left out.
6. Accepted when finite, sx, sy > 0 and `rms ≤ max_rms_um`. Grid rotation (modulo 90°) and shift are only reported. At most 2500 residuals kept.

Review window *Beam calibration*:

| Result | Buttons | Discard means |
|---|---|---|
| good | Accept / Discard | the **whole run is aborted** ("beam calibration discarded") |
| refused ("REFUSED: {why}") | Use anyway / Discard | the error is raised → Retry / Use Off (identity) and continue / Abort the run |

Closing the window = Discard.

| Message (`BeamCalError`) | Cause |
|---|---|
| `no grid found in the image (lattice peak {x} × the background, need 12)` | not on the grid, out of focus, wrong pitch, no signal |
| `the lattice is not square (period ratio {r}, angle {a}°)` | wrong sample or pitch, strong distortion |
| `the grid pitch is not resolved by the image (too few pixels per period)`; `{x} px per grid period: need at least 3` | more pixels or a smaller field |
| `the image is blank` | no video signal |
| `the image is too small for the grid pitch and filter` | < 8 filter positions per axis |
| `nothing left to fit beyond the left {x} µm` | *Skip the left edge* too large |
| `too few usable points in the image` | < 20 points left after dropping outliers |
| `the fit did not converge` | with result (Use anyway offered) |
| `the grid does not fit well (rms {a} nm > {b} nm)` | vibration, drift, charging, low contrast; with result |

*Save and measure* (`LithoWindow.run_beam_calibration` → `ScheduleRunner.run_beam_calibration`): the first two steps of a schedule of that field size, with the target WD = its nominal WD (`nominal_wd`) instead of the chips'; a failure offers no *Use Off*; parked at the Faraday cup at the end. The open schedule's settings (largest Z move, image lag) apply.

### Field calibration: algorithm and acceptance

Measured by a Field setting's Field calibration step (above), or by *Calibration → Field sizes… → Field calibration setting… → Save and measure* for the field size **selected there** (`ScheduleRunner.run_field_calibration`): the Field setting's steps 1 and 3, with the target WD = its nominal WD instead of the chips'; a failure offers no stored one; parked at the Faraday cup at the end. Settings: `FieldSize.fieldcal_config`. One result per field size name in litho.json, valid for that name and magnification. The scan rotation is **not** part of the condition (known bug 10).

| `FieldCalConfig` key | Default | Label |
|---|---|---|
| `position` | "" | At (stage position with a structured feature) |
| `pattern` | "grid" | 3 × 3 grid (9 images) / "cross" (5 images) |
| `step_fraction` | 0.3 | Shift, % of the field (1–45) |
| `image_fraction` | 0.8 | Image width, % of the field |
| `image_px` | 256 | Image (128 / 256 / 512 / 1024) |
| `frames` | 1 | Frames averaged |
| `settle_s` | 0.5 | Settle after a move |
| `max_residual_px` | 1.5 | Refuse a fit worse than |
| `denoise_px` | 2.5 | De-noise (σ px) |
| `background_fraction` | 0.125 | Flatten (background) |
| `whitening` | 0.5 | Whitening (1 = pure phase correlation) |
| `focus_magnification` | 10000 | Focus at |
| `focus_iterations` | 6 | Focus tries at the chips' WD |
| `auto_focus` | on | Use autofocus and auto stigmation (outside a schedule; a schedule has its own) |

- Reference image at shift (0, 0) first; stage re-read before every image; stage returned to the position at the end, also on failure.
- De-noised and flattened, matched by partially whitened phase correlation, sub-pixel by a 100× upsampled DFT (`SUBPIXEL`). Each image is tried for all 4 mirrorings; the best peak-to-sidelobe ratio wins. Below `WEAK_MATCH_PSR = 6.0` = "low" (display only).
- Before matching every image is mapped through the **whole** stored beam calibration (`rectify`: scale, shear, second- and third-order distortion) onto square pixels of true µm, cut to the largest rectangle scanned; the shifts are then BCS; none → log `step {n}: WARNING no beam calibration for {cond} – the field calibration is measured with the nominal beam`.
- Fit `shift = −B·Δs + drift`; the worst image dropped while its residual > max(3 × robust spread, 0.5 px), keeping ≥ 5 images.
- Accepted when `rms ≤ max_residual_px`; else "REFUSED", Use anyway / Discard. Discard of a good one: state aborted, "field calibration discarded", the previous one stays in force.
- Only the rotation is used. Scale and stretch in the result are diagnostics (stage encoder against the grid).

| Message | Cause / meaning |
|---|---|
| `the images do not match well (fit rms {a} nm = {b} px; is there a feature with structure in the field?)` | featureless or periodic area, noise, charging |
| `the images hardly overlap (stage shift too large for the image)`; `the stage shifts are too large for the image (lower the step or widen the image)` | shift > 45 % of the image width |
| `the calibration shifts would take the stage below 0` | position too near stage 0 |
| `need stage shifts along two directions` | degenerate shifts |
| `no stage position chosen for the field calibration`; `no stage position named '{n}' for the field calibration` | choose one in the dialog |
| `field calibration: image(s) {list} left out (far off the others: a bad match)` | information |
| `field calibration: the images move against the stage axes setting; it should be mirror X on/off, mirror Y on/off (Hardware → Configure… → Microscope)` | mirror setting wrong: Discard, correct it, reopen the window, repeat |
| `(MIRRORED: check the stage axes)`, `(no beam calibration)`, `(typed)` | flags in a stored result's text |

### Beam current and map

| Mode (`CURRENT_MODES`) | Label |
|---|---|
| `typed` | Use typed value |
| `centre` (default) | Measure at centre |
| `map` | Measure beam current map |
| `saved_map` | Use saved map and measure at centre |

Measurement at the centre (`_centre_current`): magnification restored if changed → stage X/Y to the Faraday cup (Z stays) → one image `view_um` wide (None = full field), `pixels` 256 → cup centre found → beam parked there unblanked on external scan → `settle_s` 0.5 s → mean of `samples` 5 readings (absolute) → blanked. Must be > 0.

Cup detection (`find_cup_centre`): σ 1.5 px smoothing; thresholds at 15 / 30 / 45 / 60 / 75 % between the 0.1 percentile and the median; candidates ≥ 20 px, ≤ 60 % of the image, not touching the edge, bounding-circle fill ≥ 0.55, axis ratio ≤ 1.6, contrast ≥ 4 noise σ. Not found → `step {n}: the Faraday cup was not found automatically ({why}): click its centre in the SEM window`; Esc there aborts the run ("Faraday cup centre not clicked"). Reasons:

- `no dark hole in the image (too little contrast, the image is uniform): is the cup in view?`
- `no dark round hole in the image`
- `the dark area covers most of the image: not the Faraday cup (a wider view?)`
- `the dark hole touches the image edge: the cup is not fully in view`
- `no image`

Map (`_map_current`): the stage moves the cup to nx × ny points (`map_n` 4 × 4; GUI 2–20) over `map_extent` 0.8 of the field, top row first: `s = s0 + B⁻¹·(centre − t)`; a full-field image of `map_pixels` 512 finds it at each (else a click). Ratio = I / I_centre; the centre reading is an extra point (nx·ny + 1 points). Saved per field size in litho.json at once.

Saved map (`_scale_saved_map`): the current `I_m` read with the cup found at (x, y) gives the reference `I_centre = I_m / ratio(x, y)` (`CurrentMap.reference_from`), so the map equals `I_m` at the cup, wherever it is in the field. The log shows both. Cup outside the map's points: the nearest point's ratio, with a WARNING. `measured_pa` is then the reference; the Beam monitor shows `I_m`. A typed value is taken as the reference.

Correction (`CurrentMap.correct_samples`): per point, at its XCS position, after quantisation: `n' = max(1, round(n · I_centre / I(x, y)))`. Linear interpolation (Delaunay) between points, nearest outside. Point step and positions unchanged; fewer than 5 samples accepted.

| Failure of | Choices |
|---|---|
| the centre measurement | Retry / `Use the typed value ({x} pA) and continue` (only with a typed value > 0) / Abort the run |
| a map point | Retry (that point; the others are kept) / `Use the centre current without a map and continue` / Abort the run |

Picoammeter messages: `no picoammeter (Hardware → Hardware…: Picoammeter)`; `the picoammeter is not connected: {why}`; `no DAQ handle to park the beam with`; `no beam current reading ({why})`; `the picoammeter reads no beam current in the Faraday cup`; `map point {k}: the picoammeter reads no beam current in the Faraday cup at (…) µm`.

State: the window keeps one `measured_pa` and one `measured_map` (measured last, this session). They are used to plan every Field setting whose mode measures and by *Run from selected*; they are not tagged with a field size (known bug 6). *Clear Measured Current* forgets both; saved maps stay. In the tree "(ref.)" = typed reference, not yet measured.

### Dose, dwell, point step

- Area: `dwell[s] = D[µC/cm²]·1e-14·step²[µm²] / I[A]`. 300 µC/cm², 20 nm, 100 pA → 12 µs.
- Line: `dwell = D_l[pC/cm]·1e-16·step/I`; dot: `dwell = Q[fC]·1e-15/I`. A schedule has only the area dose: lines get, at the nominal step, the same dwell per point as areas (line dose = dwell·I/step); a dot gets one such dwell.
- Dose factor = GDS datatype factor × array factor. Factor 0 = not written.
- Whole samples (`ExposureParameters.area_point`, `line_point`, `dot_dwell`): `n = max(min_samples, round(t0·rate))`, `t = n/rate`. Area `step' = step·√(t/t0)`, line `step' = step·t/t0`: dose exact, step changed. Dot: dose rounded. One constant `(n, step')` per dose factor.
- `min_samples_per_point` = **5** at any rate: 2.5 µs at 2 MS/s, 10 µs at 500 kS/s. High current and low dose → wider step, not higher dose.
- Warning when `step'/step` > `STEP_WARN_RATIO = 2.0` or < 0.5.
- Rate: `vector_settings["rate"]`, else the DAQ's top rate for the streamed AO channels on a 100 MHz / N clock (`device_rate`): 2 MS/s with the 6363 preset; 833.3 kS/s at an 840 kS/s limit; simulator ≤ 500 kS/s (`BackendHardware.SIMULATED_RATE`).
- Beam time shown = Σ (area/step², length/step, 1 per dot) × dose factor × nominal dwell: exposure only.

Fill (`fill.py`): points at `(k + ½)·step'` of a grid whose origin is the **field centre**; a point is written when inside by the even–odd rule; scan lines along `settings.fill_direction`, one direction unless `settings.serpentine` (JSON only). Lines: each segment in `max(1, round(L/step'))` equal parts. Self-overlap inside one polygon: hole (even–odd); overlap of two polygons: dose adds. Different dose factors have different steps, hence different grids.

`VectorScanSettings` (override by name in the schedule's `vector_settings`):

| Key | Default | Key | Default |
|---|---|---|---|
| `rate` | 500e3 (replaced by the DAQ's rate) | `blank_between_points` | false |
| `settle_base_s` | 10e-6 | `point_settle_s` | 0.0 |
| `settle_per_um_s` | 0.5e-6 | `min_samples_per_point` | 5 |
| `settle_max_s` | 300e-6 | `chunk_samples` | 65536 |
| `blank_lead_s` | 2.5e-6 | `park_um` | [0, 0] |
| `beam_delay_s` | 0.0 | `park_samples` | 8 |
| `max_unblanked_step_um` | null | `quantization` | "diffuse" ("round") |
| `merge_runs_within_um` | null | | |

Between runs: blanked lead at the old point → jump → blanked settle at the new point `min(300 µs, 10 µs + 0.5 µs/µm × distance)`. Output buffer ahead of the DAC: `DAQConfig.litho_buffer_s` = 10 s.

### GDS import, fields, arrays

- gdstk, coordinates in µm. Polygons and paths with width → areas; zero-width paths → single-pass lines; text labels ignored; dots never come from a GDS. Polygons with < 3 vertices dropped. References, arrays, rotation, magnification and reflection flattened; nesting > 64 → `cell references nested too deep (a reference loop?)`.
- Dose per layer over the **whole file**: every shape of the layer has datatype 0 → factor 1; any other datatype present → every shape factor = datatype / 1000, datatype 0 → factor 0 (not written, warning). One stray non-zero datatype re-interprets the whole layer.
- `layers`: null = all; else layer numbers and / or [layer, datatype]. Editor syntax `1/0, 2`; bad input: `layers: e.g. 1/0, 2 (layer/datatype, or a layer number)`.
- Fields (`find_fields`, source `auto`): a single (or named) top cell with references → one field per reference placement, array elements included, named `{cell} #{k}`; shapes drawn directly in that top cell are **not written** (gray on the plot). Otherwise every top cell is one field. Cells empty on the selected layers are dropped.
- Field centre (`field_placement`): `lower_left` (default; *Cell center, all layers (BEAMER export)*) = placement · middle of the cell's bounding box over *all* its layers (`PatternLibrary.cell_bbox`), so not half the cell's size from its origin when the shapes start off the origin (a partly filled BEAMER field), and the same for every choice of layers; `centre` = the cell's origin; `bbox` = bounding-box centre of the cell's *selected layers* (changing the layers can move it). Files without the key: `cell_origin` true → `centre`, else `bbox`.
- No fracturing: a cell larger than the field → "pattern outside the field of view".
- Array: copy (i, j) at (i·dx, j·dy), dose factor `1 + (j·nx + i)·Δ`, X fastest; `array_centered` shifts all by −(n − 1)·pitch / 2. `array_same_field` true: all copies in the original field, shapes **clipped without a warning** at ±(field/2 − 0.001 µm) in XCS (`CLIP_MARGIN_UM`); false: one field per copy, `{field} [i,j]`.

Reading:

- `BACKGROUND_GDS_BYTES = 20_000_000`: an unread file ≥ 20 MB is read on thread `litho-gds-read` when a schedule is opened or edited; smaller ones on the GUI thread. Choosing or reloading a file (*Choose GDS file…*, ⟳, *Add Exposure of a GDS file…*) reads on the GUI thread whatever the size.
- No maximum size. `PatternLibrary.PLACED_POINTS` = 60 M points / 2048 placed patterns cached; `FIELD_CHECKS_KEPT` 256.
- Cached until ⟳, choosing the file again, or reopening the schedule.
- Display: > 2 M outline points → level of detail (512 × 512 grid; the shapes themselves at ≤ 1.5 M points in view). Show dots: only at ≤ 10 × 10 µm in view, at most 400 000 drawn (every n-th above), 10 nm circles, at the typed / reference current (100 pA if none).

### Writing orders

Fields (`assign_markers`): Global Align field first (or Field 0), then cell-name order with numbers compared as numbers (`Field_2` before `Field_10`), then placement name.

Shapes within a field (`writer.py:ORDERS`; start = field centre):

| JSON | Label | Rule |
|---|---|---|
| `serpentine` (default) | Serpentine | rows of the median shape height, back and forth, from the end nearer the field centre |
| `least_travel` | Least travel | greedy nearest next entry point; numba; without numba and > `LEAST_TRAVEL_MAX` 200 000 shapes → serpentine rows |
| `as_is` | As in file | GDS order |
| `y` | By Y position (CCS) | rows bottom to top, back and forth |
| `size` | By size | dots, lines, areas; small to large; sizes within 5 % (`SIZE_BIN` 1.05) alike |
| `dose` | By dose factor | low to high |
| `layer` | By layer | low to high |

Equal shapes in the last three: least travel. Older names accepted: `nearest` → `least_travel`, `kind` → `size`.

### Alignment

Model (`fit_chip`):

| Markers | Fit |
|---|---|
| 2 | similarity on top of `M`: rotation, uniform scale, shift |
| 3 | full affine, exactly determined: residual rms always 0, a wrong click is not detectable by it |
| 4 | full affine, least squares; rms reported |

Passes (`_global_align`):

- Pass 1, one marker at a time: marker 1 predicted from the chip map in force; marker 2 from it shifted by marker 1's error; marker 3 from the 2-marker fit; marker 4 from the 3-marker affine.
- Pass 2: all markers predicted from the pass-1 fit. The last two passes are compared per marker in SCS; largest distance ≤ `align_tolerance_um` (default 0.5 µm) → confirmed; the fit uses the **mean** of both passes.
- Not within tolerance → box *Global Align*: Repeat (one more pass, predicted from and compared with the last) / Continue anyway (mean of the last two, logged as override) / Abort (run aborted).
- Result → `LithoWindow.chips[name]`: used by all later Exposures of the chip and later runs in this session; **not saved** in the schedule. Dropped by: chip editor *Reset*, *Reset the alignment of all chips*, opening a schedule, editing the measured rotation / scale / shear (confirmed). *Move pattern* shifts it along.

Local markers (`_assign_local`): marker inside ±field/2 of a field centre (CCS axes); maximum number of fields covered, then least total distance; at most one per field; none for the Global Align field. Measured once, no confirmation; a shift of that field only.

Field 0 (`FIELD0_NAME = "Field 0 (Global Align)"`): the Global markers fit no field's view but span ≤ one field size in X and Y → a dummy field centred on their bounding box is aligned first, nothing written there; then all fields in cell-name order. Larger span → error.

Exposure without a GDS file: alignment only, one field "alignment" at the markers' centroid; needs no beam current but still both calibrations.

Picking in the SEM window (`BackendHardware.measure_marks`): the scan is centred on the prediction (magenta cross), `view_um` (10 µm) wide, **not started**, blanker engaged: press Single or Run / Loop. Each click centres the scan there; *Confirm* (Enter) takes the scan centre, *Reset* goes back to the prediction, *Cancel* (Esc) aborts the run (`Global Align, global marker 1 cancelled`, `Local marker cancelled`).

### Errors during a run: choices

Every question of a run (this box, *Global Align*, *Pattern outside the field*) and Run's own confirmations: not modal, on top of all windows (`module/hardware.py:show_prompt`); a run's question also brings the Lithography tab forward (`show_litho`). The stage moved > 1 µm while *Global Align* asks → `the stage was moved during Global Align: …`, Retry does the field again. The schedule changed while Run asks → not run, `press Run again`. Still modal: the *Stage moving* and calculation windows, file dialogs, the settings dialogs and the delete / unsaved-changes questions.

Box title *Lithography – error during the run*. Log: `step {n}[, field {f} ({k}/{N})]: ERROR {Type}: {msg} – waiting for you (Retry / Ignore / Abort)`, then `…: retry` / `ignore` / `fallback` / `abort`.

| Button | Effect |
|---|---|
| Resume from the break point | only after `StreamUnderflowError` in a field: the rest of it (see below); the default button then |
| Retry | the step again; in an Exposure only the field that failed |
| Reconnect and retry | a microscope link is down: reconnects (nothing resent), reads X, Y, Z back, then retries |
| Ignore and continue | step / field marked failed; the run goes on and ends `done ({n} error(s) ignored)` |
| `Use Off (identity) and continue` | beam calibration fallback, this run only |
| `Use the typed value (… pA) and continue`; `Use the centre current without a map and continue` | beam current fallbacks |
| Abort the run | state **failed** with that error (not "aborted"); no parking |

| Error at | Choices |
|---|---|
| checks at the start, link check before a step / field | Retry / Abort |
| beam calibration *Measure*, beam current measurement | Retry / fallback / Abort; no fallback left → Retry / Ignore / Abort |
| parking at the end | Retry / Ignore |
| everything else | Retry / Ignore / Abort |

- Esc / closing the box = Abort (parking: Ignore). The run's Abort button answers it too.
- Error after compiling, i.e. from reserving the DAQ on: the box adds `PART OF THIS FIELD MAY BE ALREADY WRITTEN (the error came while writing): Retry writes all of it again (that part twice); Ignore leaves the rest of it unwritten.` and the default button is Abort.
- **Resume** (`ScheduleRunner._expose`, `BackendHardware.resume_exposure`): the same compiled job from the first sample not played. Before it, blanked: 1 ms hold a little way back on the path, then that path followed (1 ms, at least 4 beam delays), so settling and beam delay are as in an uninterrupted field. It can be resumed again if it runs dry again.
- Resume is refused (`the stage is at (…) µm now, the field was written at (…) µm: not resumed, …`, then Retry / Ignore / Abort) when the stage moved more than 1 µm meanwhile.
- The break point comes from the DAQ's count of generated samples. Count not readable: after −200290 (buffer empty) everything queued counts as played; after another code the last polled count is used and the box says how many ms more may be written.
- A resumed field can have one overdosed spot: where the beam stood, if it was on, from the stop until the error was noticed.
- *Ignore* at the Global Align field: the later fields are written with the previous (nominal) chip map and that field is missing.
- *Ignore* at Beam current: the following Exposures fail with "no beam current: …".
- Pattern outside the field is not an error box: `on_out_of_field` = skip / abort, or ask, box *Pattern outside the field*: Retry (move the stage) / Skip this field / Abort the run. Its vertices outside are red dots in the Litho view (at most 5000 per field), until the field fits, the next run or another schedule.
- **Retry** there (`ScheduleRunner._refield`, `_out_of_field`): the stage goes to G(c_f) + δ_f, so the beam shift is zero; with less than 5 µm of room left so, the pattern's bounding box is centred instead. Then the field's markers again: Global Align from the start (every marker, two passes or more; the map before is only the first prediction, the result is a new fit) or the Local marker (predicted with its offset). Then checked again, and asked again if still outside.
- Retry is disabled when the pattern is too large even centred, or a marker would then be outside the field. Without markers on the field, only the stage moves (the position relies on it).
- Progressive prediction: the third marker is predicted from two with the stretch and shear of the map held before kept (`fit_chip(base=…)`).

States: pending, running ▶, waiting ⚠, done ✓, skipped –, failed ✗, aborted ■.

### Pause and Abort

- **Pause** (`ScheduleRunner._check`) holds at the next checkpoint: before a step, before each **field**, before compiling and while compiling, after marker picks, between beam-current / map points, between field-calibration images, during the grid fit. A field already streaming is finished first. Releasing the button continues.
- **Abort**: sets the flag, releases every wait for the user, stops the DAQ stream (the HAL blanks and parks the beam), stops a stage move. No parking. Accepted calibrations and alignments are kept.
- Status bar while a field is written (`LithoWindow._stream_tick`, every 200 ms): `Filling 5.0 / 10 s` (before the beam starts), `Buffer 9.9 / 10 s`, `Last 3.2 / 10 s` (all queued: it only runs empty). Amber below 50 %, red below 20 %, not for *Last*.
- Each run's messages are saved in `litho logs\litho_<date>_<time>.log` next to `litho.json` (the last 200).
- Which fields were written is not remembered: starting again at the Exposure writes all its fields again.
- Closing the window while running: "A schedule is running. Abort it and close?".

### Run from selected

| Selected row | Starts at |
|---|---|
| Field setting | its first step |
| Chip | its first Exposure (none: the next one in the same Field setting, else the Field setting) |
| Exposure | that Exposure |

Everything after it runs too. From an Exposure (`_resume_column`) its Field setting's steps are skipped, but the column is set to the field size (magnification, scan rotation, Z_cal, WD rule). Needed:

- a stored beam calibration for the field size (window check; also when the mode is Off: known bug 5);
- a field calibration;
- a beam current: mode typed → the typed one; else the one measured last in this session;
- mode `map` → the map measured last, none → no correction, silently; mode `saved_map` → the saved map.

The beam preset is assumed to be in force, not recalled. Later Field settings run their steps normally. *Calibration → Run the selected Field setting's steps only* (Ctrl+K) runs the 3 steps, then parks.

### Schedule file (`*.ebls.json`)

JSON, UTF-8, `indent=1`, written to `.tmp` then replaced. Unknown keys are **ignored silently**; missing keys take the defaults. GDS paths relative to the file (absolute on another drive), `/` as separator. Not in the file: alignments, measured currents, stage positions, field size definitions, calibrations. Field sizes are referenced by name.

Top level:

| Key | Type | Default |
|---|---|---|
| `format` | str | required: `"easyebl-schedule"` |
| `version` | int | must be 7 (missing = 1 = refused) |
| `name` | str | "" |
| `settings` | object | see below |
| `vector_settings` | object | {}; an unknown key → the Exposure fails with a TypeError |
| `fields` | [Field setting] | [] → one default Field setting |

`settings` (`ScheduleSettings`):

| Key | Type | Default | Meaning |
|---|---|---|---|
| `fill_direction` | "x" / "y" | "x" | Area fill direction |
| `serpentine` | bool | false | alternate scan lines (no GUI) |
| `order` | str | "least_travel" | unused |
| `on_out_of_field` | "ask" / "skip" / "abort" | "ask" | Pattern outside the FoV |
| `max_z_change_um` | float | 2000.0 | Largest Z move |
| `periodic_correction` | bool | true | Use periodic error correction for XY stage |

Field setting: `{"column": {…}, "beam_calibration": {…}, "beam_current": {…}, "chips": […]}`. Every step object also has `type`, `label` (str, ""), `enabled` (bool, true; forced true for the 3 fixed steps).

`column` (`"type": "column"`):

| Key | Type | Default |
|---|---|---|
| `preset` | str | "" = keep the beam |
| `field_size` | str | "500 µm" |
| `set_beam` | bool | true |

`beam_calibration` (`"type": "beam_calibration"`):

| Key | Type | Default |
|---|---|---|
| `mode` | "off" / "measure" / "stored" | "measure" |
| `auto_focus` | bool | true; overrides the field size's in a run |
| `config` | older files: only its `auto_focus` is taken (the rest per field size, litho.json) | – |

`beam_current` (`"type": "beam_current"`):

| Key | Type | Default | Valid |
|---|---|---|---|
| `mode` | "typed" / "centre" / "map" / "saved_map" | "centre" | |
| `current_pa` | float | 100.0 | ≥ 0; 0 = not set |
| `view_um` | float / null | null | null or ≤ 0 = full field |
| `pixels` | int | 256 | ≥ 16 |
| `settle_s` | float | 0.5 | ≥ 0 |
| `samples` | int | 5 | ≥ 1 |
| `map_n` | [int, int] | [4, 4] | ≥ 2 |
| `map_extent` | float | 0.8 | 0 < x ≤ 1 |
| `map_pixels` | int | 512 | ≥ 16 |

Chip:

| Key | Type | Default |
|---|---|---|
| `name` | str | "Chip 1" (must be unique in the schedule) |
| `origin` | [x, y] SCS µm | [0, 0] |
| `height` | `{"mode", "wd_mm", "points", "z_um"}` | "constant", null, [], null |
| `rotation_mrad` | float | 0.0 |
| `scale` | float > 0 | 1.0 |
| `shear_mrad` | float | 0.0 |
| `exposures` | [Exposure] | [] |

`height.mode` "constant" uses `wd_mm`; "map" uses `points` = [[x CCS µm, y CCS µm, WD mm], …].

Exposure (`"type": "exposure"`):

| Key | Type | Default | Notes |
|---|---|---|---|
| `chip` | str | "" | overwritten by the chip it is stored in |
| `path` | str | "" | "" = alignment only |
| `top` | str | "" | "" = the only top cell |
| `layers` | null / [int or [int, int]] | null | null = all |
| `offset` | [x, y] µm | [0, 0] | GDS origin in CCS |
| `field_placement` | str | "lower_left" | `lower_left`, `centre`, `bbox` (a file without it: `bbox`, or `centre` with `cell_origin` true) |
| `dose_uC_cm2` | float > 0 | 300.0 | |
| `step_nm` | float > 0 | 20.0 | nominal |
| `order` | str | "serpentine" | `ORDERS` |
| `global_align` | bool | false | |
| `global_markers` | [[x, y]] CCS | [] | 2–4 |
| `local_align` | bool | false | |
| `local_markers` | [[x, y]] CCS | [] | |
| `view_um` | float | 10.0 | Marker view |
| `align_tolerance_um` | float > 0 | 0.5 | |
| `array` | bool | false | |
| `array_n` | [int, int] | [2, 2] | ≥ 1 |
| `array_pitch` | [dx, dy] µm | [10, 10] | |
| `array_dose_step` | float | 0.1 | Δ |
| `array_same_field` | bool | true | |
| `array_centered` | bool | false | |

Older files that also say version 7 but have `reuse` (beam calibration) and `skip`, `map_current`, `use_saved_map` (beam current) instead of `mode` load without a message, and both steps fall back to *Measure* / *Measure at centre* (known bug 2).

### litho.json

`%APPDATA%\easyEBL\litho.json` (Windows), else `~/.config/easyebl/litho.json`; `EASYEBL_LITHO_SETTINGS` overrides. One shared instance per process (`LithoSettings.shared`; also the Microscope window's). Loaded once; an unreadable file or invalid value falls back to the default **silently**, key by key, and the next save overwrites the file. Edit by hand only with the program closed.

| Key | Type | Default |
|---|---|---|
| `stage_positions` | [{`name`, `x`, `y`, `role`}] SCS µm | Calibration sample (`calibration`, 0, 0); Faraday cup (`faraday`, 0, 0); Stage center (`centre`, 60000, 25000); the user's: role "" |
| `stage_tolerance_um` | float | 1.0 |
| `beamcals` | [BeamCalibration] | []; one per field size + magnification |
| `field_sizes` | [{`name`, `magnification`, `wd_mm`, `rotation_deg`, `beamcal_config`, `fieldcal_config`}] | 100 / 250 / 500 µm; the two configs: tables above |
| `fieldcals` | {field size name: FieldCalResult} | {} |
| `fieldcal_config` | older files only: what every field size without its own starts with | – |
| `current_maps` | {field size name: {`points_um`, `percent`, `reference_pa`, `field_um`, `measured`}} | {} (`ratio` also read) |
| `last_dir` | str | "" |
| `sample_stages` | {name: diameter mm} | 15mm Hitachi mount 15, 40mm Hitachi mount 40, 150mm Wafer mount 150 (display only) |
| `sample_stage` | str | "15mm Hitachi mount"; "" = none |
| `r_direction` | 1 / −1 | 1 (Align Rotation) |
| `cup_current_pa`, `cup_current_time` | float / null | null; last Faraday cup reading, epoch seconds |

- BeamCalibration: `sx`, `sy`, `shear` (rad), `k`, `cubic` [8], `quad` [6], `skip_left_um`, `rotation_mrad`, `shift_um`, `rms_um`, `max_um`, `pitch_um`, `field_um`, `pixels`, `used`, `condition`, `created`, `position`, `name`, `typed`, `residual_xy_um`, `residual_um`.
- FieldCalResult: `stage_to_beam` [2 × 2], `condition`, `field_um`, `position`, `residual_um`, `n_images`, `timestamp`, `shifts`, `predicted`, `quality`, `rejected`, `drift`, `pixel_um`, `problem`, `beamcal_id`, `typed`.
- `condition`: `magnification`, `preset`, `wd_mm`, `field_size`; matched by magnification and field size only.
- Field sizes…: NaN = none; typing a value stores a *typed* calibration; sx, sy, shear go together. Renaming keeps the calibrations; changing the **magnification** leaves them without effect (they match by it).
- Field sizes… is not modal: measuring stores its table first (`_calibrate_row`), then it is locked (`set_running`) and shows the result (`set_stored`; cells edited keep their text).
- Field sizes… errors: `Row {n}: ×{m} is not a magnification the SEM accepts`; `Row {n}: a name, a whole magnification, a WD in mm and a scan rotation in degrees`; `Row {n}: the nominal WD must be 4–60 mm (got {x})`; `Row {n}: the scan rotation is whole degrees −180 … 359 (got {x})`; `Row {n}: type the beam sx, sy and shear together (or NaN in all three)`; `Row {n}: the beam sx and sy are above 0`; `Two field sizes have the same name`.

### Validation messages

`plan()` collects warnings per step; those beginning `ERROR: ` are errors and block the run.

Blocking (`LithoWindow.run_problems`):

| Message | Cause / fix |
|---|---|
| `no field calibration for field size {fs}: measure it (its Field setting's Field calibration, or Calibration → Field sizes…) or type its rotation there` | none for this name and magnification; 0 may be typed |
| `no beam calibration for {cond}: set its Field setting's Beam calibration to Measure (or Off), or type one (Field sizes…)` | |
| `no beam calibration stored for field size {fs}: measure one (Beam calibration: Measure) or type it (Field sizes…)` | mode *Use stored*, nothing stored |
| `no beam calibration for {cond}: run its Field setting first` | run from an Exposure, nothing stored |
| `no beam current map saved for field size {fs}: measure one (Beam current: Measure beam current map)` | mode *Use saved map* |
| `no beam current: measure it (its Field setting's Beam current measurement) or type it there` | mode typed, 0 pA |
| `the array's dose factors go below 0 (dose factor increment)` | Δ too negative |
| `the Global Align markers span {w} × {h} µm: they do not fit in one field ({f} µm)` | closer markers or a larger field |
| `no field size named '{n}'`; `a Field setting has no field size` | renamed or deleted: choose again in the tree |
| `chip {c}: no focus (WD) set`; `chip {c}: a height map needs at least 3 points (has {n})`; `chip {c}: the height map points lie on one line` | chip → Focus |
| `the Faraday cup's position is not recorded (Stage positions → Faraday cup)`; `no calibration sample` | not reachable with litho.json positions (known bug 7) |

Warnings (run possible after "Run anyway?"):

| Message | Meaning |
|---|---|
| `no beam preset named '{p}' in the microscope module` | the step will fail |
| `no field size chosen`; `no field size named '{fs}' (Field sizes…)` | |
| `field size {fs}: ×{m} is not a magnification the SEM accepts (nearest: ×{k})` | |
| `ScheduleError: GDS file not found: {path}`; `ScheduleError: GDS file could not be read: {path}`; `GDSError: cell '{top}' not found`; any `{Type}: {text}` | planning failed; the run will fail at that step |
| `no fields: the GDS has no non-empty top-level cells` | empty file or wrong layers |
| `alignment only, but no markers`; `no GDS file and no Global Align: the step does nothing` | |
| `no chip named '{c}'`; `no chip` | |
| `Global Align needs 2–4 markers (has {n})`; `two Global Align markers are at the same position` | the run fails in the fit (known bug 13) |
| `Local marker ({x}, {y}) is in no field's field of view` | not used |
| `Local marker ({x}, {y}) is only in the Global Align field {f}: not used` | |
| `Local marker ({x}, {y}) is not used: its field(s) {names} have another` | |
| `{n} field(s) without a Local marker: {names}` | written without a shift |
| `the marker view is wider than the field` | |
| `layer {l}: {n} shape(s) with datatype 0 among dose-encoded datatypes → dose 0, not written` | |
| `field {f}: pattern outside the field of view: {a} of {b} vertices outside the field: extends to ±{x} µm, the field is ±{y} µm` | such a field is asked about / skipped at run time, never written in part |
| `field {f}: WD {x} mm outside 4–60 mm (the height map?)` | extrapolated plane |
| `field {f}: stage target below 0 (the stage refuses negative coordinates)` | chip origin or mirror |
| `the point step written is more than 2× off the nominal {s} nm (the dwell rounded to whole samples at {r} MS/s): … – change the beam current, the dose or the nominal step` | |

File and value errors:

- `not an easyEBL schedule file`; `schedule file version {v} is not supported (this program reads version 7 only)`; `not a schedule file: {json error}`; `unknown operation type '{t}'`; `a field setting's {key} is a {type}`
- `dose and step must be positive`; `the alignment tolerance must be positive`; `an array needs at least 1 × 1 copies`; `the array's dose factors would go below 0`; `a chip's scale must be positive`
- `order must be one of serpentine, least_travel, as_is, y, size, dose, layer (not '{x}')`; `beam calibration mode must be one of off, measure, stored (not '{x}')`; `beam current mode must be one of typed, centre, map, saved_map (not '{x}')`
- `the beam current cannot be negative`; `the beam current map needs at least 2 × 2 points, an extent of 0–100 % of the field and ≥ 16 pixels`; `the beam current step needs a positive view, ≥ 16 pixels and ≥ 1 reading`
- `a chip named '{n}' exists already`; `a chip needs a name`

Chip editor: `the stage position is not known (microscope not connected?)`; `the working distance is not known (microscope not connected?)`; `the chip height was recorded at Z {a} µm, not at the field size's Z {b} µm: record it again with the stage at Z_cal`; `a point is X, Y in µm and the WD in mm`.

### Runtime errors

| Message | Meaning |
|---|---|
| `StageError: the stage is at ({x}, {y}) µm, {e} µm from the target ({X}, {Y}) (tolerance {t} µm per axis)` | X/Y check after a move |
| `StageError: Z would move by {d} µm (from {a} to {b}), more than the schedule allows ({l} µm): check Z_cal` | Schedule settings… → Largest Z move |
| `StageError: stage Z {z} µm is below 0 (Z_cal wrong?)`; `the stage Z is not known`; `the stage Z reads {a} µm after the move, not {b}` | |
| `StageError: the stage position could not be read`; `the stage position is not known after the move` | |
| `LinkProblem: the microscope link is the SEM link not connected ({why})` / `… the stage link not connected ({why})` | reply lost, cable, power |
| `the stage is at Z {z} µm, not at the field size's Z {zc} µm (the chip heights are WDs at that Z)` | run from an Exposure |
| `the stage Z or the field size's Z is not known` | |
| `the stage Z changed during the focus 3 times in a row (last {z} µm, not {zc} µm): is the stage drifting?` | |
| `the focus did not reach the chips' WD {T} mm within {n} tries (last {w} mm, tolerance {t} µm): check the stage Z` | |
| `the stage Z cannot be read after the focus`; `the working distance cannot be read after the focus`; `the WD after the focus ({w} mm) is outside 4–60 mm` | |
| `no beam current measured yet: run the Field setting (or set its Beam current to Use typed value)` | run from an Exposure |
| `no beam calibration for {cond}: run the Field setting first`; `no beam calibration stored for {cond}`; `no beam calibration for {cond}: add a Beam calibration step or type it (Field sizes…)` | |
| `no beam current: measure it or type it (the Field setting's Beam current)` | |
| `the Exposure has no fields`; `the Global Align markers are not inside one field` | |
| `the scan rate {r} MS/s (the schedule's vector_settings) is above the DAQ's output limit {l} MS/s` | |
| `OutOfFieldError: {n} point(s) outside ±10 V (max \|V\| = {v} V); pattern does not fit the field` | every compiled point is checked |
| `ValueError: Global Align needs 2 to 4 markers`; `the Global Align markers must be distinct`; `degenerate point set for affine fit (collinear points)` | 3–4 markers on a line |
| `no microscope: the magnification cannot be set` (also: the working distance, the scan rotation, the beam preset cannot be recalled); `the microscope is not connected`; `no stage (microscope not connected)` | `BackendHardware` |
| `no beam preset named '{n}' (Microscope → Beam presets…)` | |
| `stage busy: {why}`; `another stage move did not end`; `aborted while another stage move was in progress` | |
| `MotionError: move did not complete: …`; `stage did not settle within 30 s: … off` | `easyebl/microscope/stage.py` |
| `no {n} px scan fits the deflection range at this speed` | |
| `the SEM imaging window is not available for mark picking`; `cannot open the SEM imaging window` | |
| `the SEM could not be switched to external scan: not exposing` | external-control wiring / configuration |

Abort reasons (state aborted): `aborted`, `exposure aborted`, `focus cancelled`, `beam calibration discarded`, `field calibration discarded`, `Faraday cup centre not clicked`, `Global Align not confirmed`, `pattern outside the field of view`, `{marker kind} cancelled`.

Notices (information box *Stage Z*; nothing to decide): `Step {n}: the stage Z was {a} µm, not the field size's Z {b} µm – moved it to {b} µm before the Exposure (the chip heights are WDs at that Z).`; `… before the focus on the calibration grid.`; `Step {n}: the stage Z moved to {a} µm during the focus – moved it back to {b} µm; focus again (the last focus was at the wrong height).`

### Log (Messages dock)

Format `HH:MM:SS  {text}`; last 2000 lines, in memory only.

| Line | Meaning |
|---|---|
| `run from step {n}[ to {m}]` | run started |
| `step {n}: magnification ×{m} (field size {fs})` | missing = it was right already (also for the next three) |
| `step {n}: scan rotation {a} → {b} (field size {fs})` | |
| `step {n}: stage Z {a} → {b} µm (field size {fs})` | |
| `step {n}: WD {a} → {b} mm (more than 2 mm from field size {fs}'s nominal WD)` | |
| `step {n}: field size {fs} (×{m}), Z {z} µm, WD {w} mm` | column set |
| `step {n}: ×10000 on '{name}': auto focus and stigmation` (by hand: `…: focus and stigmate by hand`) | |
| `step {n}: the grid in focus at WD {w} mm` | WD0 |
| `step {n}: the grid in focus at WD {w} mm, within 2.00 µm of the chips' WD {T} mm: calibrated at Z_cal` | no Z iteration |
| `step {n}: try {k}: Z {z} µm, in focus at WD {w} mm ({d} µm from {T} mm)` | iteration |
| `beam calibration: imaging {f} µm at {px} px ({p} nm pixels), {speed} (≈ {t} min), grid pitch {g} µm` | |
| `beam calibration: sx {a} ppm, sy {b} ppm, shear {c} mrad, distortion ≤ {d} nm (…), rms {e} nm (saved for {cond})` | accepted and stored |
| `step {n}: beam calibration off: the identity (the nominal beam) for {cond}` / `… fell back: …` | |
| `step {n}: the stored beam calibration for {cond}: {text}` | |
| `step {n}: WARNING the refused beam calibration is used (override): {why}` | Use anyway |
| `step {n}: stage → Faraday cup ({x}, {y}) µm (Z stays)` | |
| `step {n}: cup centre at ({x}, {y}) µm in the field: beam parked, reading` | |
| `beam current measured: {I} pA (the following Exposures' dwell)` | |
| `step {n}: map point {k}/{N} at ({x}, {y}) µm: {I} ({p} %)` | |
| `step {n}: {D} µC/cm² at {I} pA: dwell {t} µs/point ({s} samples at {r} MS/s), point step {p} nm (nominal {q} nm)` | the parameters written (dose factor 1) |
| `step {n}: the dwell corrected point by point by the beam current map (current {lo} … {hi} % of the centre's; whole samples, the point step kept)` | map in force |
| `step {n}: streaming at {r} MS/s ({t} µs / sample)` | |
| `step {n}: field {f} ({k}/{N}): stage → ({x}, {y}) µm, WD {w} mm` | |
| `step {n}: Global Align, global marker {j} – markers off the prediction by ({dx}, {dy}) µm (stage)` | pass 1, SCS |
| `step {n}: Global Align, confirmation – markers off the prediction by …` | pass 2 |
| `step {n}: Global Align confirmed: passes {a} and {b} agree within {d} µm (tolerance {t} µm)` | |
| `step {n}: WARNING Global Align not confirmed, continued anyway (override)` | |
| `step {n}: chip {c}: rot {a} mrad, scale {s}[, stretch {b}‰, shear {d} mrad], origin ({x}, {y}) µm[, rms {r} nm]` | new chip map |
| `step {n}: the Global Align markers are in no field: Field 0 (Global Align) at CCS ({x}, {y}) µm` | |
| `step {n}: stream: output buffer {b} s, least queued {q} s, longest host gap {g} ms[, aborted: output stopped at once]` | least queued near 0 = risk of an underrun |
| `schedule finished ({n} steps)[, {k} error(s) ignored: …]` | preceded by `stage parked at the Faraday cup '{name}'` |
| `WARNING the stage was not parked at the Faraday cup` | Ignore at parking |
| `microscope link reconnected: {found}`; `WARNING the microscope link could not be reconnected: {why}` | |
| `validate: {n} steps, no warnings`; `validate: step {n}: {warning}` | F7 and every run |
| `reading {files} ({MB} MB) in the background …`; `{files} read in {t} s`; `reading {files} failed: {why}` | |
| `stage → {where}`; `stage at {where}`; `ERROR stage move: {Type}: {why}` | Move stage…, Go to |
| `litho settings not saved: {why}` | litho.json not writable |

### Threads, processes, run lock

| Thread / process | Work |
|---|---|
| GUI thread | window, planning, GDS < 20 MB, dialogs; runner requests through `GuiBridge.call` |
| `litho-run` | the run, compiling, feeding the DAQ |
| `litho-fieldcal` | field calibration |
| `litho-goto` | Move stage…, Go to |
| `litho-gds-read` | large GDS files |
| `raster*` (≤ 16) | plot drawing |
| `beamcal*` (≤ 8) | grid fit, only without numba |
| worker processes | spawned pool of `max(1, logical CPUs // 2)` (≤ 61 on Windows), started at the first run (`parallel.py:warm`), kept until the program ends; compile jobs ≥ `PARALLEL_POINTS = 1_000_000` points through shared memory; unavailable → compiled in the program's own process |

- One run or calibration at a time per window; New, Open, editing, calibration and Run actions are disabled meanwhile.
- Run lock (`LithoWindow.runLock` → `easyebl/app/mainwindow.py:_connect_run_lock`): "run" disables HV, magnification, WD / focus, stigmator, beam current, presets, AGA, auto focus / stigmation and Align Rotation in the Microscope panel and the SEM tab; brightness / contrast, ABC and beam zoom stay free. "focus" (while the focus prompt shows) frees WD, focus, stigmator, A. F. and A. Stig. Panel text: `Schedule: column locked` / `Schedule: focus and stigmate by hand`. It locks the GUI only, not the SEM's own panel.
- Progress dialog after `BUSY_DELAY_MS = 500`: `Reading {file}`, `Preparing field …`, `Compiling field {f} ({k}/{N}): {n} shapes` (writing order to 10 %, filling areas to 35 %, compiling samples to 100 %); *Abort run*.
- Every programmed stage move shows the modal *Stage moving* dialog with STOP; STOP makes the move fail → error box.

### Menus and shortcuts (Lithography window)

| Menu | Actions |
|---|---|
| Schedule | New Ctrl+N; Open… Ctrl+O; Save Ctrl+S; Save as… (platform shortcut); Validate F7; Run F5; Run from the selected step Shift+F5; Pause after this step; Abort; Reset the alignment of all chips |
| Step | Add Exposure Ctrl+E; Add Exposure of a GDS file… Ctrl+I; Add Chip; Add Field setting; Duplicate Ctrl+D; Delete; Move up Ctrl+Up; Move down Ctrl+Down; Move pattern… Ctrl+M |
| Calibration | Run the selected Field setting's steps only Ctrl+K; Field sizes… (with Field calibration setting…, Field calibration result…, Beam calibration setting…); Forget the beam calibration of this field size; Forget the field calibration of this field size |
| View | Zoom to all Ctrl+0; Zoom to the selected step Ctrl+9; Show as the SEM image (flip mirrored stage axes) |
| Stage | Move stage…; Go to the selected step's first field; Sample stages…; Exchange position…; Stage settings… |
| Toolbar | Zoom to pattern; Move pattern; Move stage; Show Stage; Color by Field; Color by Dose; Simulate write (1×, 10×, 100× default, 1000×); Show dots |
| Plot | right click: Move stage…, Move pattern…, Zoom to all; left click on a field selects its Exposure; pick mode: snaps within 12 px (`SNAP_PX`) to polygon corners / centres of any layer, Shift-click = the point itself, Esc or right click ends |
| Schedule panel | Add ▾, Dup, Del, ▲, ▼, Schedule settings…, Clear Measured Current, Run, Run from selected, Pause, Abort |

- New chip: origin = present stage position, no WD (shown as 0.0000 mm): a run that exposes it is refused until one is set.
- *Move stage…* moves X / Y only: to the click, *To* / *By* typed chip or stage coordinates, to a marker, to a stage position. Opened by right click it starts at *To the clicked position*, else at *By*. Chip coordinates use the map in force of the chip chosen at the top (`ChipTransform`: nominal or Global Align); *By* uses its linear part only, so chip +X is stage −X with mirror X on; without a chip it uses the stage axes' mirror, and *To* offers stage coordinates only. *Go to* (height map point) and *Go to the selected step's first field* also set Z = Z_cal and the WD.
- Plot: green FoV solid = field calibration valid at the present magnification; dashed "FoV (inferred)" = rotation from the calibration of the closest magnification, or the stage axes only; red = SEM window's scan area; gray = GDS content; magenta = Global, cyan = Local markers.
- Simulate write sends nothing to the hardware.

### Known bugs and traps (proven in this version's code)

1. *(Fixed after 0.9.5.)* **Focus tolerance fixed at 2 µm**: the depth of focus and the fine-focus step were never found (a wrong import in `module/hardware.py`). They are used now, with 2 µm as the smallest tolerance.
2. **Older version-7 files change steps silently.** `Operation.from_dict` drops unknown keys; `reuse`, `skip`, `map_current`, `use_saved_map` are not converted to `mode` although the version number is the same. `"skip": true` opens as *Measure at centre*; "reuse" opens as *Measure*. After opening an older file check both steps and save. `python -m easyebl.litho.demo` writes the demo files anew.
3. **Abort during a stage move ends as failed.** `BackendHardware.move_stage` raises `CancelledError`; `_guard` treats it as an error which the abort answers; final state `failed`, message `step {n}: CancelledError: stopped`.
4. **After an aborted run, stage moves from the Lithography window stop by themselves.** `GuiBridge.cancelled` is set by Abort and cleared only by the next `run` / `run_field_calibration`; until then *Move stage…*, *Go to* and *Go to the selected step's first field* call `StageControl.stop` ≈ 0.1 s after starting: `ERROR stage move: CancelledError: …`. Workaround: move from the Microscope's Stage tab, or restart the window; a started run clears it.
5. **Run from selected refused with Beam calibration Off.** `LithoWindow.run_problems` wants a stored beam calibration; `ScheduleRunner._resume_column` would use the identity. Workaround: run from the Field setting, or type sx = 1, sy = 1, shear = 0 in Field sizes….
6. **Measured current and map not tied to a field size.** `LithoWindow.measured_pa` / `measured_map` are single values: after measuring in Field setting A, *Run from selected* at an Exposure of B uses A's current (and map in mode `map`), and B's planned dwell shows it. Workaround: run B from its Field setting.
7. **Faraday cup / calibration sample never set is not detected.** Both exist from the start at (0, 0); `faraday_problem` tests only for None, `calibration_problem` only for a missing entry. The run drives to X 0, Y 0: for the grid, for the current, and for parking after **every** successful run.
8. **The chip focus does not follow a field size change** (`ScheduleTab._field_size_chosen`) nor a chip moved to another Field setting. `plan` and `run_problems` do not check `z_um`; only the chip editor warns. The run then uses the old WD, or stops in the beam calibration with "Z would move by …". Re-record with *Set* at the new Z_cal (typing a WD keeps the old `z_um` and the warning).
9. **"Forget the beam calibration of this field size" works only with the column at that field size's magnification** (`LithoWindow.forget_beamcal` uses the present magnification); otherwise nothing happens, without a message. Use Field sizes… → NaN in sx, sy, shear.
10. **A changed Scan rotation does not invalidate the field calibration.** `Condition` has no rotation; the old stage ↔ beam rotation stays in force although the scan is turned. Repeat the field calibration after changing it.
11. **Unreadable GDS ≥ 20 MB: endless retry.** `_gds_loaded` plans again after a read error, finds the file unread and starts again: repeated `reading … failed: …`. Fix or remove the file / Exposure.
12. **Pause acts earlier than its menu text "Pause after this step" says**: between fields, after picks, while compiling.
13. **1 or > 4 Global markers are only a warning** (possible by editing JSON; the editor offers 2–4): the run fails with a ValueError after markers were picked.
14. **Stale status texts.** "focus and stigmate by hand at ×10,000" and "ERROR – waiting for you: …" stay in the status bar until the next field event or the end of the run, also during the grid image, fit and current measurement. The menu's *Pause after this step* stays checked when a run ends while paused, although the next run is not paused.
15. **A stored beam calibration with `"condition": null`** (old / edited litho.json) makes Measure, Off and fallback fail: `AttributeError: 'NoneType' object has no attribute 'matches'`.
16. **Same-field arrays are clipped at the field's edge without a warning**; only the plot shows it.
17. **Wrong built-in texts**: the *Show dots* tooltip (shots "compiled once … kept in memory"; they are computed for the view only); the `coords.py:StageAxes` docstring (mirror sign reversed; the formulas and the Stage settings dialog agree with this document).

### README statements that differ from the code

| README | Code |
|---|---|
| Beam calibration and Beam current have their own check box to skip them; beam calibration off = the stored one is used | only Beam setting has a check box; the others have modes; Off = identity, *Use stored* = stored |
| `D⁻¹` by 4 fixed-point steps (twice) | until < 1e-7 µm, at most 30 steps |
| Run position tolerance "default 0.5 µm" (Stage section, last bullet) | 1.0 µm (as the bullet before it says) |
| "no Faraday cup recorded: the stage stays"; a run is refused without a calibration sample | both positions always exist, (0, 0) when never set |
| focus tolerance: quarter of the depth of focus, at least 4 fine-focus steps | 2 µm (bug 1) |
| "Not implemented yet: … a measured beam current" | implemented |
| "*Discard* fails the step" | only for a refused fit; discarding a good one aborts the run |

### Symptom → cause → fix

| Symptom | Cause | Fix |
|---|---|---|
| Refused: "no field calibration for field size …" | none for that name and magnification | set the Field setting's Field calibration to Measure, or type the rotation in Field sizes… |
| Run from selected refused: "no beam calibration for … run its Field setting first" | nothing stored, or mode Off (bug 5) | run from the Field setting; or type 1 / 1 / 0 |
| "no beam current measured yet …" | run from an Exposure in a new session or after Clear Measured Current | Ctrl+K first, or *Use typed value* |
| "schedule file version 3 is not supported …" | old format | build it again; there is no converter |
| An old schedule suddenly measures grid and current | bug 2 | set both modes, save |
| Stage goes to X 0, Y 0 | Faraday cup or calibration sample never set (bug 7) | set both in the Microscope's Stage tab |
| Faraday cup not found | wrong position, cup not fully in view, low contrast | check the position, *Image width*, contrast; or click the centre |
| "the picoammeter reads no beam current …" | beam off or blanked, beam not in the hole, meter fault | check them; Retry or the typed value |
| Images / markers mirrored in X | stage mirror wrong | Hardware → Configure… (S-3000: X on, Y off), reopen the window, repeat the field calibration |
| Fields turned against their grid (stitching errors along the edges) | field calibration missing the present rotation; *Scan rotation* changed (bug 10) | repeat the field calibration |
| Wrong pattern scale without alignment | beam calibration Off, old or typed | measure it at this field size |
| Markers far from the prediction | chip origin wrong, alignment reset, mirror or rotation wrong | correct the origin / Move pattern…; larger *Marker view* |
| Global Align passes disagree | drift, charging, imprecise picks | Repeat; better focus; then raise the tolerance |
| Global Align rms is 0 | 3 markers determine the affine exactly | use 4 markers for a check |
| Local marker's field shows "—" | in no field's view, only in the Global Align field, or the field has another | see the warning; move or remove it |
| Later fields misplaced after *Ignore* | the Global Align field was ignored | abort; repeat with alignment |
| "pattern outside the field of view" | cell larger than `K / magnification`, or alignment / beam calibration enlarges a tight one | larger field size or smaller cells, leave a margin |
| Array copies cut off | same-field array clipped at ±field/2 | switch *Array within the same field* off, or a smaller pitch |
| Shapes not written (gray) | in the top cell beside references; layer not selected; datatype 0 on a dose-encoded layer | put them in a cell; correct *Layers* / datatypes |
| Whole layer badly underexposed | one non-zero datatype makes the layer dose-encoded | datatype 1000 = factor 1 for its shapes |
| An edited GDS is not used | cached | ⟳ next to the file |
| Point step orange / "more than 2× off" | dwell below 5 samples at this current | larger nominal step, less current or more dose |
| Point step differs from the typed one | by design: scaled to whole samples, dose exact | read the dwell line in the log |
| Dwell not corrected across the field | no map in force (mode, fallback, or none measured this session) | *Use saved map and measure at centre* |
| "no grid found in the image (lattice peak …)" | not on the grid, defocused, wrong pitch | check position, focus, *Grid pitch*; Retry |
| "the grid does not fit well (rms …)" | vibration, charging, low contrast, line-start settling | slower scan, more frames, larger *Skip the left edge*; Use anyway = logged override |
| "Z would move by …, more than the schedule allows" in the beam calibration | chip WD far from the grid's (often bug 8) | record the chip focus again at Z_cal; raise *Largest Z move* only when the Z is really safe |
| "the focus did not reach the chips' WD …" | hand focus scatter above 2 µm, Z not following | compare the WDs in the log; more tries |
| Box *Stage Z* appears | Z was moved by hand or drifted; already corrected | OK; find the cause when repeated |
| Status asks for a focus but there is no prompt | stale text (bug 14) | see the log and the calibration window |
| Black SEM image at a marker request | scan not started by design | Single or Loop, click, Confirm |
| Stage stops right after *Move stage…* | a run was aborted before (bug 4) | Stage tab of the Microscope |
| "failed – CancelledError" after Abort | bug 3 | none needed |
| "Reconnect and retry" fails again | port, cable or instrument off | check it; the box names the link log |
| Window frozen while choosing a GDS | read on the GUI thread | wait |
| Log repeats "reading … failed" | bug 11 | correct the file or remove the Exposure |
| Extra python processes | compile workers | normal |
| Settings or calibrations back to defaults | litho.json unreadable, not writable, or `EASYEBL_LITHO_SETTINGS` points elsewhere | restore a backup with the program closed |
| Calibrations "NaN" after editing a field size | magnification changed | set it back or calibrate again |
| FoV dashed "(inferred)" | no field calibration at the present magnification | display only |
| Chip alignment gone | program restarted, schedule opened, Reset | alignments last for the session; align again |
| Pause does not stop the beam at once | the field being streamed is finished first | Abort stops it |

## HAL, core and imaging

Scope: `easyebl/core`, `easyebl/hal` (without DP5 / MCA), `easyebl/imaging`, `easyebl/alignment`, `easyebl/gui`. Version `0.9.5`, Python ≥ 3.10. References are `file.py:symbol`. Where README, docs or UI text contradict the code, the code's behaviour is given here (list near the end).

### Module map

| Path | Role |
|---|---|
| `core/transforms.py:AffineTransform` | immutable 3×3 homogeneous 2-D affine, `p' = A·p + t`; `a @ b` = apply b, then a |
| `core/calibration.py:FieldCalibration`, `OutOfFieldError` | µm field coordinates → deflection volts |
| `core/waveform.py:OutputChunk` | one block of sample-clocked output; `rechunk`, `concat_chunks`, `chunk_arrays`, `total_samples` |
| `hal/config.py:DAQConfig` | channels, limits, rates, buffers |
| `hal/wiring.py:Wiring`, `USB6363`, `WiringIssue` | signal → channel map of Hardware → Configure… → Wiring, with checks |
| `hal/backend.py:DAQBackend` | abstract backend, `StreamMonitor`, `StreamResult`, `BackendCapabilities`, exceptions, output tap |
| `hal/nidaq.py:NIDAQBackend` | NI-DAQmx implementation |
| `hal/simulated.py:SimulatedBackend`, `SimParams`, `DoseMap`, `ImageSample` | simulated DAQ + SEM |
| `hal/manager.py:DAQManager`, `DAQHandle`, `Lease`, `BeamState` | sharing, claims, leases, connection, safe state |
| `hal/connection.py:ReconnectWatchdog` | DAQ reconnect thread |
| `hal/devlock.py:DeviceLock` | one easyEBL process per physical DAQ |
| `hal/priority.py:feeding_thread`, `set_thread_priority` | Windows thread priority 2 (HIGHEST), GIL switch 1 ms |
| `hal/picoammeter.py:Keithley486`, `SimulatedPicoammeter`, `BeamCurrentMonitor` | beam current |
| `hal/scanmonitor.py:ScanTap`, `PersistenceAccumulator`, `ScanMonitorWorker` | XY persistence display data (no Qt) |
| `imaging/raster.py:RasterConfig`, `RasterPlan`, `LineAssembler`, `RasterImager` | raster geometry; blocking acquisition (marker aligner, scripts) |
| `imaging/engine/settings.py` | `SCAN_SPEEDS`, `RESOLUTIONS`, `AI_RANGES_V`, `EngineOptions`, `valid_rates` |
| `imaging/engine/source.py:FrameSource` | per-line waveform templates; exact voltage check |
| `imaging/engine/program.py:StreamProgram`, `Directive`, `CaptureRequest` | generator feeding one continuous stream |
| `imaging/engine/assembler.py:StreamAssembler`, `SampleRing`, `ImageAccumulator`, `CaptureAccumulator` | AI samples → rows, running average, capture average |
| `imaging/engine/frames.py:Frame`, `FrameSlot`, `EventBus`, `EngineState` | published results |
| `imaging/engine/core.py:ImagingEngine`, `EngineStatus` | scan thread, thread-safe commands |
| `imaging/export.py` | `auto_levels`, `write_png`, `write_tiff16`, `save_frame` |
| `imaging/autotune.py:AutoTuner`, `AutoTuneOptions`, `sharpness` | easyEBL's own auto focus / stigmation |
| `imaging/align_rotation.py:align_rotation`, `AlignRig` | stage R alignment with the Faraday cup |
| `imaging/beam_current.py:read_current_at` | park the beam at a field point, read the picoammeter |
| `imaging/cli.py:ImagingShell` | text commands for the engine (Python scripting; not an installed command) |
| `imaging/sem/window.py:SEMWindow` | the SEM tab |
| `imaging/sem/view.py:SEMImageView`, `panels.py`, `display.py:ContrastBrightness` | image view, control panels, display levels |
| `imaging/sem/advanced.py:AdvancedDialog`, `align.py:SEMAlignRig`, `recorder.py:SEMRecorder` | Advanced…, Align R on the real stage, video |
| `alignment/aligner.py:MarkerAligner`, `matching.py`, `fitting.py:fit_transform` | NCC template matching, transform fits |
| `gui/busy.py:BusyDialog`, `gui/scanmonitor.py:ScanMonitorWidget`, `gui/icons.py`, `gui/splash.py:Splash` | shared widgets |
| `app/backend.py:SystemBackend._open_daq` (outside scope) | builds backend + manager + engine from `system.json` |

- Layering: application modules never touch a backend; everything goes through a `DAQHandle`.
- The SEM window never talks to the DAQ: engine commands are validated and stored, images are polled.

### Coordinates, field calibration, volt mapping

- Field coordinates: µm, origin at the field centre, +x right, +y up. Image row 0 = top.
- `FieldCalibration(field_size_um=100.0, v_full_scale=10.0, correction=identity, invert_x=False, invert_y=False, name="", swap_xy=False)`.
- `volts = nominal ∘ correction (µm)`; `volts_per_um = k = 2·v_full_scale / field_size_um`.
- Without swap: `Vx = ±k·x'`, `Vy = ±k·y'`. With `swap_xy`: `Vx = ±k·y'`, `Vy = ±k·x'`. `invert_x` flips the X **output**, `invert_y` the Y output (both after the swap).
- `um_to_volts(points, check=True, limit_v=None)`: limit defaults to `v_full_scale`, relative tolerance 1e-9 → `OutOfFieldError` "`N point(s) outside ±L V (max |V| = M V); pattern does not fit the field`".
- `with_additional_transform(t)`: `correction @ t` (design → field prepended).
- `dac_step_um(bits=16, ao_range_v=10)` = `(2·range/2^bits)/k`; a 100 µm field at ±10 V: 1.53 nm.
- `AffineTransform.from_params`: `T @ R @ Shear @ S`. `decompose()`: tx, ty, rotation_rad, sx, sy, shear.
- Errors (`ValueError`): "`field_size_um must be positive`", "`v_full_scale must be positive`", "`AffineTransform matrix must be 3x3`", "`last row of an affine matrix must be [0, 0, 1]`".

Global magnification model (`microscope/coupling.py:FieldScale`):

- `field_um = K / magnification`; `um_per_volt = K / mag / (2·v_full_scale)`.
- `K` default 100 000 µm at ×1 (100 µm at ×1000); manual magnification default 1000.
- Stored as `field_at_1x_um` and `manual_magnification` in `%APPDATA%\easyEBL\microscope.json`.
- With a simulated DAQ or a simulated microscope K lives in memory only, lost at restart (by design).
- Magnification: the SEM's when reported, else the manual one. On a change the engine gets `set_calibration(cal, scale_scan=True)`: width, height and centre scale with the field, the zoom factor stays.
- `calibrate(measured, true)`: `K *= true/measured`. Errors: "`both lengths must be positive`", "`the field at ×1 must be positive`", "`the magnification must be positive`".
- Scan orientation (invert / swap) is set in Configure…, not in the calibration tab.

### Output streams

- `OutputChunk(x, y, blank, markers)`: equal-length 1-D arrays. x, y in volts (float64). `blank` True = blanked (logical). `markers`: logical name → bool.
- Errors: "`x, y and blank must be 1-D arrays of equal length`", "`marker 'NAME' length mismatch`", "`size must be positive`".
- A stream is an iterable of chunks plus a sample rate; all timing is in samples of one clock. Polarity and physical lines are applied only in the backend.
- `rechunk(chunks, size)` re-slices to exactly `size` (the last one may be shorter). `concat_chunks` fills a missing marker with False.

### DAQConfig

`hal/config.py:DAQConfig`. The class defaults describe a USB-6341-like board. The program normally does **not** use them: `DAQSection.preset` defaults to `"usb6363"` → `DAQConfig.usb6363()`.

| Field | Class default | `usb6363()` | Meaning |
|---|---|---|---|
| `device` | `"Dev1"` | argument | DAQmx device name (exact, as in NI MAX) |
| `ao_x` / `ao_y` | `ao0` / `ao1` | same | deflection outputs |
| `ao_limit_v` | 10.0 | 10.0 | hard limit of every AO sample, also the AO channel range |
| `scan_limit_v` | 10.0 | 10.0 | ± = full field; `full_scale_v = min(scan_limit_v, ao_limit_v)` |
| `blank_line` | `port0/line0` | `port0/line23` (P0.23) | hardware-timed blanker line |
| `blank_active_high` | True | **False** (low = blanked) | electrical level that blanks |
| `timed_lines` | `{}` | `{}` | extra hardware-timed DO on the blanker's port |
| `external_control_lines` | `{"port1/line0": True}` | `{"PFI6": True, "PFI7": True}` | wires selecting external scan; value = active high |
| `external_control_active_high` | True | True | polarity when the lines are given as a list |
| `static_lines` | `{"aux": "port1/line1"}` | `{}` | software-timed lines |
| `static_lines_active_high` | `{}` | `{}` | a line not listed is active high |
| `ai_channels` | `{"video": "ai0"}` | same | the first one is the SEM video |
| `ai_range_v` | 10.0 | 10.0 | ± input range |
| `ai_terminal` | `"RSE"` | `"RSE"` | `DIFF`, `RSE`, `NRSE`, `PSEUDO_DIFF` |
| `aux_outputs` | `aux0: None, aux1: None` | `aux0: ao2, aux1: ao3` | None = dummy (value only recorded) |
| `ao_rate_limits` | None | `{1: 2.857e6, 2: 2.0e6, 3: 1.54e6, 4: 1.25e6}` | max AO rate by channel count |
| `sample_clock_out` / `start_trigger_out` | None | None | PFI terminals exporting clock / trigger |
| `park_x_v` / `park_y_v` | 0.0 | 0.0 | park position |
| `max_ao_rate` | 840e3 | 2e6 | used when `ao_rate_limits` has no entry |
| `max_ai_aggregate_rate` | 500e3 | 1e6 | multi-channel AI, divided by the channel count |
| `max_ai_single_rate` | None (= aggregate) | 2e6 | one AI channel |
| `buffer_samples` | 200 000 | same | default-stream buffer floor |
| `min_buffer_s` | 1.0 s | same | default-stream buffer floor in time |
| `min_latency_samples` | 16 384 | same | floor when `latency_s` is given |
| `litho_buffer_s` | 10.0 s | same | `latency_s` of lithography exposures |
| `start_fill_s` | 10.0 s | same | queued before the clock starts (at most the buffer less one piece) |
| `max_piece_s` | 0.125 s | same | largest single write |
| `abort_tail_max_s` | 1.0 s | same | more than this queued at an abort → hard stop |
| `usb_xfer_req_size` | None | None | optional USB transfer request size |
| `tail_hold_s` | 20e-6 s | same | blanked hold at the last position before parking |
| `abort_drain_timeout_s` | 3.0 s | same | wait for the safe tail after an abort |
| `write_timeout_s` | 10.0 s | same | end-of-stream wait = this + buffer time |

- `max_scan_rate(n_ai) = 100 MHz / ceil(100 MHz / min(AO limit for 2 channels, AI limit))`: USB-6363 with 1 AI 2 MS/s, with 2 AI 500 kS/s; class defaults 500 kS/s.
- A stream always has 2 AO channels (`stream_ao_channels`); the aux outputs are static only.

`DAQConfig.validate()` messages (`ValueError`):

- "`ao_limit_v and scan_limit_v must be positive`"
- "`park position outside AO limits`"
- "`timed line 'N' (L) must be on the same port as the blanker (P)`"
- "`timed line 'N' collides with the blank line`"
- "`external-control line L is on the hardware-timed port P; the stream drives that whole port – move it to another port or a PFI line`"
- "`external-control line L is also configured as a static line`"
- "`static line 'N' (L) is on the hardware-timed port P; the stream drives that whole port – move it to another port`"
- "`sample-clock / start-trigger exports need their own PFI terminals`"
- "`unknown aux output(s) […]; available: ['aux0', 'aux1']`"
- "`aux outputs must use distinct AO channels, different from X/Y`"
- "`ai_terminal must be one of […]`"
- "`buffer_samples too small`", "`min_latency_samples too small`" (each < 1000)
- "`min_buffer_s must be > 0 and tail_hold_s ≥ 0`"
- "`litho_buffer_s, start_fill_s, max_piece_s and abort_tail_max_s must be > 0`"

How the program builds it (`app/config.py:SystemConfig.daq_config`):

1. Preset, or the DAQConfig JSON named in `daq.config_file` (replaces the preset).
2. Overrides `device`, `ai_terminal`, `ai_range_v`.
3. The `wiring` section, when present, replaces all channels (checked against the USB-6363 catalog).
4. `validate()`.

- File: `%APPDATA%\easyEBL\system.json`; env `EASYEBL_SYSTEM_CONFIG` or `--config FILE` name another one.
- **A missing, unreadable or invalid `system.json` is silently replaced by the defaults = all simulators** (`SystemConfig.load`).
- `daq` section defaults: `backend="sim"` (`"nidaqmx"` = hardware), `device="Dev1"`, `preset="usb6363"`, `config_file=""`, `rate=None`, `latency_ms=250`, `ai_terminal=None`, `ai_range_v=None`, `invert_x/invert_y/swap_xy=False`.
- `rate=None`: device maximum on hardware, **500 kS/s on the simulator**.

### Wiring model

USB-6363 preset:

| Signal | Terminal | Level / range |
|---|---|---|
| X deflection | AO0 | ±10 V = full field |
| Y deflection | AO1 | ±10 V = full field |
| Blanker | P0.23 | LOW = blanked, HIGH = beam on; wired so that undriven = **beam on**: the blanker is an accessory for EBL, and the SEM must work normally while the EBL hardware is off |
| External scan relays | PFI6 and PFI7 | both HIGH = the SEM takes X/Y from the DAQ, both LOW = SEM internal scan |
| Video | AI0 | RSE (signal against AI GND), ±10 V |
| aux0 / aux1 | AO2 / AO3 | static, 0 V unless claimed |

- Catalog `USB6363`: ao0–3; ai0–31 (DIFF: only ai0–7 and ai16–23, partner n+8); timed lines port0/line0–31; static PFI0–15.
- `port1/line0–7` = PFI0–7, `port2/line0–7` = PFI8–15 (`canonical_line`; aliases count as one pin).
- The DO task writes the **whole port** of the blanker (port0): port0 lines not configured are driven 0 during a stream. Relays belong on port1 / port2 / PFI.
- RSE: one signal wire + common ground. DIFF: AI− must be wired (AI8 for AI0); an unconnected AI− floats to the rail → saturated video.
- Give the relay inputs a pull-down, so that undriven = SEM internal scan (lines are high-impedance after a device reset).

`Wiring.validate` raises "`wiring: PROBLEM; PROBLEM; …`". Problems:

- "`Scan X: 'V' is not an analog output of the NI USB-6363`" (also Scan Y, Aux 0, Aux 1)
- "`Blanker: 'V' is not a hardware-timed line (port0/line0–31)`"
- "`Timed line 'N': 'V' is not on port0`"
- "`External control: 'V' is not a static line (PFI0–15 / port1–2)`"
- "`Static line 'N': 'V' is not a static line (PFI0–15 / port1–2)`"
- "`Sample clock out: 'V' is not a PFI terminal`" (also Start trigger out)
- "`Video input 'N': 'V' is not an analog input of the NI USB-6363`"
- "`Video input 'N': aiK is the negative input of a differential pair in DIFF`"
- "`At least one video input is needed (the SEM image)`"
- "`Video input without a name`" (also Timed line, Static line)
- "`EDS SE input 'N' is not one of the video inputs`"
- "`A, B share the analog output P`" (also "the line", "the analog input")
- "`A is on port0, which the scan stream drives as a whole – use PFI0–15`"

A malformed section raises "`wiring.X must be an object`" → the whole file counts as invalid → simulators. `Wiring.eds_video` (default `"video"`) is the AI input EDS records as its SE signal.

### Exceptions

| Class (module) | Base | Meaning |
|---|---|---|
| `HALError` (`hal/backend.py`) | `RuntimeError` | base |
| `DeviceBusyError` | `HALError` | another hardware operation, or another process holds the device |
| `LeaseHeldError` (`hal/manager.py`) | `DeviceBusyError` | another handle holds the exclusive lease |
| `ResourceConflictError` | `HALError` | a line / resource is claimed by another handle |
| `VoltageRangeError` | `HALError` | sample or static value beyond ±`ao_limit_v`, or NaN / inf |
| `StreamUnderflowError` | `HALError` | output buffer ran empty |
| `StreamOverflowError` | `HALError` | AI samples overwritten before they were read |
| `DeviceLostError` | `HALError` | device unreachable / not connected |
| `StreamAborted` | `HALError` | defined but not raised (an abort returns `StreamResult.aborted=True`) |
| `SimDeviceError` (`hal/simulated.py`) | `RuntimeError` | simulated unplug, `error_code=-201003` |
| `PicoammeterError` | `HALError` | reading problem, still connected |
| `PicoammeterLostError` | `PicoammeterError` | instrument gone |
| `OutOfFieldError` (`core/calibration.py`) | `ValueError` | scan or pattern outside the deflection range |
| `AutoTuneCancelled`, `AutoTuneFailed` (`imaging/autotune.py`) | `RuntimeError` | internal; end up in `AutoTuneResult.message` |
| `AlignError`, `AlignCancelled`, `CupNotFound` (`imaging/align_rotation.py`) | `RuntimeError` | Align Rotation |
| `FaradayCupError` (`litho/faraday.py`) | `RuntimeError` | cup not found in an image |
| `AlignmentError` (`alignment/aligner.py`) | `RuntimeError` | marker alignment |

### DAQManager, handles, claims

One manager per device: `DAQManager(backend, auto_reconnect=True, reconnect_interval_s=0.5, busy_retry_interval_s=5.0)`. `get_handle(owner)` → `DAQHandle`. Owner names in messages: `sem` (imaging engine), `eds`, `blanker release`, `align rotation`, and those of the lithography and the debug tools.

- `_op_lock`: one hardware operation at a time (streams, static writes, AI reads, switches, reopen).
- `run_stream(rate, chunks, ai_channels=(), on_ai=None, progress=None, timeout=0.0, latency_s=None, monitor=None, ai_range_v=None, before_release=None)`. `timeout` 0 = fail at once, negative or None = wait forever.
- `park(x=None, y=None, blank=True)`: static move, default the park position. `set_blank(b)`: at the present position (park position when unknown).
- `read_ai`, `read_ai_mean`: finite AI-only read, default 1000 samples at 100 kS/s (`DEFAULT_STATIC_AI_RATE`); outputs unchanged.
- `read_ai_physical`: diagnostics, any AI channel, ≤ 1 000 000 samples.
- `run_ai_stream`: AI-only oscilloscope stream; the beam is blanked **at its present position** first.
- `read_ao_readback`: X-series internal `_aoN_vs_aognd` channels, 50 samples at 10 kS/s; None when the device has none.
- `claim(*names)` / `release(*names)`: any resource name. Static lines need an explicit claim; aux outputs and `"external_control"` are claimed automatically.
- `set_external_control(True)`: claims `external_control`, blanks at the present position, switches all wires in one write. `release` or `close()` of the handle → SEM internal scan.
- `set_aux_output(name, volts)`: released → 0 V. `set_line`: blanks first.
- `set_ai_terminal(mode)`: changes the configuration for every module's later streams.
- `add_ai_tap(channel, fn)`: watch the AI samples of running streams (oscilloscope "ride along"); exceptions swallowed.
- Listener events `fn(event, data)`: `opened`, `closed`, `device_lost`, `device_restored`, `handle_created`, `claim`, `release`, `static`, `line`, `aux`, `ai_terminal`, `external_control`, `lease`, `blanker`, `stream_started`, `stream_finished`, `info`, `error`. Exceptions in listeners are swallowed.

| Message | Class | Cause |
|---|---|---|
| "`device busy (stream owned by 'X')`" | `DeviceBusyError` | X streams and the timeout elapsed; X = `None`: a short static operation |
| "`handle already running a stream (re-entrant call)`" | `DeviceBusyError` | stream started from a stream callback |
| "`cannot switch static lines while a stream is running`" | `DeviceBusyError` | `set_line` during a stream |
| "`cannot switch external scan control while a stream runs (owner 'X')`" | `DeviceBusyError` | stop the stream first |
| "`cannot set aux0 while a stream runs (owner 'X')`" | `DeviceBusyError` | aux outputs are static |
| "`the AI input mode cannot change while a stream runs (owner 'X')`" | `DeviceBusyError` | stop the stream first |
| "`'R' is claimed by 'X'`" | `ResourceConflictError` | another handle holds resource R |
| "`external control is held by 'X'`" | `ResourceConflictError` | internal scan asked by a non-holder |
| "`line 'N' must be claimed first (held by 'X')`" | `ResourceConflictError` | static line not claimed |
| "`output stream contains non-finite (NaN/inf) samples`" | `VoltageRangeError` | NaN in the waveform |
| "`output sample V V exceeds ±L V`" | `VoltageRangeError` | waveform beyond `ao_limit_v` (relative tolerance 1e-9) |
| "`static position must be finite`" | `VoltageRangeError` | NaN position |
| "`static position (X, Y) V exceeds ±L V`" | `VoltageRangeError` | position outside the range |
| "`aux0: V V outside ±L V`" | `VoltageRangeError` | aux value outside the range |
| "`rate R S/s exceeds the AO limit L S/s (2 AO channels)`" | `HALError` | clock too fast |
| "`AI rate R S/s × N channel(s) exceeds the device limit (L S/s per channel)`" | `HALError` | clock too fast for the AI channels |
| "`unknown AI channel(s) […]; configured: […]`" | `HALError` (stream), `ValueError` (read) | logical name not configured |
| "`marker line(s) […] not configured as timed_lines`" | `HALError` | marker without a wire |
| "`this DAQ configuration has no external-control lines`" | `HALError` | empty `external_control_lines` |
| "`unknown static line 'N'`" | `HALError` | not configured |
| "`unknown aux output 'N'; available: ['aux0', 'aux1']`" | `HALError` | wrong name |
| "`unknown AI input mode 'M'; choose from […]`" | `HALError` | wrong name |
| "`handle 'X' is closed`", "`device is not open`", "`manager is not open`" | `HALError` | used after shutdown |
| "`AI rate R S/s outside 0 … L S/s …`", "`samples must be 1 … 10 000 000`" | `ValueError` | read / oscilloscope arguments |
| "`rate must be positive`", "`latency_s must be a positive number`", "`ai_range_v must be a positive number`" | `ValueError` | stream arguments |

### Exclusive lease and preemption

`with handle.exclusive(reason, timeout=10.0, external_control=None):`, re-entrant per handle.

1. Another lease is waited for up to the timeout, else "`the DAQ is reserved by 'X' (REASON)`".
2. Lease set: streams, static writes, reads and switches of every other handle raise `LeaseHeldError` with the same text.
3. `on_preempt(lease)` of every preemptible handle runs in the requesting thread. The live or single SEM scan aborts; a capture does not.
4. The running operation is waited for with the remaining time, else "`'X' did not release the DAQ within T s – lease not granted`".
5. `external_control=True`: switch to external scan; the previous source is restored at the end.
6. End: `on_resume()` of the preempted handles; live imaging restarts by itself.

| Holder | Reason text | Timeout |
|---|---|---|
| lithography | `lithography exposure` | 30 s |
| beam-current read | `beam current (Faraday cup)` | 30 s |
| EDS jobs | the job's title, `EDS electron image` | 15 s |
| oscilloscope | `oscilloscope` | 2 s |

- A handle that gives up external scan while another holds the lease: nothing switches now, restored at the lease end.
- `error` events: "`preempt callback failed: …`", "`resume callback failed: …`", "`could not restore the scan source: …`", "`could not return scan to the SEM: …`", "`could not reset aux0: …`".

### Connection states, reconnect, device lock

- Only two states: connected / not connected (`DAQManager.connected`, `lost_reason`). The program uses `open(allow_missing=True)`: a missing or occupied device never prevents the start.
- Any operation while not connected: `DeviceLostError` "`device Dev1 is not connected (REASON) – reconnecting`".
- Classification (`_as_lost`): `ValueError`, `TypeError`, `KeyError`, `DeviceBusyError`, `ResourceConflictError`, `VoltageRangeError` never mean a lost device. DAQmx lost codes do. **Any other failure → `probe()`; when that fails: "`device Dev1 not responding: ORIGINAL ERROR`"**. The text after the colon is the real cause.
- On a loss: running stream aborted, beam state unknown (NaN, reported as *not blanked*), external scan unknown, `device_lost`, watchdog started.
- Watchdog: every 0.5 s `probe()` (NI: device listed + one AI sample, outputs untouched), then `backend.recover()` (NI: device lock → `reset_device()` → open) and `_bring_up()`: blanked and parked, SEM internal scan, then external scan and static lines re-applied for handles that still hold them, unclaimed aux outputs 0 V.
- A device that **refuses** (held by another process, invalid request) is neither probed nor reset; tried again every 5 s.
- Failure reason after a failed try: "`reconnect failed: …`".
- `reopen(timeout=5.0)` = Hardware → Reconnect ▸ DAQ; works connected or not, inside the same manager, no window rebuilt. Refusals (`DeviceBusyError`):
  - "`cannot reconnect the DAQ now: 'X' is using the DAQ (stream running)`"
  - "`cannot reconnect the DAQ now: the DAQ is reserved by 'X' (REASON)`"
  - "`cannot reconnect the DAQ now: 'X' did not finish within 5 s`"
  - from the menu: "`the DAQ is busy (…): stop it first`"
- Status light text: "`NI Dev1: not connected – REASON (tries again by itself; Reconnect: Hardware menu)`".
- DAQ setup failed completely (bad settings): "`the DAQ could not be set up: … (Hardware → Configure…)`"; EDS then says "`needs the scan DAQ`". Reconnect cannot help; correct the configuration.
- `DeviceLock`: file `easyebl-NI-Dev1.lock` in the temp directory, one locked byte at offset 4096, PID as text. The OS releases it when the process ends, so a left-over file is harmless.
- Lock error (`DeviceBusyError`): "`NI-Dev1 is in use by another easyEBL process (PID n) – use its window instead of starting a second program`". Protects only between easyEBL processes, not against other NI software.
- NI open errors: "`nidaqmx package not installed (pip install nidaqmx)`" (seen as "`device Dev1 not responding: nidaqmx package not installed …`"); "`device 'Dev1' not found; available: […]`" = wrong name, unplugged or switched off.

### Stream lifecycle, safe state, blanker release

`manager.py:DAQManager._run`, same for both backends:

1. Validate rate, AI channels, latency; check lease; require connected; take the op lock.
2. End a blanker release; `stream_started`.
3. The backend plays the chunks; `_checked` validates every chunk while streaming.
4. Always: `safe_state()` = blanked at the park position (0 V, 0 V), `before_release()`, unlock, `stream_finished`.

- NI static write order (`write_static`): blanking → **blank, then move**; unblanking → move, then unblank.
- If the safe state cannot be written because the device is gone, the beam state is *unknown*, never "blanked".

Release Beam Blanker (`DAQManager.release_blanker`): SEM internal scan, beam at the park position, blanker at the beam-on level, event `blanker {"released": True}`.

- Refused: lease held; "`cannot release the blanker while 'X' scans`" (`DeviceBusyError`); "`'X' uses the external scan`" (`ResourceConflictError`).
- Any later stream, static write, scan-source switch or reconnect ends the release (blanker driven again).
- The GUI button (`app/hwdebug.py:BlankerReleaseButton`) stops a running SEM scan first and retries for 10 s. Failure: "`Release Beam Blanker: …`". Grey "Beam Blanker Released" = already released.
- Normal shutdown and `atexit` use `close(release_blanker=True)`: scan back to the SEM, **beam left on** at the park position, so the SEM images as normal. A hard crash runs no cleanup; the lines keep their last level.

### NI-DAQmx implementation

`nidaq.py:NIDAQBackend._run_stream`.

| Task | Content | Clock |
|---|---|---|
| `easyebl_ao` | AO X, Y, range ±`ao_limit_v` | master: internal, continuous |
| `easyebl_do` | whole blanker port, `CHAN_FOR_ALL_LINES`, uint32 words | `/DevN/ao/SampleClock` |
| `easyebl_ai` | requested channels, `ai_terminal`, ± range | `/DevN/ao/SampleClock` |

- No separate trigger: started in the order AI, DO, AO; the slaves wait for the AO clock, so output k, DO k and AI k share one edge.
- Optional exports: `samp_clk_output_term`, `start_trig_output_term`.
- Regeneration disabled on AO and DO.
- Clock read-back differing by more than 1e-6: `RuntimeWarning` "`sample clock coerced from A to B S/s (… timing/dose error) – choose a rate dividing 100 MHz`".
- AI sample k sees the beam before update k → `ai_latency_samples = 1`.
- AO samples are clipped to ±limit only to remove rounding residue (DAQmx checks exactly).

Buffer arithmetic:

- `buf = max(buffer_samples, min_buffer_s·rate)` without `latency_s`, else `max(min_latency_samples, latency_s·rate)`.
- `piece = max(1024, min(buf // 8, max_piece_s·rate))`.
- The clock starts with `max(piece, min(buf − piece, start_fill_s·rate))` samples queued.
- AI buffer `max(4·buf, 4 s·rate)` samples per channel, read after every piece.
- Write timeout per call `max(2 s, 4·piece/rate)`.
- Imaging, 2 MS/s, 250 ms: buf 500 000, piece 62 500 (31 ms), clock start at 437 500.
- Lithography: 10 s buffer, filled (9.875 s) before the clock starts; a shorter field is queued whole. An abort during the fill plays nothing.

End of a stream:

- Normal: safe tail = `tail_hold_s·rate` samples blanked at the last position, then `max(1000, 10 ms·rate)` samples blanked at park.
- Abort with ≤ `abort_tail_max_s` queued: the queued data plays first, then the safe tail. The beam therefore goes on for up to the buffer depth.
- Abort with more queued (lithography): hard stop. AO stopped at once, then static blank, then park. The beam stays **still and unblanked for a few ms**; `info["hard_stop"] = True`; `samples_written` = generated samples.
- Error: AO stopped, tasks closed, static safe state.
- "`timeout waiting for stream completion (generated G/T, AI A/N)`" (`HALError`): the clock stopped or AI data is missing.

`StreamResult.info`: `buffer_samples`, `piece_samples`, `actual_rate`, `out_fill_min` (least ever queued), `ai_backlog_max`, `max_write_gap_s` (longest host gap), `hard_stop`.

| DAQmx codes | Becomes | Message |
|---|---|---|
| −200016, −200018, −200019, −200290, −200621 | `StreamUnderflowError` | "`output underflow (DAQmx C): host could not keep up – …`" |
| −200279, −200361, −200010 | `StreamOverflowError` | "`AI overflow (DAQmx C): samples lost – …`" |
| −201003, −50405, −88705, −88709, −88710, −201401, −50550 | `DeviceLostError` | "`device lost (DAQmx C): …`" |
| any code whose text has "no longer present", "cannot be accessed", "not present", "device has been removed", "device not found", "disconnected" | `DeviceLostError` | same |
| others | unchanged; `probe()` decides lost or not | – |

Hazard: at an underflow AO stops and the blanker line **stays at its last level** until the error surfaces and the safe state is written.

### Underflow recovery

- Cause: the host wrote nothing for longer than the buffer (GUI or Python load, USB stall, PC sleep).
- Imaging engine: latency doubled up to `max_latency_s` = 1 s, stream restarted, at most `max_recoveries` = 5 failures in a row (a stream with a full frame resets the count), then state ERROR.
- Warning text: "`StreamUnderflowError: restarting with 500 ms buffer`" (also `StreamOverflowError`).
- The raised latency stays for the session. Applying the same nominal value does not lower it (`set_options` compares with the option, not with the raised value); apply a different value.
- Status bar: `buffer N ms, margin M ms` (M = smallest backlog seen; near 0 = close to an underflow), `underruns n`.
- Lithography: the error ends the stream; `StreamUnderflowError.stop` (`StreamStop`: samples played, uncertainty) says where, and the run offers *Resume from the break point*. Dry only after the safe tail, or after the last sample: not an error, the field is complete.

### Simulator

`SimulatedBackend(config, params, sample, record)`. Per chunk (`_process`), filter states carried over:

1. Volts → µm: `field_size_um/(2·v_full_scale)`, then `distortion`.
2. First-order deflection lag `lag_tau_s`.
3. Blanker delay (whole samples) and leakage.
4. Dose `I·dt·fraction` into `DoseMap` at the actual position.
5. Video = sample intensity × gain (0 when blanked), detector low-pass, delay `round(video_delay_s·rate) + ai_latency_samples`, offset, Gaussian noise, clipped to the AI range.

| `SimParams` | Default | In the program |
|---|---|---|
| `field_size_um`, `v_full_scale` | 100, 10 | follows K / magnification |
| `lag_tau_s` | 4 µs | same |
| `blank_delay_s`, `blank_leakage` | 0, 0 | same |
| `video_delay_s`, `video_tau_s`, `ai_latency_samples` | 1 µs, 0, 1 | same |
| `beam_current_a` | 100 pA | same |
| `noise_sigma` | 0.02 V | **0.05 V** |
| `video_gain_v`, `video_offset_v` | 4 V, 0 | same |
| `dose_extent_um`, `dose_pixel_um` | 110, 0.1 | same |
| `realtime` | False | **True** |
| `ai_minus_floating`, `ai_minus_float_v`, `ai_minus_float_tau_s` | False, −11 V, 0.7 s | same; DIFF only |
| `seed` | 0 | same |
| `stage_offset`, `sample_period_um` | None, 0 | simulated stage, 120 µm period |
| `beam_blur` | None | `microscope/sim_optics.py:SimOptics` |

- Further AI channels: `gain/2 − signal/2`.
- `make_demo_sample`: 120 µm, 1200 px, crosses at (±35, ±35) µm (8 µm long, 1 µm wide), 60 particles, 2 µm grating (|x| < 15, |y − 5| < 6), seed 1.
- `SimOptics`: best focus FOCUS C 10670 / F 2300, best stigmator X 2400 / Y 1808, σ₀ 0.08 µm, α 5 mrad, 0.25 µm astigmatism per count.
- Faults for tests: `unplug(after_samples, fail_delay_s)`, `replug()`, `held_by`. Texts "`simulated: device cannot be accessed (…)`", "`simulated: device is in use by …`".
- No output buffer: no underflow, no buffer latency.
- `run_ai_stream` adds 50 / 150 / 250 Hz hum (5 / 2 / 1 mV).

### Picoammeter (Keithley 486)

`hal/picoammeter.py`. PyVISA; default `GPIB0::22::INSTR`; timeout 5000 ms; read termination `\n`, no write termination. `system.json` → `picoammeter.kind`: `keithley486`, `sim` (default), `none`.

Every connect (≈ 4 s):

| Step | Command | Wait |
|---|---|---|
| REL off, autorange, ASCII + prefix, line-cycle integration, continuous | `Z0R0G0S1T4X` | – |
| zero check on | `C1X` | 1.0 s |
| zero correct | `C2X` | 2.0 s |
| zero check off | `C0X` | 1.0 s |
| status word | `U0X`, read | must contain C0, Z0, T4 |

- Else: "`486 not measuring after the zero correction (status '…')`".
- A reading is a plain VISA read; T4 = continuous, nothing is triggered, so no trigger overrun. Format `<prefix><±mantissa>E<±exp>`, e.g. `NDCI+1.2345E-09`. Prefix starting with `O` → "`overflow (…)`"; anything else → "`unreadable reading '…'`".
- `BeamCurrentMonitor`: polls every 0.2 s, publishes the **absolute** value. I/O failure → closed, tried again every 3 s with a new zero correction. Overflow / unreadable: stays connected, no value.
- `average(n)`: n fresh readings; none valid: "`no beam current reading (…)`".
- `SimulatedPicoammeter`: −I while the beam is not blanked, 0.05 pA noise.
- No background subtraction: the value with the blanked beam is leakage / offset.
- Errors: "`PyVISA is not installed (pip install pyvisa)`", "`no VISA library (install NI-VISA / NI-488.2): …`", "`GPIB0::22::INSTR: …`" (address, cable, power), "`not connected`", "`read: …`", "`status: …`", "`C1X: …`", "`unknown picoammeter kind '…'`".

`imaging/beam_current.py:read_current_at`: engine stopped (wait ≤ 5 s) → lease with external scan → `park(x, y, blank=False)` → settle → mean of N → park blanked. Errors: "`no picoammeter (Hardware → Hardware…: Picoammeter)`", "`the picoammeter is not connected: …`", "`no DAQ handle to park the beam with`".

### Faraday cup finder

`litho/faraday.py:find_cup_centre(image, pixel_um)` → (x, y) µm from the image centre, y up. Used by Align R and the lithography's beam-current step.

- Gaussian 1.5 px; thresholds at 0.15, 0.3, 0.45, 0.6, 0.75 between the 0.1 percentile and the median; dark blobs of ≥ 20 px, ≤ 60 % of the image, not touching the edge.
- Round: blob area / bounding circle ≥ 0.55 and axis ratio ≤ 1.6. Contrast to a surrounding ring ≥ 4 σ. Score = contrast · fill² / ratio. Centroid refined at the level halfway between inside and ring.
- "`no image`"
- "`no dark hole in the image (too little contrast, the image is uniform): is the cup in view?`"
- "`the dark area covers most of the image: not the Faraday cup (a wider view?)`"
- "`the dark hole touches the image edge: the cup is not fully in view`"
- "`no dark round hole in the image`"

### Scan monitor (Beam monitor)

- The backend pushes exactly the samples it writes into `ScanTap` (ring of 2²⁰ samples, lock-free, never blocks). Short of room: decimated; full: dropped. Shown as "`n skipped`", harmless for the stream.
- The spot = last position mark ≤ the device's generated count, so it follows the beam, not the host's writes.
- `PersistenceAccumulator`: histogram of **unblanked** samples over ±10 V, 16 time buckets, optional linear fade, log intensity. Persistence 0 = ∞. Scan inversion / swap undone.
- Rendered every 0.1 s while the widget is shown. Resolution 64–1024 (default 256), persistence 2 s, fade on; saved in `system.json` → `monitor`.
- Text: kS/s generated over about 1 s, `% unblanked`, `beam ON` / `beam blanked`, position in V, "`no stream`" when idle. Solid dot = beam on, ring = blanked.
- It shows commanded outputs, not measured voltages (those: Hardware Debug).
- Cleared like its *Clear* button when a lithography field's write starts (after the field's stage move and markers; not for a field with nothing to write): `LithoHardware.clear_beam_monitor` → `ScanTap.request_screen_clear`, which the monitor's worker sees on its next frame.

### Raster geometry

Line = `flyback | pre-line | nx × samples per pixel`. Frame = blanked frame settle + ny lines. A blanked hold of `ceil(lag samples) + 2` ends the stream.

| `RasterConfig` | Default | | `RasterConfig` | Default |
|---|---|---|---|---|
| `nx`, `ny` | 256, 256 | | `flyback_s` | 40e-6 |
| `center_um` | (0, 0) | | `flyback_shape` | `linear` (`cosine`, `step`) |
| `width_um` | 80 | | `blank_flyback` | True |
| `height_um` | None (square pixels) | | `frame_settle_s` | 200e-6 |
| `rotation_rad` | 0 | | `bidirectional` | False |
| `rate` | 400e3 | | `x_direction`, `y_direction` | +1, `down` |
| `dwell_s` | 5e-6 | | `frames` | 1 |
| `settle_samples` | 0 | | `lag_comp_s` | 0 |
| `preline_s` | 20e-6 | | `ai_latency_samples` | 1.0 |
| `preline_mode` | `ramp` (`hold`) | | `line_sync_marker`, `frame_sync_marker` | None |
| `blank_preline` | False | | `blank_during_pixels` | False |

- `samples_per_pixel = max(1, round(dwell·rate))`; actual dwell = that / rate. Pixel = mean of its samples without the first `settle_samples`.
- `ramp` pre-line continues the pixel staircase before the first pixel (overscan); `hold` waits at the first pixel (no overscan).
- Pixel sample k takes AI sample `k + ai_latency_samples + lag_comp_s·rate` (fractions interpolated).
- Frame time = `(settle + ny·(flyback + pre-line + nx·spp)) / rate` (all in samples).
- Widest centred, unrotated, landscape scan with `ramp`: `W = field / (1 + (2·ceil(n_pre/spp) − 1)/nx)`. At 640 px and 2 MS/s: TV 89.0 %, Fast 1 94.3 %, Fast 2 97.1 %, Slow 1 98.9 %, Photo 99.8 % of the field. "Full field" showing zoom ×1.06 at Fast 1 is normal.
- Errors (`ValueError`): "`nx and ny must be ≥ 1`", "`rate and dwell must be positive`", "`scan size must be positive`", "`settle_samples must be < samples_per_pixel`", "`preline_mode must be one of …`", "`flyback_shape must be one of …`", "`x_direction must be +1 or -1`", "`y_direction must be 'down' or 'up'`", "`frames must be ≥ 1`", "`total AI delay (ai_latency_samples + lag_comp_s) must be ≥ 0`".

### Scan speeds and resolutions

Every preset: pre-line 20 µs, flyback 40 µs (blanked), frame settle 200 µs, pixel settle 0 samples. Only the dwell differs. Frame times at 2 MS/s:

| Preset | Dwell | Samples/px | 640×480 | 1280×960 | 2560×1920 |
|---|---|---|---|---|---|
| TV | 0.5 µs | 1 | 0.183 s | 0.67 s | 2.6 s |
| Fast 1 (at start) | 1 µs | 2 | 0.336 s | 1.29 s | 5.0 s |
| Fast 2 | 2 µs | 4 | 0.643 s | 2.52 s | 9.9 s |
| Slow 1 | 5 µs | 10 | 1.57 s | 6.2 s | 24.7 s |
| Slow 2 | 10 µs | 20 | 3.10 s | 12.4 s | 49.3 s |
| Slow 3 (capture default) | 20 µs | 40 | 6.17 s | 24.6 s | 98.4 s |
| Photo 1 | 40 µs | 80 | 12.3 s | 49.2 s | 197 s |
| Photo 2 | 80 µs | 160 | 24.6 s | 98.4 s | 393 s |
| Photo 3 | 160 µs | 320 | 49.2 s | 197 s | 787 s |

- All samples of a pixel are averaged: noise falls with √(samples per pixel).
- Simulator (500 kS/s): TV, Fast 1 and Fast 2 all give 2 µs; Slow 1 gives 4 µs; the rest are nominal.
- `RESOLUTIONS`: 320×240, 640×480 (start), 1280×960, 2560×1920, 256², 512², 1024², 2048². Custom 16…16384 px per side (buttons 4096², 5000², 8000², 10000²); 4 bytes per pixel and channel.
- `AI_RANGES_V`: ±10, 5, 2, 1, 0.5, 0.2, 0.1 V.
- `valid_rates`: 100 MHz / {50, 64, 80, 100, 125, 160, 200, 250, 400, 500, 1000, 2000, 4000, 10000}, up to the device limit.
- Wrong preset name: "`unknown scan speed 'X'; choose from […]`" (`KeyError`).

### Imaging engine

| `EngineOptions` | Default | Notes |
|---|---|---|
| `rate` | None = `max_scan_rate` | change restarts the stream |
| `latency_s` | 0.25 s | program: `daq.latency_ms`; change restarts the stream |
| `max_latency_s` | 1.0 s | upper bound of `latency_s` and of the auto-doubling |
| `averaging` | 1 | 1…1024 (GUI 1…256); live only |
| `ai_range_v` | None | per-stream override of the configured range |
| `chunk_s` | 4 ms | 0.5…100 ms; settings act at the end of such a group of lines |
| `publish_hz` | 20 | 1…200; partial frames; large images less often (copying ≤ 10 % of the time) |
| `restart_on_change` | True | cut the frame at once instead of finishing it |
| `auto_recover`, `max_recoveries` | True, 5 | underflow / overflow |
| `auto_external_control` | True | SEM on external scan while scanning |
| `device_timeout_s` | 2.0 s | wait for another module's stream |
| `gil_switch_interval_s` | 0.001 | process-wide |

Option errors (`ValueError`): "`rate must be positive`", "`latency must be between 5 ms and 1 s`", "`averaging must be 1…1024 frames`", "`ai_range_v must be positive`", "`chunk_s must be 0.5…100 ms`", "`publish_hz must be 1…200`", "`rate R S/s exceeds the device limit L S/s`".

| `EngineState` | Meaning | Leaves by |
|---|---|---|
| IDLE | not scanned yet, beam blanked and parked | run, single, capture |
| STARTING | tasks being set up | first line |
| LIVE | continuous scan | freeze, stop, lease, loss |
| FREEZING | finishing the frame | end of the frame; pressed again = stop now |
| SINGLE | one frame | done → FROZEN |
| CAPTURE | integrated photo | done → FROZEN |
| FROZEN | stopped, last image kept | run |
| PAUSED | another handle holds the lease | lease end (resumes), or stop |
| DISCONNECTED | DAQ lost | reconnect (resumes), or stop |
| ERROR | last run failed, `last_error` | run |
| CLOSED | engine closed | – |

- One continuous stream while scanning. Speed, size, zoom, shift, rotation and calibration change at a line boundary without stopping the hardware and reach the beam after about the buffer depth (250 ms).
- `freeze()` finishes the frame; again = at once. `stop()` aborts. Run/Stop pressed in SINGLE, CAPTURE, PAUSED or DISCONNECTED = stop, which also cancels the automatic resume.
- `capture(frames=1, config=None, speed=None, narrow=False, **changes)` → Future of a `Frame`: 1…1024 frames, exact mean. Live settings are kept, but **scanning ends FROZEN; live does not resume**. Without an explicit size / position a scan that does not fit is narrowed silently.
- Capture failure (`RuntimeError`): "`capture not completed: REASON`", REASON = "`stopped`", "`incomplete data`", "`DAQ connection lost`", "`engine closed`" or the stream error; "`capture superseded by a new capture`".
- Averaging: running mean per row, weight `1/min(n+1, N)`; restarts when pixel count, size, position or rotation change. New rows overwrite the old image line by line.
- Size limit: "`scan W × H µm is larger than the full field of view (F µm)`".
- Voltage limit, every sample checked: "`scan needs V V, beyond the ±L V deflection range; reduce the scan width, beam shift, rotation or pre-line overscan`".
- GUI zoom, shift and rotation clamp instead of raising. Smallest zoom width 0.1 % of the field (`MIN_FIELD_FRACTION`).
- Saturation: > 2 % of the pixels at ≥ 98 % of the range → "`video input saturated: N% of pixels at the ±R V limit. … Check the video wiring, or change the input mode / range (easyEBL menu: Hardware → Configure… → Wiring).`"; in DIFF it names the open AI−. Armed again below 0.5 %.
- `hold_external_scan()`: the SEM stays on external scan between scans (auto focus).
- "`external scan on failed: …`" is only a warning: the scan **goes on**, but the SEM does not follow it.
- "`device busy: …`" → ERROR, not retried. "`imaging engine is closed`". "`scanning did not stop – AI input mode not changed`". "`scan thread did not stop in time`".
- `EngineStatus.stalled`: no driver progress for > 2 s while running → `STALLED` in the status bar.
- `EventBus.history` keeps the last 200 events.

`ImagingShell(engine).run_commands("run; speed Slow 1; wait frames=2; capture shot frames=2")`: commands `run, freeze [now], single, stop, speed, res, width, shift, center, rotate, bidir, avg, rate, latency, airange, aimode, set, capture, save, wait, status, settings, external, aux, events, quit`. Any dwell: `speed 3` (µs).

### Export, metadata, recording

`export.py:save_frame`. Captures are saved automatically to the user's Pictures folder (`gui/folders.py:pictures_dir`), stem `sem_YYYYmmdd_HHMMSS`. Folder and formats (Advanced… → Saving) last for the session only.

| File | Content |
|---|---|
| `.tif` | 16-bit grey, uncompressed, raw volts: `V = value/65535·2R − R` (R = AI range); metadata JSON in ImageDescription |
| `.png` | 8-bit with the display contrast / brightness |
| `.npy` | float32 volts (off by default) |
| `.json` | metadata |
| `_databar.png` | 8-bit with the data bar, height `max(30, ny//24)` |

- JSON keys: `nx, ny, width_um, height_um, pixel_size_um, center_um, rotation_rad, dwell_s, sample_rate, samples_per_pixel, bidirectional, frames_averaged, kind, complete, timestamp, field_size_um, channels, ai_range_v, tif_scale, microscope, display_levels_v`. `microscope` = column and stage readbacks.
- Several channels: `STEM_CHANNEL.ext`.
- Images are saved **as scanned**: Corrected View, digital zoom, crosshair, measuring line and field inset are in no file and no recording.
- `auto_levels`: 0.5 and 99.5 percentile of the finite pixels (subsampled above 400 000). The GUI adds 5 % on each side.
- `ContrastBrightness`: span `2R·10^(−3·contrast)`, centre `−R + 2R·brightness`; start values 0.35 and 0.55. The first image is auto-levelled after 1/8 of its rows. Display only, the volts stay.
- Messages: "`saved A, B in FOLDER`", "`save failed: …`", "`nothing to save yet`".

Recording (`sem/recorder.py`):

- The displayed image with the data bar, at the scan's pixel size, 5 / 10 (default) / 25 frames per second in real time; missed frames are repeated.
- Temporary file `easyebl_rec_*.gray` in the temp directory, width × height bytes per frame (check the free disk space for long recordings).
- All frames have the first image's size; others are fitted in with black borders.
- MP4 (H.264, Qt Multimedia, 600 s saving limit) or AVI (uncompressed 8-bit, OpenDML). An unknown extension gets `.mp4` appended.
- Errors: "`MP4 recording failed: …`" (`timed out` after 600 s), "`recording too long for one AVI file`", "`saving the recording failed: …`", "`recording stopped: no image was shown, nothing recorded`".

### Auto focus (A. F.)

`autotune.py:AutoTuner`. Needs the SEM's remote control and the imaging engine. Uses the present scan field. One procedure at a time; a modal window with Cancel and a live plot (`sem/tune_dialog.py:SharpnessPlot`) of the sharpness against the focus (`F + (C − C_start)/0.08155`), stigmator X and Y.

| `AutoTuneOptions` | Default |
|---|---|
| `focus_speed`, `focus_px`; `stig_speed`, `stig_px` | Slow 1, 256 (0.34 s per image) |
| `settle_s` | 0 |
| `convergence_rad` | 5e-3 |
| `blur_px` | 2.0 |
| `near_mm`, `range_mm`, `step_mm` | 0.3, 1.0, 0.1 |
| `focus_contrast`, `stig_contrast` | 1.5, 1.1 |
| `stig_step`, `stig_step_max` | 64, 512 |
| `stig_settled`, `stig_gain`, `focus_settled`, `focus_gain`, `stig_rounds` (`run_far`) | 64, 1.05, 4, 1.05, 6 |
| `sharpness_drop` (`run_near`) | 0.10 |
| `min_sharpness` | 0 |
| `timeout_s` | 10 s per setting, 15 s per image |

Sharpness: noise σ from the median absolute second difference; Gaussian 1 px; Sobel energy at 0 / 45 / 90 / 135° minus the noise's share; harmonic mean of the four; divided by the variance of the image smoothed with 8 px. 0 when the signal sum ≤ 0.5 × the noise sum.

One procedure, `_Ctx.seek` then `_Ctx.refine`, also used by the stigmation:

1. `seek`: the start, then both sides in turn at offsets d₁, 2·d₁, 4·d₁ … (gaps capped, see below). Bracketed when on each side of the sharpest so far a point is ≥ `focus_contrast` × less sharp. A side where that holds is not continued while the other has offsets left; when that one ends without a peak, it is.
2. `refine`: points halfway between the sharpest and both neighbours until the gaps are < 2 × the tolerance, then a log-parabola through the best three.

Focus offsets, in mm of WD (kV-aware table): d₁ = 2 focus steps (focus step = the defocus that blurs the test image by 2 px), ≤ `step_mm`; gap ≤ max(4 focus steps, 0.03 mm), beyond `near_mm` ≤ max(4 focus steps, `step_mm`); limit ±`range_mm`. ×10k: 0.03–0.04, 0.06–0.09 … then ≈ 0.1 mm. Tolerance `focus_tolerance_counts`: 2·α·Δz = max(live pixel, 0.61 λ/α), ≥ 1 count. All with FOCUS F while it reaches; else FOCUS C is moved so that FOCUS F is mid-range, and the nearer of the open settings is taken next instead of the other side.

- `run_far()` (the beam calibration's first focus): the focus within ±`range_mm`, then – as by hand – the stigmation (X and Y over the whole range) and the focus within ±`near_mm` in turn, each only while the one before improved the image. A stigmation improved it when the stigmator moved > `stig_settled` counts and the image got > `stig_gain` × sharper; a focus, when it moved > `focus_settled` FOCUS F counts and got > `focus_gain` × sharper. Each is judged against the sharpness where it started, in its own test images. Typical: AF → AS (stop), or AF → AS → AF (stop). Still improving after `stig_rounds` stigmations → fails. What was found before a failure is kept. Fast first: with a strong astigmatism far from the focus the first focus is near a line focus, and the sequence may stop there – the run's manual focus prompt is the fallback.
- `run_near(reference)` (its rounds): the focus within ±`near_mm`. Best sharpness < (1 − `sharpness_drop`) × *reference* → stigmator X and Y, then the focus again, once. What was found before a failure is kept.
- FOCUS C never moves more than 0.1 mm of WD per write, also when restoring.
- A result is kept when a peak was found. Otherwise, on cancel and on any error all start values are set again.
- A live scan resumes; otherwise the engine stays FROZEN.

Result line: "`focus: done – sharper than before (focus_fine A→B), sharpness ×R [N steps, T s]`" or "`focus: not changed – REASON [N steps, T s]`". Reasons:

- "`the microscope is not connected (no focus / stigmator control)`"
- "`focus / stigmator values not read yet`"
- "`focus: {no visible detail | the sharpness does not change clearly | the sharpest image is at the end, no peak} within ±1 mm of WD`" (`run_near`: ±0.3 mm)
- "`stigmation X: … over the whole range`" 
- "`stigmation: not settled after 6 rounds`" (`run_far`)
- "`blank test image`" (constant or incomplete image: beam blanked, no video)
- "`cancelled`", "`TimeoutError: …`", any SEM error text
- suffix "`; restoring the start values failed: …`" → check focus and stigmator by hand
- `RuntimeError` "`an auto focus / stigmation is already running`"

### Auto stigmation (A. Stig)

- Stigmator X, then Y; range 0–4095 in steps of 16. The search above with d₁ = 64 counts, gaps ≤ 512, `stig_contrast` 1.1, tolerance 16; a missing peak in X ends it.
- Same restore and failure texts as the focus.
- Focus first: far out of focus the stigmator shows no clear optimum.

### Align Rotation (Align R)

Turns the stage's R about the recorded Stage Center until the Faraday cup is where it was recorded (`litho.json`). `ALIGN_TOL_UM = 100`, `ALIGN_ROUNDS = 6`, `ALIGN_CURRENT_FRACTION = 0.5`, `ALIGN_PROGRESS = 0.5`; image 512² (in a wide field more, up to 2048²: pixels ≤ 7 µm) at the present scan speed; beam-current settle 0.3 s, 3 readings.

1. Image of the full field, centred, scan rotation 0; cup found; X/Y centre it; the beam parked there gives the reference current.
2. Angle left = direction of the recorded cup − direction of the cup now, seen from the Stage Center (short way).
3. Done when the arc (angle × distance from the centre) < 100 µm, when the last turn did not at least halve the angle, or after 6 turns.
4. R turned by direction × angle; stage to the predicted cup position; cup found and centred again.
5. Cup not there, or its current < 50 % of the reference: the other R direction is tried; the working one is saved as `r_direction` in `litho.json`.

- Cup not found on the first image or in the second direction: the user clicks its centre.
- No usable picoammeter: "`the beam current cannot be read (…) – the cup is not checked by its current`"; goes on.
- A remaining `radial_um` (distance from the centre) cannot be turned away: Stage Center or Faraday cup recorded wrongly, or field calibration off.
- Not started: "`Align Rotation needs the stage (microscope not connected)`"; "`Align Rotation: the Faraday cup's position is not recorded (Stage tab → Faraday Cup → Set)`" (recorded X = Y = 0); "`Align Rotation: a lithography schedule is running`"; "`Align Rotation is already running`".
- "`Align Rotation failed: …`" reasons: "`the Faraday cup is recorded at the Stage center: a turn cannot move it`", "`no beam current at the cup's centre: is the Faraday cup in view (and the beam on)?`", "`the Faraday cup is not where a turn either way puts it`", "`the stage stayed busy`" (600 s), "`stage busy: …`", "`the stage's X/Y is not known`", "`no scan fits the deflection range`", "`the image was not taken`" (300 s).

### SEM window

Toolbar: Run/Stop, Single, Capture, Record (arrow: 5 / 10 / 25 frames/s), Full FoV, A. F., A. Stig, A. G. A., Auto C/B, Align R, Crosshair, Scan line, Field inset, Corrected View, Advanced….

Menu *Tool → Analyze vibration pattern…* (`SEMWindow.analyze_vibration`, `sem/vibration_dialog.py`, `imaging/vibration.py:analyze_frame`): X displacement only.

- Image: the latest complete frame with the present settings, else the lines scanned so far (≥ 64), else the last complete one. Averaged: one new frame (`engine.capture`), then live again; refused while a schedule runs.
- Method: pieces of ≤ 1 ms (≥ 16 px, ≥ 4 × smoothing); reference = Hann-weighted mean of the neighbouring lines (7 lines, more on fast scans) without the line itself, 3 rounds; minus the slow change from line to line; spectrum in blocks of ≤ 10 s; each peak fitted and subtracted before the next. Smoothing (1 / 2 / 4 / 8 px) and the amplitude correction (`gain`) come from a known ±0.5 px movement added to the image.
- Blind (gray, NaN): response < 0.5, i.e. within about 0.13 × line rate of its multiples (0 included; less on fast scans). Upper limit ≈ half the piece rate (≈ 200–750 Hz). Two-way scans: the lines of one direction.
- Peak: ≥ 4 × the noise around it. Doubtful: < 7 × (the first three mains harmonics: < 5 ×), < 0.02 px, or < 15 % of the strongest and not a mains harmonic.
- Synthetic images: 0.5–50 nm within about 10 %, still images without clear peaks; not checked against a known vibration on the instrument.
- Messages: `Not analyzed: the image shows only noise …`, `… too small: at least 64 complete lines of 32 pixels`, `… too little sharp detail along X for its noise`, `there is no SEM image yet – start a scan`.

Menu *Tool → Stage analysis…* (`SEMWindow.stage_analysis`, `sem/stage_analysis.py`: `StageAnalysisDialog`, `StageAnalysisRun`, `SEMAnalysisRig`; the program and the results: `imaging/stage_analysis.py`, no Qt).

- Offset = true − encoder displacement against the first image, µm, stage axes. True = −M·(image shift); M = inverse of the `scale` test's stage → beam map, without that test the stage mirror. Image shift: `fieldcal.phase_correlation` (whitening 0.6) after `prefilter`; matches with a peak-to-sidelobe ratio < 6 (`WEAK`) are left out.
- Defaults: ×100, 1024², Fast 2, 5 repeats, longest trip 5 mm per axis: 305 images. Trips > 500 µm only towards the Stage center; others within ±500 µm.
- Moves: single straight legs, `StageControl.move(approach=False, free=…)`. Motors on between the legs of an arrival, released (S2) after it, unless the strategy holds them. Difference from a normal move: each leg settles, not only the last.
- `noise`: ≥ 5 images at the start and the end; σ after a linear drift. `reversal`: from ±300 µm; then from +300 µm back by 0, 10 … 500 µm and to the point in +. `small`: 2 … 50 µm, two of each, + then −. `creep`: 0 … 20 s held, then 0 … 10 s released. `returns`: the stage's own *backlash* approach. `strategies`: per repeat one trip for all of them, shuffled; image – trip – same arrival – image; ranked by the rms distance of all arrivals of a strategy from their mean (`trip_rms_um`: the change over one trip only, which can be small with both arrivals off).
- Jump: > 3 µm and > 6 σ between two images that should agree (no move between them, or the same arrival). Arriving *direct* it can also be play.
- A failed move is logged and its trial left out; 3 in a row end the analysis. An abort or error still writes the results (`NOT FINISHED: …`).
- `log.jsonl`: `header` (settings, SEM and stage state), `move`, `free`, `image`, `note`, `end`; `stage_analysis.load(folder)` + `analyze(records, header["stage_move"])` gives the results again. Images: 16 bit PNG over each one's own range (`scale` in the log).
- Not started: `the microscope and its stage are not connected`, `a lithography schedule is running`, `the stage is moving`, `the SEM window is busy`, `the scan DAQ is in use by …`, `the trips would take the stage below 0`. Upper stage limits are not known to it: the question shows the range.

Menu *Tool → Stage backlash check…* (`SEMWindow.stage_check`, `StageCheckDialog`; `CheckConfig`, `check_plan`, `check_results`).

- Moves: `StageControl.move({X, Y})` as everywhere (`own_approach` in the log), also the way out. Start: from (−d, −d), 4 images without movement. Then per round the 8 directions (±d in X, Y or both) in random order: out, back, image. Defaults: d 500 µm, 2 rounds: 17 arrivals, 20 images. Range: ±d, and one approach further in −.
- Judged: the offset (true − encoder) of each arrival minus a straight line over time; in X and Y ≤ *Target* (2 µm) → `PASSED`. The encoders' own difference is shown, not counted (exposures correct for the position read).
- Why not passed: the range of the directions' means > 1.5 × the largest difference between rounds → "the approach is too short", else slips or drift. Needs 2 rounds.
- No scale test: the image is at the same place each time, a few % of scale error do not matter.

Menu *Tool → Stage periodic error…* (`SEMWindow.stage_periodic_error`, `sem/periodic.py`: `StagePeriodicDialog`, `PeriodicRun`; measurement, fit and files: `imaging/periodic.py`, no Qt).

- Why again: the shape belongs to the screw, the phase to the controller's count. Turned by hand with the controller off, the count stays and the phase is wrong; nothing shows it. `StageControl.reconnected` only reminds of it.
- Stops: per axis 17 equal steps (117.6 µm) over 2 turns, 18 images, always in +, motors held; the first stop with the stage's own approach. 17, not 16: the second turn's stops lie between the first's, 17 phases. With 8 per turn the sine of the 4th harmonic is 0 at every stop.
- True movement: each image against the one before in 3 × 3 fixed parts of the field (36 % each). The scan's scale is not calibrated here (measured: Y 7 … 19 % off, X 1 … 4 %): each part is divided by its own scale (median of image step / encoder step), what still differs by a constant is taken out by a median polish (`true_path`). Allowed: ± 35 % (`MAX_SCALE_OFF`). Parts > 3 µm off the others or with a match quality < 6 are not used; fewer than 3 good parts: the image is taken again once, then the measurement ends.
- Fit (`fit_error`): straight line (scale, drift) + cos, sin of 1000, 500, 333, 250 µm of the encoder's reading; 18 points, 10 parameters. Not used when the scatter is > 1.5 µm (`MAX_SCATTER_UM`).
- Against the 5.4 mm sweep of 2026-12-16 (real images, 18 stops picked from it, several places): 0.3 … 0.9 µm rms from its curve, one place refused (scatter 3.7 µm).
- The correction is off while it measures. At the end: new curves → `set_correction`, switched on, saved in `microscope.json`; stopped or refused → curves and switch as before.
- Needs a field ≥ 726 µm (`PeriodicConfig.validate`): ×100 (default), not ×200.
- Files: curves `{"kind": "easyEBL stage periodic error", "axes": {"X": [[period, cos, sin], …], "Y": …}, "measured", "note"}`; each run `result.json` (points, waves, scatter, the curves before) and `images`.
- Correction: `easyebl/microscope/correction.py` (`StageCorrection`, `AxisCorrection`: true = encoder + Σ cos·cos(2π·encoder/P) + sin·sin(…)), in `StageControl` (`set_correction`, `set_correcting`; `correcting` = the switch, `encoder` = the readings as they are): targets → encoder before `M0`, readings → true in `_read_controller`. Kept in `microscope.json`: `stage_correction`, `stage_correcting` (default off). The period is the lead screw's, 1 mm (5.4 turns measured: X 1002, Y 1005 ± 7 µm).
- Schedules: `ScheduleSettings.periodic_correction` (default true). `LithoHardware.correct_stage(True / False)` before the first move, `correct_stage(None)` at every end. Meanwhile `StageControl.keep_correction` refuses any change (`StageBusy`). Never measured: the run goes on uncorrected with a WARNING in the log.

| Key | Action |
|---|---|
| F5 | Run / Freeze; while freezing: stop |
| F6 | Single |
| F3 / F4 | faster / slower preset |
| F9 | Capture |
| Ctrl+S | save the displayed image |
| Ctrl+A | Auto levels |
| Ctrl++ or Ctrl+=, Ctrl+−, Ctrl+0 | scan zoom in, out, full field |
| Shift + arrows | beam shift by the Step setting (1–25 % of the width, default 5 %) |
| Enter | confirm a marker pick |
| Esc | **stops everything**: stage, schedule, EDS, auto function, pick, SEM scan |

Shortcuts work only while the SEM tab is shown.

| Mouse on the image | Action |
|---|---|
| left drag | measuring line (kept in field µm); a click without a drag clears it |
| Shift + left drag | beam shift |
| Shift + wheel | scan zoom, ×2 per three notches |
| wheel | digital zoom, display only, up to 32 screen px per pixel |
| middle drag | moves the digitally zoomed image |
| right click | Center with beam, Center with stage, Clear measurement, Reset to Full FoV |

- No zoom here changes the column magnification. Data-bar magnification = column magnification × field / scan width.
- Center with stage: stage move from the lithography calibration of the selected field size, else from the stage mirror (Configure…; default X mirrored, Y not: move = (−dx, +dy)).
- Data bar: "`-- kV`" when HV is off or unknown, "`WD --`" without focus readbacks, "`×—`" without a magnification.
- Status bar: state, `EXT SCAN` / `SEM scan` / `scan ?`, fps, rate, buffer, margin, pixel size, preset timing, pointer, measuring line.
- Capture defaults 1280×960, Slow 3, 1 frame (1–256). "`a capture is already running`", "`capture not started: …`", "`capture failed: …`".

Auto C/B (the SEM's ABC) and A. G. A. (the SEM's AGA), `SEMWindow._sem_routine`:

1. Own scan stopped (≤ 10 s), blanker released (retried ≤ 10 s).
2. The SEM command; its answer ends the routine (≤ 240 s; cannot be interrupted).
3. Live scan resumed if it was live. Auto C/B otherwise takes one Single, then Auto levels.
4. Esc meanwhile: no resume, the beam is blanked again.

- "`Auto C/B failed: the beam blanker could not be released – …`": a lease or another module's external scan. The SEM command was not sent.
- "`Auto C/B needs the microscope's remote control`"; "`Auto C/B: the SEM's … is still running`".
- "`Auto C/B: the beam could not be blanked again: …`" → check the blanker in Hardware Debug.
- Auto C/B changes the SEM's own contrast / brightness; Auto levels only the display.

While a lithography schedule runs: A. F., A. Stig (free while it waits for a focus by hand), A. G. A. and Align R are disabled; Auto C/B, contrast / brightness and the scan zoom are not.

Marker pick (`SEMWindow.request_pick`; from the lithography alignment and Align R):

- Magenta bar with the prompt; magenta crosses = predicted position; a green crosshair across the whole image meets at the scan centre (open `PICK_CROSS_GAP` = 6 px each side of it, so the mark shows).
- Each left click moves the **scan centre** to the clicked point (beam shift); click again to refine. Confirm / Enter answers the scan centre, not the last click. Reset = back to the prediction. Cancel answers "no position".
- The image only follows with the next scanned lines: frozen image → press Run before refining.
- Near the field edge the scan becomes narrower: "`scan narrowed to W µm to fit the field`".
- Zoom, pan and digital zoom work meanwhile; the measuring line does not.

Corrected View: display only, the image turned into stage (STS) or chip (CCS) coordinates and cropped. The choices come from the lithography's field size; none → greyed out. Clicks, read-out and picks still give the field as scanned. Switches to the running chip during a schedule.

Advanced… tabs:

| Tab | Settings |
|---|---|
| Hardware | sample rate, buffer 5–1000 ms, output block, partial updates, restart frame on change, auto recovery |
| Scan waveform | serpentine, pre-line mode, blank pre-line, flyback shape, lag compensation, AI latency |
| Calibration | K, manual magnification, *Calibrate* from the measuring line |
| Auto focus / stigma | speed and size (32–4096 px) of the test images |
| Saving | folder, auto-save, formats, data bar |

- Only K and the manual magnification are kept after a restart; permanent rate and latency: Configure….
- "`Not applied: …`": the failing setting and those after it were not applied.
- "`Not calibrated: …`"; "`the image was taken at another field (magnification or calibration changed); take a new image and redraw the line`".

### Marker alignment library

`easyebl/alignment` is for scripts; the lithography window uses picks.

- `MarkerAligner(imager, scan=None, template=None, window_um=20.0, min_score=0.5, bidirectional_average=True, search_radius_um=None, background_sigma_px=None)`. Default scan 128² at 4 µs with blanked pre-line; default template a cross of 8 × 1 µm.
- Each mark is imaged scanning +x and −x; the mean cancels the lag shift, half the difference is `lag_shift_um`. Score = the worse of the two NCC peaks, parabolic sub-pixel position.
- Rejected marks: "`score S < M`", "`forward/backward disagree by D µm (> 25% of window)`".
- Models (minimum marks): translation 1, rigid 2, similarity 2 (default), affine 3 not on one line.
- Errors: "`no mark was found with sufficient score`", "`cannot fit 'M' with N good mark(s): …`", "`scan aborted`", "`template larger than image`", "`template has zero variance`", "`search region does not overlap valid correlation area`", "`degenerate point set for affine fit (collinear points)`".

### Threads

| Thread | Work |
|---|---|
| Qt main | GUI; frames polled every 16 ms, status every 250 ms |
| `easyebl-imaging` | scan thread: waveform, DAQ writes and reads; priority HIGHEST |
| `easyebl-frames` | one per stream: rows, publishing, capture sums |
| `easyebl-reconnect` | DAQ watchdog, only while not connected |
| `easyebl-auto-reconnect` | SEM, stage, DP5 every 3 s |
| `easyebl-reconnect-KEY` | one user reconnect |
| `beam-current` | picoammeter polling and reconnect |
| `easyebl-scan-monitor` | beam monitor |
| `easyebl-autotune` | auto focus / stigmation |
| `easyebl-sem-abc`, `easyebl-sem-aga` | the SEM's own routines |
| `sem-align-rotation` | Align R |

HAL callbacks (`on_ai`, `progress`, stream listeners) run in the streaming thread with the op lock held: HAL calls from there fail with the busy / re-entrant messages.

### README, docs and UI texts that contradict the code

| Text | Code |
|---|---|
| README: buffer `latency_s` default 100 ms | 250 ms (`EngineOptions.latency_s`, `DAQSection.latency_ms`) |
| `docs/architecture.md` §2: input re-chunked to a quarter of the buffer | ⅛, at most 0.125 s |
| `docs/architecture.md` §2: every stream, also an abort, ends with a clocked safe tail | hard stop when > 1 s is queued (`abort_tail_max_s`) |
| README: input range in Advanced…; DIFF in Advanced… or with `--ai-terminal` | only Hardware → Configure… → Wiring; the flag does not exist (flags: `--sim`, `--config`, `--open`) |
| README hardware notes: pass a `DAQConfig` JSON with `--config` | `--config` expects a `system.json`-type file; a DAQConfig JSON has none of its sections and gives all simulators without a message. Use the DAQ config file in Configure… |
| README hardware notes: blanker `port0/line0`, active high | `DAQConfig` class default only; the program's preset is P0.23, active low |
| README: Release Beam Blanker refused while a scan runs | the button stops an SEM scan first |
| README: the oscilloscope blanks and parks the beam | blanked at its present position |
| `requirements.txt`: Keithley 428, commands `easyebl-sem, …` | Keithley 486; the only command is `easyebl` |
| README: NI backend not yet validated on hardware | code comments cite measurements on a USB-6363 |
| Field of view panel: "wheel zooms, drag pans, double-click centres a point" | Shift + wheel, Shift + drag; there is no double-click action (right click → Center with beam) |
| Advanced… → Calibration: "Switch on Measure in the toolbar" | no such button; left-drag on the image |
| Advanced… → Auto focus: "≈ 8–9 steps per focus knob" | corrected after 0.9.5 |

### Known bugs of this version (provable in the code)

1. **Buffer latency above 1000 ms disables the DAQ.** Configure… allows 5–2000 ms, `EngineOptions.validate` at most 1 s: "`ValueError: latency must be between 5 ms and 1 s`". SEM, EDS and lithography are then without a DAQ. Set ≤ 1000 ms.
2. **A sample clock above the device limit disables the DAQ.** Configure… allows up to 10 000 kS/s: "`ValueError: rate R S/s exceeds the device limit L S/s`". Set 0 (device maximum).
3. **File names with a further dot are cut.** `save_frame` uses `with_suffix`: `sample1.5kV.tif` becomes `sample1.tif`, `.png`, `.json`, overwriting existing `sample1.*`; only `_databar.png` keeps the name. Use no dots.
4. **A recording is lost when saving fails or is cancelled in the progress window.** `SEMWindow.stop_record` deletes the temporary file in every case. Only cancelling the file dialog asks.
5. **Op lock kept after a failed safe state.** When the final `safe_state()` raises an error that is not a lost device, `DAQManager._run` re-raises before releasing the lock: other handles get "`device busy (stream owned by 'X')`", the same handle "`handle already running a stream (re-entrant call)`", and closing hangs. End the process, start again, check the blanker.
6. **The raised buffer is not reset** by applying the same latency again (see Underflow recovery).
7. **Advanced… → Apply can change the sample clock.** A configured clock not in `valid_rates` is shown as "fastest"; Apply then sets the fastest.
8. `SEMImageView.centerRequested` is connected but never emitted (the missing double-click).

### Symptom → cause → fix

| Symptom / message | Cause | Fix |
|---|---|---|
| Blue device lights, artificial image | simulators: `backend: "sim"`, `--sim`, missing / invalid `system.json`, wrong `--config` file | Hardware → Configure…, choose the hardware, Apply & reconnect |
| "`device 'Dev1' not found; available: […]`" | wrong name, USB off or unplugged | take a name from the list / NI MAX; power, cable; connects by itself |
| "`device Dev1 not responding: nidaqmx package not installed …`" | Python package missing | `pip install nidaqmx`, plus the NI-DAQmx runtime |
| "`NI-Dev1 is in use by another easyEBL process (PID n) …`" | a second easyEBL or script has the DAQ | close it; tried again every 5 s |
| "`device lost (DAQmx −201003): …`", DISCONNECTED | USB or power interrupted | cable, power; scanning resumes by itself, a capture must be repeated |
| "`device Dev1 is not connected (…) – reconnecting`" | still away | see the text in brackets |
| "`device busy (stream owned by 'X')`" | X streams | stop X; nothing runs: bug 5, restart the program |
| "`the DAQ is reserved by 'X' (…)`", PAUSED | EDS job, exposure or oscilloscope holds the lease | wait or stop it; live resumes by itself |
| "`'sem' did not release the DAQ within …`" | a capture runs | wait for it or stop it |
| "`cannot reconnect the DAQ now: …`" | stream or lease active | stop it, then Reconnect |
| "`latency must be between 5 ms and 1 s`" | bug 1 | buffer latency ≤ 1000 ms |
| "`wiring: …`" | two signals on one pin, wrong channel type | correct the named signal in the Wiring tab |
| "`StreamUnderflowError: restarting with N ms buffer`" | host stall | once: harmless. Often: larger latency, close other programs, no PC sleep / USB power saving |
| ERROR after several underflows | more than 5 failures in a row | lower sample clock, larger latency, Run |
| "`AI overflow …`" | host read too slowly | as underflow |
| "`timeout waiting for stream completion …`" | clock stopped or AI data missing | Reconnect DAQ; no other NI software on the device |
| "`sample clock coerced …`" | the rate does not divide 100 MHz | a rate from the Advanced… list |
| `VIDEO SATURATED`, image all white or black | DIFF with open AI−, range too small, detector level | RSE or wire AI−; larger range; SEM contrast / brightness |
| Noise only, no image | beam blanked, HV off, SEM on internal scan, wrong AI channel | `EXT SCAN` must show while scanning; blanker, AO and AI in Hardware Debug |
| `EXT SCAN` shown, image ignores zoom and shift | relay wires or their polarity | PFI6 / PFI7 levels in Hardware Debug; Wiring tab |
| "`external scan on failed: 'external_control' is claimed by 'X'`" | another module holds it | stop X, Run again |
| Beam monitor draws the raster, but the SEM image is wrong | the monitor shows commanded values | measured AO in Hardware Debug, cables |
| Image mirrored or turned by 90° | scan orientation | Configure…: invert X / Y, swap X/Y |
| Beam on while the program says blanked (or reverse) | `blank_active_high` or line wrong | measure P0.23, set the polarity in the Wiring tab |
| The SEM's own screen stays dark while easyEBL is idle | beam blanked by easyEBL | Release Beam Blanker |
| Beam on after easyEBL is closed | intended, the SEM images as normal | blank / HV off at the SEM |
| Blanker engaged again after a release | a later scan, exposure, EDS job or reconnect | release again |
| Full field shows zoom ×1.06, not ×1 | pre-line overscan at fast speeds | normal; slower speed, or pre-line `hold` |
| "`scan needs V V, beyond the ±10 V deflection range; …`" | explicit size, shift or rotation too large | reduce one of them |
| "`N point(s) outside ±10 V …`" | pattern or scan larger than the field | lower magnification, smaller pattern, check the alignment |
| Lengths measured wrongly | K not calibrated, or the manual magnification is used | line across a known feature → Advanced… → Calibrate |
| Calibration forgotten after a restart | a simulator is in use | expected (memory only) |
| Settings act late | buffer depth | smaller latency (nearer to underflow) |
| TV, Fast 1 and Fast 2 alike | low clock (simulator 500 kS/s) | raise the sample clock |
| Comb-like vertical edges | serpentine scan with wrong lag compensation | tune Lag compensation, or serpentine off |
| Features shifted sideways between speeds | deflection + detector lag | Lag compensation, or a slower speed |
| Left image edge distorted | beam not at line speed yet | pre-line `ramp`, slower speed |
| Scanning stops after a capture | a capture ends FROZEN | Run |
| Brightness jumps on the screen | Auto levels, Continuous | display only; volts are in the TIFF |
| Saved image lacks Corrected View, line or crosshair | saved as scanned | screenshot, or turn the image offline |
| Saved under a shortened name | bug 3 | no dots in the name |
| A. F. "`no clear optimum`" / "`no visible detail`" | flat area, far out of focus, noise | move to structure, focus roughly by hand, slower or larger test image |
| A. F. "`the sharpest image is at the end of …`" | focus more than 1 mm of WD away | set the WD near focus, try again |
| A. Stig "`no improvement …`" | already sharp, drift or charging | start values are kept; no action |
| A. F. / A. Stig greyed out | SEM not connected, a search runs, a schedule runs | Reconnect SEM, or wait |
| "`focus / stigmator values not read yet`" | SEM readbacks missing | Column → Advanced… → Read All |
| Auto C/B or AGA waits for minutes | no answer from the SEM yet (limit 240 s) | look at the SEM; Esc only prevents the resume |
| Auto C/B "`the beam blanker could not be released …`" | lease or external scan held elsewhere | stop that module |
| Align R does not find the cup | cut by the edge, low contrast, out of view | whole cup in view, more contrast, or click its centre |
| Align R "`the last turn did not bring it much closer …`" | R backlash / repeatability | accept, or run again |
| Align R: large distance difference left | Stage Center or cup recorded wrongly, K wrong | record again, calibrate |
| Align R turned the wrong way first | R direction unknown yet | handled by itself, then saved |
| "`486 not measuring after the zero correction …`" | command sequence disturbed | Reconnect; power-cycle the 486 |
| "`no VISA library …`", "`PyVISA is not installed …`" | software missing | install NI-VISA + NI-488.2, `pip install pyvisa` |
| Picoammeter "`overflow (…)`" | input current too large | check the input and the beam current |
| Beam current ≈ 0 | beam blanked or not in the cup | Measure beam current parks the beam in the cup |
| "`n skipped`" in the beam monitor | display behind | harmless |

## Microscope, stage and application shell

Scope: `easyebl/microscope/**`, `easyebl/microscope/s3000/**`, `easyebl/app/**`, `docs/s3000/stage_controller_link.md`, `pyproject.toml`, `requirements.txt`. Facts are from code unless marked (doc) = `docs/s3000/stage_controller_link.md` or (obs) = instrument observation recorded in code comments. Version `0.1.0`; vendored driver `easyebl.microscope.s3000.__version__ == "0.1.0+2c6eb28"`.

Quick facts:
- One process, one window, one `SystemBackend`. SEM and stage controller are on **two separate serial ports**: SEM 9600 8N1 text protocol; stage 4800 8N1 framed protocol. The app does not use the `#STAGE ON/OFF` relay.
- A device is only ever *connected* or *not connected*. Reconnect happens in place (same Python objects, windows not rebuilt) and automatically every 3 s.
- A missing or unreadable `system.json` silently means **everything simulated** (blue lights).
- Units: X/Y/Z µm, R/T degrees, WD mm, HV kV, field µm. Focus, stigmator, beam, contrast, brightness are raw counts.

### Module map

| File | Contents |
|---|---|
| `easyebl/__main__.py` | `python -m easyebl` → `easyebl.app.main` (messages in the console) |
| `easyebl/launch.py` | `easyebl.exe` (pip GUI program, no console) → `easyebl.app.main`; prints and crash tracebacks to `%APPDATA%\easyEBL\easyebl.log` |
| `install.bat`, `tools/install.py` | Windows installer: Python check, `.venv`, missing packages, `easyebl.exe`, Desktop shortcut |
| `app/__init__.py` | `main`, `_parser`, `instance_name`, `_send_to_running`, `_listen`, `SUBSYSTEM_KEYS` |
| `app/config.py` | `SystemConfig`, `DAQSection`, `EDSSection`, `MicroscopeSection`, `PicoammeterSection`, `ScanMonitorSection`, `default_config_path` (no Qt) |
| `app/backend.py` | `SystemBackend`, `ComponentStatus`, `COMPONENTS`, `couple_sim_stage`, `SIM_STAGE_TO_BEAM` (no Qt) |
| `app/gui.py` | `EasyEBLApp` (backend + main window), `HardwareDialog` (Configure…), `SUBSYSTEMS`, `make_icon` |
| `app/mainwindow.py` | `MainWindow`, `ModuleHost` (embeds a subsystem window), `MessageLog` |
| `app/hwdebug.py` | `HardwareDebugDialog`, `BlankerReleaseButton`, `hexdump` |
| `app/scope.py` | `ScopeDialog` (Oscilloscope / FFT), `amplitude_spectrum` |
| `app/wiring_gui.py` | `WiringEditor` (Wiring tab; model in `hal/wiring.py:Wiring`) |
| `microscope/__init__.py` | `open_microscope(port, command_delay_s=0.25, sem_polling=True, stage_polling=True, stage_port=None, trackball_speed=1, **session_kw)` → `(link, SEMControl, StageControl or None)` |
| `microscope/bundle.py` | `MicroscopeBundle` (link, sem, stage, settings, field_scale, autotune), `open_bundle` |
| `microscope/link.py` | `MicroscopeLink` (per-port worker, priority queue, state, failure log), `NotConnected`, `default_log_dir` |
| `microscope/poll.py` | `Poller`, `PollTask` |
| `microscope/sem.py` | `SEMControl`, `ALL_ITEMS`, `POLLED`, `ON_DEMAND_ITEMS`, `PRESET_KEYS`, `MAGNIFICATIONS` |
| `microscope/stage.py` | `StageControl`, `StageBusy`, `StageRecovering`, `r_target`, motion constants |
| `microscope/control.py` | `MicroscopeControl` interface, `StubMicroscope`, `NotAvailable` |
| `microscope/coupling.py` | `FieldScale` (field = K / magnification) |
| `microscope/settings.py` | `MicroscopeSettings` (`microscope.json`) |
| `microscope/gui.py` | `MicroscopeWindow`, `StagePositionsPanel`, `MoveDialog`, `BeamPresetDialog` |
| `microscope/movewait.py` | `StageMoveDialog`, `run_blocking_move` |
| `microscope/sim.py`, `sim_optics.py` | `simulated_session`, `SlowSimulatedInstrument`, `SimOptics`, `couple_sim_optics` |
| `microscope/s3000/transport.py` | `SerialTransport` (pyserial), `list_serial_ports`, `BAUD_RATE = 9600` |
| `microscope/s3000/channel.py` | `LineChannel` (CR lines, raw log), `FramedLineChannel` (stage frames), `LogEntry`, `validate_line_text` |
| `microscope/s3000/session.py` | `Session` (SEM client + stage client + channels) |
| `microscope/s3000/sem.py` | `SemClient`, `SemReply`, `parse_reply`, `RESULT_CODES`, `Timeouts` |
| `microscope/s3000/stage.py` | `StageClient`, `Axis`, `CoordinateCodec`, `cmd_*` builders, `parse_stage_message`, `MotionState`, `AXIS_EVENT_MEANINGS` |
| `microscope/s3000/commands.py` | SEM command builders, ranges, `READ_COMMANDS`, `MAG_PRINTED` |
| `microscope/s3000/focus_wd.py` | `WD_TABLE`, `wd_from_focus`, `focus_for_wd` |
| `microscope/s3000/errors.py` | exception classes |
| `microscope/s3000/simulator.py` | `SimulatedInstrument`, `FramedStagePort`, `SimOptions` |

### Install and dependencies

- Python ≥ 3.10. Core: numpy ≥ 1.24, scipy ≥ 1.10, numba ≥ 0.60.
- Extras (`pyproject.toml`): `gds` gdstk ≥ 0.9; `gui` PySide6 ≥ 6.5 + pyqtgraph ≥ 0.13; `ni` nidaqmx ≥ 0.9; `eds` pyusb ≥ 1.2 + libusb-package ≥ 1.0; `microscope` pyserial ≥ 3.5; `picoammeter` pyvisa ≥ 1.13; `test` pytest, pytest-qt and GUI packages; `all` = everything but the pytest packages.
- Only console script: `easyebl = easyebl.app:main`.
- Non-pip drivers: NI-DAQmx runtime (USB-6363), NI-488.2 + NI-VISA (GPIB picoammeter), WinUSB/libusb for the DP5.
- pytest markers: `system`, `gui`, `hardware`.

### Command line

`easyebl [--sim] [--config FILE] [--open LIST]`

| Option | Effect |
|---|---|
| `--sim` | `SystemConfig.as_simulated()`: DAQ→`sim`, EDS→`mock`, microscope port→`sim`, picoammeter→`sim`; EDS / microscope / picoammeter set to `none` stay `none`. Hardware config not saved this session (`persistent=False`). `microscope.json`, `eds.json`, `litho.json`, `mainwindow.ini` are still the normal files and can still be written (K is not: simulators keep it in memory) |
| `--config FILE` | a **SystemConfig** JSON (schema of `system.json`); Configure… saves to it; `mainwindow.ini` goes next to it. Not a DAQConfig JSON: unknown keys are ignored, so a DAQConfig file yields an all-simulator configuration |
| `--open a,b` | keys `sem`, `eds`, `litho` (tabs), `microscope` (left side bar shown). The last tab named ends in front |

- Unknown key: `easyebl: error: unknown subsystem(s): xyz`, exit code 2.
- No options for ports, rates or input mode; those are only in Configure….

### Startup sequence

`app/__init__.py:main`:
1. Parse arguments; create `QApplication`.
2. Single-instance check: connect to local socket `easyebl-<alphanumeric user name>` (500 ms). If it connects: send `show` or `open k1,k2`, wait ≤ 3 s for `ok`, print `easyEBL is already running – its window was brought to the front.`, exit 0.
3. Dark theme, splash; `SystemConfig.load`; apply `--sim`.
4. `EasyEBLApp(...)` creates `SystemBackend` (nothing opened yet) and `MainWindow`; `_listen` opens the local server (removes a stale one).
5. `EasyEBLApp.start` → `SystemBackend.start` opens **DAQ → EDS → microscope (SEM port, then stage port) → picoammeter**. A failure is stored in `SystemBackend.errors[key]`, shown on the splash as `<name>: failed – <reason>`; the start goes on.
6. Auto-reconnect thread starts. `MainWindow.build` creates the tabs SEM, EDS, Lithography, then the microscope panels and beam monitor; layout restored; status timer 1 s (`EasyEBLApp.STATUS_MS`).
7. `--open` subsystems shown.

Splash texts: `Reading the configuration…`, `Loading the settings…`, `Opening the DAQ (Dev1)…`, `Opening the EDS (DP5)…`, `Connecting to the microscope (COM4, stage COM7)…`, `Opening the picoammeter (Keithley 486, GPIB0::22::INSTR)…`, `Building the windows…`.

Single-instance consequences:
- One easyEBL per OS user. `--sim` and `--config` of a second start are **ignored**; the running window comes forward.
- A hung instance still holding the socket makes every new start exit at once with the "already running" text (the result does not depend on the `ok` reply). Fix: end the old process.
- Separately `hal/devlock.py:DeviceLock` (`easyebl-NI-<device>.lock` in the temp folder) stops a second process (script, other user) from using the same DAQ: `NI-Dev1 is in use by another easyEBL process (PID n) – use its window instead of starting a second program`.

### Configuration files

| File | Windows default | Linux/macOS default | Override | Class |
|---|---|---|---|---|
| hardware config | `%APPDATA%\easyEBL\system.json` | `~/.config/easyebl/system.json` | `--config`, `EASYEBL_SYSTEM_CONFIG` | `app/config.py:SystemConfig` |
| microscope settings | `%APPDATA%\easyEBL\microscope.json` | `~/.config/easyebl/microscope.json` | `EASYEBL_MICROSCOPE_SETTINGS` | `microscope/settings.py:MicroscopeSettings` |
| lithography settings (stage positions, field sizes, calibrations) | `%APPDATA%\easyEBL\litho.json` | `~/.config/easyebl/litho.json` | `EASYEBL_LITHO_SETTINGS` | `litho/settings.py:LithoSettings` |
| EDS settings | `%APPDATA%\easyEBL\eds.json` | `~/.config/easyebl/eds.json` | `EASYEBL_EDS_SETTINGS` | `eds/settings.py:EDSSettings` |
| window layout | `mainwindow.ini` in the **folder of the system config** | same | follows `--config` / `EASYEBL_SYSTEM_CONFIG` | `MainWindow.save_layout` |
| link failure logs | `%APPDATA%\easyEBL\linklogs\` | `~/.config/easyebl/linklogs/` | `EASYEBL_LINK_LOG_DIR` | `microscope/link.py` |

- If `APPDATA` is unset the Windows base is the home folder. `system.json` and `microscope.json` are written atomically (`<file>.tmp`, then replaced), indent 2, UTF-8.
- `SystemConfig.load` and `MicroscopeSettings.load`: missing, unreadable or invalid JSON → **defaults, no message**. This includes JSON saved with a UTF-8 BOM. In `SystemConfig` a wrong type in `wiring` (TypeError) also discards the whole file. The next save overwrites the broken file. Unknown keys are dropped.
- There is no general application log file. Messages live only in the Messages box (max 3000 lines). Only link failures go to disk.

#### system.json

| Section.key | Default | Meaning / values |
|---|---|---|
| `daq.backend` | `"sim"` | `"sim"` or `"nidaqmx"` |
| `daq.device` | `"Dev1"` | NI MAX device name |
| `daq.preset` | `"usb6363"` | `"usb6363"`; anything else = generic `DAQConfig()` (`"default"`) |
| `daq.config_file` | `""` | DAQConfig JSON; replaces the preset |
| `daq.rate` | `null` | S/s; null = device maximum, simulator 500 kS/s |
| `daq.latency_ms` | `250.0` | output buffer depth (minimum used: 5 ms) |
| `daq.ai_terminal` | `null` | `DIFF`, `RSE`, `NRSE`, `PSEUDO_DIFF`; null = preset (6363: RSE) |
| `daq.ai_range_v` | `null` | ±V: 10, 5, 2, 1, 0.5, 0.2, 0.1; null = preset |
| `daq.invert_x`, `invert_y`, `swap_xy` | `false` | scan orientation; inversions act on the outputs, after the swap |
| `eds.mca` | `"mock"` | `"dp5"`, `"mock"`, `"none"` |
| `eds.external_control` | `true` | switch the SEM to external scan for EDS jobs |
| `microscope.port` | `"sim"` | `"COM4"` …, `"sim"` (SEM **and** stage simulated), `"none"` |
| `microscope.baudrate` | `9600` | SEM port only. Menu: 1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200 |
| `microscope.stage_port` | `"COM7"` | stage controller's own port, always 4800 baud; `"none"` = no stage |
| `microscope.stage_mirror_x` | `true` | stage +X moves the image to +x |
| `microscope.stage_mirror_y` | `false` | stage +Y moves the image to +y |
| `monitor.visible` | `true` | beam monitor |
| `monitor.resolution` | `256` | pixels per axis over ±10 V |
| `monitor.retention_s` | `2.0` | persistence; 0 = until Clear |
| `monitor.fade` | `true` | older samples fade |
| `picoammeter.kind` | `"sim"` | `"keithley486"`, `"sim"`, `"none"` |
| `picoammeter.resource` | `"GPIB0::22::INSTR"` | VISA resource |
| `wiring` | `null` | null = wiring of the preset / config file; else the object below |

`wiring` (`hal/wiring.py:Wiring`) defaults = 6363 preset: `ao_x "ao0"`, `ao_y "ao1"`, `aux0 "ao2"`, `aux1 "ao3"`, `blank_line "port0/line23"`, `blank_active_high false`, `timed_lines {}`, `external_control_lines {"PFI6": true, "PFI7": true}` (true = active high = external scan), `static_lines {}`, `static_lines_active_high {}`, `ai_channels {"video": "ai0"}` (first = SEM image), `eds_video "video"`, `sample_clock_out null`, `start_trigger_out null`.

Minimal hardware file (a section left out takes its **simulator** default):
```json
{"daq": {"backend": "nidaqmx", "device": "Dev1"}, "eds": {"mca": "dp5"},
 "microscope": {"port": "COM4", "baudrate": 9600, "stage_port": "COM7"},
 "picoammeter": {"kind": "keithley486", "resource": "GPIB0::22::INSTR"}}
```

#### microscope.json

| Key | Default | Meaning |
|---|---|---|
| `port` | `"COM4"` | record only; the app opens `system.json: microscope.port`. Fallback for `tests/hardware` |
| `sem_polling` | `true` | stored but **ignored**: `open_bundle` always polls the SEM |
| `stage_polling` | `true` | Auto-read check box |
| `field_at_1x_um` | `100000.0` | K, field (µm) of the full deflection range at ×1 |
| `manual_magnification` | `1000.0` | used while the SEM reports no magnification |
| `stage_backlash_um` | `50.0` | X/Y approach; 0 = off (GUI 0–1000) |
| `stage_z_backlash_um` | `50.0` | Z approach, from below; 0 = off (GUI 0–1000) |
| `stage_r_backlash_deg` | `1.0` | R approach; 0 = off (GUI 0–30) |
| `stage_retry_tries` | `3` | stage reads without answer before *not connected* (min 1). No GUI |
| `stage_retry_wait_s` | `10.0` | wait between those tries. No GUI |
| `stage_trackball_speed` | `1` | 0 Slow, 1 Medium, 2 Fast |
| `column_advanced` | `false` | unused in this version |
| `beam_presets` | `[]` | see Beam presets |

- Migration: `field_mag_product_um` → `field_at_1x_um`; `sem_status_poll_s` → `sem_polling`.
- Values are not type-checked on load.
- Edit by hand only while easyEBL is closed: the file is saved again on every approach / trackball / preset / K change and at close.

#### mainwindow.ini

QSettings INI: `geometry`, `state` (docks, `MainWindow.STATE_VERSION = 2`), `tab` (index). Saved on every close event. Unusable state → default layout (left 340, right 420, bottom 230 px). Panels lost or off screen: *Panels → Reset the layout*, or delete the file while closed.

### SystemBackend

`app/backend.py:SystemBackend(config, eds_settings_path=None, microscope_settings=None, microscope_delay_s=0.25)`. No Qt; usable from scripts: `SystemBackend(SystemConfig.load()).start()`, `.close()`.

Attributes: `manager` (DAQManager), `engine` (ImagingEngine), `mca`, `eds` (EDSController), `eds_settings`, `microscope` (MicroscopeBundle), `beam_current` (BeamCurrentMonitor), `errors`, `started`, `busy`.

Open order and dependencies:
1. `_open_daq`: DAQConfig from preset/file + wiring; `DAQManager.open(allow_missing=True)` (a missing board is not an error); `ImagingEngine`.
2. `_open_eds`: needs the manager, else error `needs the scan DAQ`. Creates the controller, then `eds.reconnect()`.
3. `_open_microscope`: `open_bundle`; a port that cannot open leaves the link *not connected* (`COM4: not connected – <reason>`); `tie_field([engine, eds])`; simulator couplings; `AutoTuner`.
4. `_open_picoammeter`: the monitor thread connects by itself.

Close order (`close`): stop the auto-reconnect thread (join 5 s) → picoammeter → microscope (autotune, field scale, save `microscope.json`, stage link, SEM link) → EDS controller → engine → MCA → DAQ manager.
- Program shutdown uses `close(release_blanker=True)`: the **beam is left unblanked** at the park position, scan given back to the SEM. `restart_backend` (Configure) closes with the beam blanked.

`reconnect(key)`, keys `RECONNECTABLE = ("daq", "eds", "microscope", "stage", "picoammeter")`; returns a Future or raises `RuntimeError`:

| Message | Cause |
|---|---|
| `the DAQ could not be set up: … (Hardware → Configure…)` | `_open_daq` failed (bad wiring / config file); no manager exists |
| `the DAQ is busy ('X' is using the DAQ (stream running)): stop it first` | scan, exposure, oscilloscope |
| `the DAQ is busy (the DAQ is reserved by 'X' (reason)): stop it first` | exclusive lease |
| `EDS: <error or "not configured">` | no EDS controller |
| `an EDS acquisition is running: stop it first` | busy |
| `the SEM is not configured (Hardware → Configure…)` | no SEM link |
| `the stage is not configured (Hardware → Configure…)` | no stage link; also when `stage_port` equals the SEM port |
| `the stage is moving: wait for it (or STOP) first` | `StageControl.busy` |
| `picoammeter: …` | no monitor |

The SEM reconnect is never refused.

Auto reconnect (`_auto_reconnect`, `AUTO_RECONNECT_S = 3.0`): SEM, stage (not while busy), EDS (not while busy) when not connected; one attempt at a time per device. The DAQ retries in `hal/connection.py:ReconnectWatchdog` (0.5 s; 5 s while the device refuses to open, e.g. held by another program); the picoammeter in its monitor (3 s).

### Status lights

`SystemBackend.status()` → `ComponentStatus(state, text)`; `MainWindow.update_status` every 1 s. Names (`COMPONENTS`): `Scan DAQ`, `EDS pulse processor`, `SEM`, `Stage`, `Picoammeter`.

| State | Colour | Meaning |
|---|---|---|
| `ok` | green `#4c4` | hardware connected |
| `sim` | blue `#6af` | simulator |
| `warn` | orange `#fb4` | connected but needs attention; only produced by EDS (`DP5: error…`) |
| `waiting` | orange | defined but never produced |
| `error` | red `#f55` | not connected; label `<name> – Reconnect`, click reconnects, tooltip gives the reason |
| `off` | grey `#777` | not used (configured `none`); its Reconnect action is disabled |

Tooltip texts:
- `S-3000 on COM4`; `S-3000 simulator`; `SEM (COM4): not connected – <reason> – Reconnect (Hardware menu)`
- `stage controller on COM7`; `stage simulator`; `stage (COM7): not connected – <reason> – Reconnect (Hardware menu)`; `not connected` alone = no separate stage link (stage port equal to SEM port)
- `NI Dev1 connected`; `NI Dev1: not connected – device not found (tries again by itself; Reconnect: Hardware menu)`; `simulator`
- `DP5 connected (S/N …)`; `DP5 mock device`; `DP5: not connected – <why> – Reconnect (Hardware menu)`
- `Keithley 486 … connected`; `simulated beam current`; `…: not connected – … (tries again by itself; Reconnect: Hardware menu)`
- `not used`; `not started`

Transition messages: `<name> not connected: <text>` (only if it had been seen connected before, so not for a device missing since the start) and `<name> connected again`.

Other status bar labels: `SEM port idle` / `SEM port: <job> (+n queued)`; `stage read every 0.6 s` (+ `(moving)`), `stage auto-read on` / `stage auto-read off`, `no stage`, `stage not answering – trying again (2/3) in 9 s`.

### Reconnect in place and Configure

- **Hardware → Reconnect ▸** (per device or All), or click a red light. Same handle objects; windows are not rebuilt. Messages: `SEM: reconnecting…`, then `SEM: connected` or `SEM: not connected – <error>`; refused: `Scan DAQ: not reconnected – <reason>`.
- After a reconnect: SEM → `SEMControl.reconnected` reads all 15 settings; stage → `StageControl.reconnected` clears the retry, sets motion states idle, sends the start-up settings, reads positions; DP5 → model, serial, channels re-read. **Nothing is resent.**
- Greying: the Column group while the SEM link is down, the Stage group while the stage link is down (`MicroscopeWindow._sync_links`); tooltips `SEM not connected – Reconnect (Hardware menu)` / `stage not connected – Reconnect (Hardware menu)`. The Advanced… window is not greyed; its requests then fail with `NotConnected`.

`EasyEBLApp.configure` → `HardwareDialog`; *Apply & reconnect*:
- `apply_in_place`: only `microscope.port`, `stage_port` and/or `baudrate` changed, all real ports before and after → saved, the link moves (`MicroscopeLink.set_port`), message `SEM: moving to COM5…`.
- **Nothing changed → nothing is reconnected**, despite the button text. Use Reconnect.
- Anything else (including the mirror flags, or changing to/from `sim` / `none`) → `restart_backend`: asks `Reconnecting closes <busy list or "every subsystem">. Continue?`, closes and rebuilds every subsystem. Unsaved-data prompts can cancel it.
- The button is disabled while the Wiring tab has conflicts (tab title `Wiring ⚠ n`).
- *All simulators* fills in simulators. With `--sim`: `Started with --sim: changes apply to this session and are not saved.`
- Save failure: `Configuration not saved: <OSError>`.
- Ports can be typed by hand (text up to the first space is used); `↻` lists ports again.

Wiring conflict messages (`Wiring.check`; from a file raised as `ValueError: wiring: …` and the DAQ is not set up):
- `Scan X: 'X' is not an analog output of the NI USB-6363`
- `Blanker: 'X' is not a hardware-timed line (port0/line0–31)`; `Timed line 'n': 'X' is not on port0`
- `External control: 'X' is not a static line (PFI0–15 / port1–2)`; `Static line 'n': …`
- `Video input 'n': aiX is the negative input of a differential pair in DIFF`
- `At least one video input is needed (the SEM image)`; `EDS SE input 'x' is not one of the video inputs`
- `… share the analog output …` / `… share the line …` / `… share the analog input …`
- `… is on port0, which the scan stream drives as a whole – use PFI0–15`

### Main window

Layout: centre tabs **SEM, EDS, Lithography**; left dock *Microscope* (Column group, Stage group, Beam monitor; fixed at its minimum width); right dock *<tab> settings*; bottom dock *Data* = **Messages** and **EDS live spectrum**; status bar lights.
- A tab is built whenever its handle exists, even when the device is not connected. Only "not used" or a failed setup gives a placeholder: `<tab> is not available.` + reason; left bar: `Microscope not available.` SEM and Lithography need the DAQ handle; EDS needs EDS + DAQ; the left bar needs the SEM link.
- A tab that fails to build: message `<tab>: cannot open – <Type>: <msg>`.

Menus: *File* (active tab's file actions, `Shut down easyEBL…` Ctrl+Q) · *Hardware* (`Configure…`, `Reconnect ▸` Scan DAQ / EDS pulse processor / SEM / Stage / Picoammeter / All, `Hardware Debug…`) · the active tab's menus · *Panels* (Microscope, Settings, Data, `Reset the layout`) · *Help* (`About easyEBL`: version, config path, all component states).

Shortcuts: Esc (stop everything), Ctrl+Q. Tab shortcuts work only while that tab is shown. SEM tab: F5 run/freeze, F6 single, F3/F4 scan speed step −1/+1, F9 capture, Ctrl+S save, Ctrl+A auto levels, Shift+arrows shift the scan region, Ctrl +/−/0 zoom / full field, Return/Enter confirm a pick.

**Esc** (`MainWindow.stop_everything`): stage S0 → lithography (pick cancelled, run aborted) → EDS stop → auto function cancel → SEM scan stop. Message `STOP (Esc): stage, lithography, EDS, SEM scan` (lists what was told to stop, not what was running). Per-item failure: `STOP <what>: <Type>: <msg>`. Not stopped: the oscilloscope's own stream, HV, the SEM's own ABC/AGA.
- In the modal *Stage moving* window Esc = STOP of the stage only. In a busy window (auto focus …) Esc = cancel; for ABC/AGA it only prevents the scan from resuming.

Messages (`MessageLog`): `[source]` easyEBL, SEM, EDS, Lithography, Microscope. Colour is **keyword based**: red if the line contains `error`, `failed`, `fail:`, `cannot`, `not available`, `stop (esc)`, `disconnected`, `aborted`; orange for `warning`, `warn:`, `check `, `not changed`, `no improvement`, `outside`, `too `. A red line is not proof of a fault, and a plain `… not connected …` line is not coloured.

Closing the window = shutdown: `Shut down easyEBL?` / `The window closes and the hardware is disconnected.` + `Still running: SEM scanning, EDS acquisition, stage moving (it will be stopped).` Refusing an unsaved-data prompt cancels the shutdown.

Beam monitor: *Beam current* (picoammeter, refreshed every 200 ms; `—` = none / not connected, reason in the tooltip); *Last measured (HH:MM, d Mon)* from `litho.json` (`cup_current_pa`, `cup_current_time`); X/Y screen of the samples written to the DAQ.

**Release Beam Blanker** (`BlankerReleaseButton`): stops a running SEM scan or auto function, retries ≤ 10 s for the hand-over, then `DAQManager.release_blanker` (internal scan, beam on at the park position).
- `Beam Blanker Released` and grey while released; any beam use in easyEBL engages the blanker again.
- Success: `Beam blanker released: the SEM scans by itself (any beam use in easyEBL blanks again).`
- Refusals prefixed `Release Beam Blanker: `, e.g. `cannot release the blanker while 'X' scans`, `'X' uses the external scan`. EDS and lithography runs are never stopped by it.

**Hardware Debug…** (refresh 500 ms): AO set/measured, AI mean/RMS (200 samples at 100 kS/s), *Blanked* and *External scan (DAQ)* check boxes (disabled while a stream runs), picoammeter *Read now* / *Zero correct*, DP5 status fields, raw status, diagnostics. `busy` in a cell = a stream owns the DAQ. Closing it returns its external-scan claim.

**Oscilloscope / FFT…**: points 1024–1048576, rate 1 kS/s–2 MS/s, range ±0.1–±10 V, average 1–100. A configured video input during a scan rides along (`riding along the scan (…)`; `waiting for a scan that records the video input`); otherwise it takes the DAQ exclusively (asks to stop SEM/EDS; `A lithography schedule is running: Oscilloscope waits until it has ended.`).

### Run lock

`LithoWindow.runLock(mode)` → `MainWindow._connect_run_lock` → `set_run_lock` of `MicroscopeWindow` and `SEMWindow`. Modes: `""`, `"run"`, `"focus"` (the run asks for a manual focus).

| Control | run | focus |
|---|---|---|
| HV value, HV button, Magnification, Beam coarse/fine, Beam Preset…, AGA, Scan rotation | locked | locked |
| WD, Focus coarse/fine, Stigmation X/Y | locked | free |
| SEM tab: A. F., A. Stig | locked | free |
| SEM tab: A. G. A., Align R | locked | locked |
| Contrast, Brightness, Auto C/B | free | free |
| Scan mode, Detector, Freeze, Read All, trackball, stage Set/Goto/double-click moves | **not locked by this code** (a stage move is only refused while another runs) | same |

Column title note: `Schedule: column locked` / `Schedule: focus and stigmate by hand`. It is a GUI lock only; `SEMControl` calls from scripts are not blocked.

### Link worker (`microscope/link.py:MicroscopeLink`)

- One link per port: SEM link (`role "sem"`, name `microscope link`) and `link.stage_link` (`role "stage"`, name `stage link`). Each has its own worker thread, priority queue, poller, state, failure log. They share one `events` bus and never wait for each other.
- States: `connected`, `disconnected`, `closed`.
- `submit(fn, priority=READ, what="", key=None)` → Future; `call(...)` waits (60 s; not for GUI threads). `key` de-duplicates waiting requests.

| Priority | Value | Use |
|---|---|---|
| `RECONNECT` | −1 | reconnect |
| `SEM_SET` | 0 | SEM settings/actions |
| `STAGE_CMD` | 1 | stage moves, start-up, S2 |
| `READ` | 2 | explicit reads |
| `POLL` | 3 | background reads |

- Lower value first, FIFO within a priority; a running request is never interrupted. A long SEM routine (ABC, AGA, HV ON) blocks the SEM queue until answered; the stage link is unaffected.
- The link becomes `disconnected` when a job raises `ConnectionUncertain` (lost / garbled reply) or `TransportError` (port). Other exceptions (`CommandFailed`, `StageCommandRejected`, `MotionError`, …) leave it connected.
- While disconnected every request fails at once: `NotConnected: microscope link not connected (COM4) – Reconnect (Hardware menu)` (or `stage link not connected (COM7) …`).
- Closed: `RuntimeError: microscope link closed`.
- Event messages: `microscope link disconnected: <error>`, `microscope link connected (COM4)`, `<job>: <Type>: <msg>` for failures.
- A pulled USB-serial adapter is seen by the reader thread, but the link state changes only at the next request (≤ one poll).

Failure log: on the connected → disconnected transition, written 3 s later (`log_delay_s`, so late replies are in it), to `linklogs/link_YYYYmmdd_HHMMSS.log` or `link_stage_YYYYmmdd_HHMMSS.log`.
- Content: header with the reason; last 200 jobs (start, kind, what, outcome); raw port log (TX / RX / NOTE, up to 20000 entries).
- Message: `microscope link log saved: <path>`; failure: `the link log could not be written to <path>: <e>`.
- Simulated links write none. Files are never deleted automatically. A port that could not be opened at the start writes none (no transition).

Reading the raw log (`12:34:56.789 TX   R MAG<CR>`), NOTE texts:
- `port opened`, `port not opened: …`, `transport error: …`
- `SEM read failed – …: trying again (2/3)`, `SEM read 'R MAG' answered on try 2`, `partial line discarded before a retry`
- `SEM line with no request waiting (late or unsolicited): …`, `SEM link uncertain: …`
- `stage query '#00R3': no response (recoverable)`, `stage link uncertain: …`, `stage observation: …`
- `line without the stage frame dropped: …`, `late answer K (last sent: M) dropped: …`, `unclaimed line …`
- `motion wait timed out; state uncertain (no command resent)`
- `SEM link resynchronized by user`, `Stage link resynchronized by user` (written by every reconnect, automatic ones too)

### Polling (`microscope/poll.py:Poller`)

One `Poller` per link; reads back to back, no fixed interval (the next starts when the last is answered).

| Link | Round |
|---|---|
| SEM | `MAG` → `FOCUS C` → `FOCUS F` → `HV` (every 2nd round) |
| Stage | X/Y (`00R3`) → Z/T (`20R3`) → R (`10R1`), also during moves |

- SEM read ≈ 0.25–0.75 s; stage read 0.13–0.19 s, round ≈ 0.5 s (obs).
- Everything else on the SEM (emission, beam, stigmator, contrast, brightness, RUN, detector, scan, rotation) is read only at start/reconnect, after easyEBL sets it, and by *Advanced… → Read All* (`ON_DEMAND_ITEMS`). **A change of these on the SEM's own panel is not seen until Read All.**
- Chamber pressure (`R VACD`, state `pressure`; not in the manual, checked on the S-3000) and vacuum mode (`R VAC`, state `vacuum`), `SEMControl.read_vacuum`: shown in Column → Advanced… as *Pressure* and *Vacuum mode*. Replies `<1Pa`, `1` … `270`, `>270Pa` are shown as `< 1 Pa`, `10 Pa`, `> 270 Pa`. The pressure is polled every 4th round (≈ 5 s), the mode only while that window is open; *Read All* reads both. The status bar's *Vacuum* light (`MainWindow.update_vacuum`): green `< 1 Pa`, red 1 Pa or more (with the pressure; also in low-vacuum mode), gray not known; a change is written to Messages. `not available`: the SEM refuses the read. The mode says only what is selected: in high vacuum a pumped chamber reads `< 1 Pa`.
- After a failed read the poller waits 1 s. A poll waiting > 120 s counts as failed.
- `poller.held()` (nestable context manager) starts no new reads. `SEMControl.hold_polling()` holds the SEM link's poller only. Users: auto focus/stigmation, imaging for calibrations, field writing, Align Rotation.
- Measured cost/period: tooltip of the stage-read label; `poller.stats()`.

### SEM protocol (Hitachi S-3000, RS-232)

Port: 9600 baud, 8 data bits, no parity, 1 stop bit, no flow control; line end CR (0x0D); ASCII; write timeout 2 s. One request outstanding at a time.

Syntax:
- Setting/action: `<CMD> <args>` CR. Read: `R <ITEM>` CR. Single spaces only.
- Reply to a setting: `<echo> <result>` CR. Reply to a read: `<echo> <data> <result>` CR, e.g. `R MAG 1.2k G0`.
- The reply to a setting/routine comes only **after execution** (ABC, AGA, HV ON take long).
- Echo is upper-cased (`MAG 10k` → `MAG 10K G0`), a leading `#` is dropped (obs); read data keep their case. `echo_variants` accepts all forms.

Result codes (`RESULT_CODES`); any but `G0` → `CommandFailed`, the link stays connected:

| Code | Meaning |
|---|---|
| `G0` | Normal end |
| `E1` | Abnormal end |
| `E2` | Unexecuted (unexecutable); also stage lines while stage control is off (obs) |
| `E6` | S3 motor drive stage unconnected; also `#STAGE OFF` while already off |
| `E7` | Data reading error |
| `E8` | Undefined command received |
| `E9` | Unacceptable set value 1 or set value 2 received |

Reply timeouts (`Timeouts`):

| Request | s |
|---|---|
| default (reads, settings) | 5 |
| `HV ON` / `HV OFF` | 60 |
| `ABC`, `AFC`, `ASF`, `AFS`, `AGA` | 180 |
| `AUTO1`, `AUTO2` | 600 |
| `VAC` | 600 |
| `#PHOTO ON` | photographing time + 120 |

Retries: only reads, `read_attempts = 3` with `retry_quiet_s = 0.3` between (late reply set aside, partial line dropped), so a silent SEM takes ≈ 15.6 s to be declared. Settings are **never** resent: one timeout → not connected, and the setting may or may not have been executed.

Commands used by the HAL:

| Purpose | Command | Range |
|---|---|---|
| Magnification | `MAG <token>` | 65 listed values; ≥ 1000 needs k notation (`MAG 1200` → `E9`, `MAG 1.2k` ok) (obs) |
| HV | `HV 5.00`, `HV 20.0`, `HV ON`, `HV OFF` | 0.30–9.99 kV step 0.01; 10.0–30.0 kV step 0.1; `R HV` gives kV or `OFF` |
| Focus | `FOCUS C n`, `FOCUS F n` | 0–16383 (SEM clamps at ≥ 5174 at 30 kV, lower at lower voltages), 0–4095 |
| Stigmator | `STG X n`, `STG Y n` | 0–4095, SEM steps of 16 |
| Beam current 1 | `BEAM C n`, `BEAM F n` | 0–99 raw |
| Contrast / brightness | `CONT n`, `BRT n` | 0–4095 |
| Freeze | `RUN ON`, `RUN OFF` | `RUN OFF` freezes the display; it does not blank the beam |
| Scan mode | `SCAN x`; `R SCAN` (answered though undocumented) | F TV 1, S TV 2, 1–4 slow, R reduced area |
| Raster rotation | `ROTATION n`, `ROTATION ON/OFF` | 0–359 |
| Detector | `INPUTS AF <token>` | SE, BSE1→`BSE`, BSE2→`ANU`, X-RAY1→`X1`, X-RAY2→`X2`, AUX1→`A1`, AE, EBIC→`EB`, CL, TE, IP (EP)→`EP`, AUX2→`A2` |
| Automatic | `ABC ON`, `AGA ON`, `AFC C/F`, `ASF ON` | AFC/ASF not used by the GUI |

- Driver-only (no GUI): `BEAM2`, `WD n` (3–60 whole mm), `VAC`, `#PHOTO ON`, `PSPEED` 40/80/200/400, `MPSPEED` 40/80, `SPLIT`, `DYNF` 0–255, `TILTC` 0–180, `MONIT`, `REDUCE`, `AUTO1/2 ON`, analysis positions. `VAC` needs `low_vacuum_capable=True`, else `ConfigurationError: VAC commands are only valid on low-vacuum-capable models (low_vacuum_capable=False)`. The protocol has no command to choose between the two beam-current memories.
- Magnifications: 15 18 20 25 30 35 40 45 50 60 70 80 90; 100 120 150 180 200 250 300 350 400 450 500 600 700 800 900; the same pattern as 1k–9k (1 1.2 1.5 1.8 2 2.5 3 3.5 4 4.5 5 6 7 8 9) and 10k–90k; 100k 120k 150k 180k 200k 250k 300k.

Quirks (obs) and how the code handles them:
- Stigmator: a single write of one ±16 step ends ±240 off within ~0.3 s. `set_stigmator` writes a change ≤ 16 counts twice, a larger one once, reads back, up to `STIG_RETRIES = 2` more tries; a readback within < 16 counts is accepted. After the last try no error is raised; the Future gives the value read back.
- Focus: each write is read back, rewritten once, then `RuntimeError: FOCUS F: set 2048, the SEM reads back 2040`.
- `WD n` has whole mm only, and `R WD` is the table read backwards and rounded, so easyEBL uses neither.

### SEMControl API (`microscope/sem.py`)

Setters queue at `SEM_SET` and return a `concurrent.futures.Future`; readbacks come from the cache at once (None = not read).

`state` keys: `hv_on`, `hv_kv` (None while off), `hv_setpoint_kv`, `mag`, `wd_mm`, `emission`, `beam_coarse`, `beam_fine`, `focus_coarse`, `focus_fine`, `stig_x`, `stig_y`, `contrast`, `brightness`, `running`, `detector`, `scan`, `rotation`, `vacuum`, `pressure`. `t_read[key]` = time of the last readback.

| Method | Notes |
|---|---|
| `magnification()`, `working_distance_mm()`, `accelerating_voltage_kv()` | voltage is None while HV is off |
| `set_magnification(m)` | listed values only (number or `"1.2k"`); resolves to the readback (the SEM may limit it) |
| `step_magnification(n)` | steps in the list |
| `set_hv(kv)` | setpoint only, does not switch HV on |
| `hv_on(kv=30.0)` | from off: sets the setpoint first (None keeps the SEM's), then `HV ON`, reads HV and emission |
| `hv_off()` | |
| `set_focus("C"/"F", n)`, `focus(delta, coarse=False)` | steps 8 fine / 64 coarse |
| `set_working_distance(mm)` | 4–60 mm, sends FOCUS C and F from the table, reads both |
| `set_stigmator("X"/"Y", n)`, `stigmate(dx, dy)` | step 16 |
| `set_beam("C"/"F", n)`, `set_contrast(n)`, `set_brightness(n)` | not read back |
| `set_rotation(deg)` | rounded, modulo 360; 0 sends `ROTATION OFF` |
| `set_scan(mode)`, `set_running(on)`, `set_detector(name)` | |
| `auto_brightness_contrast()`, `alignment("gun")`, `auto_focus(coarse)`, `auto_stigma()` | ABC, AGA, AFC, ASF. ABC/AGA need the SEM's own scan and the blanker released (the SEM window arranges both; a direct call does not) |
| `read_preset()`, `apply_preset(dict)` | beam presets |
| `refresh(items)`, `set_polling(on)`, `hold_polling()`, `pending(name)` | |

- Coalescing (`_set_latest`): repeated settings of one quantity while one is pending collapse to the last value.
- Raised before sending (`ValidationError`/`ValueError`): `Magnification 1100 is not in the permitted list (manual section 8)`; `Accelerating voltage must be 0.30-9.99 or 10.0-30.0 kV, got 35`; `15.05 kV is not on the 0.1 kV step for 10.0-30.0 kV`; `working distance must be 4–60 mm (got 3.5)`; `FOCUS F must be 0…4095`. The GUI shows `not sent: <text>`.
- `NotAvailable` texts: `magnification (not read yet)`, `focus fine (not read yet)`; the GUI appends ` – not available`.

GUI Column group:
- Acceleration box: HV on → Enter / leaving the box sends it; HV off → only kept for the next *HV ON* (box starts at 30 kV).
- HV ON/OFF asks first and opens a modal window until the SEM reports the state (HV re-read every 1 s, `HV_TIMEOUT_S = 120`): `HV ON: the SEM did not report HV on within 120 s`.
- Confirmation questions appear only on a real link, not on the simulator.
- Scan rotation is shown −180…180 (−5° is sent as 355).

### Focus and working distance (`s3000/focus_wd.py`)

- `effective focus e = FOCUS C + 0.08155 × (FOCUS F − 2048)` (`FINE_WEIGHT`, `FINE_CENTRE`).
- **Voltage**: the lens setting x = e + 167.0 = `FOCUS C + 0.08155 × FOCUS F` goes with √V\*, V\* = V (1 + 0.000978 V), V in kV; s = √(V\*(V) / V\*(30 kV)) (`lens_scale`):

  | Voltage | Lens setting for a WD |
  |---|---|
  | above 15 kV | x = s × x30(WD) |
  | 0.5–15 kV | x = s × (x30(WD) + D(V, WD)) |

  x30 is the 30 kV table below; D (+35 … −500 counts) is a correction the SEM adds at low voltage, interpolated in the measured rows of `s3000/focus_kv_data.py`. s: 25 kV 0.911, 20 kV 0.813, 15 kV 0.702, 10 kV 0.572, 5 kV 0.403, 1 kV 0.180.
- `wd_from_focus(c, f, kv)`: monotone cubic (PCHIP) through the table at that voltage (e → WD), linear extension outside, clamped to 3–60 mm. `focus_for_wd(mm, kv)`: input clamped to 4–60 mm, coarse = rounded e, remainder in fine counts. Without `kv`: 30 kV.
- Which voltage: `SEMControl.focus_kv()` = HV's, or the setpoint while HV is off. The SEM sets its focus anew for the same WD when the voltage changes; easyEBL reads the focus together with a new voltage. If HV is off when easyEBL starts, `R HV` says only `OFF`: the setpoint is then taken from the SEM's own `R WD` (read once). A setpoint changed on the SEM's panel while HV is off is seen only when HV is on.
- At 30 kV one coarse count ≈ 1 µm at 5 mm, 4 µm at 15 mm, 27 µm at 60 mm (1/s times that at a lower voltage); one fine count ≈ 1/12 of that. Higher focus value = shorter WD.
- Measured: the 30 kV table 2026-11-23; 15 voltages from 0.5 to 30 kV on 2026-12-12 (`WD n` sent, the focus read back). Checked at 14, 8, 4 and 1.2 kV, not used in the fit: within 5 µm of WD of the 30 kV table's own accuracy. The reference is the SEM's calibration, not a sample of known height.
- Table at 30 kV, WD mm → FOCUS C (FOCUS F is 2042–2053 throughout):

| WD | C | WD | C | WD | C | WD | C | WD | C | WD | C |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 4 | 16129 | 14 | 10939 | 24 | 8965 | 34 | 7869 | 44 | 7155 | 54 | 6647 |
| 5 | 15221 | 15 | 10670 | 25 | 8829 | 35 | 7784 | 45 | 7097 | 55 | 6604 |
| 6 | 14458 | 16 | 10422 | 26 | 8700 | 36 | 7703 | 46 | 7040 | 56 | 6562 |
| 7 | 13805 | 17 | 10193 | 27 | 8578 | 37 | 7625 | 47 | 6986 | 57 | 6522 |
| 8 | 13239 | 18 | 9980 | 28 | 8461 | 38 | 7550 | 48 | 6933 | 58 | 6482 |
| 9 | 12743 | 19 | 9783 | 29 | 8351 | 39 | 7478 | 49 | 6882 | 59 | 6444 |
| 10 | 12302 | 20 | 9598 | 30 | 8245 | 40 | 7409 | 50 | 6832 | 60 | 6406 |
| 11 | 11909 | 21 | 9425 | 31 | 8145 | 41 | 7342 | 51 | 6784 | | |
| 12 | 11554 | 22 | 9262 | 32 | 8049 | 42 | 7277 | 52 | 6737 | | |
| 13 | 11232 | 23 | 9110 | 33 | 7957 | 43 | 7215 | 53 | 6691 | | |

### Field scale (`microscope/coupling.py:FieldScale`)

- `field_um = K / magnification`; `um_per_volt = K / M / (2 × v_full_scale)`; K = `field_at_1x_um`, default `DEFAULT_FIELD_AT_1X_UM = 100000` (100 µm at ×1000) **until calibrated**.
- Magnification from the SEM; if it reports none, `manual_magnification` (default 1000).
- Applied to the imaging engine, the EDS controller and the simulated SEM; updated on every magnification change, including one made on the SEM panel (polled).
- `calibrate(measured_um, true_um)`: K × true / measured. `set_k(k)`. Message: `field calibration: 120000 µm at ×1 → 100 µm at ×1200`.
- Persisted to `microscope.json` only when neither the DAQ nor the SEM link is simulated; otherwise kept in memory and lost at exit.
- Errors: `the field at ×1 must be positive`, `the magnification must be positive`, `both lengths must be positive`.

### Beam presets

`microscope.json: beam_presets` = list of objects:
```json
{"name": "Preset 1", "beam_coarse": 50, "beam_fine": 50, "stig_x": 2048, "stig_y": 2048, "contrast": 2048, "brightness": 2048}
```
- Ranges: `beam_coarse`, `beam_fine` 0–99; `stig_x`, `stig_y`, `contrast`, `brightness` 0–4095; integers. HV, magnification, focus and WD are **not** in a preset.
- *Save current…* reads the six fresh; *Update from SEM* overwrites; *Recall* (or double-click) checks all six before sending anything.
- Messages (prefix `beam presets: `): `saved 'P1'`, `recalled 'P1'`, `'P1' not sent: preset stig x must be 0…4095 (got None)` (missing or out of range), `'P1' not saved – reading the SEM failed: …`, `recalling 'P1' failed: …`, `a preset named 'P1' exists already`, `a preset needs a name`, `Beam C must be a whole number 0…99`, `presets not saved: …`.

### Stage controller link

Port: own COM port, **4800 baud 8N1**, no software or hardware flow control enabled by easyEBL, CR line end (`microscope.baudrate` does not apply). Cable: SEM PC ↔ controller is a null-modem cable (pins 2↔3 and 7↔8 crossed); the PC port needs the same wiring (doc). A bare, unframed command gets no answer (doc).

Frames (`FramedLineChannel`):

| Line | Meaning |
|---|---|
| `*0D001A<L>--<cmd>` | PC command; `<L>` = A…Z, +1 per line, wraps Z→A; command without `#` |
| `*0C010A<L>--<reply>` | controller's answer, same letter |
| `*0D010A<l>--<line>` | controller's own message, its own letter (motion events, limit, touch); needs no acknowledgement (doc) |

- The controller can hold an answer back until the next line (seen 2026-12-16, an event at a move's end crossing a read) and stay one behind. After a timeout (2 s) the driver sends up to 3 dummy reads `10R1`, 0.5 s apart; while behind it waits only 0.3 s before one. Reconnect sends them too, before the start-up settings. Commands are never sent again.
- An answer is accepted once, only for a letter still outstanding; otherwise logged `late answer …` and dropped. Garbage before `*0` is ignored; unframed lines are dropped.
- Examples: `*0D001AH--00R3` → `*0C010AH--0Q1CD8D20C487F0`; `*0D001AJ--10R1` → `*0C010AJ--1P0001BC`; Z move done `*0D010AI--200`.

Command grammar `<u><a><op> <params>` (hex, upper case; u = controller, a = motor). Driver and error texts show it as `#uaop`:

| u a | Axis | Pulses per unit | Coordinate coding used |
|---|---|---|---|
| 0 0 | X | 25.6 /µm | unsigned 24 bit |
| 0 1 | Y | 25.6 /µm | unsigned 24 bit |
| 1 0 | R | 1849 /° | **signed** 24-bit two's complement |
| 2 0 | Z | 22.32 /µm | unsigned 24 bit |
| 2 1 | T | 3528 /° | unsigned 24 bit |

(The manual swaps the Z and T units; the code uses the corrected ones.)

| Op | Function | Reply |
|---|---|---|
| `M0 xxxxxx` | target | `uE0` |
| `C0` | start **both** motors of the controller | `uE0`, later `ua0` |
| `M3 xxxxxx ±` | constant speed (not used by the app) | `uE0` |
| `S0` | halt one axis | `uE0`, then `ua4` |
| `S2` | motors free (per controller) | `uE0` |
| `C2 xxxxxx` | rename the coordinate (never sent by `StageControl`) | `uE0` |
| `R0` | limit sensors | `uaA` none, `uaB` CW, `uaC` CCW, `uaD` both; `uE0` |
| `R1` | position | `uPxxxxxx` |
| `R3` | both positions + trackball speed | `uQxxxxxxyyyyyys` |
| `R4` | touch sensor | `uaK` on / `uaL` off; `uE0` |
| `R5` | trackball speed | `uSn` |
| `I0 mm00gg` | trackball mask (FF/FE/FC) and gain | `uE0` |
| `I1`, `I2`, `I3` | speed profile, CW soft limit, CCW soft limit (not readable) | `uE0` |
| `O1 n`, `O2 n` | trackball speed 0–2; limit mode 0 normal / 1 endless | `uE0` |

Acknowledgements: `uE0` accepted (not completed), `uE1` command error, `uE2` communication error.

Axis events `ua<code>` (`AXIS_EVENT_MEANINGS`), shown as `stage X: Beyond CW limit`:

| Code | Text | Motion state |
|---|---|---|
| 0 | Normal halt after MOVE | `completed` |
| 1 | Beyond CW limit | `limit` |
| 2 | Beyond CCW limit | `limit` |
| 4 | Halted by S0 during movement | `halted` |
| 6 | Within CW limit | unchanged |
| 7 | Within CCW limit | unchanged |
| 8 | Overcurrent protection activated | `fault` |
| 9 | Motor error (no encoder return pulse) | `fault` |

Other states: `idle`, `moving`, `uncertain` (wait timed out, or C0 unacknowledged). Readout colours: green normal, orange moving/halted, red limit/fault/uncertain.

Driver timeouts: acknowledgement 2.0 s; query 2.0 s; E0 expected after R0/R4 1.5 s; S0 waits ≤ 2.5 s for the bus, then is sent anyway.

### StageControl (`microscope/stage.py`)

Start-up settings (sent at start and after every reconnect):
1. `10O2 1`: R endless mode.
2. (part of 1.) `10I2 0A2827`, `10I3 000000`, then `10O2 1`: the manual's rotary enhance mode (`configure_rotary_enhance`). The controller keeps R within 0 … 360° itself and takes targets beyond it either way: turn = target − present coordinate (observed 2026-12-17: 350° → 370° turned +20°, read 10°; 20° → −10° turned −30°, read 350°; 5° → 725° two turns). The SEM leaves I3 at ≈ 30–35°, which refuses turns below it with E1.
3. `21I2 033AE0`, `21I3 FFF91C`: T soft limits −0.5° … 60° (`T_SOFT_LIMITS_DEG`). The controller kept its own lower limit above 18°, so T could not tilt down (every lower target E1, R0 `21C`; seen 2026-12-15). T's coordinate is signed, like R's: `M0 FFFC8E` took T to −0.25° and it read back `FFFC8E`.
4. `21I1 003720 000064`: T speed 4°/s, ramp 1 s (`T_SPEED_DEG_S`, `T_RAMP_S`). At the controller's own speed (≈ 7°/s, short ramp) T stopped part way up with event `218` (overcurrent), while slowing down: 0 → 55° stopped at 27.7°, 27.7 → 55° at 54.3°. 3°/s and 5°/s ran clean. Set only here; the trackball speed doesn't change it.
5. `00I0 FF00gg`, `01I0 FF00gg`, `00O1 n`: trackball. Slow (n 0, gain 4), Medium (1, 4), Fast (2, 8).

Success: `stage: start-up settings sent (R endless, T soft limits -0.5 … 60°, T speed 4°/s, trackball medium)`. Failure: `stage start-up: <step> not set: <error>`; the following steps are skipped. Steps are named `R endless mode`, `T soft limits -0.5 … 60°`, `T speed 4°/s, ramp 1 s`, `trackball medium`.

A T target outside −0.5° … 60° is refused before anything moves: `T: target -1.00° is outside the soft limits -0.5 … 60°` (`ValueError`). The Exchange position's T is held to the same range.

API:

| Member | Notes |
|---|---|
| `positions`, `pulses`, `t_read` | dicts by `"X","Y","Z","R","T"`; `positions["R"]` is modulo 360, `pulses["R"]` the raw coordinate |
| `move(targets, relative=False, approach=True)` | Future → final positions; own thread |
| `stop(axis=None)` | S0 now, bypasses the queue; cancels a move not started |
| `refresh(axes)`, `set_polling(on)` | |
| `busy`, `moving`, `motion_state(axis)`, `settling`, `recovering`, `recovery_text()` | |
| `set_trackball_speed(0–2)`, `send_startup()`, `started` (Future), `reconnected()` | |
| `backlash_um` 50, `r_backlash_deg` 1, `settle_tol`, `settle_timeout_s` 30, `settle_poll_s` 0.2, `move_timeout_s` 600, `recover_checks` 3, `recover_wait_s` 10 | |
| `approach_plan(targets, current)`, `r_target(cur, target)` | pure planning |

Move algorithm (`_run_move`):
1. Read the controllers of the commanded axes.
2. R *to*: any value modulo 360, the nearest way (`r_target`); R *by*: exactly that much, whole turns too, at most ±4000° at once (`R_MAX_TURN_DEG`). Before the second leg of an approach R is read again: the controller may have wrapped it.
3. Per controller (X with Y, Z with T, R): commanded axes all within `SKIP_BELOW` (X/Y/Z 1 µm, R/T 0.01°) are not moved: `stage move: X +0.40 µm – less than 1 µm: not moved`. Any of them farther: all of them are told to move. None left → the Future resolves at once.
4. One-way approach: X/Y must end travelling + by ≥ `stage_backlash_um`, R by ≥ `stage_r_backlash_deg`. If not, a first leg goes to target − backlash (X/Y clamped at 0). X and Y both commanded: always both, so the last leg is the same diagonal step (`backlash`, `backlash`) however the stage came; one axis alone: only when needed, the other holds. Z must end travelling − (the sample up) by ≥ `stage_z_backlash_um`: down, or up by less → first to target + approach (below), not when it is within 1 µm already; its lower limit is not known here, so a target close to it can fail there. T goes directly. So a − move or a short + move visibly overshoots and returns: normal.
5. Target < 0 for X/Y/Z/T is refused before anything moves.
6. Per leg: the partner axis of each controller is read (R1) and re-targeted where it is (C0 starts both motors); `M0` each; `C0`; wait for the events (≤ 600 s).
7. Final read, then settle: X/Y/Z/T re-read every 0.2 s until within tolerance (1 µm; T 0.01°), ≤ 30 s, and X/Y/Z steady: ≤ 0.3 µm off, or two readings ≤ 0.2 µm apart (waited for ≤ 3 s, then taken as it is). R does not correct: its reading after the event must be within 0.01°.
8. `S2` on the moved controllers, also after failure or STOP (the worm gears hold the stage). Not with `move(…, free=False)` (a field's moves, stage analysis): then `free_motors()`; `StageControl.held` = the controllers left on. Such a move also moves axes within 1 µm when their motors are off. A failed one releases them.

Read with no answer ("someone may be using the stage", e.g. its trackball):
- The reads pause, retried after 10 s, 3 tries in all, then the link is not connected. Meanwhile a move is refused.
- A move already running whose own read falls in that window **fails**, although the motors may have moved.
- `stage answering again` ends it.
- Exceptions: M0/C0/S2/start-up with no acknowledgement in 2 s are not repeated (not connected at once, start-up/S0: at the next request); the partner read of step 6 uses 3 tries × 2 s.

Exchange Out (`move(targets, clear_z=True)`, `clear_plan`): T, with Z when the target Z is ≥ the present one (the sample goes down); then X, Y, R; then Z when the sample goes up. Each group is one move as above, with its approach and settling. All controllers are read first; an axis not known or a target < 0 → nothing moves. STOP or an error ends it at that group. Position: `litho.json`, `exchange_position` {X, Y, Z, T, R} (default 10000, 25000, 27000, 0, 0); not a `StagePosition`. The button is off during a move and while a schedule runs.

Exchange In (`MicroscopeWindow.exchange_in`): the same kind of move to the Faraday cup's X/Y, Z 27000 µm, T 0° (`EXCHANGE_IN`); R stays. On arrival `SEMWindow.exchange_in`: `MAG 15` is sent (the SEM takes its lowest at this WD; read back), one image, the cup found → Align Rotation → live scan, full field. Cup not found: `Exchange In failed: no Faraday cup at its recorded position (…)`, live scan, R not turned. Cancel: the scan stays stopped. Enabled when `exchange_in_problem()` is empty: HV on, both links connected, stage still, cup recorded, no schedule / calibration run, no EDS job, SEM not capturing / recording / tuning / aligning.

STOP (`stop`, the red square button, Esc): S0 to the axes of running moves and any moving/uncertain ones; to all five when none is known to move. A halted move ends with `move did not complete: X=halted`. No reset is needed afterwards; the next move just starts.

Messages and errors:

| Text | Type | Cause |
|---|---|---|
| `a stage move is in progress: wait for it to end (or STOP)` | `StageBusy` | second move (API) |
| `a stage move is in progress – wait for it to end (or STOP)` | GUI message | same |
| `stage not answering (try 1/3) – is the stage in use? Trying again in 10 s` | `StageRecovering` (a `StageBusy`) | read unanswered |
| `stage not answering – trying again (2/3) in 8 s – move refused` | `StageRecovering` | move during the wait |
| `no response to '#00R3' within 2 s (3 tries, 10 s apart)` | `ConnectionUncertain` | controller silent → not connected |
| `no acknowledgement to '#00C0' within 2 s` | `ConnectionUncertain` | reply lost; the motion may have started |
| `'#10M0 …' rejected by stage controller 1: E1 (command error)` | `StageCommandRejected` | target beyond a controller soft limit, or bad parameter |
| `move did not complete: X=halted` / `=limit` / `=fault` / `=uncertain` | `MotionError` | STOP / limit switch / overcurrent or motor error / no event in 600 s |
| `stage did not reach the setpoint: R +0.05 deg off` | `MotionError` | R off after its event |
| `stage did not settle within 30 s: X +1.6 µm off` | `MotionError` | X/Y/Z/T never within tolerance |
| `stage settling: Z -2.1 µm off` | info | normal while settling |
| `settling: the position could not be read` | `MotionError` | no position |
| `X: target -10.0 µm is below the stage zero (negative coordinates are not enabled)` | `ValueError` | target < 0 |
| `R: by 5000° is too far at once (at most 4000°)` | `ValueError` | relative R too far |
| `relative move: the start position is not known`, `relative move of zero`, `no targets`, `unknown axis 'A' (X, Y, Z, R, T)` | `RuntimeError` / `ValueError` | bad request |
| `Axes already moving: X, Y` | `MotionError` | driver level |
| `halt: X: <reason>`, `stage stop: …` | `MotionError` / error event | S0 not acknowledged |
| `stage: S2 (motor free) controller 0: …` | error event | the move result still stands |
| `stage move cancelled`, `stage move ended: stopped`, `stage move ended: <e>`, `stage move done` | info | end of a move |
| `the stage needs a port of its own (stage_port)` | `ValueError` | StageControl on a link without stage link |

Stage GUI:
- Double-click an X/Y/Z/R/T readout → move dialog (to / by); R *to* an angle: the short way.
- On hardware *Set* (R) and *Goto* ask `Move …?`; the double-click dialog does not ask again.
- Every GUI move opens the application-modal *Stage moving* window (positions, `settling: … off`, STOP, no close button). Its line `The microscope port is reserved for the move: SEM settings wait until it ends.` is outdated: the ports are separate.
- X/Y/Z/T are decoded unsigned: a raw value just below zero (FFFFFF), if the controller sends one, shows as ≈ 655359.96 µm (X/Y), 751667 µm (Z), 4755.4° (T).

R facts (doc): the coordinate does not wrap at 360° (370.5° read back); `FFF8C7` = −1°; `C2` on R usually keeps the low 16 bits, so easyEBL does not rename it. Display is modulo 360.

### Stage positions

`microscope/gui.py:StagePositionsPanel`, stored in `litho.json: stage_positions` as `[{"name", "x", "y", "role"}]`; shared live with the Lithography window; X, Y only (no Z).

| Fixed position (role) | Panel label | Default |
|---|---|---|
| `calibration` | Calibration Position | (0, 0) |
| `faraday` | Faraday Cup | (0, 0) |
| `centre` | Stage Center (R axis under the beam) | (60000, 25000) |

- Until *Set*, *Goto* of the first two drives to X 0, Y 0.
- *Set* stores the stage's present X, Y (asks on hardware). *Goto* moves X, Y with the approach; Z and focus unchanged. *Add Custom Location* → `Custom1`, `Custom2`, …; ✎ rename, ✕ delete.
- Errors: `the stage position is not known (microscope not connected?)`, `a stage position named 'X' exists already`, `a stage position needs a name`, `'X' keeps its name`, `'X' is always kept (set it again instead)`, `no stage position named 'X'`.
- *Align Rotation using Faraday Cup* runs in the SEM tab.

### Simulators

Used with `--sim`, *All simulators*, or the default configuration.

| Component | Simulator |
|---|---|
| DAQ | `hal.SimulatedBackend`, real-time, noise σ 0.05, demo sample repeating every 120 µm, 500 kS/s default |
| EDS | the DP5 driver's mock device |
| SEM | `s3000/simulator.py:SimulatedInstrument`: same text grammar, result codes, k-notation rule, focus / WD / voltage coupling, coarse clamp; 0.25 s per reply; HV ON and auto routines ≈ 1 s more |
| Stage | a second instance behind `FramedStagePort` (frames as the controller); 0.15 s per reply; 51200 pulses/s on every axis (2000 µm/s in X/Y); X/Y/Z/T report done 26 pulses (≈ 1 µm) short and settle within 1 s |
| Picoammeter | simulated beam current; 0 while blanked |

- Start state: HV on 20.0 kV, ×1k, WD 15 mm; stage X 58954.9, Y 37267.1, Z 15001.2 µm, R 359.99°, T 0.028°.
- `couple_sim_stage`: the image follows the stage through the hidden map `SIM_STAGE_TO_BEAM` (0.35° rotation, +0.6 %).
- `couple_sim_optics`: image blur from focus and stigmator. Best focus is FOCUS C 10670 / F 2300, best stigmator X 2400 / Y 1808, so the simulated image **starts slightly blurred** by design.
- Not simulated: limit switches, motor faults, effects of ABC/AGA, X/Y/Z soft limits (values accepted and ignored). R's and T's soft limits are: R starts with its lower one at 32°, T at 20° (as the controller had them), until the start-up settings change them.
- Simulated links have no port: Reconnect only clears the state; `set_port` → `RuntimeError: the simulator has no port to change`; no failure logs; no confirmation questions.
- Scripts: `from easyebl.microscope import open_microscope; link, sem, stage = open_microscope("sim")`; hardware: `open_microscope("COM4", stage_port="COM7")` (close easyEBL first). End with `link.close()` (closes the stage link too).

### Exception reference

| Class (base) | Typical text | Link afterwards |
|---|---|---|
| `TransportError` | `Could not open serial port 'COM4': …`; `Serial read failed on COM4: …`; `Serial write failed on COM4: …`; `port not open: <first error>`; `pyserial is required for SerialTransport: pip install pyserial` | not connected |
| `ConnectionUncertain` | `no complete reply to 'R MAG' within 5 s (3 tries)`, optionally `(partial bytes retained: b'…')`; `Reply does not echo request 'R MAG' (raw '…')`; `Refusing '#00R3': <earlier reason>. Call resync(confirm=True).` | not connected |
| `StageNoResponse` (`ConnectionUncertain`) | `no response to '#00R3' within 2 s`; `StageControl` turns it into `StageRecovering` | stays until the last try |
| `CommandFailed` | `'MAG 1200' -> E9 (Unacceptable set value 1 or set value 2 received); raw reply 'MAG 1200 E9'` | connected |
| `ProtocolError` | wrapped in `ConnectionUncertain`: `Malformed result field …`, `Successful read reply carries no data field`, `Reply has no result field` | not connected |
| `ValidationError` (also `ValueError`) | range/format; nothing sent | connected |
| `ConfigurationError` | `resync(confirm=True) is required…`; `Soft limits cannot be read back; pass confirm_overwrite=True deliberately`; low-vacuum | connected |
| `StageCommandRejected`, `MotionError` (`StageError`) | see StageControl | connected |
| `StageRejectedBySem` (`StageError`) | `'#00R1' answered by the SEM with E2 (stage control is off; send '#STAGE ON' first (sem.stage_control(True))); raw reply …`; only when stage lines go to the SEM port | connected |
| `NotConnected` (`ConnectionError`) | `microscope link not connected (COM4) – Reconnect (Hardware menu)` | was already not connected |
| `StageBusy`, `StageRecovering` (`RuntimeError`) | see StageControl | connected |
| `NotAvailable` (`NotImplementedError`) | no microscope / value not read yet | – |

All but the last three rows derive from `s3000/errors.py:S3000Error`. "Call resync(confirm=True)" in a pasted message is driver wording; the user action is **Hardware → Reconnect ▸**. After a lost reply to a setting or move the instrument may have executed it: check the readbacks.

### Known bugs and surprises provable from the code

1. `SEMControl.hold_polling` and the lithography / Align Rotation `_reads_held` hold only the **SEM** link's poller; stage polling continues. Docstring and README say both are held.
2. *Release Beam Blanker* is placed inside the Column group (`MainWindow._install_microscope`), which `_sync_links` disables while the SEM serial link is down. The button is then grey although the DAQ is fine. Alternative: reconnect the SEM port, or Hardware Debug… → untick *Blanked*.
3. A **retried** relative R move (Retry in the moving window) goes to its end angle the nearest way, not by the rest of the whole turns.
4. After an in-place SEM port change the SEM light's tooltip still shows the **old** port while connected: `_mic_status` reads `SystemBackend.config`, which `apply_in_place` does not replace. Display only.
5. While a configured SEM or stage port cannot be opened, the auto-reconnect adds an error line about every 3 s: `reconnect COM4: TransportError: Could not open serial port …`.
6. If the port opens but the instrument is silent (off, wrong COM port, wrong cable), every automatic attempt first sets the link *connected*: the light turns green (SEM ≈ 16 s, stage ≈ 2 s), then red again, and **each cycle writes a new `linklogs` file**. Files are never cleaned up.
7. `SEMControl.set_working_distance` leaves focus targets in `_targets` when no focus setting was pending. Until the next `set_focus`, `focus(delta)` steps from that WD's value, not from a later change on the SEM panel, and `pending("focus_coarse")` / `pending("focus_fine")` stay True. API only; the GUI sends absolute values.
8. `MainWindow.teardown` closes Lithography, then EDS, then SEM. Cancelling the EDS unsaved-data prompt during shutdown or Configure therefore leaves the Lithography window already closed: its tab stays empty until easyEBL is restarted.
9. The shutdown question says a moving stage will be stopped, but neither `shutdown` nor `SystemBackend.close` sends S0 for an ordinary move (aborting a lithography run is separate). Press STOP first.
10. The WD box allows 3.0–60 mm, the HAL only 4–60: `not sent: working distance must be 4–60 mm (got 3.5)`.
11. A magnification readback not in the 65-step table is stored as None: the box shows `×—`, and `FieldScale` falls back to `manual_magnification`.
12. Scan mode, Detector and Freeze stay usable during a schedule (see Run lock).

### README / comments versus code

| Text | Code |
|---|---|
| README: background SEM / stage reads held during imaging and writing | only the SEM's |
| README: only brightness/contrast, ABC and beam zoom free during a run | scan mode, detector, freeze, Read All, trackball are free too |
| README: ABC ends after at most 240 s | the driver gives up after 180 s (`Timeouts.automatic`) and the SEM link becomes not connected; 240 s is only the window's outer limit |
| README: "Only the simulator has been used so far" (serial ports) | outdated; code and docs record measurements on the S-3000 |
| README hardware notes: DAQConfig JSON via `--config`, `--ai-terminal DIFF` | `--config` takes a SystemConfig; there is no `--ai-terminal`. Use Configure… (*Config file*; Wiring → *Input mode*) |
| README: position tolerance default 0.5 µm | `LithoSettings.stage_tolerance_um = 1.0` |
| README: layout saved in `%APPDATA%\easyEBL\mainwindow.ini` | in the folder of the active system config |
| README: positions edited in the **Stage** tab | Stage *group* of the left side bar |
| `requirements.txt`: console scripts `easyebl-sem, …`; "Keithley 428" | only `easyebl`; the driver is for the Keithley **486** |
| `backend.py`: reconnects "quietly" | an error line per failed port open (bug 5) |
| Stage group text `No stage port configured (Settings: Microscope, Stage port).` | set it in Hardware → Configure… → Devices → *Stage port* |
| `SerialTransport` docstring: "fixed at 9600 8N1" | `baudrate` is a parameter (stage 4800) |
| `focus_wd.py` docstring: `SEMControl` compares with the SEM's `WD` readback | corrected after 0.9.5 |

### Hardware tests

`pytest tests/hardware` skips itself if devices are absent or in use. Environment: `EASYEBL_NO_HARDWARE_TESTS=1` skip all; `EASYEBL_HW_NO_STAGE=1` no moves; `EASYEBL_HW_DRY_RUN=1` simulators; `EASYEBL_HW_MICROSCOPE_PORT=COMn`. Plain `pytest` includes them, and on the instrument PC they make small X/Y moves.

### Symptom → cause → fix

| Symptom / pasted text | Cause | Fix |
|---|---|---|
| All lights blue on the instrument PC | no `system.json`, invalid JSON / BOM, or `--sim` | Configure… → real devices → Apply; Help → About shows the config path |
| Configuration gone after hand-editing `system.json` | JSON error → defaults loaded, file overwritten at the next save | restore a copy; UTF-8 without BOM |
| `easyEBL is already running – its window was brought to the front.` but no window | hung or hidden old process | end the old process, start again |
| `--sim` or `--config` has no effect | an instance was running; options ignored | shut it down first |
| `Could not open serial port 'COM4': … PermissionError` / access denied | port held by another program or script | close it; easyEBL reconnects by itself within 3 s |
| `Could not open serial port 'COM4': … FileNotFoundError` | adapter unplugged or renumbered | check Device Manager; Configure… → new port |
| `no complete reply to 'R HV' within 5 s (3 tries)` right after connecting | SEM off or not answering, wrong COM port / baud / cable | check the SEM and its PC software; 9600 baud; SEM and stage ports swapped? |
| SEM or Stage light alternates green / red | port opens, instrument silent (bug 6) | same; delete surplus `linklogs` later |
| `stage start-up: R endless mode not set: no acknowledgement to '#10O2 1' within 2 s` | wrong stage port, straight instead of null-modem cable, controller off | check Stage port and cable; Reconnect ▸ Stage |
| Stage light red with tooltip `not connected` only; `the stage is not configured` | stage port = SEM port | set the stage controller's own port |
| Stage light grey, `No stage port configured …` | `stage_port` is `none` | Configure… → *Stage port* |
| `stage not answering (try 1/3) – is the stage in use?` | trackball in use, or controller silent | wait 10 s; after 3 tries check the controller, Reconnect ▸ Stage |
| `NotConnected: microscope link not connected (COM4) – Reconnect (Hardware menu)` | an earlier lost reply or port error | find the first error in Messages / `linklogs`; Reconnect ▸ SEM |
| `Refusing '…': …. Call resync(confirm=True).` | link uncertain since the quoted reason | Reconnect; verify the last setting |
| `'MAG …' -> E9` / `-> E2` / `-> E8` | value refused / not executable now / unknown command | use a listed value; check the SEM's state |
| Coarse focus does not go below 5174 (at 30 kV) | SEM clamp (`COARSE_MIN`) | WD cannot go beyond ≈ 60 mm |
| `HV ON: the SEM did not report HV on within 120 s` | the SEM did not switch on | look at the SEM itself; then Read All |
| `'HV ON' -> E2 (Unexecuted …)` | the SEM refuses in its present state, e.g. the chamber is not pumped (seen at 10 Pa with the water chiller off) | the *Vacuum* light must be green (*Pressure* `< 1 Pa`); look at the SEM's own vacuum status and messages |
| HV value typed but nothing happens | HV is off: kept for the next HV ON | press HV ON |
| Beam, stigmator, contrast differ from the SEM panel | not polled | Advanced… → Read All |
| AGA/ABC: SEM not connected after 3 min | routine longer than 180 s | wait for the SEM; Reconnect ▸ SEM |
| Field size wrong by a constant factor | K not calibrated (default 100000), or manual magnification in use | calibrate K; check the SEM light |
| K lost after a restart | calibrated with a simulated DAQ or SEM | calibrate on hardware |
| X/Y overshoots 50 µm and returns | one-way approach | normal; *X/Y approach* 0 turns it off (Stage group, *Advanced…*) |
| Z goes 50 µm below the target and comes up | one-way approach | normal; *Z approach* 0 turns it off |
| Move "does nothing" | every axis within 1 µm / 0.01° of its target | normal (`… not moved`) |
| `… is below the stage zero (negative coordinates are not enabled)` | target < 0 | choose a target ≥ 0 |
| `move did not complete: X=limit` | limit switch | move back the other way |
| `move did not complete: X=fault` | overcurrent or no encoder pulses | check for an obstruction and the controller; Reconnect ▸ Stage |
| `move did not complete: X=uncertain` | no completion event in 600 s | check the stage; Reconnect ▸ Stage |
| `stage did not settle within 30 s: …` | axis stayed > 1 µm off (e.g. trackball touched) | repeat the move; check the axis |
| `stage did not reach the setpoint: R …` | R ended > 0.01° off | repeat the turn |
| `'#10M0 …' rejected by stage controller 1: E1` | R soft limits not opened (start-up failed) | Reconnect ▸ Stage; look for `start-up settings sent` |
| R reads 355° after setting −5° | display modulo 360 | normal |
| Goto Faraday Cup drives to 0, 0 | position never set | drive there, then *Set* |
| `a stage move is in progress …` | second move | wait or STOP |
| Release Beam Blanker grey although the beam is blanked | SEM serial link down (bug 2) or no DAQ | reconnect the SEM port; or Hardware Debug… |
| `Release Beam Blanker: cannot release the blanker while 'X' scans` | EDS or exposure running | stop it |
| Apply & reconnect did nothing | configuration unchanged | Hardware → Reconnect ▸ |
| `the DAQ is busy (…): stop it first` | scan, lease or oscilloscope | stop it |
| `EDS: needs the scan DAQ` | DAQ setup failed | fix the DAQ error first |
| Tab shows `… is not available.` | device "not used", or the setup error in the text | Configure… |
| Lithography tab empty after a cancelled shutdown | bug 8 | restart easyEBL |
| Panels missing | docks closed or bad layout | *Panels* menu; *Reset the layout*; delete `mainwindow.ini` |
| Column controls locked, `Schedule: column locked` | a schedule runs | wait, or abort it |
| `the stage position is not known (microscope not connected?)` | no position read yet | wait for the first read; Reconnect ▸ Stage |

## EDS, DP5 and tests

Scope: `easyebl/eds/**`, `easyebl/xray/**`, `easyebl/hal/dp5/**`, `easyebl/hal/mca.py`, `docs/dp5/**`, `tools/**`, layout of `tests/**`. Statements are the behaviour of the code; README / docs disagreements are listed under "README and docs vs code". Paths below are relative to `easyebl/` unless they start with `tests/`, `docs/` or `tools/`. Units: energies keV (calibration UI in eV), times s, lengths µm, rates counts/s.

### Module map

| File | Content |
|---|---|
| `hal/mca.py` | `PulseProcessor` (ABC), `DP5PulseProcessor`, `MCAReading`, `MCAError`, `MCABusyError`, `create_pulse_processor` |
| `hal/dp5/protocol.py` | packet format, request PIDs `REQ_*`, response PIDs `RSP_*`, `Ack`, `DP5Error` family, checksum |
| `hal/dp5/transport.py` | `USBTransport` (pyusb + libusb-1.0 over WinUSB), `list_devices` |
| `hal/dp5/device.py` | `DP5`: worker thread, thread-safe API, loss detection, speeds, thresholds |
| `hal/dp5/status.py` | 64-byte status → `Status`, `decode_status` |
| `hal/dp5/commands.py` | `COMMANDS` catalogue, device filtering, config-string helpers, Amptek config-file I/O |
| `hal/dp5/presets.py` | `SPEEDS` 1–5, dead-time model, `ALL_SDK_SDD` (verbatim SDK files, reference only) |
| `hal/dp5/gain.py` | coarse-gain tables (display / planning only) |
| `hal/dp5/spectrum.py` | driver `Spectrum` (not the EDS one), packet decoding, `.mca` `save_mca` / `load_mca` |
| `hal/dp5/mock.py` | `MockTransport`: simulated DP5 speaking the packet protocol |
| `eds/controller.py` | `EDSController`, `EDSJob`, `EDSOptions`, `JobCancelled`, `_Beam` |
| `eds/beam.py` | `BeamProgram`, `Ticket`, `AIWindows`, `grid_points`, `raster_pattern` |
| `eds/spectrum.py` | `EnergyCalibration`, `Spectrum`, `SpectrumMap`, `ElectronImage`, `load_spectrum`, `load_map` |
| `eds/datamanager.py` | `DataItem`, `DataManager`, `open_file`, `save_item`, `default_filename` |
| `eds/settings.py` | `EDSSettings` ↔ `eds.json` |
| `eds/analysis/background.py` | `smooth`, `snip`, `snip_background` |
| `eds/analysis/peaksearch.py` | `find_peaks`, `refine_peak`, `Peak` |
| `eds/analysis/peaks.py` | AutoID `identify_elements`, `residual_peaks` |
| `eds/analysis/fitting.py` | `fit_spectrum`, `family_reference`, `pileup_shape`, `FitResult` |
| `eds/analysis/quant.py` | `quantify`, `choose_family`, `VALENCE` |
| `eds/analysis/maps.py` | `window_maps`, `fitted_maps`, `quant_maps`, `phase_map`, `bin_map` |
| `eds/analysis/beam.py` | Duane–Hunt E0: `duane_hunt`, `estimate_beam_kv` |
| `eds/analysis/chamberscope.py` | `chamberscope_suspected` |
| `eds/gui/window.py` | `EDSWindow`, `PropertiesDialog` |
| `eds/gui/calibration.py` | `CalibrationDialog`, `element_peaks` |
| `eds/gui/processor.py` | `ProcessorDialog` (raw DP5 parameters) |
| `eds/gui/views.py` | `SpectrumView`, `ElectronImageView`, `MapTile`, `PeriodicTable` |
| `xray/__init__.py` | line / edge / attenuation tables from `xray/data/xray_data.npz` |
| `xray/generation.py` | `Detector`, `Conditions`, ZA generation model, efficiency, escape fraction |
| `tools/gen_xray_data.py` | developer tool regenerating the npz (needs `xraydb`, not a runtime dependency) |

Context outside the scope: `app/backend.py:SystemBackend._open_eds` builds processor + controller; `app/mainwindow.py:MainWindow._take_eds` moves the EDS window's docks into the main window; `app/hwdebug.py` shows DP5 status and diagnostics.

### DP5 USB transport

- VID `0x10C4`, PID `0x842A`, configuration 1, interface 0, bulk OUT `0x02`, bulk IN `0x81`, 64-byte packets. `READ_SIZE` 32768. `DEFAULT_TIMEOUT_MS` 500; `DIAGNOSTIC_TIMEOUT_MS` 2500 (request `03 05` only).
- Windows driver must be **WinUSB** with a device interface GUID (Amptek driver, or easyEBL's set-up, below). "WinUsb Device" chosen in Device Manager writes no GUID: the DP5 is then listed but cannot be opened. libusb DLL from pip `libusb-package`; fallback `usb.backend.libusb1`. Packages: extra `eds` = `pyusb>=1.2`, `libusb-package>=1.0`.
- One program at a time can claim the interface: close DPPMCA / Firmware Manager / a second easyEBL.
- `USBTransport(index=0, read_delay_s=0.0)`: easyEBL always opens the **first** DP5 (no GUI or config setting for the index).
- `set_configuration()` errors are ignored (WinUSB); `claim_interface` errors propagate.
- **Set-up in Windows** (`hal/dp5/winsetup.py`): after a failed open, `find()` looks (registry, no administrator rights) for a connected DP5 whose service is not `WINUSB` or that lacks the GUID `{5A8ED6A1-7FC3-4b6a-A536-95DF35D03448}`, the only one Amptek's programs recognize (libusb takes any) → `DP5PulseProcessor.needs_setup`. The app asks *New DP5 detected* (`EasyEBLApp._offer_dp5_setup`) once it has lasted 4 s and nothing runs (SEM scan, EDS, stage move, lithography); *Not now* holds until the DP5 is plugged in again or *Reconnect*.
- The set-up runs `winsetup.py` as administrator (`python -I`, standard library only), for that one device: bind `winusb.inf` (Microsoft's, signed) through SetupAPI / `DiInstallDevice` unless it has WinUSB, write `DeviceInterfaceGUIDs`, restart the device. A driver that was there is replaced (the question names it). By hand: `python easyebl/hal/dp5/winsetup.py`. Windows keeps it per USB port.
- Stale IN data is flushed (`flush`, up to 16 reads, 20 ms each) only in `open()`, not after a failed transaction.
- **Zero-length packet**: a request whose total length is a multiple of `max_packet` (64) is followed by an empty write; without it the DP5 never answers (e.g. 120-byte config string = 128-byte packet).
- Only USB is implemented; the DP5's Ethernet / RS-232 are not.

### DP5 packet protocol

```
F5 FA | PID1 PID2 | LEN_hi LEN_lo | DATA (LEN bytes) | CHK_hi CHK_lo     CHK = (-sum(preceding bytes)) & 0xFFFF
```

One request → one response. `LEN` < 32768. Config text ≤ 512 bytes per packet (`MAX_CONFIG_DATA`); a longer string is shortened (`US;`→`;`, `OFF;`→`OF;`, `RISING;`→`RI;`, `FALLING;`→`FA;`) and split at `;`.

| Constant | PID1 PID2 | Response | Used by easyEBL at run time |
|---|---|---|---|
| `REQ_STATUS` | `01 01` | `80 01`, 64 B | open, heartbeat, polling while counting |
| `REQ_SPECTRUM` | `02 01` | `81 odd` | FPGA check at open |
| `REQ_SPECTRUM_CLEAR` | `02 02` | `81 odd`, then clear | no |
| `REQ_SPECTRUM_STATUS` | `02 03` | `81 even` | partial and final reads |
| `REQ_SPECTRUM_STATUS_CLEAR` | `02 04` | `81 even`, then clear | clear, map pixels, live monitor |
| `REQ_SCOPE` / `REQ_SCOPE_REARM` | `03 01` / `03 03` | `82 01` or `82 03` (overflow) / `82 01` | no |
| `REQ_MISC_DATA` | `03 02` | `82 02`, 512 B | API only |
| `REQ_DIAGNOSTIC` | `03 05` | `82 05`, ≤ 2.5 s | Hardware Debug → Read diagnostics |
| `REQ_HW_DESCRIPTION` | `03 06` | `82 06` | no |
| `REQ_SCA`, `_LATCH`, `_LATCH_CLEAR` | `04 01`–`04 03` | `83 01` | no |
| `REQ_CONFIG_TEXT` | `20 02` | ACK | yes |
| `REQ_CONFIG_READBACK` | `20 03` | `82 07` | yes |
| `REQ_CLEAR_SPECTRUM` | `F0 01` | ACK | no |
| `REQ_ENABLE_MCA` / `REQ_DISABLE_MCA` | `F0 02` / `F0 03` | ACK | yes |
| `REQ_ARM_SCOPE` | `F0 04` | ACK | no |
| `REQ_AUTOSET_INPUT_OFFSET` | `F0 05` | ACK | API only |
| `REQ_AUTOSET_FAST_THRESHOLD` | `F0 06` | ACK | API only |
| `REQ_WRITE_MISC_DATA` | `F0 09` | ACK | API only |
| `REQ_CLEAR_GP_COUNTER` | `F0 10` | ACK | API only |
| `REQ_COMM_TEST` | `F1 00` | ACK | no |

- Spectrum response: channels = `256 << ((PID2-1)>>1)`, PID2 1–12 (256 … 8192); 3 bytes little-endian per channel; even PID2 appends the 64-byte status.
- ACK codes (`Ack`, PID2 of an `FF` packet): 00 OK, 01 SYNC_ERROR, 02 PID_ERROR, 03 LEN_ERROR, 04 CHECKSUM_ERROR, 05 BAD_PARAMETER, 06 BAD_HEX_RECORD, 07 UNRECOGNIZED_COMMAND, 08 FPGA_ERROR, 09 CP2201_NOT_FOUND, 0A SCOPE_DATA_NOT_AVAILABLE, 0B PC5_NOT_PRESENT, 0C OK_SHARING_REQUEST, 0D BUSY_OTHER_INTERFACE, 0E I2C_ERROR, 0F OK_FPGA_UPLOAD_ADDRESS, 10 FEATURE_NOT_SUPPORTED, 11 CAL_DATA_NOT_PRESENT. Success = 00, 0C, 0F.

### DP5 status block (`status.py:decode_status`)

Counters little-endian; HV, detector temperature and TEC voltage big-endian.

| Bytes | Field of `Status` |
|---|---|
| 0–3 | `fast_count` (input counts) |
| 4–7 | `slow_count` (events in the spectrum) |
| 8–11 | `gp_count` |
| 12; 13–15 | `accumulation_time`: ms part + 100 ms units |
| 16–19 | `live_time` (MCA8000D only; **0 on a DP5**) |
| 20–23 | `real_time`, ms |
| 24, 25 | firmware, FPGA version (major nibble, minor nibble) |
| 26–29 | serial number (valid if byte 29 < 0x80) |
| 30–31 | `hv`, 0.5 V/count (PC5 only) |
| 32–33 | `detector_temp_k`, 0.1 K/count (PC5 only) |
| 34 | `board_temp_c`, signed |
| 35 | D7 `preset_real_time_done`, D6 `fast_threshold_locked`, D5 `mca_enabled`, D4 `preset_count_reached`, D2 `scope_data_ready`, D1 `configured` |
| 36 | D7 = 0 → `input_offset_locked`, D6 `mcs_done`, D5 `reboot_flag` (FW ≥ 6.05), D1 `clock_80mhz`, D0 `fpga_auto_clock` |
| 37 | firmware build, low nibble (FW > 6.05) |
| 38 | D7 `pc5_present`, D6 `pc5_hv_positive`, D5 `pc5_8v5` |
| 39 | device type: 0 DP5, 1 PX5, 2 DP5G, 3 MCA8000D, 4 TB5, 5 DP5-X |
| 40–41 | `tec_voltage` = raw / 758.5 V |
| 42, 49 | `dpp_options`, `dpp_eco` |

- `hv` and `detector_temp_k` on a DP5 without PC5 are meaningless, not a detector fault. easyEBL never controls detector bias or cooler.
- `Status.summary()` form: `DP5 S/N … FW … FPGA … <board> board <T> C MCA ON|off fast … slow … real … s acc … s`.

### DP5 configuration commands

ASCII `CMD=VAL;`. The driver enforces no limits; the DP5 rejects with `BAD_PARAMETER` echoing the offending text. Full list, limits and SDK defaults: `commands.py:COMMANDS`.

| Command | Meaning | Documented range | Who writes it in easyEBL |
|---|---|---|---|
| `TPEA` | peaking time µs | 0.2–25.6 (80 MHz) | speed preset |
| `TFLA` | flat top µs | 0–51.2 | speed preset |
| `TPFA` | fast peaking ns | discrete 50 … 3200 | speed preset |
| `THFA` | fast threshold | 0–255.93 (not %) | speed preset (30.00) |
| `PURE` / `RTDE` / `PDMD` | pile-up rejection / RTD / peak mode | ON,OFF / ON,OFF / NORM,MIN | speed preset: ON / OFF / NORM |
| `BLRM` / `BLRD` / `BLRU` | baseline restorer | – / 0–3 / 0–3 | speed preset: 1 / 3 / 0 |
| `CLCK` | clock MHz | 20, 80, AUTO | speed preset: 80 |
| `THSL` | slow threshold, % of full scale | 0–24.9 | **Min. energy** (`EDSController.set_min_energy`) |
| `GAIN` | total gain | 0.75–150 (DP5), 0.75–250 (Rev Dx) | re-sent unchanged after a speed change; Processor dialog |
| `GAIA` / `GAIF` | coarse index / fine gain 0.75–1.25 | never together with `GAIN` | never |
| `MCAC` | channels | 256 … 8192, powers of 2 | Processor dialog |
| `AINP`, `INOF`, `RESL` | polarity, offset mV, reset lockout µs | | Processor dialog |
| `PRER` | preset real time s or OFF | 0–4294967.29 | acquisitions only (`f"{s:.3f}"`, 1 ms) |
| `PRET`, `PREC` | preset accumulation time / counts | | never |
| `HVSE`, `TECS`, `PAPS` | bias, TEC, preamp supply | need a PC5 | never |

- Device filter `commands.py:allowed_commands`, plain DP5 without PC5: drops HVSE, TECS, PAPS, VOLU, CON1, CON2, SCTC, PREL, PAPZ (PAPZ only Rev Dx configuration K / L).
- `DP5.write_config`: upper-cases, keeps one gain style (`GAIN` wins), puts `RESC` first, drops disallowed commands (log `not sent (not valid for this device): …`), skips those answered `PC5_NOT_PRESENT` (`last_write_skipped`), raises `DP5AckError` for the rest.
- `DP5.read_config`: values `?` / `??` (not readable on this FPGA) are removed from the result.
- `DP5.reset_config()` = `RESC=YES`: not reachable from the GUI.

### Firmware quirks handled in code

| Quirk (FW 6.10.02, FPGA 7.07) | Handling |
|---|---|
| Reaching `PRER` stops counting and sets "preset real time done", but "MCA enabled" stays set | `PulseProcessor.wait_done` and `.acquire` disable the MCA before read-and-clear, else counting would restart |
| `GAIN` is re-derived when TPEA / CLCK change | `DP5.apply_speed` reads GAIN first, re-sends it with the shaping, checks to 0.5 %, writes it once more alone, then logs `speed N: GAIN x could not be restored (now y)` |
| Autoset of THFA leaves the fast channel nearly blind until THFA is written | `DP5.autoset_fast_threshold` writes the value back |
| `PAPS` answers PC5_NOT_PRESENT without a PC5 | filtered |
| `RESC`, `CUSP` not readable | dropped from read-back |
| No list mode | maps are step scans (one preset acquisition per pixel) |
| TPFA 50 ns unreliable | speed 1 uses 100 ns |

### Speed presets (`presets.py:SPEEDS`)

| Speed | TPEA µs | TFLA µs | TPFA ns | THFA | Pulse 2·TPEA+TFLA | Max OCR ≈ | ICR at 30 % dead ≈ |
|---|---|---|---|---|---|---|---|
| 1 fastest | 1.0 | 0.2 | 100 | 30 | 2.2 µs | 156 kcps | 150 kcps |
| 2 | 3.2 | 0.2 | 100 | 30 | 6.6 µs | 52 kcps | 50 kcps |
| 3 (Amptek SDD default shaping) | 9.6 | 0.2 | 100 | 30 | 19.4 µs | 18 kcps | 17 kcps |
| 4 | 16.0 | 0.2 | 200 | 30 | 32.2 µs | 11 kcps | 10 kcps |
| 5 best resolution | 25.6 | 0.2 | 400 | 30 | 51.4 µs | 6.7 kcps | 6.5 kcps |

- All speeds: `CLCK` 80, `PURE` ON, `RTDE` OFF, `PDMD` NORM, `BLRM` 1, `BLRD` 3, `BLRU` 0. Keys written: `SHAPING_KEYS`.
- Never changed by a preset: GAIN (only restored), AINP, INOF, RESL, THSL, MCAC. Peaks should not move.
- **Choosing a speed overwrites a hand-set THFA with 30**, also PURE / RTDE / TFLA / TPFA. Set THFA after the speed.
- Dead-time model: paralyzable, τ = `DEADTIME_FACTOR` 1.07 × (2·TPEA+TFLA); OCR = ICR·exp(−ICR·τ); maximum OCR at 63 % dead. More beam current beyond that lowers OCR.
- Aliases in `ALIASES` (fast=1, default=3, high_resolution=5 …). Bad value: `KeyError("speed must be 1-5 (1 = fastest), got …")`, `KeyError("unknown speed …; use 1-5 (1 = fastest) or […]")`.
- `PulseProcessor.current_speed` compares **TPEA only** (±0.05 µs). No match → the combo shows `custom (set in the processor dialog)`.
- Short shaping lets more noise through: bench figure, beam off, THSL 1 %: ~100 kcps of noise at speed 1, 150 cps at speed 2. Raise Min. energy for speeds 1–2.

### Driver API not used by the EDS GUI

- `DP5.start/stop` polling (`mca` cumulative or `delta` read-and-clear, interval ≥ 0.05 s, default 0.5), `auto_speed(max_dead=0.40)`, `measure_dead_time`, `auto_threshold` (THFA autoset per speed, beam off; touches THSL only with `slow=True`), `speed_overrides`, `save_mca`, `load_config_file`, misc data.
- easyEBL has **no auto-threshold and no auto-speed button**.
- `DP5PulseProcessor._stop_polling` stops a driver polling loop before configure / enable.

### Driver threading and loss detection

- One thread `DP5-worker` owns USB; public calls queue a job and wait `call_timeout` (10 s). Calls made on the worker thread run inline. Listener callbacks run on the worker.
- Declared **lost** when: libusb error −4 / `ENODEV` / `transport not open` (at once); `max_io_failures` = 3 failed transactions in a row; `max_call_timeouts` = 2 unanswered public calls in a row. The worker ends, event `lost`.
- Heartbeat: status read after `heartbeat_s` = 2.0 s without traffic, so an unplugged DP5 is noticed when nothing uses it.
- A single failed USB transaction is not retried: it fails the running job even when the DP5 is not declared lost.
- `open()`: transport open → status → spectrum request as FPGA check. `FPGA_ERROR` there does **not** fail the open: `DP5.fpga_programmed` = False, only logged (`FPGA NOT PROGRAMMED`); later reads fail with `DP5 ACK error FPGA_ERROR`.
- Logger name: `dp5`.

### Pulse-processor HAL (`hal/mca.py`)

- `create_pulse_processor(kind)`: `"dp5"`, `"mock"` (20 kcps input, seed 1); else `ValueError("unknown pulse processor '…' (dp5, mock)")`. There is no `"sim"` kind.
- `MCAReading`: `icr` = fast/real, `ocr` = slow/real, `dead_fraction` = max(0, 1 − slow/fast), **`live_time` = real × min(1, slow/fast)** (= real time if fast = 0). The DP5 accumulation time is kept (`acc_time`) but is not the live time.
- `open()` re-reads status and MCAC, PRER, PRET, GAIN, TPEA; `info()` = model, serial, firmware, fpga, board, mock. Before the first open `channels` is 1024 and `info()` is empty; after a loss the last values stay.
- `reconnect()` = close + open in the same object. Listeners `cb(connected, reason)` fire only on a **change**: a failed first open triggers none (reason in `last_error`).
- `set_preset_real_time`: rounds to 1 ms; no write if equal to the cached value.
- `session(owner)`: exclusive, re-entrant per owner, refuses at once (no waiting).
- Not wrapped in `MCAError`: `get_settings`, `enable`, `disable`, `read`, `status`, the preset write → raw `usb.core.USBError`, `DP5Error`, `TimeoutError` can surface.

### Mock DP5 (`mock.py:MockTransport`)

- ⁵⁵Fe-like spectrum: 88 % Mn Kα 5.895, 12 % Mn Kβ 6.490 keV, 3 % flat tail 0.5–6 keV. **Independent of beam position, sample, kV and blanking**: every point and map pixel looks the same.
- Defaults MCAC 1024, GAIN 20, TPEA 4.0, TFLA 0.2, THSL 0.976. Scale = 40·20/GAIN/MCAC keV per channel = **39.06 eV/ch**: Mn Kα sits near channel 150. With the default calibration (10 eV/ch) it is displayed near 1.5 keV and AutoID cannot name Mn until calibrated (Tools → Energy calibration, click the peak, choose Mn Kα).
- Dead time follows the 1.07 model (≈ 16 % at the defaults). Speed at start = custom (TPEA 4). Fixed fake serial number.
- Implements status, spectrum, enable / disable, config write / read-back, PRET, PRER, misc data, diagnostics (192 bytes), THFA autoset → 18.50; others → UNRECOGNIZED_COMMAND. HVSE / TECS / PAPS → PC5_NOT_PRESENT. Names in `reject` → BAD_PARAMETER.
- `unplug()` / `plug()` (via `DP5PulseProcessor.mock_transport`) simulate the cable. Errors: `No DP5 found (mock unplugged)`, `No such device (mock unplugged)`.

### Connection and reconnect in the program

- Config: Hardware → Configure…; `system.json` section `eds`: `mca` = `dp5` | `mock` (default) | `none`; `external_control` (default true: switch the SEM to external scan for EDS jobs). SE input: wiring key `eds_video` (default `video`, null = none).
- The controller needs a DAQ manager. If the DAQ could not even be set up: EDS error `needs the scan DAQ`. A DAQ that is merely unplugged does not prevent the EDS from being built.
- Not connected at start → window still built, MCA controls greyed (tooltip `EDS not connected`).
- Auto-retry every `SystemBackend.AUTO_RECONNECT_S` = 3.0 s while not connected and not busy.
- Manual: Hardware → Reconnect → EDS, red status light, or Tools → Reconnect pulse processor. Refused while an acquisition runs.
- On connect only the **slow threshold (Min. energy)** is rewritten. Speed, GAIN, MCAC, THFA, polarity are whatever the DP5 has. The energy calibration comes from `eds.json` and is not checked against the device's channel count or gain.
- Status texts: `DP5 connected (S/N …)`, `DP5 mock device`, `DP5: not connected – <why> – Reconnect (Hardware menu)`, `DP5: error: …` (live read-out failing), `not used`.
- Hardware Debug → *Amptek DP-5*: Read status (`status: <error>`), Read diagnostics (`cannot read: <Type>: <text>`), hex dumps; `No DP-5 (EDS not configured or not open)`.

### EDS controller: jobs

| Call | Kind | Beam | Counting |
|---|---|---|---|
| `acquire_spectrum(t, at_um=)` | `spectrum` | static write (`handle.park`), no stream; SE = mean of 1000 AI samples | preset real time, or live-time loop |
| `acquire_spectrum(t, region_um=, shape="rect"/"ellipse")` | `spectrum` | endless serpentine pattern of 48×48 positions (`area_points`), one sample each | same |
| `acquire_spectrum(t)` | `spectrum` | untouched (SEM positions it); the GUI uses it only for a calibration acquisition with no site and no image, or to remeasure an item of shape `spot` | same |
| `acquire_image(nx, ny, dwell_s, region_um)` | `image` | own raster, blanked 200 µs flyback; **works without a DP5** | none |
| `acquire_map(nx, ny, dwell_s, region_um)` | `map` | step scan | PRER = dwell per pixel |
| `acquire_linescan(p0, p1, n, dwell_s)` | `linescan` | 1×n step scan, points at (i+0.5)/n | PRER per point |

- One job at a time. The job thread holds `_mca_lock` and `mca.session("eds")`; beam jobs hold `handle.exclusive(reason, timeout=15 s, external_control=…)`: live SEM imaging pauses and resumes by itself, the SEM scan source is restored, the beam ends blanked and parked.
- Live-time mode: PRER off, host polls every ~5 ms until `live_time ≥ t`; gives up after 20·t + 10 s. Real-time mode gives up after t + 10 s.
- Default image region in the controller: largest nx:ny rectangle with square pixels in the field. Default map region: whole field (the GUI passes the map region, else the image area).
- Cancel (`cancel()`, Stop, Esc): spectra and maps keep what was counted. A map pixel in progress is not interrupted: `wait_done` first sleeps the dwell.
- Events (`events.subscribe()`): `job_started`, `job_done` (data `cancelled` / `failed`), `error` (data `traceback`), `spectrum`, `image`, `pixel`, `settings`, `connected`, `disconnected`, `idle_spectrum`, `warning`, `info`.

`EDSOptions` defaults: `rate` None, `max_rate` 1.25e6 S/s (clock = 100 MHz / integer), `latency_s` 0.4, `chunk_n` 8192, `pixel_slack_s` 0.015, `enable_guard_s` 0.003, `settle_s` 100e-6, `row_settle_s` 1e-3, `ai_delay_samples` 1, `lease_timeout_s` 15, `update_s` 0.25, `area_points` 48, `flyback_s` 200e-6, `cube_dtype` uint16. Only `video_channel` and `external_control` come from the configuration; the rest is code.

### Map synchronisation (`EDSController._job_points`)

1. All pixels are queued in `BeamProgram.schedule`; slot = `row_settle` + dwell + slack samples on the DAQ clock, so the output latency costs nothing per pixel.
2. The host estimates the sample being generated (`_Beam.now_index`, from `StreamMonitor`) and waits for slot start + settle (row settle for column 0).
3. `mca.enable()`; the DP5 stops itself after the preset. There is no hardware gate line: a software-timed enable inside a hardware-timed slot.
4. `wait_done`, then read-and-clear while the beam moves on. SE signal = AI mean over the dwell window.
5. Host later than slot end − dwell − 3 ms: pixel queued again at the end, slack → min(slack·1.25 + 2 ms, 0.25 s); shown as `N redone`, metadata `rescheduled`.

- No pixel is counted at a wrong position; a slow PC makes the map longer, not wrong.
- Overhead ≈ 20 ms/pixel; the GUI estimate is n·(dwell + 20 ms). Metadata: `overhead_s`, `slot_s`, `elapsed_s`, `rate`.
- Minimum dwell 1 ms (DP5 preset resolution). GUI limits: dwell 1–60000 ms, 1–1024 pixels per axis, 2–4096 line points.
- Counts are clipped at 65535 per channel and pixel (uint16) without a message.
- Memory: nx·ny·channels·2 bytes (64×48×2048 = 12.6 MB; 1024×1024×2048 = 4.3 GB).

### Live (idle) monitor

- Thread `easyebl-eds-idle`: between jobs the MCA counts without preset, read-and-clear every `idle_update_s` (default 1.0 s, GUI 0.1–60). Does not touch the beam.
- `idle_state`: `off`, `live`, `job`, `paused`, `not connected`, `error: …`. Failures are reported once: `DP5 live readout failed: …`; recovery `DP5: live readout restored`; retried at least every 0.5 s.
- During a job the live panel shows deltas of the job's own data (maps: at most every 0.5 s).

### Min. energy / slow threshold

- `thsl_for(E)` = 100·channel(E)/channels, clipped to 0–`THSL_MAX` 24.9 %. Depends on the energy calibration **and** the channel count. Default 0.22 keV (below C Kα 0.277); at 10 eV/ch and 1024 ch = 2.148 %.
- Rewritten: on connect, 400 ms after editing the box, after applying a calibration, after closing the Processor dialog, after a job if changed during it.
- Consequence: **a THSL typed in the Processor dialog is overwritten as soon as the dialog closes**; use Min. energy.
- Wrong calibration → wrong cut-off (missing low-energy lines, or a noise peak).

### Dead-time display and chamberscope warning

- Bar `dead time N %`: grey < 5, green 5–50, red > 50 (`EDSWindow.DEAD_GREEN`). Display only; nothing stops automatically.
- ICR < OCR → dead time shows 0 % and live time = real time: the fast channel misses pulses (THFA too high).
- Overlay on the live plot: **`Chamberscope not turned off?`** (`window.py:EDSWindow._show_live`, test `chamberscope_suspected`). Meaning: light of the chamber camera / IR LED on the detector.
- Evaluated on every live update, between and during jobs. Advisory only; hidden again when a later update passes.
- All conditions needed:
  1. ≥ 3 channels at or above Min. energy; counts smoothed over `CS_SMOOTH_KEV` 0.03.
  2. Smoothed count at the cut-off > 0, and within `CS_RISE_WINDOW_KEV` 0.20 above it never more than `CS_MAX_RISE` 1.5 × that value (peak starts at the cut-off; C Kα rises 3–5× and fails this).
  3. ≥ `CS_MIN_COUNTS` 50 counts up to where the smoothed curve falls below half its start.
  4. That width ≥ `CS_MIN_WIDTH_KEV` 0.20 **or** that rate ≥ `CS_MIN_RATE_CPS` 100 counts/s.
- The test sees only counts: any signal of that shape triggers it, including electronic noise just above the threshold (fast speed, low Min. energy). Discriminate: camera off and beam off; if the text persists, raise Min. energy or use a slower speed.
- Uses `settings.min_energy_kev` and the current energy calibration, not the threshold read back from the DP5.

### Energy calibration

- Linear: E(k) = offset + gain·k in keV at the **centre** of channel k (k from 0). Default and *Clear calibration*: 0 eV, 10 eV/ch (`DEFAULT_GAIN_KEV` 0.010).
- `EnergyCalibration.fit`: 1 pair → slope only, through the current offset; ≥ 2 → least squares.
- Dialog (Tools → Energy calibration…, not modal): spectrum = the current one or *Acquire* (1–3600 s **live time**, at the selected site, else the image area). Click a peak → marker snaps to the centroid (`refine_peak`); click the element → its line nearest by the shown calibration is paired; the line can be changed in the table (needed when the start calibration is far off). Ranges: offset ±5000 eV, slope 0.001–1000 eV/ch.
- Lines of one family within 60 eV are merged to their weighted mean (`element_peaks`); only lines ≥ 0.2 keV.
- Nothing changes until **Apply**. Pairs are saved at once (`calibration_points`) and kept across spectra and sessions. Pairs taken at another GAIN or MCAC spoil the fit: *Remove all*.
- Apply: controller and `eds.json` updated, threshold rewritten, spectra and maps redrawn with the new calibration. Spectra and element maps always use the **current** calibration, also for opened files; a file's own calibration appears only in Properties. Exception: line profiles (see bugs).
- Recalibrate after changing MCAC or GAIN. Only MCAC triggers a message (`MCA channels O → N: the energy calibration changed – recalibrate (Tools → Energy calibration)`); a GAIN change is silent.

### Beam energy E0

- After each spectrum / map: `EDSWindow._assign_beam_kv` → Duane–Hunt fit, else the nominal value (Advanced → Nominal beam energy, 1–40 kV). Metadata `beam_kv_source`: `spectrum`, `nominal`, `file`. Display: `NN.N kV from the spectrum` / `nominal (end of continuum not measurable)` / `from the file`.
- The nominal value follows the SEM's accelerating voltage while HV is on (`_follow_microscope_kv`, every 100 ms tick, only on change).
- `duane_hunt` returns None unless: ≥ 32 channels; total ≥ 3000 counts (10·`min_counts`); ≥ 300 counts in the fitted window; 3 keV < E0 < top of the MCA range − 0.3 keV; σ ≤ max(0.5 kV, 5 %); optimum not at the grid edge. 0.1 keV bins, window 0.6·E0 … E0 + 3 keV, grid 0.01 keV, characteristic peaks clipped.
- An MCA range of 1024 ch × 10 eV (10.2 keV) can never show the end of a 15–20 kV continuum: "nominal" is then normal.

### Analysis algorithms

**Detector model** (`generation.py:Detector`): window `AP3.3` (300 nm polymer + 40 nm Al, × 0.77 grid), `Be8` (8 µm Be) or `none`; Si 450 µm; dead layer 50 nm; FWHM 130 eV at Mn Kα; Fano 0.115; FWHM² = noise² + 2.3548²·F·3.85 eV·E. With Fano 0.115 a resolution setting below ≈ 120 eV has no further effect (noise term clamped).

**Background** (`snip_background`): SNIP on log-log-sqrt data, 3-channel smoothing, window 1.6·FWHM(E), decreasing, from 0.15 keV, mirrored at the start.

**Peak search** (`find_peaks`): maxima of smoothed net counts, area/√(background+area) ≥ 5, merge distance 1.2·FWHM, ≤ 40 peaks, E ≥ 0.15 keV, ±2σ moment refinement.

**AutoID** (`identify_elements`):

- `e_min_kev` 0.25, `max_elements` 15, `passes` 3, final `min_fit_significance` 12 (area/σ of the main family).
- Tolerance 0.6·FWHM + 15 eV; candidate line weight ≥ 0.2. Score per other line that must be visible (expected > 4σ): +1 for observed/expected 0.4–2.5, −3 below 0.15, −1 otherwise; prior +1 for `COMMON_ELEMENTS`, −1 for other Z 59–71 and ≥ 89; accepted if ≥ −2.5.
- Skipped as artefacts: Si escape (E − 1.740 keV, parent > 15×), sum peaks (down to 0.25 keV low, < 8 % of both parents), flank of a > 20× stronger peak.
- Never proposed (`EXCLUDED_ELEMENTS`): H He Li Be Ne Ar Kr Xe Rn Tc Pm Po At Fr Ra Ac Pa Np Pu. Pick by hand if needed.
- Further passes look at residual peaks of a fit, excess z ≥ 6·√χ²ᵣ (√ factor ≥ 1).
- An energy calibration error of a few tens of eV is enough for wrong elements.
- GUI: runs after a spectrum if *AutoID + quant when a spectrum is done* is ticked, the item is still selected, total > 200 counts, not cancelled. It only **adds** elements; wrong ones stay until removed (periodic table, *Clear elements*).

**Fit** (`fit_spectrum`):

- Weighted non-negative linear least squares; every family (K, L, M) of each element excited at E0 with its main line in range; range 0.2 keV … min(E0, top of the MCA range); escape peaks; 3 pile-up shapes (0, −80, −160 eV); SNIP background × piecewise-linear correction (knots 0.6, 1, 2, 3.5, 6, 10, 15 keV).
- Refinement by scan: FWHM × 0.85 … 1.25, Fano 0.06 / 0.115 / 0.17, ± 3 % polish, energy shift ±4 / 8 / 12 eV. Larger calibration errors are not absorbed. `extras`: `fwhm_mn_ev`, `fano`, `shift_ev`, `width_scale`, `pileup_counts`.
- σ is scaled by √χ²ᵣ when that is > 1.

**Quantification** (`quantify`): standardless ZA, iterated (≤ 50, tol 1e-5), **normalised to 100 %**; no secondary fluorescence, no Coster–Kronig, no standards; module estimate ±5–20 % relative for major elements.

- Family (`choose_family`): K, then L, then M with overvoltage E0/edge ≥ 1.5; K only if its main line ≥ 0.9 keV or Z ≤ 11.
- **Oxygen is left out unless *oxygen by stoichiometry (oxides)* is ticked** (`exclude=("O",)`, not exposed in the GUI); note `O excluded (enable 'oxygen by stoichiometry' for oxides)`. Stoichiometric O uses `VALENCE` (Fe 3, Cu 2, Ti 4, Cr 3, Mn 2, Si 4, Al 3, C 4, N 5 …); without valence: `no standard valence for X – counted as metal`.
- `no positive intensities`: no remaining element had a positive fitted area.
- Wrong E0, take-off (default 35°) or window falsify results, light elements most.

**Maps** (`maps.py`):

- *Window (fast)*: ±1 FWHM around the main line minus the sum spectrum's background fraction (negative values possible; overlaps not separated).
- *Fitted (deconvolved)*: per-pixel least squares with the sum fit's shapes, not constrained to ≥ 0.
- *Quantitative (wt%)*: fitted counts clipped at 0 / matrix factors of the sum-spectrum quant, normalised per pixel; noisy at low counts (use Binning 1–16).
- *Phase map*: k-means (k 2–12, default 4, seed 0) on the shown maps scaled by their standard deviation; phase 0 = largest area.
- During a scan: ≥ 1 s between computations; with no elements selected, AutoID on the sum needs > 5000 counts and its result becomes the selection. Unscanned pixels are blank.

### X-ray data (`xray/data/xray_data.npz`)

- From xraydb (Elam, Ravel & Sieber 2002): Z 1–94, lines 0.1–30 keV, subshells K, L1–L3, M1–M5; attenuation per line and on a 700-point grid 0.05–40 keV.
- `lines(element, family, beam_kv)` keeps lines with edge < beam energy; `weight` is relative to the family's strongest line; `lines_near(E, tol)` lists candidates.
- Errors: `unknown element '…'`, `Z=… outside 1…94`, `negative mass fraction`, `empty composition`, `unknown window '…'` (all `ValueError`).
- Regenerate: `pip install xraydb`, then `python tools/gen_xray_data.py` (a developer tool).

### Files

| Data | Format | Notes |
|---|---|---|
| Spectrum | EMSA/MAS `.msa` (UTF-8) or `.npz` (`counts`, `header` JSON) | extra keys `#EASYEBL_FAST`, `#EASYEBL_SLOW`, `#EASYEBL_META` (one-line JSON); `.msa` keeps the time only to the minute |
| Map, line scan | `.npz`: `cube` (ny, nx, ch), `real_time`, `live_time`, `fast_count`, `se`, `done`, `header` (calibration, region_um, dwell_s, beam_kv, takeoff_deg, timestamp, metadata) | row 0 = top (+y); line = map with ny 1 and metadata `type` = `linescan`, `p0_um`, `p1_um`, `points_um` |
| Quant | CSV: element, line, wt%, wt% sigma, at%, oxide, oxide wt%, net counts | |
| Element maps | PNG 8-bit, each scaled to its 99.5 percentile | not quantitative; raw data are in the map's `.npz` |
| Electron image | PNG (0.5–99.5 %) or `.npy` volts | |

- Foreign EMSA: `XUNITS` eV or keV, `DATATYPE` Y or XY (energy column ignored, `OFFSET` + `XPERCHAN` used); missing beam energy → 20 kV, take-off → 35°, missing gain → 10 eV/ch.
- `.mca` (Amptek) cannot be opened in the GUI (filter `*.msa *.emsa *.txt *.npz`); only by `hal.dp5.load_mca`.
- `metadata["data_manager"]`: number, name, kind, shape, params (fractions of the field), conditions, source, remeasure_of.

### Settings file `eds.json`

Path `%APPDATA%\easyEBL\eds.json` (Windows), `~/.config/easyebl/eds.json` (else); env `EASYEBL_EDS_SETTINGS` overrides. Written when a calibration or its pairs change and when the EDS window closes (a crash loses other edits); atomic via `.tmp`. Unknown keys are ignored. An unreadable or invalid JSON file is **silently replaced by defaults**, calibration included.

| Key | Default | Remark |
|---|---|---|
| `calibration` | `{"offset_kev": 0.0, "gain_kev": 0.01, "name": ""}` | |
| `calibration_source` | `""` | processor name + serial at Apply; informative only |
| `calibration_points` | `[]` | dicts `element`, `label`, `energy_kev`, `channel`, `source` |
| `window` | `"AP3.3"` | `AP3.3`, `Be8`, `none` |
| `fwhm_mn_ev` | 130.0 | GUI 100–300 |
| `fano`, `si_thickness_um` | 0.115, 450.0 | editable only in the file |
| `beam_kv`, `takeoff_deg` | 20.0, 35.0 | nominal E0; GUI 1–40, 5–90 |
| `field_um` | 100.0 | not used by the program (field = SEM magnification) |
| `spectrum_time_s`, `live_time_mode` | 30.0, false | GUI 0.05–36000 |
| `map_nx`, `map_ny`, `map_dwell_ms` | 64, 48, 50.0 | |
| `image_nx`, `image_ny`, `image_dwell_us` | 512, 512, 4.0 | GUI offers square sizes 128–1024 |
| `oxygen_by_stoichiometry` | false | |
| `min_energy_kev` | 0.22 | GUI 0.02–5 |
| `idle_monitor`, `idle_update_s` | true, 1.0 | |
| `save_folder` | `""` | empty = current directory |

Not saved: selected elements, speed (kept only in the DP5), line-scan settings, map kind / binning, the AutoID box, data items. The device choice is in `system.json`.

### GUI

- Toolbar over the electron image: Pan, Point (default), Rectangle, Ellipse, Line, Map area. Clicking or drawing only **creates a site**; *Acquire* measures it. *Clear all* removes unmeasured sites, the line and the map region, not data.
- Nothing selected → *Acquire* measures the whole image area. Acquiring at a site with data makes a new item.
- *From SEM*: latest SEM frame. With scan rotation: `note: the SEM image is rotated – EDS sites use unrotated field coordinates` (sites will not match the picture).
- Sites are fractions of the field: a magnification change keeps the place in the view and changes the µm.
- Settings tabs: *Acquire* (Time, live time, Min. energy, Processor speed, Beam energy, Advanced: Nominal beam energy, Sync from SEM, Take-off, Resolution, Window, Live MCA update; Display: log scale, overlay all spectra, normalise), *Map* (map, line scan, map display), *Composition* (Periodic table…, AutoID, Clear elements, Fit & quantify, table).
- Data Manager columns `#`, Name, Type, Where, Status (`not acquired`, `acquiring`, `unsaved`, `saved`). Context menu: Delete, Save…, Remeasure, Rename…, Properties…, Open…, Save all unsaved…. Numbers are never reused in a session and restart at 1 in the next.
- Map tile / line profile: left click = preview only (`(not kept)`), right click → *Add … to Data Manager*. *Sum spectrum* adds an item.
- *Remeasure* repeats the geometry (as field fractions) with time / pixels / dwell, at the **present** magnification, speed and threshold.
- Processor dialog: MCAC, GAIN, TPEA, TFLA, THSL, THFA, PURE, RTDE, AINP, INOF, RESL; PRER read-only; *Write changed*. Not available during an acquisition.
- Speed or Min. energy changed during an acquisition is applied afterwards (`processor speed N: applied after the acquisition`).
- Line markers: K red, L blue, M green, limited to lines E0 can excite.

| Shortcut | Action | Scope |
|---|---|---|
| Ctrl+O | Open data… | while the EDS tab is shown |
| Ctrl+S | Save selected… | while the EDS tab is shown |
| Del | delete the selected items | focus in the Data Manager list |
| F2, double-click on the name | rename | focus in the list |
| Esc | stop everything: EDS job, stage, lithography, SEM scan | whole program |
| Ctrl+Q | shut down | whole program |

Closing (or a configuration change that rebuilds the windows) with unsaved items: `N item(s) have not been saved:` with Save… / Discard / Cancel.

### Threads

| Thread | Role |
|---|---|
| `DP5-worker` | USB I/O, heartbeat |
| `easyebl-eds-spectrum`, `-map`, `-linescan`, `-image` | job |
| `easyebl-eds-stream` | HAL stream of area spectra, maps, line scans |
| `easyebl-eds-image` (a second one) | HAL stream of the electron image |
| `easyebl-eds-idle` | live monitor |
| `easyebl-eds-analysis` (pool of 1) | AutoID, fit, quant, phases |
| `easyebl-eds-maps` (pool of 1) | element maps |
| `dp5-diagnostics` | Hardware Debug diagnostics |
| `easyebl-reconnect-eds`, `easyebl-auto-reconnect` | reconnect from the Hardware menu / automatic |
| Qt main thread | `EDSWindow._tick` every 100 ms drains events. Speed, threshold, Processor dialog, Hardware Debug *Read status* and Tools → Reconnect call the DP5 **on the GUI thread** and can freeze it up to 10 s per DP5 call |

Jobs and live reads hold `EDSController._mca_lock`; the DAQ lease is taken inside the job. Scripts must not call `ctrl.mca` while a job runs.

### Exceptions and messages

Classes: `RuntimeError` → `HALError` → `MCAError` → `MCABusyError`; `Exception` → `DP5Error` → `DP5ProtocolError`, `DP5AckError` (`.code`, `.data`, `.request`); `JobCancelled(RuntimeError)` is internal. A failed job appears as three lines: `<description>: <Type>: <text>`, `<description>: failed`, `<description> failed: <text>`.

| Message | Class | Cause |
|---|---|---|
| `No DP5 found (USB VID 10C4 / PID 842A). Is it plugged in, powered and bound to WinUSB? Is another program (DPPMCA) using it?` | `OSError` | no USB device with that ID visible to libusb |
| `DP5 index N requested but only M found` | `OSError` | API: bad index |
| `cannot open the DP5: …` | `MCAError` | wraps any open error |
| `transport not open` | `OSError` | used after close |
| `DP5 not connected`, `DP5 not open`, `DP5 closed` | `DP5Error` | lost, never opened, closed while queued |
| `DP5 not connected (cannot open the DP5: …)`, `DP5 not connected (DP5 lost: …)` | `MCAError` | HAL call while not connected; the bracket is the last reason |
| `no answer from the DP5 worker (2 calls timed out)` | `DP5Error` | worker hangs → declared lost |
| `DP5 ACK error BAD_PARAMETER: XXXX=…;` | `DP5AckError` | value refused by the DP5 |
| `DP5 ACK error FPGA_ERROR` | `DP5AckError` | FPGA not programmed |
| `DP5 ACK error BUSY_OTHER_INTERFACE` | `DP5AckError` | DP5 used over another interface |
| `short packet (N bytes)`, `bad sync bytes …`, `length field too large`, `truncated packet (a/b bytes)`, `checksum error`, `incomplete response (N bytes)` | `DP5ProtocolError` | corrupted or desynchronised USB data |
| `expected ACK for …, got …`, `unexpected status response …`, `unexpected readback response …`, `not a spectrum packet: …`, `not a spectrum PID2: 0x…`, `spectrum packet too short (a/b)` | `DP5ProtocolError` | answer does not fit the request |
| `single command longer than 512 bytes: …`, `packet data too long`, `status block needs 64 bytes, got N` | `ValueError` | API misuse / bad data |
| `DP5 configuration failed: …` | `MCAError` | `configure` (dialog, threshold) |
| `DP5 speed preset failed: …` | `MCAError` | `apply_speed` |
| `DP5: preset not reached within N s` | `MCAError` | map pixel did not stop within dwell + 5 s |
| `DP5: acquisition did not stop at its preset` | `MCAError` | `PulseProcessor.acquire` (API) |
| `the pulse processor did not stop at its preset` | `TimeoutError` | spectrum: real-time preset not reached, or live time not reached in 20·t + 10 s |
| `DP5 is in use by '…'` | `MCABusyError` | another session owner |
| `preset real time must be > 0`, `idle interval must be > 0` | `ValueError` | API |
| `EDS busy: …` | `RuntimeError` | second job |
| `EDS busy (…): stop the acquisition before reconnecting`, `an EDS acquisition is running: stop it first` | `RuntimeError` | reconnect during a job (EDS window / Hardware menu) |
| `the pulse processor is in use by '…'` | `RuntimeError` | reconnect during another owner's session |
| `EDS not connected (DP5): reconnect it first` | `RuntimeError` | spectrum, map or line without a DP5 |
| `EDS controller closed` | `RuntimeError` | after shutdown / rebuild |
| `the minimum energy cannot change during an acquisition`, `the processor speed cannot change during an acquisition` | `RuntimeError` | API call during a job |
| `the EDS beam stream did not start` | `TimeoutError` | DAQ stream generates nothing within 10 s |
| `the EDS beam stream ended unexpectedly` | `RuntimeError` | DAQ stream stopped |
| `beam stream stalled (at a < b)`, `beam stream stalled (generated a < b)` | `TimeoutError` | DAQ clock not advancing |
| `the beam command was not picked up by the stream` | `TimeoutError` | stream thread blocked > 5 s |
| `slot not generated` | `TimeoutError` | map: next slot not generated within 10 s |
| `N point(s) outside ±V V (max \|V\| = … V); pattern does not fit the field` | `OutOfFieldError` | site / map beyond the deflection range |
| `the DAQ is reserved by '…' (…)`, `'…' did not release the DAQ within 15.0 s – lease not granted` | `LeaseHeldError` | capture, exposure or oscilloscope holds the DAQ |
| `map needs ≥1×1 pixels and a dwell ≥ 1 ms (DP5 preset resolution)`, `bad image size / dwell`, `acquisition time must be > 0`, `give a point or a region, not both`, `shape must be 'rect' or 'ellipse'` | `ValueError` | parameters |
| `no video channel configured` | `ValueError` | electron image with EDS SE input none or missing |
| `gain must be positive (keV per channel)`, `a single calibration point must be at a positive channel`, `the calibration points must be at different channels`, `give one energy per channel` | `ValueError` | calibration |
| `binning larger than the map` | `ValueError` | shown as `maps failed: ValueError: …` |
| `spectra have different channel counts` | `ValueError` | adding spectra (API) |
| `… has no recorded acquisition to repeat` | `ValueError` | remeasure of a derived or foreign item (API; GUI: `nothing to remeasure (no recorded acquisition)`) |

GUI messages: `cannot start: …`, `reconnect failed: …`, `min. energy not applied: …`, `processor speed not applied: …`, `could not save settings: …`, `maps failed: …`, `analysing spectrum failed: …`, `analysis busy`, `busy: …`, `no spectrum selected`, `no map acquired`, `compute element maps first`, `draw a line on the electron image first (Line tool)`, `point: outside the image – ignored`, `the map region was outside the new image: maps cover the whole image`, `the SEM has no image yet`, `… is being acquired – stop it first`, `the SEM does not report its accelerating voltage (…) – enter the beam energy by hand` (also when HV is off).

The main message list colours by keyword (`MessageLog.ERROR_WORDS`): `error`, `failed`, `cannot`, `disconnected` … are red; a plain `… not connected` line is not.

### Tests

Config in `pyproject.toml`: `testpaths = ["tests"]`, markers `system`, `gui`, `hardware`. `tests/conftest.py` sets `QT_QPA_PLATFORM=offscreen` (only if unset) and points `EASYEBL_MICROSCOPE_SETTINGS`, `EASYEBL_SYSTEM_CONFIG`, `EASYEBL_LITHO_SETTINGS` to `tmp_path`.

| Directory | Marker | Covers |
|---|---|---|
| `tests/unit` | none | pure logic, HAL on the simulator, DP5 mock, fake `nidaqmx` (`fake_nidaqmx.py`), synthetic spectra (`eds_synth.py`) |
| `tests/system` | `system` | full pipelines on the simulator: alignment, DAQ disconnect, engine, GDS + sharing, imaging, litho |
| `tests/gui` | `gui` (except `test_sem_recorder.py`) | windows on simulators, offscreen Qt; needs PySide6, pyqtgraph, pytest-qt, gdstk for litho |
| `tests/hardware` | `hardware` | real DP5 and S-3000, self-skipping |
| `tests/data/dp5_spectra` | – | 9 real 2048-channel `.msa` spectra (Cu ×2, Si, Al, stainless ×2, TiO2, NaCl, Au) |

| EDS / DP5 test file | Covers |
|---|---|
| `unit/test_mca.py` | adapter on the mock: open, preset, acquire, session, speeds, failed open, unplug, timeouts → lost |
| `unit/test_eds_controller.py` | spectra, area, image, map, cancel, SEM pause / resume, `BeamProgram`, live monitor, threshold, reconnect |
| `unit/test_eds_analysis.py` | SNIP, peaks, calibration, AutoID (synthetic and real), quant, escape, maps, EMSA |
| `unit/test_eds_chamberscope.py` | warning conditions |
| `unit/test_eds_datamanager.py` | items, dirty state, files |
| `unit/test_duane_hunt.py` | E0 |
| `unit/test_system_backend.py` | backend with the mock, component errors |
| `gui/test_eds_gui.py` | EDS window |
| `gui/test_hardware_debug.py` | Hardware Debug (DP5 status, diagnostics) |
| `hardware/test_dp5_hardware.py` | identity, THSL, shaping switch, counting / preset, acquire, live monitor |

Targeted runs (from the repository root):

```
pytest tests/unit/test_mca.py
pytest tests/unit/test_eds_controller.py -k idle
pytest tests/unit -k "eds or mca or duane"
pytest tests/gui/test_eds_gui.py
pytest tests/hardware/test_dp5_hardware.py -rs
```

| Variable | Effect |
|---|---|
| `EASYEBL_NO_HARDWARE_TESTS=1` | skip all hardware tests |
| `EASYEBL_HW_DRY_RUN=1` | hardware tests on the DP5 mock / S-3000 simulator |
| `EASYEBL_HW_NO_STAGE=1` | no stage moves |
| `EASYEBL_HW_MICROSCOPE_PORT=COMn` | SEM port (else the saved configuration, else COM4) |
| `EASYEBL_EDS_SETTINGS` | path of `eds.json` for the program; **not** redirected by `conftest.py`, tests pass a path themselves |

- Empty and `0` count as unset for the three flags. PowerShell: `$env:EASYEBL_NO_HARDWARE_TESTS=1; pytest` (the `VAR=1 pytest` form is POSIX).
- **Plain `pytest` on the instrument PC uses the real hardware** (DP5 settings, SEM settings, small stage X / Y moves) if it is connected and free. Avoid with the variable, `-m "not hardware"`, or by naming files.
- DP5 tests restore the shaping keys, THSL, GAIN and the preset; they never touch HVSE / TECS and do not depend on counts.
- Skip reasons: `DP5 not available: …`, `DP5 does not answer: …`, `hardware tests switched off (EASYEBL_NO_HARDWARE_TESTS)`, `microscope port … not available: …`, `no reply from the SEM on … (switched off or not connected): …`, `stage moves switched off (EASYEBL_HW_NO_STAGE)`.

### Known bugs provable from the code

1. **A failed map or line scan loses the pixels already acquired.** `EDSWindow._job_done` turns the exception into `res = None`; `_item_done` then sets `item.data = None` and removes the item (a failed spectrum loses its partial counts, its site stays). Only *Stop* keeps partial data. The partial result survives in `controller.job.partial` until the next job starts. Mitigation: split long maps.
2. **Maps with dwell above ~10.4 s fail after one late pixel**: `_job_points` then waits for the next slot with `timeout=10.0`, but that slot is generated only ~0.4 s before the present one ends → `slot not generated`, then bug 1.
3. **THSL typed in the Processor dialog does not persist**: `EDSWindow.open_processor` calls `apply_min_energy()` when the dialog closes.
4. **Save all unsaved can overwrite files of an earlier session**: `DataManager.save_all` writes `NNN_<name>.<ext>` without an existence check, and numbers restart at 1. Use a new folder per session.
5. **Processor dialog: USB errors while reading are not caught**: `ProcessorDialog.read` handles only `MCAError`; `DP5PulseProcessor.get_settings` does not wrap driver errors.
6. **Line profiles use the calibration of the acquisition time**: `_show_linescan` integrates `sm.window_image` with the map's own calibration, while spectra and element maps use the current one. After recalibrating, the element curves integrate the old windows.
7. **Line profiles are not redrawn when the elements change** (`set_elements` does not call `_show_linescan`): select another item, then the line again. With no elements selected, the elements come from the *map shown*, not from the line scan; with no map only SE is drawn.
8. `MainWindow.beam_users` refers to `EDSController.stop`, which does not exist (`cancel` does): `AttributeError` if an EDS job runs while there is no EDS window.
9. `Status.is_rev_dx` tests `(firmware_raw << 8) + build >= 0x686`, documented as FW ≥ 6.08.06 (which would be `0x6806`): every FW 6 DP5 passes. Affects the displayed board revision, gain table and PAPZ filter on older firmware only.
10. `PulseProcessor.set_preset_real_time` and `channels` trust their cache: `configure({"RESC": "YES"})` (API only) does not invalidate them. Reopen afterwards.
11. Driver polling (`DP5.start`) ends only when "MCA enabled" clears; with `PRER` the bit stays set on FW 6.10.02, so `stopped` / `preset` is never reported. API only; the EDS does not use it.
12. `tests/gui/test_sem_recorder.py` has no `gui` marker: `pytest -m gui` omits it, `-m "not gui"` runs it.

### README and docs vs code

| Document | Claim | Code |
|---|---|---|
| README, EDS workflow | after clicking a point / dragging an area "the spectrum is acquired there" | only a site is created; *Acquire* starts it |
| README, Data Manager | Remeasure: same geometry **and conditions** | only time / pixels / dwell are repeated; magnification, speed, threshold are the present ones |
| README, DP5 notes | "factory fast threshold (THFA 30)" | 30 is easyEBL's preset; Amptek's SDD default file has 41.43; any speed choice writes 30 again |
| README, Tests | `pytest -m gui` = the GUI tests | misses `test_sem_recorder.py` |
| README, source tree | `eds/`, `alignment/`, `litho/`, `gui/`, `app/` listed below `tests/` | they are in `easyebl/` |
| `requirements.txt` comment | console entry points `easyebl-sem, …` | only `easyebl` |
| `docs/dp5/acquisition_guide.md` §2, §5 | presets set THSL 2 / 1.25 / 1 %; `BLRU` per speed; speed 1 TPFA 50 ns | THSL not in the presets; BLRU 0 for all; TPFA 100 ns |
| `acquisition_guide.md` §6, §9 | `auto_threshold()` sets THFA and THSL; GUI button *Auto thresholds* | THSL only with `slow=True`; no such button in easyEBL |
| `acquisition_guide.md` §2 | at the end of `PRER` the DP5 clears "MCA enabled" | stays set on FW 6.10.02 (`wait_done`, mock) |
| `docs/dp5/driver_architecture.md` | `dp5_gui.py`, `test_dp5_live.py`, `examples/`, `tools/gen_docs.py`, `docs/settings_reference.md`, `DP5_USB_Protocol_Summary.md` | files of the standalone driver, absent here; import as `from easyebl.hal.dp5 import …` |
| `driver_architecture.md` events | no `lost` | `lost`, heartbeat and loss detection exist |
| `EDSController.reconnect` docstring, comment in `open_processor` | the Processor dialog owns the processor | it takes no `session()`; it only pauses the live monitor |

### Symptom → cause → fix

| Symptom | Cause | Fix |
|---|---|---|
| `No DP5 found (USB VID 10C4 …)` | cable or power | check power and USB; retried every 3 s |
| `a DP5 is connected, but not set up in Windows: …` | no driver, another driver, or no interface GUID | answer *Set up* to *New DP5 detected*; asked again after Hardware → Reconnect → EDS pulse processor |
| `cannot open the DP5: …` with an access / busy text from pyusb | another program holds the interface | close DPPMCA, Firmware Manager, another easyEBL |
| `cannot open the DP5: No module named 'usb'` | pyusb missing | `pip install pyusb libusb-package` |
| `cannot open the DP5: No backend available` | libusb DLL missing | `pip install libusb-package` |
| `DP5 lost: …` again and again | USB cable, hub, power | direct port, other cable; Hardware Debug → Read status |
| Job ends with a USB error, DP5 still connected | one transaction failed, no retry | repeat; if frequent, as above |
| `unexpected … response`, `checksum error` repeatedly | requests and answers out of step | Reconnect EDS (flushes the endpoint) |
| `DP5 ACK error FPGA_ERROR` | FPGA not programmed | power-cycle the DP5; else load the FPGA image with Amptek's tool |
| *Acquire* grey, tooltip `EDS not connected` | processor not open | Hardware → Reconnect → EDS; Configure… must name *Amptek DP5 (USB)* |
| Tab shows `EDS is not available.` … `not used` | `eds.mca` = `none` | Hardware → Configure… |
| `needs the scan DAQ` | the DAQ could not be set up | correct the DAQ in Configure… |
| Every place gives the same two peaks | mock DP5 in use (light blue, `DP5 mock device`) | choose *Amptek DP5 (USB)* |
| Simulator peak near 1.5 keV, wrong element | default 10 eV/ch, mock ≈ 39 eV/ch | calibrate with Mn |
| AutoID wrong, markers beside the peaks | calibration off (GAIN / MCAC changed, defaults loaded) | calibrate with ≥ 2 lines far apart, *Apply*, *Clear elements*, AutoID |
| Large residuals in the calibration table | pairs of another gain, or a wrong line | *Remove all*, mark again; correct the line in the table |
| Calibration back at 10 eV/ch after a restart | `eds.json` missing or invalid, or *Apply* not pressed | recalibrate, *Apply* |
| Large peak at 0 keV / at the cut-off | electronic noise | raise Min. energy or use a slower speed |
| `Chamberscope not turned off?` | light on the detector, or noise above the threshold | switch off camera / IR LED; else raise Min. energy or slower speed |
| C / N / O lines missing | Min. energy too high, speed 1–2 needing a high threshold, window `Be8` on the real detector | Min. energy ≈ 0.22 keV, speed 3–5 |
| THSL reverts | bug 3 | set Min. energy |
| THFA reverts to 30 | a speed was chosen afterwards | set THFA after the speed |
| Dead time 0 %, ICR < OCR | THFA too high: fast channel misses pulses | lower THFA (Processor dialog) |
| ICR high with the beam off | THFA too low: noise triggers | raise THFA |
| Dead time red, OCR falls with more current | beyond the 63 % throughput maximum | less beam current or a faster speed |
| ICR and OCR 0 | beam blanked or HV off, detector supply off, wrong `AINP`, `RESL` too long | check beam and detector supply (not controlled by easyEBL), then AINP / RESL |
| `the pulse processor did not stop at its preset` with *live time* on | live / real below 5 %: dead time too high, or noise in the fast channel without spectrum counts | reduce current / raise THFA, or use real time |
| E0 `nominal (end of continuum not measurable)` | MCA range ends below E0, or too few counts | normal; check the nominal value, or widen the range (GAIN) |
| No oxygen in the quant table although picked | excluded by design | tick *oxygen by stoichiometry (oxides)* |
| Quant table empty, `no positive intensities` | selected elements not found in the fit | check elements and calibration |
| Total always 100 % | normalised, standardless | expected |
| Light elements quantified badly | E0, take-off, window, absorption model | correct the Advanced values; treat as semi-quantitative |
| Map slower than dwell × pixels | ≈ 20 ms/pixel overhead; `N redone` = late host | longer dwell, fewer pixels, close heavy programs |
| Map or line gone after an error | bug 1 | not recoverable in the GUI; split maps |
| `slot not generated` | bug 2, or stalled DAQ stream | dwell ≤ 10 s; check the DAQ |
| Stop of a map takes a while | the running pixel's dwell is finished first | wait one dwell |
| Window map shows an element that is not there | overlap, background | *Fitted (deconvolved)* |
| No element tiles during a scan | no elements selected and ≤ 5000 counts | select elements |
| Line profile without element curves, or unchanged after a new element | bug 7 | select elements, then another item, then the line |
| `no video channel configured`, no SE image | EDS SE input is none | Configure… → wiring → *EDS SE input* |
| `cannot start: EDS busy: …` | job or calibration acquisition running | Stop |
| `DAQ reserved by '…'` in the status line | another module holds the lease | wait, or stop it |
| `… did not release the DAQ within 15.0 s` | capture or exposure running | wait until it ends |
| `pattern does not fit the field` | site outside the deflection range | smaller region, nearer the centre |
| Sites do not match the picture | rotated SEM scan taken as the image | acquire the image in the EDS tab, or rotation 0 |
| SEM live image stops during EDS | exclusive lease, intended | resumes by itself |
| SEM is not switched to external scan for EDS | `eds.external_control` false | Configure… → *Switch the SEM to external scan for EDS jobs* |
| Earlier spectra overwritten in a folder | bug 4 | one folder per session |
| `.mca` file does not open | format not supported in the GUI | export as EMSA |
| Window frozen for seconds on speed change or Reconnect | DP5 calls on the GUI thread | wait (≤ 10 s per call); check USB |
| Hardware tests skip | device off, or held by easyEBL | close easyEBL; `pytest -rs` prints the reason |
| pytest moved the stage or changed the SEM | plain `pytest` includes `tests/hardware` | `EASYEBL_NO_HARDWARE_TESTS=1` |
