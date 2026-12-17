# Changes

## After 0.9.5

- **A new DP5 works without setting up its driver by hand.** When a DP5 is connected that Windows has no driver for (a "?" in
  Device Manager), or whose interface GUID is missing, easyEBL offers to set it up: Windows' own WinUSB driver and the GUID
  that Amptek's programs look for. Windows asks for administrator permission. It may be asked once more on another USB port.
- Lithography: the *Calibration* menu has only *Field sizes…* and *Beam delay…* now. Gone are *Run the selected Field setting's steps only*
  (Ctrl+K; untick *Enabled* of the Exposures instead) and the two *Forget …* entries (type NaN in *Field sizes…*).
- **Fixed: R often turned nearly a full round instead of the short way.** The stage controller now keeps R within 0 … 360°
  itself. R *to* takes any value, modulo 360°, the nearest way; *by* turns exactly that much, whole turns too.
- Stage group: *Exchange Position* is now **Exchange Out**, and **Exchange In** is new: the stage to the Faraday cup (Z 27000 µm, T 0°),
  the cup looked for in one image at the SEM's lowest magnification, then Align Rotation, then live on the cup.
- Stage group: R is a readout like the others (double-click: move it); its box with *Read* and *Set* is gone. Auto-read and
  *Advanced…* are beside it.
- Lithography: the **field calibration is a step of each Field setting** again: Off (no rotation), Measure or Use stored, between
  Beam calibration and Beam current. Older schedules use the stored one, as before; a new Field setting measures.
- Field calibration: focused first, as the beam calibration is, because scale and shear depend on the WD: Z is moved until the
  focus is at the chips' WD (measured from *Field sizes…*: the field size's nominal WD). At the Faraday cup it finds the hole and
  focuses beside it. *Field calibration…* is now *Field calibration setting…*, with the focus options and *Save* /
  *Save and measure*; the stage is parked at the Faraday cup afterwards. Measure the stored ones again.
- Stage: an answer the controller holds back (seen at the end of a move; every later answer then came one line late, and the
  link kept disconnecting and reconnecting) is brought out by dummy reads instead of counting as an error, also right after *Reconnect*.
- Stage: Z moves now always end with the sample travelling up, by at least the new *Z approach* (50 µm; 0: off). A move
  down goes that much below the target first, never above it.
- Stage group: the approaches and *Correct X/Y* moved to **Advanced…**, next to *Auto-read*.
- Stage: **Correct X/Y** (Stage group, *Advanced…*, off at first) corrects the periodic error of the stage's X and Y drives, up to
  ± 8 µm in X and ± 3 µm in Y, repeating at every 1 mm turn of the lead screws. Tested on the S-3000 with 71 random targets
  within 5 mm of the Faraday cup: 1.2 µm rms off instead of 5.2, 93 % within 2 µm.
- SEM: *Tool → Stage periodic error…* measures that error in about 3 minutes (18 images along X, then Y, over two turns), shows
  it over one turn and puts the new curves to use. The curves can be saved, loaded and cleared. Measure again after X or Y
  was turned by hand with the stage controller off: the error is then shifted, which easyEBL cannot see.
- Lithography: *Schedule settings… → Use periodic error correction for XY stage* (on by default, also for older schedules)
  switches the correction for the run; afterwards that switch is as before. Align the chip again
  before continuing a job that was aligned without it.
- Field calibration: the images are mapped through the whole beam calibration (scale, shear and distortion) before they
  are matched; before, the distortion was ignored. A bias of about 2 % of the angle towards zero is gone too. On a
  simulated beam with everything wrong the angle is now right within 0.15 mrad (before: 1 mrad). Measure it again.
- **Fixed: a measured field calibration was applied with the wrong rotation** when it also contained shear (a beam
  calibration that is not perfect): the mean of its X and Y axes was used, not the scan's X direction that the beam
  calibration refers to – 13.6 instead of 21 mrad at ×40 once. Fields far from the Global Align markers were off by the
  difference × the distance. The rotation shown is now the one used. Align the chip again after updating.
- Lithography: the SEM window's old image is cleared when a marker is asked for; it was of another place.
- Fixed: in the Litho view, the red *imaging* box and the green field outlines ignored the beam calibration. With a large
  one the box was drawn away from the marker being aligned (120 µm at ×40 with 12 % in Y). Only the drawing was wrong: the
  beam scanned the predicted place.
- Lithography: *Calibration → Field sizes…* now does both calibrations of a field size. *Field calibration…* moved there
  from the menu and works on the selected field size, *Field calibration result…* shows the stored one, and the table says
  whether a rotation was measured or only typed. The dialog stays open and no longer blocks the program.
- Lithography: how a beam calibration is measured (grid pitch, image, largest residual, …) is now kept per field size:
  *Field sizes… → Beam calibration setting…*, which can also measure it right away. New there: the image's width in % of the field,
  for a calibration sample smaller than the field. Schedules only keep the mode and *Use autofocus
  and auto stigmation*, which overrides the field size's. **What
  older schedules say about it is ignored**: enter it once for each field size that is not measured with the defaults.
  The field calibration's settings are per field size too; each starts with the ones used until now.
- Lithography: the stage's X and Y motors stay on from the move to a field's centre until the field is written or
  aborted (before: released right after the move). The S-3000's stage was seen to slide 10 µm when released, after its
  position had been read.
- SEM: *Tool → Stage analysis…* measures in the image how accurately the stage moves: backlash, reproducibility, creep,
  slips the encoders do not show, and which way of approaching a position is best. Every run is logged with its images.
- SEM: *Tool → Stage backlash check…*, a quick test: does the sample come back within 2 µm from every direction, with the
  present X/Y approach?
- Stage: a move of X and Y always ends with the same diagonal step, from (X − approach, Y − approach) to the target
  (before: an axis that travelled far enough in + skipped it). The two axes pull on each other, so this is more
  repeatable. Some moves take one step more.
- Lithography: its questions (errors during a run, Global Align, pattern outside the field, Run's confirmations) stay on
  top but no longer block the program: the Litho view can be panned and zoomed while they wait. Those of a run bring
  the Lithography tab forward. Moving the stage while Global Align asks is noticed: the field is then aligned again
  (Retry).
- Stage: a move that fails asks **Retry** or **Abort** in the *Stage moving* window itself. Retry moves to the same
  target again. Only after Abort does the step that moved the stage (beam calibration, beam current, exposure, …)
  report the error and offer its own choices.
- **Fixed: wrong dose with *Use saved map* when the cup was not where it was for the map.** The current measured was
  taken as the one at the map's 0 % point, wherever in the field the cup was found. The map is now scaled to equal the
  measured current at the cup. Exposures with a saved map before this are off by the map's value at the cup.
- Fixed: the beam current map's colours were drawn with X and Y swapped once the EDS module had been loaded. Only the
  picture was wrong: the points, their values and the dwell correction were right.
- Lithography, beam current map: Retry repeats only the point that failed (before: the whole map).
- Fixed: "the stage is at …, 1.02 µm from the target". An axis already within 1 µm of its target was told to hold
  while the other one moved, and could end out of tolerance. Now X and Y both move when either has to; they stay only
  when both are within 1 µm.
- Stage: a move also waits until the stage has stopped closing in, so the position used afterwards is where it came to
  rest.
- Lithography: a pattern that the alignment offset puts outside the field can be brought back in. The box offers
  **Retry**: the stage moves by the measured offset, then the markers are aligned again in full (Global Align or the
  field's Local marker), starting from the alignment before. Or skip the field, or abort (before: only these two).
- Lithography, Litho view: the vertices outside the field are marked with red dots, until the next run.
- Lithography: an exposure whose output ran dry (`StreamUnderflowError`) can be **resumed from the break point**: a new
  button in the error box writes the rest of the field, nothing twice (before: Retry wrote the whole field again).
- Lithography, status bar: a bar shows the output buffer while a field is written, in seconds queued ahead of the beam.
  The write progress now follows the beam, not the samples queued (up to 10 s ahead of it).
- Lithography: the messages of every run are saved in `%APPDATA%\easyEBL\litho logs` (the last 200 runs).
- Lithography: the 10 s output buffer is filled before the beam starts writing a field (before: the beam started with
  1 s queued). A field shorter than that is queued whole. Abort works during the fill, and nothing is written then.
- Lithography: the beam monitor is cleared when a field's write starts, so it shows that field's pattern only.
- Marker alignment: a green crosshair across the whole SEM image marks the centre (before: a small cross).
- Stage: **Exchange Position**, a green button that takes X, Y, Z, T and R to where the sample is exchanged, lowering
  the sample first or raising it last. Set the position in Lithography, *Stage → Exchange position…* (default X 10000,
  Y 25000, Z 27000 µm, T 0°, R 0°). *STOP ALL AXES* is now the red square button beside it (Esc as before).
- Stage: T's soft limits are set to −0.5° … 60° at connect. The controller kept its own lower limit above 18°, so T
  could not tilt down (every move down refused). T can now be slightly negative, and a T target outside these limits
  is refused before anything moves.
- Stage: T moves at 4°/s with a 1 s ramp, set at connect (before: the controller's own speed, about 7°/s, at which T
  often stopped part way with an overcurrent). The trackball speed doesn't change it.
- Lithography, Exposure: **Field placement** replaces the checkbox for the field centre. New Exposures
  centre the field on the whole cell, all its layers (*Cell center, all layers (BEAMER export)*; before: on the shapes
  of the chosen layers, so a small layer moved the stage away from where it was aligned). Schedules saved before keep
  their placement.
- SEM, *Center with stage* and *Center with beam* work right after the magnification was changed. They read the
  magnification from the SEM and always move (before: refused until a new scan).
- SEM: *Tool → Analyze vibration pattern…* shows the spectrum of the vibration along X in the latest image, in nm, with
  mains multiples named, to look for interference and mechanical vibration.
- Lithography, beam calibration, first focus: auto focus and auto stigmation alternate, as by hand: after the first
  focus, a stigmation; a focus only if that improved the image (stigmator moved > 64 counts, > 5 % sharper); another
  stigmation only if the focus improved it (> 4 counts, > 5 % sharper). Usually 2–3 searches (before: whole rounds of
  stigmation and focus until settled).
- Lithography, beam calibration: the focus on the grid is automatic. The first one is an auto focus (±1 mm of WD)
  with auto stigmation; the later ones, at the chips' WD, an auto focus (±0.3 mm), with auto stigmation only when the
  image is more than 10 % less sharp than at the first one. You are asked when they fail, or after *Focus tries*
  rounds without success (before: the step failed). Switch: *Use autofocus and auto stigmation* in the step's
  settings, on by default, also in schedules saved before.
- The grid image's scan speed is *Fast 2* in new schedules (before: *Slow 1*; saved schedules keep theirs).
- *A. F.* and *A. Stig* work while a run waits for you to focus by hand, and show a live plot of the sharpness
  against the focus and stigmator settings.
- *A. F.* is one procedure now, without a menu: from the present focus outwards, to both sides in turn with doubling
  steps, until a peak is found, at most ±1 mm of WD (±0.3 mm in the beam calibration). *A. Stig* searches the same
  way. *Fine only*, *Coarse only* and *Focus + stigmation* are gone.
- **The working distance is now right at every accelerating voltage** (0.5–30 kV; before, only at 30 kV: 10 mm
  at 20 kV was shown as 18 mm). Reading and setting the WD, the auto focus steps and the focus tolerance of the
  beam calibration use the voltage. Nothing changes at 30 kV.
  **Focus and *Set* again every chip focus (WD) that was recorded below 30 kV with an older version.**
- Windows: `install.bat` checks Python, makes `.venv`, installs what is missing and puts an easyEBL shortcut on the
  Desktop. The program is now `easyebl.exe`, without a console window; its messages go to
  `%APPDATA%\easyEBL\easyebl.log`.
- SEM images are saved in your Pictures folder (before: `captures` in the folder easyEBL was started from); EDS and
  Lithography file dialogs start in Documents until you choose a folder.
- A *Vacuum* light in the status bar: green when the chamber pressure is below 1 Pa, else red with the pressure.
  Column → Advanced… shows the pressure and the vacuum mode.
- Lithography, *Move stage…*: *To* and *By* typed chip or stage coordinates.
- Fixed: below 30 kV the auto focus could not go to the coarse focus values needed there.

## 0.9.5 (2026-12-12)

The first numbered version of easyEBL (source code only): electron-beam lithography, SEM imaging and EDS in one
program, for a Hitachi S-3000 with an NI USB-6363, an Amptek DP5 and a Keithley 486 picoammeter. Everything
also runs on simulators.

**Before you use it on an instrument:** easyEBL drives real hardware. Check every signal with the beam off.
The newest features, marked * below, have only been tested on the simulators.

### What it does

- **SEM imaging**: live scans, capture and recording, autofocus and stigmation, measurements, beam monitor.
- **EDS**: spectra, line scans, maps, composition, with a data manager.
- **Lithography**: GDS import, chips and an exposure schedule, dose arrays, Global and Local alignment,
  beam and field calibration, focus maps, beam current from a Faraday cup.
- **Microscope**: column, beam presets and stage, with saved positions.

### New in the last weeks

- The stage runs on its own serial port, so its position is live during a move and the SEM never waits for it.
- Every device reconnects in place: from the Hardware menu, by a click on its red light, or by itself.
- Beam delay calibration and correction, with a run-in and run-out on every line.*
- The magnification is checked before every step, field and marking, and set back when it changed.*
- The beam calibration starts at the focus last used on the calibration sample.*
- Global Align predicts each marker from the ones before.*
- Fixed: the program could freeze when Python's garbage collection ran on a background thread.*

### Known problems

- Rarely, Python crashed while the main window was being built (seen only in repeated automatic tests). If it
  happens at the start, start easyEBL again.

### Documentation

A tutorial with three worked examples on a simulated instrument, a standard operating procedure and a
troubleshooting page: <https://caoyuan96421.github.io/easyEBL/>
