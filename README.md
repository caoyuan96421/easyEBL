# easyEBL

**easyEBL turns a conventional scanning electron microscope into an electron-beam lithography system.** It is
one desktop program, in Python, that images the sample, writes GDS patterns into resist, aligns them to existing
markers and does X-ray analysis. It drives the microscope's external scan inputs and beam blanker with an
NI-DAQmx card, and the column and stage over RS-232.

Version 0.9.5 · [Documentation](https://caoyuan96421.github.io/easyEBL/) · [What is new](CHANGELOG.md)

**What it does**

* **Electron-beam lithography**: GDS import, several chips on one holder, dose arrays, multi-field exposure
  schedules, Global and Local alignment to markers, beam and field calibration, focus maps, and the beam
  current from a Faraday cup.
* **SEM imaging**: live scans, capture and recording, autofocus and stigmation, measurements.
* **EDS** (energy-dispersive X-ray spectroscopy): spectra, automatic element identification, standardless
  quantification, line scans and maps (see [EDS](#eds-amptek-dp5)).
* **Microscope control**: high voltage, magnification, focus, beam presets and the five-axis stage (see
  [Microscope](#microscope-hitachi-s-3000-rs-232)).
* **Simulators for every device**: the whole program runs without hardware, to learn it or to develop it.

**Hardware it is built for**

| Part | Device | Connection |
|---|---|---|
| Microscope | Hitachi S-3000 with external scan inputs and a beam blanker | RS-232, one port for the column and one for the stage |
| Scan and blanking | NI USB-6363 (another NI-DAQmx card with hardware-timed analog and digital outputs may work) | 2 analog outputs: X / Y; digital outputs: blanker and external scan; analog input: video. One sample clock for all |
| X-ray detector | Amptek DP5 pulse processor | USB |
| Beam current | Keithley 486 picoammeter | GPIB |

Each device is optional: what is not connected is greyed out. The hardware sits behind a **hardware abstraction
layer (HAL)**, so another microscope or card can be added there.

> ⚠️ **easyEBL drives real hardware.** Before the first run on a new or rewired setup, check every signal on an
> oscilloscope with the beam off.

## Documentation

Read it online at <https://caoyuan96421.github.io/easyEBL/>, or here:

* **[Tutorial](docs/tutorial/README.md)**: EBL from the beginning, with three worked examples on a simulated
  instrument (a dose test, one field with global alignment, many fields with global and local alignment).
* **[Standard operating procedure](docs/tutorial/SOP.md)** and
  **[troubleshooting](docs/tutorial/troubleshooting.md)** for the real instrument.
* **[Details](docs/DETAILS.md)**: a dense implementation reference for AI agents that answer users' questions.

## Install

**Windows**: get the source (`git clone`, or *Code → Download ZIP* on GitHub) into the folder where it is to stay, and
double-click **`install.bat`** there.  It

1. checks for 64-bit Python 3.10 or newer (if there is none it says where to get it);
2. makes the virtual environment `.venv` when it is missing;
3. installs the packages that are missing;
4. installs easyEBL with its program, `easyebl.exe`;
5. puts an **easyEBL** shortcut on the Desktop.

What is there already is left alone, so run it again after an update, to repair the installation, or after moving the
folder.

By hand, or on another system:

```bash
python -m venv .venv
.venv\Scripts\activate            # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
pip install -e .                   # the easyebl package and the `easyebl` program
```

`requirements.txt` lists every prerequisite (numpy, scipy, PySide6, pyqtgraph, gdstk, nidaqmx,
pyusb, libusb-package, pyserial, pytest, pytest-qt).  The pyproject extras (`pip install -e ".[all,test]"`)
install the same set.  The hardware also needs the **NI-DAQmx** runtime from NI and, for the DP5,
Windows' own WinUSB driver: easyEBL sets that up when it finds a DP5 without it (*New DP5 detected*; Windows
asks for administrator permission).  Windows keeps it per USB port, so another port may ask once more.

## Running

Double-click the **easyEBL** shortcut on the Desktop, or start the program from a terminal (with `.venv` activated):

```bash
easyebl                  # the hardware configured in Hardware → Configure… (saved per user)
easyebl --sim            # this session on simulators only (the saved configuration is kept)
easyebl --open litho     # bring this forward: sem, eds, litho (tabs) or microscope (side bar)
python -m easyebl        # the same program, with its messages in the terminal
```

**Files**: images go to your **Pictures** folder and other files to **Documents** until you choose another folder.
Settings and logs are in `%APPDATA%\easyEBL`: `easyebl.exe` has no console, so what it would print there goes to
`easyebl.log` (an error that ends the program is also shown in a message box), and the records of lost serial
connections to `linklogs`.  Nothing is written into the program's own folder.

While it starts, a **splash screen** shows the easyEBL logo and, in a line at the bottom, each step:
the DAQ, the EDS, the microscope and the picoammeter as they are opened (with the device from the
configuration, e.g. "Connecting to the microscope (COM4)…"; a device that fails is reported and the
start goes on), then the windows being built.  It closes when the main window shows.

It opens the **main window** (laid out for a 1920 × 1080 screen, in the system's application font) – the one
window of the program, which runs in the foreground:

* **Centre – tabs SEM, EDS, Lithography**: the SEM image, the EDS electron image and spectrum,
  the lithography stage plot – each with its tools at the top (icon, text under it):
  - *SEM*: Run / Stop, Single, Capture, Record, Full FoV, **A. F.** (Autofocus), **A. Stig** (Auto stigmation), **A. G. A.** (Auto gun alignment, the SEM's AGA;
    the full names in the tool tips), **Auto C/B** (the SEM's ABC), **Align R** (Align Rotation), Crosshair,
    Scan line, Field inset,
    **Corrected View**, Advanced…;
  - *EDS*: the electron-image tools Pan, Point, Rectangle, Ellipse, Line, Map area;
  - *Lithography*: Zoom to pattern, Move pattern, Move stage, Show Stage, Color by Field, Color by
    Dose, Simulate write, Show dots.
* **Left – the microscope**: three groups, laid out without a scroll bar, the side bar fixed at the
  width they need: **Column** (Acceleration with HV ON / OFF, Magnification, Focus (WD), then Beam
  Preset…, AGA and **Advanced…** – a floating window, not modal, with Read All, stigmation, coarse /
  fine focus, contrast / brightness, scan, detector, beam coarse / fine, Freeze and Scan rotation –
  and Release Beam Blanker at its bottom), **Stage** (the red STOP button – all axes, also Esc –, **Exchange Out** and **Exchange In**, the X / Y / R and Z / T readouts in
  two columns, Auto-read and Advanced… beside R, and the **stage positions**: Calibration Position,
  Faraday Cup and Stage Center always shown, your own under them – one line each, two lines kept for them, a
  scroll bar once there are more – then Add Custom Location and Align Rotation using Faraday Cup), and the
  **Beam monitor** in the height left (the scan monitor described below).  The SEM and the stage
  are read by polling all the time (no Read menu items).
  **Exchange Out** (asks first) moves all five axes, one group after the other: T, with Z when that lowers the
  sample; X, Y, R; then Z when it raises the sample.  STOP or an error ends it there.  Off while a schedule runs.  The
  position is set in the Lithography tab, *Stage → Exchange position…*, and is in no list of stage positions.
  **Exchange In** (asks first), for after the exchange: the stage goes to the Faraday cup at Z 27000 µm, T 0° in the same
  careful order (R stays); the SEM goes to the lowest magnification it takes there, and one image is searched for the
  cup.  Found: **Align Rotation** runs, then the scan goes on live with the cup in the middle.  Not found: it ends there
  with a message, R not turned, the scan live.  Only with the HV on and the SEM idle or just imaging – its tool
  tip says what is in the way (a schedule, EDS, a recording, the stage moving, …).
* **Right – the active tab's settings**: SEM scan / capture / image / field of view; EDS acquire /
  map / composition with the **Data Manager** under them; lithography chips and exposure schedule.
* **Bottom – side by side**: **Messages** of every subsystem in one list (the source in its
  colour, warnings orange, errors red) and the **EDS live spectrum**.  A marker pick asked by the
  lithography brings the SEM tab forward (the pick is there).
* **Menus**: *File* (the active tab's file actions, e.g. the EDS's Open / Save; **Shut down easyEBL**,
  Ctrl+Q) · *Hardware* (Configure…, Reconnect ▸, Hardware Debug…) · the active tab's own menus (e.g. the
  Lithography's Schedule, Step, Calibration, View, Stage) · *Panels* (show / hide the side bars, reset
  the layout) · *Help* (About easyEBL).  A tab's keyboard shortcuts (F5, Ctrl+S, …) work only while it
  is shown.
* **Esc stops everything**: every stage axis, a running exposure schedule (and a marker pick), EDS
  acquisitions, a running auto function and the SEM scan.
* The side bars can be moved, floated and resized; the layout is saved in
  `%APPDATA%\easyEBL\mainwindow.ini`.  **Closing the window shuts easyEBL down** (it asks first;
  the hardware is disconnected).
* The status bar has a light for each device – the scan DAQ, the EDS pulse processor, the **SEM**,
  the **Stage** and the picoammeter: connected (green), simulated (blue), needing attention (orange)
  or **not connected** (red, the label reads *… – Reconnect*; the tooltip says why).  A device is only
  ever connected or not connected; clicking a red light reconnects that device.  A device that is not
  connected is also **tried again by itself every 3 s** (the DAQ every 0.5 s, or 5 s while another
  program holds it), and the messages say when it is connected again.
* **Every subsystem is always built**, whatever is connected: what needs a device that is not
  connected is greyed out (e.g. the Column / Stage groups, the EDS Acquire buttons) and comes back by
  itself when the device is connected again.

* **Hardware → Configure…** chooses each device and its address: NI-DAQmx device name or the
  simulator, wiring preset or a DAQConfig JSON, scan orientation (invert / swap X/Y), sample clock,
  buffer latency, video input mode; DP5 (USB), its mock device or none; the microscope's serial port (listed), the
  simulator or none, and the baud rate.  *Apply & reconnect* saves it to
  `%APPDATA%\easyEBL\system.json` and reconnects; *All simulators* fills in the simulators.  A
  change of only the SEM's or the stage's port (or the SEM's baud rate) is applied in place – the
  link moves to the new port; any other change builds the subsystems again.
* **Hardware → Reconnect ▸** DAQ / EDS / SEM / Stage / Picoammeter / All – any time, connected or
  not: the device is closed and opened again **inside the same handle**, nothing else is closed and
  no window is rebuilt; afterwards the subsystem catches up (the SEM re-reads its settings, the stage
  sends its start-up settings and re-reads its positions, the DP5 re-reads its model and channels).
  Refused while it would break something: the DAQ during a stream (a scan, a lithography exposure),
  the EDS during an acquisition, the stage during a move.
* **Hardware → Hardware Debug…** – a live readout (twice a second) of the scan DAQ and the DP5,
  on the hardware and on the simulators alike:
  * every AO channel of the USB-6363 (ao0–ao3: X / Y deflection, aux), with the value set and the
    value measured.  On the board it is measured through the X-series internal `_aoN_vs_aognd` channels;
    the simulator reports what was written;
  * every AI channel of the input mode (ai0–ai31 RSE, ai0–7 / ai16–23 DIFF), mean and RMS, the
    configured ones named (video, …);
  * the **beam blanker** and the **two SEM control lines** (external-scan wires): state and electrical
    level.  You can set both: *Blanked* drives the blanker, *External scan* switches both wires
    together, each with its polarity, and blanks first;
  * the DP5's status fields, its raw 64-byte status and, on *Read diagnostics*, its raw diagnostic
    block (0x03 0x05), as hex dumps.
  * **Oscilloscope / FFT…** (under the AI table, on the selected input): streams one AI channel on
    its own, in a window of its own.
    * You choose the channel, the points (1k–1M), the sample rate (up to 2 MS/s), the input range
      (±0.1 … ±10 V, also the waveform's scale) and the averaging.
    * Above: the waveform of the last *points* samples. Below: the amplitude spectrum (Hann window,
      V RMS per bin, in dB or linear, log or linear frequency), averaged over the last *N* blocks.
    * A status line shows mean, RMS, peak-to-peak and the strongest frequency.
    * **A video input while a scan runs** (SEM live / single / capture, EDS imaging): the scope rides
      along. It watches the scan's own samples of that input and leaves the scan running, with no
      question. The samples come at the scan's rate and the computer downsamples them to the chosen
      rate: means of round(scan rate ÷ rate) samples, which also filters out aliasing. The status line shows
      both rates. The input range is the scan's own; the chosen range only scales the plot. When the
      scan stops, the scope waits for the next one.
    * **Any other input, or the video input with no scan running**: the scope runs its own stream at
      the chosen rate and range. That takes the whole scan DAQ, because the USB-6363 runs one AI task at a
      time. The beam is blanked and parked, and the DAQ is reserved until Stop. *Start* first asks to stop
      SEM imaging and EDS acquisitions if any are running. A running exposure schedule is never
      stopped: Start is refused until it has ended.

  It goes through the HAL like every module, so claims and leases apply: while a scan runs the
  inputs read *busy* and the deflection columns show the live beam position.
* **Release Beam Blanker** (the orange button at the bottom of the side bar's Column group; one line – what it is
  for in its tooltip) unblanks the beam
  and hands the scan back to the SEM, so you can image from the SEM's own computer while easyEBL is idle.
  It is grey while the blanker is released.  Anything in easyEBL that uses the beam engages the blanker
  again and the button lights up for the next release: a live scan or capture, an exposure, an EDS
  acquisition, a static beam move, a scan-source switch or a reconnect.  It is refused, with a message
  in the Messages box, while a scan or a lease is running or another module holds the external scan.
* **Beam monitor** (the left side bar, the height the Column and Stage groups leave): two readouts at
  its top, the live **Beam current** (the picoammeter) and, in orange, **Last measured (when)** – the
  current the Lithography's Measure beam current step (or a Map beam current's centre point) read with
  the beam parked in the cup; kept in `litho.json`, so it is there after a restart.  Then a square
  screen (at least 256 px, larger when there is room; the stream rate, unblanked share and the beam
  position over its top-left corner) and under it, on one line, Resolution, Persistence, Fade and
  Clear.  The screen shows the X/Y deflection as an oscilloscope in XY mode with
  persistence, over the full ±10 V field, in the same image coordinates as the other windows (the
  scan orientation's invert X/Y and swap X/Y are undone).  A bright dot always marks where the beam
  is now (solid: beam on, hollow ring: blanked), following the samples the DAQ has actually generated
  and every static move.  It is fed with exactly the samples written to the DAQ;
  blanked samples are not plotted.  The rate shown is what the DAQ outputs (its generated sample
  count over the last second; 0 when idle), not the host's writes, which run ahead in bursts (the
  buffer pre-fill, block-wise refills).  Resolution (default 256²) and persistence time (∞ = until
  *Clear*) are saved in `system.json`.  The stream hands samples off through a lock-free ring buffer
  (decimated or skipped when full, never waited for); binning and drawing run in their own thread.
* All subsystems share the one backend (one DAQ manager, one DP5, one SEM port, one stage port), so SEM and
  EDS share the DAQ through the HAL lease.
* Only one easyEBL runs per user: starting it again brings the running window to the front (and
  shows what `--open` names).

In VS Code select the `.venv` interpreter (*Python: Select Interpreter*) and pick *easyEBL* or
*easyEBL (simulators)* in *Run and Debug* (F5).

## Quick start (simulator)

```python
from easyebl.core import FieldCalibration
from easyebl.hal import DAQManager, create_backend
from easyebl.imaging import RasterConfig, RasterImager
from easyebl.alignment import MarkerAligner
from easyebl.litho import LithoWriter, ExposureParameters, read_gds

mgr = DAQManager(create_backend("sim")).open()          # or create_backend("nidaqmx", cfg)
cal = FieldCalibration(field_size_um=100.0, v_full_scale=10.0)

# imaging
img = RasterImager(mgr.get_handle("imaging"), cal).acquire(RasterConfig(nx=512, ny=512, width_um=80))

# marker alignment (design → field transform)
aligner = MarkerAligner(RasterImager(mgr.get_handle("align"), cal), window_um=20)
res = aligner.align([(-35, -35), (35, -35), (35, 35), (-35, 35)], model="similarity")

# GDS lithography with per-polygon dose factors, placed with the alignment result
pattern = read_gds("design.gds")
params = ExposureParameters(beam_current_a=250e-12, area_dose_uC_cm2=300, area_step_um=0.02)
report = LithoWriter(mgr.get_handle("litho"), cal).expose(pattern, params, transform=res.transform)
```

Every exposure streams with the SEM on **external scan**. The writer claims the switch on its handle for the
stream (the HAL blanks the beam before switching) and releases it afterwards, also when the stream fails. If
the SEM is on external scan already, the switch is left alone. A Lithography schedule also reserves the DAQ
(an exclusive lease) for each field, so the imaging engine cannot scan over the resist meanwhile.

## SEM imaging (USB-6363)

Open → *SEM imaging*.  The window looks and works like a commercial SEM screen:

* **Run / Freeze** (F5): Freeze finishes the frame; press again to stop at once. **Single** (F6).
* **Speed**: TV · Fast 1–2 · Slow 1–3 · Photo 1–3 (0.5–160 µs per pixel; F3/F4 step faster or slower). A
  speed preset also sets the pre-line, flyback and settling times; they are shown in the status bar, not
  adjustable. **Pixels**: 320×240 to 2560×1920, or *Custom…* – any size up to 16384 × 16384 (presets
  4096², 5000², 8000², 10000²; the dialog shows the frame time and the image memory).  The capture size
  has *Custom…* too, for ultra-high-resolution photos.  Frames are assembled and published on a thread of
  their own, so whole-image work (an 8000 × 8000 frame is 256 MB) never holds up the DAQ output buffer;
  partial frames of a large scan are published less often (copying kept under 10 % of the time).
* **Capture** (F9): photo scan at its own size, speed and integration. Saved automatically as a 16‑bit TIFF (raw volts), a PNG, a PNG with the data bar, and JSON metadata.
* **Record**: a video of the image as displayed (the Image contrast / brightness levels, the data bar
  under it; no crosshair or other overlays), in real time at 5, 10 or 25 frames/s (the button's arrow;
  10 by default): a slow scan shows line by line, a frozen image stands still.  While recording the
  button shows **REC m:ss**; the frames go to a temporary file.  Record again stops and asks where to
  save: **MP4** (H.264, Qt Multimedia – no extra package) or **AVI** (uncompressed 8-bit grey, OpenDML,
  so recordings beyond 1 GB play); cancelling asks whether to discard the recording.
* **Image** group: display **contrast / brightness**, **Auto levels** (Ctrl+A, one-shot or continuous: the
  display stretched to the image), and running **averaging**.
* **Auto C/B** (toolbar) runs the **SEM's own ABC**
  (`ABC ON`).  The SEM needs its own scan for it, so our scan stops first (the engine gives the scan back to
  the SEM); the S-3000 answers `ABC ON` when it has finished – that reply ends the request (at most 240 s) –
  then contrast / brightness are read back, a live scan resumes (else one Single scan is taken) and **Auto
  levels** (the Image group) runs on the first image.  Esc meanwhile: the SEM finishes its ABC, our scan
  stays stopped and Auto levels is skipped.
* **Auto gun align** runs the SEM's AGA the same way (no question first): our scan stops, the SEM has its scan
  until it answers `AGA ON`, then a live scan resumes (no Auto levels).  The column panel's *Auto gun
  alignment* button does the same in the main window.
* **Tool → Analyze vibration pattern…**: the spectrum of the vibration along X (the fast scan) in the latest image, to
  find mains interference or mechanical vibration.  Every line is cut into pieces of ≤ 1 ms; how far each is shifted
  against the neighbouring lines, at its time from the scan's clock, gives the movement in nm up to a few hundred Hz.
  Peaks at multiples of 50 / 60 Hz are named.  It needs sharp detail along X, a high magnification for nm movements, and
  a longer image (slower scan, more lines) for a finer frequency resolution.  Near multiples of the line rate it is blind
  (gray); the window says when mains falls there and which scan speeds show it.  An averaged image is replaced by one new
  frame.  *Save CSV…* keeps the spectrum.  On the simulators, set `EASYEBL_SIM_VIBRATION` (e.g. `60:0.05`, Hz:µm) before
  the start to have something to find.
* **Tool → Stage analysis…**: how accurately the stage moves, measured in the image and not by its encoders – for shifts
  the encoders do not show.  At low magnification (×100) the stage makes programs of X / Y moves about a sample (the
  Faraday cup, the calibration sample, another recorded position, or where it is) and each image is matched to the first
  one.  Tests, each with its check box: no movement (resolution, drift), scale, reversal (backlash, and how long an
  approach has to be), small steps, after stopping (creep, and what releasing the motors does), return to the same
  point after trips up to *Longest trip*, and **strategies**: the same trips with different approach distances and
  directions, X and Y together or one after the other, motors held or released, in random order.  The sample should
  show **one clear feature that does not repeat** (a grid is warned about).  Switch on the beam and focus first.  It asks
  before it starts, with the range the stage will use: long trips go towards the Stage center, Z, T and R stay.  The
  whole program waits meanwhile; *Abort* stops the stage and keeps what was measured.  Afterwards the stage is back at the
  sample and the magnification as before.  Each run has a folder in `Documents\easyEBL\stage analysis`: `summary.txt`,
  `moves.csv` (target, encoder and true position of every stop), `log.jsonl` (everything) and the images.
* **Tool → Stage backlash check…**: the quick test, a few minutes.  With the stage's own moves and the present *X/Y
  approach* the sample is reached from all eight directions, *Distance* (0.5 mm) away, *Rounds* (2) times; each arrival is
  imaged.  It passes when every arrival is within *Target* (2 µm) of their mean in X and in Y, whatever the encoders
  say; a steady drift is taken out and shown.  Not passed: it says whether the error depends on where the move came
  from (the approach is too short) or not (slips).  Logged like the stage analysis, in `Documents\easyEBL\stage check`.
* **Tool → Stage periodic error…**: the error of the stage's X and Y that repeats at every 1 mm turn of the lead screws – what the
  backlash check cannot see, as it always returns to one point.  Two plots show the curve in use for X and for Y over one
  turn (grey: switched off) and where the stage is now.  *Measure…* (about 3 min) steps X, then Y over two turns around
  the sample, 18 images each; the points and the new curve appear as it goes.  **The new curves are used right away**; if the points
  scatter by more than 1.5 µm the old ones stay.  The surface needs detail (dirt, scratches) in focus.  *Clear* forgets
  the curves, *Save…* / *Load…* keep them in a file.  Each run is kept in `Documents\easyEBL\stage periodic error`.
  **Measure again after X or Y was turned by hand with the stage controller off**: the error is then shifted, and easyEBL
  cannot notice it.
* **Correct X/Y** (Stage group, *Advanced…*): the switch that uses the measured periodic error – in every X / Y move and every position
  shown; off at first.  On the S-3000 (2026-12-16) random targets were then reached within 1.2 µm rms, 93 % within 2 µm (off: 5.2 µm).
  It holds for moves that end with the normal X/Y approach.  Switching it shifts the positions by up to 8 µm: align
  the chip again.
  A schedule switches it by its own setting while it runs (*Schedule settings… → Use periodic error correction for XY
  stage*, on by default) and back afterwards.
* **Corrected View** (toolbar): the image turned into the **chip's coordinates** (CCS: the chip's map in
  force – typed or measured by Global Align – and the field rotation, so markers look as in the GDS) or the
  **stage's** (STS: the field rotation of the field size's field calibration turned back, the stage mirror
  as on the stage plot), then cropped to the largest rectangle inside it (enlarged to fill the view).
  The deflection's own scale and shear (the field size's beam calibration) are taken out first, so a
  turned image is not sheared.
  Clicks, picks, the measuring line and the pointer read-out still give the field as scanned.  Greyed out
  without a field size (Microscope window); on by itself – the stage – once one is selected.  With the
  stage and the schedule's chips to choose from, a click opens a menu (each, and *Off*).  While a schedule
  runs it switches to the CCS of the running (or next) Exposure's chip when the run starts or moves to
  another chip; the button stays live, so you can pick another view or *Off* for the rest of the run;
  afterwards the choice from before the run again.  The button reads *Corrected View (Stage)* / *Corrected View (Chip 1)*, the status bar
  *Corrected View: Stage (STS)* / *Chip 1 (CCS)* (or *Raw view (beam)*).
* **Align R** (toolbar; also *Align Rotation using Faraday Cup* in the side bar's Stage group) – **Align Rotation**: with the Faraday cup in
  view, it is found in an image of the full field (the same finder as Measure beam current; not found:
  you click its centre in the image, the progress window steps aside meanwhile) and the stage centres it;
  with a picoammeter the beam parked there reads the reference current.  Then the stage's R turns the
  sample about the **Stage Center** (the Stage group) by the angle between where the cup is and where it was
  recorded (*Faraday Cup*, as seen from the centre), the stage goes to where the cup should now be, finds
  and centres it again, and so on until the turn left would move the cup less than **100 µm** (with the
  stage at the recorded Faraday Cup position the cup is then within 100 µm of the centre of the field of
  view, plus any difference in its distance from the centre), at most 6 turns, or until a turn did not
  at least halve the angle (R's backlash / repeatability); R turns the short way, across 0° too.  With a
  picoammeter a cup found must read at least half the reference current; when it is not where the turn
  should put it, the other R direction is tried – the one that works is kept (`r_direction` in
  `litho.json`).  A difference in the cup's distance from the centre cannot be turned away: it is
  reported.  The image is turned into stage µm as *Center with stage* does (the field size's calibration
  when one is selected, else the stage mirror).  Steps and result in the message log; locked while a
  lithography schedule runs.
* **Auto C/B, Auto gun align, Autofocus, Auto stigmation and Align Rotation wait in a modal window**: the program is blocked
  until they end, the window shows the progress and closes by itself.  Our autofocus / stigmation show a live plot of the
  sharpness against the setting (focus, stigmator X and Y in one plot; FOCUS C as FOCUS F counts) and have
  *Cancel* (also Esc: the start values are set again), Align Rotation too (the stage stops); the SEM's own routines (ABC, AGA) cannot be
  interrupted.
* **Field of view** group: **size** (the swept range, down to 0.1 % of the full field: ×1000), **position** (beam shift) and **rotation**.  The
  inset in the lower-left corner shows the scanned region within the full field.
* **Mouse on the image**:
  - **left drag** – the measuring line: its length is shown on the line and, with Δx, Δy and the
    angle, in the status bar; it is kept in field µm, so it stays on its feature while the scan pans
    or zooms.  A click without a drag clears it.
  - **Shift + left drag** – pans the scanned region (beam shift); the image follows the mouse.
  - **Shift + wheel** – zooms the scanned region (the swept range, ×2 per three notches; Ctrl+± /
    Ctrl+0) – the column magnification is never touched; zooming out stops at the full field of view.
  - **wheel** – digital zoom of the image itself about the cursor, down to single pixels (a 5000 ×
    5000 capture can be inspected pixel by pixel); **middle drag** pans the zoomed image.
  - **right click** – *Center with beam* (beam shift to the clicked point), *Center with stage* (the
    stage moves the clicked point to the image centre – when the Lithography schedule has a field size through the
    beam calibration and stage ↔ beam rotation of the field size at (or closest to) the column's magnification, else through the
    stage mirror of Hardware → Configure… – behind the modal stage dialog; the log says how far it really
    moved: it ends within 1 µm, and does not move when X and Y are both less than 1 µm from their targets).  Both first
    read the magnification, the scan rotation and the stage's X / Y.  They then always move, by the
    clicked share of the field at the magnification just read.  A scan rotation other than the field size's is
    corrected for: +1° turns the field rotation by −1°, *Clear measurement*, *Reset to Full FoV* (the full
    beam field and no digital zoom).
* **Data bar** with the scale bar, the image magnification (the column's magnification is that of the
  full field of view; zooming in multiplies it by full field / scan width) and date. There is also a
  scan-line marker during slow scans.
* **Magnification, focus/WD, stigmation, gun alignment** go to the SEM over RS-232 (the side bar's Column group); the
  field follows the column magnification (see *Field calibration* below).  The data bar shows the SEM's kV and WD, and captures
  store the column and stage readbacks in their metadata.
* **A. F.** (auto focus) and **A. Stig** (SEM toolbar) are easyEBL's own searches
  (`easyebl/imaging/autotune.py`; the SEM's AFC / ASF are not used).  They use small test images
  of the scan field as it is (by default Slow 1 at 256², ≈ 0.35 s; speed and size for each search
  in *Advanced… → Auto focus / stigma*) and a gradient-based sharpness measure.  It is Tenengrad
  (squared Sobel gradients) on a lightly de-noised image, taken in four directions with the
  detector noise's share taken off: the noise is measured in each image.  The harmonic mean of
  the four directions is used, dominated by the most blurred direction, so a line focus scores
  below the round spot.  It is divided by the gross contrast so brightness and contrast cancel.  Each step is
  one `SEMControl` setting confirmed by its readback (≈ 0.5 s on the S-3000) plus one image, and
  background reads are held meanwhile.  The SEM is switched to external scan once for the whole
  run (`ImagingEngine.hold_external_scan()`), not at every test image.
  - **The search**, the same for the focus and the stigmator: from the present setting outwards, to both sides in
    turn with doubling steps – 0, −1, +1, −2, +2, −4, +4, … – until a peak is bracketed: a setting on each side of the
    sharpest clearly less sharp.  A side already clearly worse is left while the other goes on.  Then settings halfway
    between the sharpest and its neighbours, down to the tolerance, and a parabola through the best three.  No
    peak within the limit: it fails.
  - **Focus**: the limit is ± 1 mm of WD.  The first step is 2 focus steps (one blurs the test image by ≈ 2 pixels; ≈ 0.04 mm at
    ×10k), at most 0.1 mm; from ≈ 0.1 mm on (more at a low magnification) the steps are equal, so that they cannot step over the
    focus.  Peak: 1.5 × as sharp as each side.  Tolerance: the depth of focus.  FOCUS F does it as far as it
    reaches (± 1.4 mm at WD 27 and 30 kV, ± 0.45 mm at WD 11); beyond, FOCUS C is moved, by ≈ 0.1 mm of WD per setting, one side after
    the other.
  - **Stigmation**: X, then Y, from 64 counts, at most 512 apart, over the whole range.  Peak: 1.1 × as sharp.
    Tolerance: 16 counts, its step.
  - **Depth of focus**: the largest defocus whose blur 2·α·Δz stays below the larger of the live image's
    pixel and the diffraction-limited probe (0.61 λ / α, λ from the accelerating voltage; α the beam
    convergence, 5 mrad), turned into FOCUS F counts with the focus table (the WD calibration) – e.g.
    ≈ 48 counts for a 640-pixel image of a 100 µm field.  FOCUS F is not refined beyond it.
  - **Falling back to the start values:** a result is kept when a peak was found.  Otherwise the start values are set again, as they are on cancel, on an error, on a
    readback that disagrees, with no clear optimum (no structure), or with a peak at the end of
    the range.
  - **Progress** shows under the buttons, with *Cancel*, and the result goes to Messages.
  - **Hooks for other subsystems:** the backend's `AutoTuner` (`bundle.autotune`, shared with
    the SEM window), `SEMWindow.auto_focus()` / `auto_stigmate()`, and
    the lithography hardware's `auto_focus()` / `auto_stigmate()`.  Each returns an
    `AutoTuneResult`, or a future of one.
  - **Simulators:** the simulated image blurs with the simulated focus and stigmator
    (`microscope/sim_optics.py`).
* **External scan is automatic**: scanning switches the SEM to the DAQ's X/Y, stopping (freeze, single
  frame done, stop) gives the scan back to the SEM.  The status bar shows *EXT SCAN* while it is claimed.
* **Deflection range**: the full field of view is ±`scan_limit_v`; every waveform sample – pre-line
  overshoot, flyback, rotated corners – must stay within ±`ao_limit_v`.  On the 6363 both are ±10 V (DAQmx
  refuses AO samples beyond ±10 V; the DAC itself ends at ±10.1 V), so a scan whose pre-line or rotation
  would leave the range is narrowed to the widest that fits (zoom readout slightly above ×1).
* **Advanced…**: sample rate, buffer/latency, video input range, serpentine scan, pre-line mode, blank
  during pre-line, flyback shape, lag compensation, field calibration, and save options.
* **Field calibration** is global – one value for every magnification: `K`, the field the full
  deflection range sweeps at a hypothetical ×1 (shown also as µm/V).  The field at magnification M is
  `K / M`.  *Advanced… → Calibration* shows `K`, the magnification (from the SEM; entered by hand while
  the SEM does not report one) and the resulting field and µm/V.  To calibrate, draw a measuring line
  across a feature of known size, enter its real length and press *Calibrate*: `K` is scaled by
  real / measured.  `K` and the manual magnification are kept in `%APPDATA%\easyEBL\microscope.json`
  (in memory only with the simulators).  The scan orientation (invert / swap X/Y) is wiring and is set in
  *Hardware → Configure…*.

The engine can also be driven by text commands from Python
(`easyebl.imaging.cli.ImagingShell(engine).run_commands("run; wait frames=5; capture shot frames=2")`).

### How the imaging engine uses the hardware

* **One fixed, fast clock.** The 6363 runs at 2 MS/s with one video channel. Dwell is a whole number of clock
  ticks, and every tick is digitised and averaged into its pixel. Slow scans therefore gain SNR, and changing
  the speed never restarts the hardware.
* **One continuous stream with a small buffer.** The output buffer holds only `latency_s` of data (default 100 ms) and
  is topped up in ⅛ pieces. Speed, size, shift and rotation changes are applied at the next line boundary, so the
  hardware never stops. A change reaches the beam after about the buffer depth, instead of after a task restart plus up to 1 s of queued data.
* **Steady frames.** AI is read every ⅛ buffer, so frames are published within milliseconds of their last line.
  Frame times come from the sample clock and are exact.
* **Own thread, published outputs.** The engine (`easyebl/imaging/engine/`) owns the DAQ handle in a high-priority
  scan thread. Commands from the GUI, the console or scripts are validated in the caller's thread and applied by the scan
  thread. Images are published to a latest-frame slot and events go to bounded queues, so no consumer can stall
  scanning or grow memory.
* **Self-healing.** If the host stalls longer than the buffer, the DAQ underflows. The HAL then blanks and parks the beam, and
  the engine doubles the buffer and restarts on its own (at most 5 times in a row).

**Auxiliary outputs.** The HAL exposes AO2/AO3 as static auxiliary outputs **`aux0`/`aux1`**
(`handle.set_aux_output("aux1", 1.5)`). They are dummy channels on boards without them.

**Static beam and ADC, no stream.** `handle.park(x_v, y_v, blank=False)` holds the beam at a voltage;
`handle.read_ai_mean("video", samples=1000)` reads the video input now (a finite AI-only acquisition,
100 kS/s by default, averaged; `read_ai` returns the samples).  Outputs are untouched; both are refused
while a stream runs.  Point EDS spectra use exactly this: no stream while the DP5 counts.

**Lost USB connection.** If the 6363 is unplugged or switched off, the current call fails with
`DeviceLostError`. Operations then fail at once instead of hanging, and the beam state is reported as *unknown*.
A watchdog probes the device every 0.5 s with a harmless one-sample AI read. When the device answers again, the HAL resets
it, writes the safe state (blanked, parked), selects the SEM's internal scan, and then re-applies external control and
static lines for handles that still hold them. The engine shows **DISCONNECTED**, keeps its mode and settings, and
resumes scanning by itself. A capture in progress fails, and an interrupted single frame is rescanned. The programs also start
without the device and connect when it appears. Simulator tests: `tests/system/test_disconnect_system.py`.

## EDS (Amptek DP5)

Open → *EDS*.  In *Hardware → Configure…* the pulse processor is the DP5 over USB, or the DP5
driver's mock device, which counts a ⁵⁵Fe-like spectrum (Mn Kα/Kβ) independent of the beam
position (the simulator configuration).

**Workflow (Point & ID / mapping):** acquire an electron image (or take the SEM's latest
frame), then click a point or drag a rectangle/ellipse – the spectrum is acquired there,
elements are identified (AutoID, or pick them on the periodic table) and quantified
(standardless ZA, optional oxygen by stoichiometry).  Draw a map area or a line for spectrum
maps and line scans; maps can be shown as window, fitted (deconvolved) or quantitative
(wt %) maps and clustered into phases.  Spectra save as EMSA `.msa`, maps as `.npz`.

**Data Manager** (below the electron image): every point / area spectrum, line scan and map of
the session is an item with a number (and a name if you give it one), kept in memory – a new map
or line scan never replaces an earlier one, and acquiring again at a measured site makes a new
item.  Clicking an item selects it: its outline is drawn thicker on the image with its number in
bold, a map shows its element maps, a line scan its profile.  Clicking a map pixel or a point
of the line profile only *shows* its spectrum; right-click there → **Add to Data Manager** keeps
it as an item.  Right-click an item: **Delete**, **Save**
(EMSA / `.npz`), **Remeasure** (a new item with the same geometry and conditions), **Rename**,
**Properties** (dwell, real/live time, beam energy, magnification, field, region, processor
speed and threshold, timestamp, microscope readbacks).  *Open…* reads spectrum, map and line
files back in (the name, geometry and conditions are stored in the file, so they can be
remeasured).  Unsaved items are marked; closing the window with unsaved items asks to save
(into a folder), discard or cancel.  *Clear all* removes only sites not measured yet.
Element maps are computed **while the map scans** (about once a second, from the pixels
scanned so far; unscanned pixels stay blank) and follow any change of the elements, map type,
binning or oxide mode – during the scan and after it.
**Tools → Energy calibration**: linear offset + slope, editable, or fitted from peaks you mark
in calibration spectra and name on the periodic table (the pairs are kept across spectra).
The DP5 **speed** (1 fastest … 5 best resolution) is a combo box in the Acquire tab, written as
soon as it is chosen; **Tools → Pulse processor** is only for setting raw DP5 parameters by
hand.  The live panel's dead-time bar shows the good range (5–50 %) in green, above it red.

**Sharing the DAQ:** every EDS job takes the HAL's *exclusive lease*: the live SEM image pauses
(state `PAUSED`), the SEM is switched to external scan for the job, and imaging resumes by
itself afterwards; a capture or an exposure is never interrupted (the lease waits).  Two
separate programs cannot drive the same NI device (an OS lock gives a clear "in use" error),
which is why there is one easyEBL program for every subsystem.

**How maps are acquired:** the DP5 has no list mode, so maps are step scans.  Every pixel gets
a slot (settle + dwell + ~15 ms) scheduled ahead on the DAQ sample clock; when the beam reaches
it, the MCA counts for a preset real time (`PRER`, 1 ms resolution) and is read out and cleared
while the beam moves on.  A slot the PC reaches too late is redone at the end.  On the
USB-6363 + DP5 the overhead is ≈ 22 ms per pixel (64×48 at 50 ms dwell ≈ 3.6 min).

**DP5 notes (FW 6.10.02):** a preset real time stops counting and sets "preset done" but leaves
"MCA enabled" set (the HAL disables it before read-and-clear).  If the factory fast threshold
(`THFA` 30) misses pulses (ICR < OCR), raise or lower `THFA` in the pulse-processor dialog; the
live time is clamped to the real time meanwhile.

## Microscope (Hitachi S-3000, RS-232)

Open → *Microscope*; the SEM's port and baud rate and the **Stage port** are set in *Hardware →
Configure…*.

The SEM text protocol and the stage controller each have **their own serial port**: the SEM 9600
8N1 (e.g. COM4), the stage controller 4800 8N1 (e.g. COM7) with framed lines – every command
`*0D001A<letter>--<command>`, answered `*0C010A<the same letter>--<reply>`, the controller's own
lines (motion events, limit / touch lines) `*0D010A<its letter>--<line>`; no `#STAGE ON/OFF`
(see `docs/s3000/stage_controller_link.md`).  The driver (`easyebl/microscope/s3000`) is vendored
from *hitachi_s3000_control_lib*, which was verified on the S-3000. On top of it:

* **`MicroscopeLink`** – one per port, each with its own worker, queue, background poller,
  connection state, Reconnect and failure log; they share one event bus and never wait for each other
  (a stage move does not hold up the SEM).  Each runs one request at a time in priority order:
  settings, then stage moves, then reads, then background polling.  A SEM setting waits at most for
  the transaction already on the wire (replies take 0.25–1 s).  A **SEM read** (`R …`) with no
  reply, or a garbled one, is sent again after 0.3 s (a late reply is set aside, a broken line
  dropped), up to three tries; only then is the SEM link *not connected*.  When a **stage
  answer** does not come, dummy reads of R's position are sent first: the controller sometimes holds
  an answer back, mostly at the end of a move, and sends it with the next line – that is no error.
  A **stage read** still with no answer (someone may be using the stage) is tried again after **10 s**, up to three tries, then the
  stage link is *not connected*; meanwhile the stage's reads pause, the status bar shows *stage not
  answering – trying again (n/3)* and a move is refused (`stage_retry_tries` / `stage_retry_wait_s`
  in `microscope.json`).  A stage answer is matched to its command by the letter; one that comes
  after its command was given up is dropped.  A setting or a move is never resent: after its reply
  times out the link is not connected at once.  A link that is not connected refuses every request
  until **Hardware → Reconnect ▸ SEM / Stage** (or a click on its red light) – any time: the port is
  closed and opened again and everything is read again (a lost reply may or may not have been
  executed: the reads show what the instrument did).
* **`SEMControl`** (column HAL): HV setpoint / on / off, magnification (the 65-step list), working
  distance (computed from the coarse and fine focus and the accelerating voltage through the S-3000's
  focus table, µm resolution; setting a WD, any value in 4–60 mm, sends the table's `FOCUS C` and
  `FOCUS F` for the voltage in force), coarse/fine focus, stigmator, condenser coarse/fine (raw 0–99), SEM display contrast /
  brightness / scan mode / freeze, detector, AFC / ASF / ABC / AGA (AFC / ASF are no longer in the
  GUIs: easyEBL's own auto focus / stigma replace them).  A focus setting is confirmed by one
  readback (written again once if the SEM reports something else, then an error).  A stigmator
  change of more than one step is written once; a one-step change is written twice, because the
  S-3000 misapplies a single one-step write.  Either way it is read back.  On the S-3000 every
  transaction takes ≈ 0.25 s and the readback shows the new value at once (measured 2026-11-25).
  `hold_polling()` pauses the background reads for a sequence of settings.  Readbacks are cached (instant for
  the GUIs), refreshed after each setting and by the background reads so changes
  on the SEM panel are seen.  Repeated settings coalesce: ten wheel steps during one transaction
  become one `MAG` with the final value.
* **`StageControl`** (stage HAL, on the stage's port): X, Y, Z in µm and R, T in degrees.
  **Start-up settings** when it connects (the SEM PC sent them at its own start-up): R endless mode
  (`10I2 0A2827`, `10I3 000000`, `10O2 1`), T's soft limits −0.5° … 60° (the controller's own lower one,
  above 18°, kept T from tilting down), T's speed 4°/s with a 1 s ramp (faster, T stopped part way
  with an overcurrent), and the trackball (X / Y gain and speed factor of the
  *Trackball* slider's step).  **Polling**: X/Y, Z/T and R are read back to back (a read 0.13–0.19 s:
  ≈ 0.5 s per round, measured on the S-3000) – **also while the stage moves**, so the readouts follow
  the motion.  Moves are absolute or relative and wait for the motors' completion events.  **STOP**
  never waits in the queue: S0 is sent at once (after at most the read on the wire), and a move that
  is being sent at that moment is halted too.  Negative coordinates stay disabled until their
  encoding is checked on the instrument.
* **A move**, the same for every move in easyEBL, runs on a thread of its own and sends its requests
  between the polls: **one read** of the commanded axes (X and Y both already within 1 µm
  are not moved, one farther: both are told to move; Z with T the same way, R / T 0.01°; none left: no move), the legs (backlash clearing included; `M0` per axis, `C0`
  per controller), each waiting for the controllers to report **stopped**, then the positions:
  X / Y / Z / T are read until they are **within 1 µm** (T 0.01°) of the target and no longer closing in
  (two readings within 0.2 µm; they may still move after reporting stopped) – up to 30 s, then the move fails; R does not correct: its one reading after stopped must be within 0.01°.  Then `S2`
  (motors free – the worm gears hold the stage) – also when it fails or is stopped.  A second move
  meanwhile is refused (`StageBusy`).  A move that fails asks in the wait dialog: **Retry** (the same targets) or
  **Abort**; only then does the error reach the step or command that moved.  Subsystems that move the stage on their own show the modal
  wait dialog of `easyebl.microscope.movewait` (`run_blocking_move`, `StageMoveDialog`, with STOP).
* **Wiring.** Imaging and EDS use the column through `MicroscopeControl`.  `FieldScale`
  (`microscope/coupling.py`) keeps the DAQ field at `K / magnification` (the global field calibration,
  see the SEM window); zooming keeps the scan's share of the field.  EDS takes the
  SEM's kV as the nominal beam energy, and spectra and images carry the column and stage readbacks.
* The side bar's **Column** group: one setting per line – Acceleration (kV,
  with the HV ON / OFF button), Magnification (the combo box shows and sets it), Focus (WD), then
  Beam Preset…, AGA (Auto Gun Alignment) and **Advanced…**: a floating window (not modal: the panel
  stays usable; clicked again it comes to the front) with Read All, the chamber pressure and vacuum mode, stigmation X / Y, coarse /
  fine focus, contrast / brightness, scan, detector, beam coarse / fine (condenser), Freeze and
  **Scan rotation** – the SEM's raster rotation, whole degrees −180 … 180 (0: off; the SEM takes
  0 … 359: −5° is sent as 355° and 355° read back shows as −5°), read by Read All and not in the
  background like the rest; it turns the external X / Y scan too.
  Release Beam Blanker at its bottom.  The SEM and the stage are read by polling (no Read buttons).  While a
  schedule runs, the locked column says so at the right of the Column title.  The **Stage** group,
  under it:
  - the red **STOP** button (all axes; also *Esc*) and the green **Exchange Out** and **Exchange In**;
  - large readouts for X, Y, R and Z, T in two columns (double-click a value to move that axis to /
    by a value; a value turns orange while its axis moves, red on a limit or fault; R takes
    any value and turns the nearest way: 359° → 1° is +2°, −5° is 355°), with Auto-read and **Advanced…** (the
    X/Y, Z and R approaches and *Correct X/Y*) beside R, then the
    **Trackball** slider: Slow, Medium (the SEM PC's) or Fast (twice the SEM PC's fast: gain 8
    instead of 4), sent to the stage controller at once and at every start;
  - the **stage positions**, one per line: *Calibration Position*, *Faraday Cup* and *Stage
    Center* with *(x, y)*, **Set** (the stage's X, Y now; asks first) and **Goto** (X, Y; Z and the
    focus stay), then your own from **Add Custom Location** (Custom1, Custom2, … at the stage's X, Y)
    one line each with ✎ (rename) and ✕ (delete), Set and Goto – two lines kept for them, also while
    there are none, a scroll bar once there are more (the fixed ones are always shown).  What Set / Add / Rename did goes to the
    Messages.  X, Y only – no Z is kept.  Saved at once in
    `litho.json`; the Lithography plot draws them.  The **Stage Center** (60000, 25000 to start with)
    is where the R axis is under the beam: the Lithography plot draws the sample stage around it.
  - **Align Rotation using Faraday Cup** (beside Add Custom Location): brings the SEM tab forward and runs
    Align Rotation there (SEM imaging, below).

  When a link fails, the raw TX/RX port traffic and the last jobs are written to
  `%APPDATA%\easyEBL\linklogs\link_<time>.log` (the stage's: `link_stage_<time>.log`; a line in
  the messages names the file).

  On the real instrument, HV switching, the automatic routines and moves ask for confirmation.  The
  SEM's own routine left in the window is **Auto Gun Alignment** (`AGA ON`, beside Beam Preset…;
  also in the SEM toolbar).  HV is one button: *HV ON* while off.  The voltage box has no Set button: while HV is on it shows
  the SEM's voltage and Enter (or leaving the box) sets a new one; while HV is off a change is only
  kept, and HV ON switches on at it (at start: **30 kV** unless HV is already on), *HV OFF* while on; the
  emission current (µA) is in the button's tooltip.  Auto focus and stigma are in the SEM imaging window.  The SEM's own scan mode is read back (`R SCAN`: answered by the S-3000
  although its manual does not list it) and shown under Advanced.
* **Beam presets** (*Beam Preset…* in the Column group): any number of
  named settings of beam 1 coarse / fine, stigmator X / Y and contrast / brightness.  *Save current…*
  reads the six values fresh from the SEM; *Recall* (or double-click) sends them, after checking all
  six first.  Names and values can be edited in the table, and rows reordered or deleted.  Presets
  are stored in `microscope.json`.  Only beam 1 is used: the protocol has no command to select
  between the SEM's two beam-current memories.

The serial ports are opened once by the easyEBL backend and shared by the SEM, EDS and microscope
windows.

## Lithography

*Open → Lithography* is the e-beam lithography module.  Its window plots the **stage
coordinates (SCS, µm)**, drawn the same way round as the SEM image (*View → Show as the SEM
image*).  It shows:

- every chip: its CCS origin and x / y axes (nominal, or as measured by a Global Align);
- every field of every Exposure: its field of view (dashed), its pattern where the chip map puts
  it, and the selected step's fields drawn thicker (in the same colours); the whole GDS – every layer, also shapes in no
  field such as markers placed in the top cell itself – is drawn gray underneath, so what the
  Exposure does not write stays gray;
- with the toolbar's drawing modes: the patterns **coloured by field** (10 colours picked to look as
  different as possible; each field, in the run order, gets the one most different from its
  neighbours' – the fields around it, diagonals too, the nearest counting most – so touching fields never
  share a colour; the same colour in the written fills and in Simulate write) or **by dose factor** (the
  viridis colour map from the lowest to the highest factor, its **colour bar** with labelled ticks on
  the plot's right edge; dose 0 gray) and the **shots** themselves (*Show dots*: filled circles 10 nm across,
  shown by themselves while the plot is zoomed in to 10 × 10 µm or less and hidden above; the points
  of the compiled job – the dwell at the reference beam current in force for the Exposure (100 pA if
  none), each shape at its whole-sample step on the same grid – that get beam time, so zero-dose
  shapes are left out; worked out for the region shown only, each time it changes (only the shapes
  there, a large pad only its points in view – nothing of the whole GDS is compiled or kept, so a
  GDS of billions of shots costs no memory; a few tens of ms per redraw); above 400 000 in view every
  n-th is drawn);
- **Simulate write** (toolbar): a dummy write on the plot, shape by shape, in the order the run
  writes – the Exposure steps in turn, each step's fields in the planned writing order (the Global
  Align field first), and in a field its shapes in the Exposure's writing order.  Each shape takes its own
  writing time (an area: area × dose ÷ beam current, a line: length × line dose ÷ current, a dot:
  its dwell – × its dose factor; dose-0 shapes are skipped), sped up by the button's arrow menu (1×,
  10×, 100× (default), 1000× the writing time).  When it starts the plot is zoomed to the pattern
  and frozen: the shapes to be written are taken off (the gray GDS, markers, fields and stage
  positions stay), the plot is drawn once into a frame buffer over it – which takes the mouse, so
  no panning or zooming – and the shapes are added back into that buffer as they are written, in
  the plot's colour mode (areas outlined and filled, lines and dots drawn), at about 60 frames per
  second; each frame paints only the new shapes and updates only where they are (well under a
  millisecond on a GDS of 77 000 shapes).  The shape being written is outlined red; the status bar
  shows the step, field k / n, shape j / m and the writing time so far.  No shots are compiled, so a
  large GDS plays at once; stage moves, jumps and settling are not shown, nor the live stage.
  Pressing the button again stops it at once; what is painted stays until the plot is clicked,
  scrolled, resized or changed, then the plot is back (a resize while it plays: drawn again).
  Nothing goes to the DAQ or the stage, and it is off (and stopped) during a run;
- the **sample stage**: the mount as a thin grey circle, centred where it is under the beam – stage
  (60 mm, 25 mm).  A click on *Show Stage* (toolbar; pressed while a stage is shown) opens its menu:
  *No stage*, the configured stages, *Sample stages…*; *Stage → Sample stages…* also configures the
  list (name, diameter; all round) – at first 15mm Hitachi mount (shown), 40mm Hitachi mount, 150mm
  Wafer mount.  Kept in litho.json.
  Display only: no effect on exposure, and not part of *Zoom to all*;
- the alignment markers (Global: magenta, Local: cyan);
- the named stage positions, and the stage with its current field of view: the full deflection
  field (green) and, when the SEM imaging window scans a reduced or shifted area, that area (red).

**Reading a large GDS.** A GDS file is read once and held **packed**: each cell's shapes as a few
large arrays (every vertex in one, one dose / layer / datatype per shape), not one object per shape;
references (arrays too) are flattened as one transform of those arrays, and the gdstk library is let
go once read.  The planner, the writer (order, fill, shots) and the plot all work on the arrays.  A
fractured file of 4.8 million polygons (296 MB) reads in about 5 s into about 0.4 GB (it took over
5.5 GB and was still not done).  A file of 20 MB or more is read in the background when the schedule
is set or edited: the window stays live ("Reading …" in the status bar) and the plan follows.

A field (or the gray whole GDS) of more than 2 million outline points is drawn at a **level of
detail**: zoomed out, the outline of a 512 × 512 coverage grid of its shapes (Color by dose: one per
dose level); zoomed in to at most 1.5 million points in view, the shapes in view themselves – drawn
again 150 ms after a pan / zoom changes which.  The gray whole GDS is left out when it is just the
fields again (the top cell only places them, every layer written).  The fill works through 250 000
polygons at a time, and Simulate write paints at most 20 000 shapes per path.  On that 4.8 million
polygon file the window reads, plans and draws it in about 12 s at about 1 GB more than an empty
window (Simulate write: about 1.2 GB more again).

**Drawing a large GDS.** The GDS is read once and kept in memory; panning and zooming never read it
again.  The static drawing – the gray GDS outlines, the patterns (plain, by field, by dose, the
selected step's) and the written fills – is not painted by Qt on every repaint: a **frame buffer**
draws it into one image of the view with numpy, its work split over threads (Qt's own painting
from Python runs on one core).  Only the parts in view are drawn (the outlines are kept sorted by
place in chunks), each segment clipped to the view and drawn about one point per pixel, the fills by
a scan-line fill with a pixel as the step.  While the plot pans or zooms, the last image is moved /
scaled at once and the sharp one replaces it as soon as it is drawn, in the background; other
repaints (the stage, the field of view, a hover) only copy the image.  On a GDS of 77 000 shapes
(620 000 outline segments) an image takes about 40 ms for the whole pattern and a few ms zoomed in,
and a pan / zoom step about 20 ms (it was about 0.3 s).  Lines are 1 px wide (the selected step's
3 px) and not antialiased, as before; a shape smaller than a pixel is a pixel.

**Zoom to pattern** (toolbar) fits the plot to what is written – every field's shapes with a dose –
and the alignment markers; the gray GDS around them (dose 0, outside the fields) and the stage
positions are left out (nothing written and no marker: Zoom to all).

**Move stage…** (right click on the plot, the toolbar, or the *Stage* menu) moves in X / Y only: Z and the
focus stay.  Choose *To the clicked position* (the default after a right click), *To* typed coordinates, *By* a typed
distance (the default otherwise), *To a marker of the chip* (Global / Local), or *To a stage position*.
*To* and *By* take **chip coordinates** (the axes of the chip's GDS, with its alignment when it has one) or
**stage coordinates** (on the S-3000 the stage's X runs against the chip's).  *To* starts at the present position.
*By* in chip coordinates follows the directions on the plot and works without a chip too.

The status bar is one line: the chip and field size of the step selected in the schedule (⚠ when
its field size or calibrations need attention), its fields and the polygons / lines / dots they
write (dose > 0, array copies included), and its beam time (≈, from the plan: no stage moves,
alignment or settling).  Hovering the chip shows the details: its alignment, the field size's
magnification and Z, the WD now, the beam and field calibrations, the last field's map, the field
and the stage position.  While a run writes a field of that chip the right side shows the shapes
exposed / total, the chip's progress bar and the time left (the beam time left, scaled by how long
the chip's fields have taken so far); a message that needs you (an error, focus by hand) takes its
place until the run goes on.  Simulate write shows its own progress there.

While a run calculates – reading the GDS (*Reading phc_PEC.gds*), preparing a field (*Preparing field
F3 (12/40)*) or compiling it (*Compiling field F3 (12/40): 1.2 M shapes*: its writing order, filling
the areas, compiling the samples, as a percentage) – a progress dialog says so once it has taken
more than half a second, and closes by itself; its *Abort run* stops the run, a compile partway.
The beam calibration's grid fit shows its progress in the Beam calibration window.

### Field sizes and focus (WD2)

The stage Z is not accurate enough, and there is no height sensor, to focus with Z, and the WD
(from the focus) is nominal.  So the stage Z stays at the field size's **Z_cal** on every chip and
the **focus** does the rest:

1. **Field size** (*Calibration → Field sizes…*: name, magnification, nominal WD and **scan rotation**
   – whole degrees, −180 … 359, 0: off, set with the magnification when a Field setting runs; it turns the beam's
   scan, so it can bring the field calibration's rotation (stage ↔ beam) near zero; to start with
   100 µm ×1200 WD 7 mm, 250 µm ×500 WD 11 mm, 500 µm ×250 WD 24 mm).  There is no field size
   "selected" anywhere: outside a schedule the magnification is just the magnification.  Each
   **Field setting** of a schedule has one (chosen in its row of the schedule tree; 500 µm for a new
   one); **the run sets it** at each Field setting: the magnification, and the stage Z to
   **Z_cal = 1000 × the nominal WD** (µm; X / Y stay; not limited by
   *largest Z move*).  The WD is kept when it is within **2 mm** of the nominal WD, else set to the
   nominal.  Then the Beam calibration step, when it measures, takes the stage to the **calibration
   sample**, where it **focuses and stigmates by itself** and asks you to do it by hand when that fails
   (*Continue* / *Abort*; do not move Z).
   It starts at the **WD last used on the calibration sample**: easyEBL notes the WD (as polled, with the
   stage Z) all the time while the stage is within 3 mm of its position, and after each focus there
   in a run; a different stage Z is allowed for.
   When the magnification or Z will change, *Run* asks first.  A run from an
   Exposure sets the column the same way (no focus prompt) before it skips its Field setting's steps.
   The **magnification is read from the SEM and set back** when it is not the field size's: before every
   step and field, before and after markers are marked (changed meanwhile: the markers are asked for
   again), and right before the beam writes.  The run's log warns about each change.  One the SEM does not
   take is an error, and a beam or field calibration during which it changed is refused.
   An Exposure that finds the stage off Z_cal (Z moved since) moves it back to Z_cal (X / Y stay) and
   goes on; an information box says so (it does not stop the run).
2. **Z_cal** needs no recording: it comes from the Field setting's field size.  Stage positions are
   X, Y only; *Goto* (the Stage group) moves X, Y, and the lithography's own moves to a position
   (calibration sample, field calibration, Faraday cup) go to its X, Y at Z_cal.
3. **The chip's focus** (WD2): go to the chip, focus on the corner / first alignment mark with the
   stage at Z_cal, and record it in the chip's **Focus** group (select the chip in the schedule
   tree): **Single height** – one WD for the chip (*Set* takes the WD in focus now; a new chip has
   none, shown as 0.0000 mm, and the schedule does not run until it is set) – or **Height map** – WDs at ≥ 3 points for a plane (a
   least-squares plane in chip coordinates; each field's WD from it at its centre).  There is no
   "keep the focus" mode.  Recording it with the stage at another Z than the field size's is warned
   about (the one Z check); it is recorded anyway.

**Calibrations per field size.**  *Field sizes…* also shows each field size's calibrations at its
magnification: the field calibration's **rotation** (mrad, stage ↔ beam) and the beam calibration's
**sx, sy, shear** (mrad).  Each is **NaN** until measured (below, or by a schedule's Beam
calibration and Field calibration steps) or typed there; typed or edited values are stored marked *typed*, and NaN removes one (the
beam's three go together).  The **Beam distortion** column shows the largest third-order beam
distortion over the field (each term in its tooltip; measured only, not typed), and *Beam
distortion…* the selected field size's terms with the maps of the beam position error and the fit
residual.  **Field cal from** says whether the rotation was *Measured* (when) or only *Typed*: an error in it puts a
field away from the Global Align markers off by 1 µm per mm and mrad.  Renaming a field size keeps its calibrations.

The buttons work on the selected field size; the dialog stays open and blocks nothing:
- **Field calibration setting…**: how its field calibration is measured (stage position, stage shifts, images, focusing …; see
  *Field calibration* below), kept with the field size for every schedule that measures it.  *Save and measure* also measures
  it now, at the field size's nominal WD.  **Field calibration result…** shows the stored one: rotation, scale, shear, the fit and each image's shift.
- **Beam calibration setting…**: how its beam calibration is measured (image, its width – less than the field when the sample is
  smaller –, grid pitch, the largest residual, scan
  speed, focusing …).  Kept with the field size, not in the schedule: every schedule that measures uses it.  *Save and
  measure* also measures it now, as the Beam calibration step does, but at the field size's nominal WD (there are no
  chips); the stage ends at the Faraday cup.

Measuring stores the table first; while it runs nothing can be edited.

Selecting a field size
(its magnification, WD and Z) needs no calibration, but **an Exposure needs both**: without a field
calibration, or a beam calibration (stored, or measured by an earlier Beam calibration step), the
plan shows an error and the step fails before anything is written.

The stage plot's green **FoV** (and the red imaging outline) is solid with the field calibration of
the magnification the column is at; otherwise it is dashed, labelled *FoV (inferred)*, and turned by
the field calibration of the closest magnification (the stage axes when there is none).

During a run the stage moves in X and Y only; after it reaches a field centre the focus is set to
the chip's WD there (WD2, or the plane).  A Z move larger than *largest Z move* (*Schedule settings…* next to *Clear Measured Current*,
default 2 mm) or a Z below 0 fails before the stage moves.

### Coordinates

| frame | meaning |
|---|---|
| GDS | an Exposure's GDS file, top-level cell coordinates (µm) |
| CCS | chip coordinates: GDS + the Exposure's offset (no rotation), axes as in the SEM image |
| FCS | field coordinates: CCS − the field centre |
| SCS | stage coordinates (encoder read-back) |
| BCS | true µm of the nominal beam position along the scan axes, from the field centre |
| XCS | scanner coordinates: deflection volts ÷ (V/µm) of the global field calibration (field = K / mag) |

| step | map | from |
|---|---|---|
| CCS → SCS | `scs = G(ccs) = A_g·ccs + t_g` | nominal: `A_g = M` (stage mirror), `t_g` = chip origin; Global Align: 2 markers rotation + scale + shift, 3–4 affine; kept for every later Exposure on the chip |
| field target | `s_f = G(c_f)`; `ŝ` = its read-back | |
| FCS → BCS | `bcs = B·(A_g·fcs + G(c_f) − ŝ + δ_f)` | `B`: the field calibration's rotation (with `M`); `δ_f`: the field's Local marker (SCS) |
| BCS → XCS | `xcs = L⁻¹·D⁻¹(bcs)`, the inverse of `bcs = D(L·xcs)`, `D(q) = q + C(q)` (`D⁻¹` by 4 fixed-point steps) | beam calibration: `L` = X / Y scale and shear, `C` all third-order terms (radial, spiral, two 2-fold, 4-fold) and the second order `Q` (`D(q) = q + Q(q) + C(q)`) |
| XCS → volts | `V = xcs · 2V_fs / field` | the global field calibration (SEM window) |

Marker picking runs the chain backwards with the same maps (the clicked XCS → BCS → SCS), so
within a field `L` and `B` cancel between measuring and writing.  Without alignment the
pattern is written with the beam calibration's scale / shear / distortion and the field
calibration's rotation; with alignment the scale, shear, rotation and shift come from the
alignment, the distortion from the beam calibration, and the field calibration places the
later fields.

The stage mirror is a hardware setting: *Hardware → Configure… → Devices → Microscope*
(S-3000: mirror X on, Y off).

### Calibrations

Every **Field setting** has four steps, each shown as a group when the Field setting is
selected: **Beam setting** (a beam preset; its check box off: the beam
kept as it is), **Beam calibration**, **Field calibration** and **Beam current**, each with a menu that says whether it
is measured or a stored / typed one is used.  Its field size is set first (the
magnification and Z).  *Calibration → Run the selected Field setting's steps only* (Ctrl+K) runs
just these.  A new Field setting forgets the beam current in force (its own measurement gives the
new one).

* **Beam calibration** – one menu:
  - **Off (identity)**: the nominal beam (scale 1, no shear, no distortion) for the Field setting's
    Exposures; nothing is done at the sample and nothing stored is used.
  - **Use stored**: the calibration stored for the field size; nothing is done at the sample.  None
    stored: the run does not start (the step's line and editor say so).
  - **Measure** (default): below.  A failure – no grid found, a fit refused for its residual and
    discarded – asks: *Retry*, **Use Off (identity) and continue** (this run only), or *Abort the run*.

  How it measures is the field size's *Beam calibration setting* (*Calibration → Field sizes…*); only
  **Use autofocus and auto stigmation** is the schedule's own, and overrides the field size's.  Measure: the stage goes to the calibration sample (its X, Y, Z_cal); the focus stays.  The column
  zooms to ×10k (*Focus at*) and focuses: auto focus within ± 1 mm of WD, auto stigmation over the whole range,
  the focus again within ± 0.3 mm – the last two repeated while the stigmator still moves (by more than 32 counts) and the
  image gets sharper, at most 6 times.  When that fails, or with **Use autofocus and auto stigmation** off, by hand: the
  SEM window scans live, and a prompt waits – it does not block the other windows: focus and
  stigmate, then *Continue* (or *Abort*).  The WD read back (WD0) is where
  the grid is in focus at Z_cal; the stage Z must not change.  A Z nudged by accident is moved
  back (an information box says so): off before the prompt – to Z_cal first; moved while you
  focused – back where it was and the prompt again (that focus was at the wrong height); Z moving
  at 3 prompts in a row fails the step (the stage drifting?).
  **At the chips' WD**: when the schedule's chips (its enabled Exposures) have heights, the beam
  is calibrated in focus at their WD `T` (the mean of each chip's WD2 / WD2x, averaged over the
  chips).  The stage cannot reach it at Z_cal, so it is found in turns: the focus set to
  `T` and Z moved to Z' = Z_cal + (T − WD0) (1 mm of WD = 1000 µm of Z), focused again
  (WD'), then Z'' = Z' + (T − WD'), … until the focus found is within the tolerance of `T` – a
  quarter of the depth of focus, at least 4 fine-focus steps.  After *focus tries at the chips' WD*
  (default 6) without that you are asked to focus by hand, and it goes on from there.
  **Use autofocus and auto stigmation** (on by default): these later focuses are made by auto focus
  within ± 0.3 mm of WD.  When its best sharpness is more than 10 % below that of the first focus, auto stigmation
  and the focus again follow (after a focus by hand, the next auto focus is the one compared with).  When one finds no peak, you are asked to focus by hand, with the reason, and the
  next one is automatic again.  *Focus by hand* in their window does the same.  Off: every focus by hand.  A WD0 already within the tolerance needs no Z move;
  no chip height: the calibration stays at WD0 and Z_cal.  After the image the stage goes back to
  Z_cal and the focus stays at `T`.  Back at the step's magnification one image of the calibration grid (1 µm
  square) is taken over the whole field at ≤ 0.1 µm pixels (5000 × 5000 for 500 µm), at the step's
  *scan speed* (Fast 1 / 2, Slow 1 / 2 / 3; default Fast 2 – the editor shows about how long the
  image takes: ≈ 1 min for 5000 × 5000 at Fast 2, ≈ 2 min at Slow 1, ≈ 8 min at Slow 3).  The grid's
  two lattice frequencies are demodulated and their phases fitted for the X / Y scale, shear and
  **every third-order distortion term**, on equal footing: with `z = x + iy`,
  `C(z) = c₁·z·∣z∣² + c₂·z̄·∣z∣² + c₃·z³ + c₄·z̄³` (8 numbers) – `Re c₁` radial (pincushion /
  barrel), `Im c₁` **spiral** (a rotation growing with r²), `c₂`, `c₃` 2-fold, `c₄` 4-fold (the
  grid's rotation and shift are fitted and dropped) – and the **second order** along the scan axes
  (`Δx = e₁x² + e₂xy + e₃y²`, `Δy = f₁x² + f₂xy + f₃y²`: an even error a symmetric deflection would
  not have, e.g. amplifier non-linearity).  The first **20 µm from the image's left edge** (*Skip the
  left edge*) are left out of the fit and of everything reported: every line starts there right after
  the flyback, while the deflection is still settling.  A window shows the image, the numbers (each
  third-order term as its displacement at the field corner, each second-order term at the edge), and
  two maps: the **beam position error** over
  the field and the **fit residual** (measured − fitted at the fit's points: a pattern there is
  distortion the model does not hold);
  *Accept* keeps it, saved in `litho.json`, for the **field size** (used at any WD on the chips);
  *Accept* (or *Use anyway*) and *Discard* close the window.
  Every accepted one is stored with its field size (the last one per field size and
  magnification); *Use stored* takes it – the step's line and editor show which one (its date and
  numbers).  One stored without a field size (an older file)
  is not used; one saved before the other third-order terms has its pincushion `k` as the radial
  term.  The writing direction inverts the distortion by fixed-point iteration (4 steps: far below
  a nanometre).
* **Beam current** – one menu; the **typed value** (100 pA by default) is always shown: the
  current with *Use typed value*, else the reference the Exposures are planned with until measured
  ("(ref.)" in the list) and the fallback when the measurement fails.  The current of an Exposure is
  its Field setting's.
  - **Use typed value**: the typed current.
  - **Measure at centre** (default): measured in the Faraday cup (below).  A failure asks: *Retry*,
    **Use the typed value (… pA) and continue** (offered when one is typed), or *Abort the run*.
  - **Measure beam current map**: measured at the centre, then mapped across the field (below), the map
    saved for the field size.  A map point that fails asks: *Retry* (that point only), **Use the centre current without a map and
    continue**, or *Abort the run*.
  - **Use saved map and measure at centre**: measured at the centre; the map saved for the field size,
    scaled so that it equals the measured current where the cup was found,
    corrects the dwell (not mapped again).  None saved: the run does not start.

  The magnification is first set back to the field size's when it differs; the image the
  Faraday cup is found in covers the **full field** of
  the field size by default (*image width* at its lowest: "full field"); a width can be typed.  The
  cup is found **wherever it is in the image, whatever else is in view**: the darkest round feature
  (dark blobs at several levels, scored by their contrast against their surroundings, roundness and
  compactness – lines, squares, edges and specks lose; at least ≈ 5 px across).  When the cup
  is **not found automatically**, the SEM window asks you to **click the centre of its hole** (as
  for a marker; Esc cancels the run), and the beam is parked there for the reading.
  - **The map** (*Measure beam current map*): for large fields, where the current is not
    uniform across the field.  After the reading at the centre the stage moves the cup to an nx × ny
    grid of the field (default 4 × 4; *Extent*: the outer points' spacing, 80 % of the field), through
    the field calibration's stage → beam map; at each a full-field image (*Image* px) finds the cup
    (not found: **you click its centre**, as above) and the current is read there.  The log lists the
    grid (rows top to bottom, against the centre); the list shows the spread (`200 pA, map −5.0…+2.1 %`).
    The following Exposures' dwell is **corrected point by point after compiling**: the whole samples
    from the dose, dose factor, nominal step and the centre current (the step scaled, at least 5
    samples) become `max(1, round(n · I_centre / I(x, y)))` – whole samples, no fraction, the point step
    and positions unchanged, fewer than 5 samples accepted.  Between the points the map is linear,
    outside them the nearest point's.  A new Field setting drops the map; a run from an Exposure uses
    the one measured last.  **The map is
    saved per field size** (litho.json: the points and the current there in % against the centre,
    with the reference current, the field and the date); *Calibration → Field sizes…* shows its
    spread in the *Beam current map* column, and **Beam current map…** plots it (the field coloured by
    the interpolated current against the centre, the measured points with their %; *Forget this map*
    drops it).
  - While the current is read – at the centre and at every map point – the cup's centre found is
    marked on the SEM image (a yellow ring).
* **Field calibration** (stage ↔ beam rotation) – one menu:
  - **Off (no rotation)**: the beam's axes along the stage's (only the stage's mirror setting), for this run only.
  - **Use stored**: the one stored for the field size.  None stored: the run does not start.  Schedules saved before this
    step existed use it.
  - **Measure** (default for a new Field setting): below.  A failure asks: *Retry*, **Use the stored field calibration and
    continue** (when there is one), or *Abort the run*.

  How it is measured is the field size's *Field calibration setting…* (*Calibration → Field sizes…*), but for **Use autofocus
  and auto stigmation**, which is the schedule's own.  *Save and measure* there does the same outside a schedule.
  Measure: the stage goes to the chosen position with a structured feature.  Scale and shear depend on the WD, so it is
  **focused as the beam calibration is** (above): zoomed in (*Focus at*), then Z moved until the focus is at the chips' WD – from
  *Save and measure* at the field size's nominal WD.  easyEBL remembers where each position was in focus last and starts there.
  At the **Faraday cup** a full-field image finds the hole first (you click it when that fails).  If the zoomed-in view would
  show any of it, the stage moves so that the view is on the rim, and another image checks that.  If the view is still not clear, you focus
  by hand.  The calibration images are then taken with the hole at the field's center.  Afterwards Z goes back to
  Z_cal and the focus stays at that WD.  The log warns when the beam calibration the images go through, or a stored field
  calibration, was measured more than 0.1 mm of WD away.  The images: a reference image, then one at each of a 3 × 3 grid (or 5-point
  cross) of stage shifts of ±30 % of the field; the images are de-noised (Gaussian, 2.5 px) and
  flattened (a wide blur subtracted), matched by partially whitened phase correlation (sub-pixel;
  quality: the peak-to-sidelobe ratio), and an image far off the others is left out of the fit;
  the shifts, converted to BCS through the beam calibration, give `B`.  Only its **stage ↔ beam
  rotation** is used; its scale (stage encoder against the grid) is a check.  A window shows the
  progress and the result; *Accept* keeps it – **one per field size, across sessions** (in
  `litho.json`); *Discard* keeps the one before, and a schedule's run stops.  Each
  image is matched for every mirroring, so a wrong mirror setting shows as a mismatch, pointing to
  the hardware setting.  Without one for the field size an Exposure does not run.

A fit that is refused (rms over the limit, weak matches, …) is shown with **Use anyway** next to
*Discard*: an override – the refused calibration is used (logged as such); *Discard* fails the
step.  When nothing could be fitted at all (no grid found) there is nothing to use.

**Beam delay** (*Calibration → Beam delay…*): how much later than the blanker the beam follows X / Y, and
how late the detector is, measured on the calibration grid (under the beam, in focus; the stage stays).
It belongs to the SEM's scan speed setting, not to the magnification, so there is one calibration for all
field sizes, and *Measure* sets the SEM to Slow scan 2, as a run does.  First the beam is held still while
the blanker switches on and off: the detector's own delay.  Then lines are scanned forwards and straight
back over the same place at 4, 10 and 20 nm/µs, along X and along Y: the delay shifts the two traces apart
by 2 · speed · delay.  The detector's response is taken out, so what is left is the deflection against the
blanker.  A shift that is not proportional to the speed, X and Y more than 1 µs apart, or a detector signal
at the input's limit is warned about.  The value is found within ± 0.45 of the grid's pitch (about 56 µs on
a 1 µm grid).  *Save* keeps it in `litho.json`.  It does not see a slow settling after long jumps.

*Schedule settings…* say what uses it, each **Off**, **Calibrated** (the default) or a **Typed value** (µs):

- **Beam delay in exposures**: the blanker is sent later than X / Y by the beam delay (the mean of X and
  Y), rounded to whole samples (2.54 µs: 5 samples at 2 MS/s).  Without it every line starts too heavy and
  ends short.  The blanked hold at the end of a line is at least as long as the delay.  Every line also gets
  a blanked **run-in** (3 × the delay, along its first step at the same speed) and **run-out** (1 × the
  delay), so the beam is at speed at the first point and still at the last one.  The run-in is taken out of
  the settle time before the line (which only grows if it is shorter than that) and the run-out out of the
  hold after it.  Both end at the edge of the deflection range: a line that starts right at the edge has no
  run-in.  Dots and step-and-blank exposures have none; corners inside an outline are not corrected.
- **Lag in images**: the run's images (markers, beam calibration, Faraday cup) are corrected for beam +
  detector delay, which otherwise shifts them along the scan by delay / pixel dwell.  The SEM window's own
  *Lag compensation* is set back after the run.

*Calibrated* without a calibration corrects nothing; the run's log and the settings say so.

### Stage

- X and Y always end travelling in + by at least the *X/Y approach* distance (default 50 µm;
  the Stage group, *Advanced…*), to clear the backlash.  A move of both always goes first to
  (X − approach, Y − approach), then both to the target together: the axes pull on each other a little, so
  the last step is the same every time.  After a move the motors are released; **while a field is exposed they stay on**, from the
  move to the field's centre (alignment, waiting for you and *Retry* included) until it is written, skipped
  or aborted: a released stage can slide after its position was read.  R likewise ends turning + by at least the
  *R approach* (default 1°), at any angle.  **Z ends going −, the sample travelling up**, by at least the *Z approach*
  (default 50 µm): a move down, or up by less, first goes that much below the target, never above it towards the
  lens.  R turns endlessly: at
  connect easyEBL puts the controller in the endless mode its manual describes, where it keeps R within 0 … 360° itself.
  R moved *to* any value, modulo 360°, turns the nearest way there (359° → 1° is +2°), never more than half a
  turn (plus the approach); *by* turns exactly that much, whole turns too.  Every move then waits until each moved axis
  reads within 1 µm of its setpoint (R / T 0.01°); the lithography checks that same last reading
  against its *stage tolerance* (default 1 µm, per axis) – no second read – and the field
  calibration fits the stage shifts the moves really ended at.
- Every stage move of the lithography (schedule, calibrations, *Go to*) shows the modal *Stage
  moving* dialog (live positions, STOP); a move already in progress is waited for first, and
  Abort stops the stage.
- During a run, each move is checked against the freshly read position: a step fails when the
  stage is farther than the *position tolerance* (Stage settings…, default 0.5 µm).

### Tabs

* The stage positions are edited in the microscope's **Stage** tab (see *Microscope*); the plot
  draws them and follows every change.  Saved in `%APPDATA%\easyEBL\litho.json`
  (`EASYEBL_LITHO_SETTINGS` overrides) with the field sizes and the calibrations.
* **The schedule tree** (the side panel; there is no Chips tab):

  ```
  Field setting [500 µm ▾]        100 pA (ref.)
    Chip 1                        WD 24.000 mm
      1. Exposure …               300 µC/cm² · 12 µs · 20 nm
      2. Exposure …
    Chip 2
      3. Exposure …
  Field setting [100 µm ▾]
    …
  ```

  *Add* ▾: **Field setting** (with its four steps), **Chip** (in the selected Field setting, its
  origin at the stage, in focus at the field size's nominal WD) and **Exposure** (on the selected
  chip).  *Dup*, *Del* (a Field setting or a chip with its contents, asked first; never the last
  Field setting), ▲ / ▼ (a chip or an Exposure at the edge moves on to the neighbouring Field setting
  / chip).  Chip names are unique in the schedule.  Selecting a row shows its settings below:
* **Chip**: **Placement** – name, origin (the nominal stage position of the CCS origin; *= Stage*),
  **Rotation** (mrad), **Scale** and **Shear** (mrad) – the chip's map on the stage beyond the stage
  axes, typed for a first alignment by eye: the plot, the field targets and the marker predictions
  follow at once (saved with the schedule); after a Global Align they show the measured map in green,
  and editing one (confirmed) replaces it, starting from the measured values –, the alignment
  (*Reset*), then *Add*, *Delete* and *Move pattern…* (a reference point – the origin, the first field
  centre, the pattern centre, *Selected marker* (any Global or Local marker of the chip, from a
  dropdown) or *Select on screen* – to the stage, a click or a typed position; *Select on screen*
  closes the dialog for a click on the stage plot that snaps to the nearest corner or centre of the
  chip's polygons, as marker picking does (Shift-click: the point itself; Esc: back), then opens it
  again with that point).  **Focus** – *Single height* (*Focus (WD)* and *Set*) or *Height map* (the
  X / Y / WD table; *Record here* at Z_cal – the selected point's WD again when the stage is at it,
  else a new point –, *Click & Select* (a click on the plot adds a point there at the WD in focus
  now; a field centre snaps), *Go to* a point – Z_cal and its WD – and *Delete*); the WD range over
  the chip's fields.
* **Field setting**: its four steps' groups (see *Calibrations*).
* **Exposure**: a whole GDS file on its chip (top cell, layers, offset of the GDS origin in CCS); choosing the
    file – also the same one again – reads it from disk, and **⟳** next to it reloads it after it changed.
    Each top-level cell (the references placed by the top cell, array elements included) is one
    field.  **Field placement** says where it lies on the cell: *Cell center, all layers (BEAMER export)* (default: the field's
    centre is where the cell is placed plus the middle of its bounding box, the same whatever layers are written),
    *Cell origin as center*, or *Bounding-box center as center* (of the chosen layers only).  Schedules saved before this choice keep theirs.
    **Writing order** (combo box, the shapes in each field): *Serpentine* (default – rows of the
    typical shape's height, back and forth, from the end nearer the field centre: one sweep across the
    field, about 1.5 s for 4.8 million shapes; best for dense arrays), *Least travel* (from the field
    centre, always the nearest shape next, from where the beam left the last one to where the next
    starts: the shortest blanked jumps; best for scattered shapes; a compiled (numba) search, about
    2 s for 4.8 million shapes – without numba a minute for millions, so above 200 000 shapes it
    falls back to the serpentine rows), *As in file* (the GDS
    order), *By Y position (CCS)* (rows from bottom to top, a row the typical shape's height, back and
    forth across), *By size* (dots, lines, then areas from small to large), *By dose factor* (low to
    high) and *By layer* (low to high); in the last three, shapes alike are written in least travel.
    The run, Simulate write and the write-progress fill all follow it.
    Dose and **nominal** point step (GDS dose factors multiply the dwell; the step written is scaled from
    the nominal one, see *Output rate* below).  **The dose factor comes
    from the datatype, decided layer by layer** (no setting; the editor shows it per layer): a layer
    whose shapes all have datatype 0 is written at the plain dose (factor 1); a layer with other
    datatypes carries the dose in them – factor = datatype / 1000 (2/500 → 0.500, 2/1000 → 1.000,
    2/1250 → 1.250); datatype 0 on such a layer is dose 0 (not written, a warning).  With layers
    1 and 2 selected, 1/0 and 2/500, 2/1000 in the file: layer 1 at the plain dose, layer 2 at 0.5×
    and 1×.  Markers are CCS points: **Global Align** 2–4 markers – inside one field's field of view:
    that field is aligned and written first, then the others in cell-name order; in no field's but
    within one field size: a dummy **Field 0** centred on them (drawn and labelled on the plot) is
    aligned first and nothing written there, then every field in cell-name order (with its Local
    marker, or no further alignment); wider than a field: an error, the schedule does not run.
    Cell-name order compares numbers as numbers (Field_2 before Field_10).  They are measured twice (1 → 2 → 1 → 2).  The
    first pass predicts each marker from the ones before it: marker 1 from the chip's map, marker 2
    shifted by how far marker 1 was off, marker 3 with the rotation and scale of the first two, marker 4
    with the full affine of the first three – so the later ones are nearly where predicted.  The second
    pass is predicted from the whole first pass (an independent check), and the two passes must agree within the *alignment tolerance* (default 0.5 µm; the
    mean is used) – else *Repeat* (one more pass, predicted from the last and compared with it;
    nothing starts over), *Continue anyway* (an override) or *Abort*; **Local
    markers**, assigned automatically to fields whose field of view holds them, at most one per
    field, so that as many fields as possible get one (then the nearest centres) – the table's
    *field* column shows each marker's field (— : not used); its buttons: *Add manually* (a row to type X, Y
    in), *Pick & Add*, *Pick & Replace* (the selected marker moved to a click) and *Remove* (the
    selected rows).  Wrong assignments are warnings.  Without a GDS file the step only aligns.
    **Markers are picked on the plot**: *Pick* (one Global marker), *Pick all on the plot…*
    (marker 1, 2, … in turn) and, for Local markers, *Pick & Add* (each click adds one, Esc
    ends) and *Pick & Replace* (one click).  A click snaps to the nearest corner or centre of any polygon of the Exposure's
    GDS – every layer, exposed or not, also shapes in the top cell itself – within 12 screen
    pixels (ringed in yellow while the mouse moves; nothing near: nothing taken); Shift-click
    takes the clicked point itself; Esc or a right click ends picking.
    **Array** (an optional group, off by default): the pattern repeated *copies* x × y times, copy
    (i, j) shifted by (i·dx, j·dy) and written at dose factor 1 + (j·nx + i)·Δ (*dose factor
    increment*; × the GDS datatype's factor) – copy (0, 0) first and where the GDS puts it, or with
    *centre the array* the array centred there.  The Dose group's dose is the base dose (factor 1).
    *Array within the same field* (default): every field holds all the copies, and the shapes are
    **clipped at the field's edge** (polygons cut to the deflection field in the beam's frame, 1 nm
    inside it; lines cut, dots outside dropped) – the plot, Color by Dose, the beam time and the
    written pattern show them cut.  Off: each copy is a field of its own (`name [i,j]`, its own
    stage move, focus and Local marker).  The editor shows the copies' dose factor range.

  *Validate* (and Run) warns about: patterns outside the field of view, markers in no field or
  two in one, Global markers not in one field, unknown chips, beam presets or field sizes, missing
  beam or field calibrations, chips without a usable height.  A run is refused (with the reasons)
  without a field size or a calibration sample, or with a chip without a focus.  Schedules are JSON files
  (`*.ebls.json`, version 7 only: the Field settings with their steps, chips – heights included – and
  Exposures); GDS paths are stored relative to the file.
* **Run** starts by putting the SEM in RUN mode on Slow scan 2 (left so afterwards), then runs
  every step from the first.  When it finishes, the stage goes to the Faraday cup (its X, Y,
  Z_cal; the focus stays – no Faraday cup recorded: the stage stays); after a failure or Abort it stays.
  **An error never ends a run by itself**: the run pauses (the step ⚠, magenta) and asks –
  *Retry* (the step again; in an Exposure only the **field** that failed, so the fields already
  written are not written twice – when the error came while the field was being written the question
  says that part of it may be written, and Retry writes all of it again), *Resume from the break point*
  (only when the DAQ's output ran dry while writing: the rest of the field, from where it stopped; do
  not move the stage before), *Ignore and continue* (the
  step / field marked failed, the run goes on; the run ends *done (N errors ignored)*, each listed in
  the log) or *Abort the run*.  The checks at the start offer Retry / Abort, the park at the Faraday
  cup Retry / Ignore; the run's Abort answers an open question with Abort.  A **microscope link
  that is not connected** (a reply was lost – e.g. while idle reads ran – or a port error) is caught
  before the run, every step and every field: *Reconnect and retry* reconnects it (nothing is sent
  again: check the stage and the SEM first) and reads the stage back; the question names the link failure log.  While
  an image is taken (beam calibration, Faraday cup) and while a field is written, the background SEM /
  stage reads are held (nothing moves then).  **While a schedule runs the
  column is locked** in the Microscope panel and the SEM tab: HV, magnification, WD /
  focus, stigmator, beam current, presets, AGA, Auto focus / Auto stigma and the alignments; only
  brightness / contrast, ABC (Auto C/B, Auto levels) and zoom by beam (the scan width, Shift +
  wheel) stay free.  While the run asks for a focus by hand, focus and stigmation are free, *A. F.* and *A. Stig* too.
  **Run from selected**: from a Field setting – all of it; from a chip or an Exposure – its Field
  setting's steps skipped (the column set to its field size), only when a beam calibration of the
  field size is stored; otherwise it is refused with the reason.
* **The schedule tree** has two columns: **Step** (with an Exposure's estimated **beam time**:
  every field's exposure points – area / step² of a polygon, length / step of a line, 1 of a dot –
  × their dose factor × the dwell; exposure only: no stage moves, alignment, settling or flyback)
  and **Parameters**: a Field setting's beam current (measured, the reference typed, or `–`), a
  chip's focus, an Exposure's dose, dwell per point and point step as written (an
  array: the range over its copies, e.g. `300–450 µC/cm² · 12–18 µs · 20 nm`).  Until the beam
  current is known the dose is the nominal one and the dwell `–`.  A step more than 2× off the
  nominal one is shown in orange, with a warning in the plan and the run log.
* **Output rate**: an Exposure streams at the DAQ's top rate for the X / Y outputs (2 MS/s on the
  USB-6363; the simulator 500 kS/s), logged per Exposure.  **Every point's dwell is one constant
  whole number of samples per dose factor** – the dwell of the nominal step (dose · step² / I) rounded
  to the nearest sample, **at least 5 samples** at any rate (2.5 µs at 2 MS/s; `min_samples_per_point`
  in `vector_settings`)
  – and **the point step is scaled so the dose stays exact** (a shorter dwell: a wider step):
  areas step × √(rounded / exact dwell), lines step × (rounded / exact dwell); the DAC digitises the
  scaled grid.  No pattern of longer and shorter dwells that could alias with the rows (stripes).  A
  dot's dwell is rounded too (its dose within half a sample).  The nominal step is only a target: a
  step written more than 2× off it is warned about (lower / raise the beam current, the dose or the
  nominal step).  A `"rate"` in
  the schedule file's `vector_settings` overrides it (S/s); a rate above the DAQ's limit is refused
  before anything is written.  A Measure
  beam current step shows its current there (measured, or typed when skipped).  The measurement
  updates every following Exposure at once (also for *Run from selected* later); the step
  editor's readout shows the dwell and beam time too, and the samples and step written.
* **Written pattern**: while an Exposure writes, its polygons are filled solid in the stage view
  (in the outline's colour: plain, by field or by dose) – a written field at once, the field being
  written shape by shape with the write progress (in the writing order); a skipped field stays an
  outline.  The fill stays until the next run or another schedule.
* **Running** an Exposure, field by field: the stage goes to the field's target (X, Y) and the
  focus to the chip's WD there; for each marker the SEM imaging window zooms its scan onto the
  predicted position (beam shift and scan width) (magenta cross) **without starting it**: take a
  *Single* image or *Loop* in the SEM window (the blanker stays engaged until then).  **Each click centres the scan
  on the clicked point** (beam shift), so the marker comes under the centre of the green crosshair (across the whole image) – near the
  field edge the scan narrows to fit instead of stopping short (also for a predicted position near
  the edge; the bar says so, and the asked width is back once away from the edge); click again to refine, as often as you like.  The bar above the image shows
  the scan centre, its offset from the prediction and the clicks; **Confirm** (Enter) takes the
  scan centre as the marker position, *Reset* goes back to the prediction, *Cancel* (Esc) aborts
  the run.  Then the SEM scan stops and the pattern is written through the chain.  A pattern
  outside the field is asked about, skipped or aborts, as set in *Schedule settings*; its vertices outside are red
  dots in the Litho view until the next run.  Asked, *Retry* moves the stage by the offset the markers showed (when
  the pattern then fits) and aligns again: all Global Align passes, or the field's Local marker, starting from the
  alignment just made.
* **Demo files**: `python -m easyebl.litho.demo` writes them to `examples/litho/`:
  `multifield_demo.gds` (3 × 3 fields of 80 µm on a 100 µm pitch; layer 1 the pattern, its dose in
  the datatype – 1000, the rings 1200 –, layer 2 alignment crosses at (±45, ±45) µm), `multifield_demo.ebls.json` (field size 250 µm, chip at
  stage (5000, 5000) µm, the Field setting's steps – record the calibration sample –, one
  Exposure of layer 1 with Global Align in the first field and a Local marker in every other) and
  `dummy_demo.ebls.json` (the GDS without alignment, then an alignment-only Exposure).

Not implemented yet: automatic marker finding (markers are clicked) and autofocus on the
chips (focused by hand).  On the simulators the SEM image follows
the simulated stage through a hidden stage → beam map (0.35° and +0.6 %), so a field calibration has something to find.

## Architecture

```
easyebl/
  core/       AffineTransform, FieldCalibration (µm ↔ V), OutputChunk streams
  hal/        DAQConfig, DAQBackend (abstract), DAQManager + DAQHandle, SimulatedBackend, NIDAQBackend
  imaging/    RasterConfig → RasterPlan (waveforms) → RasterImager (+ LineAssembler for AI);
              autotune.py: auto focus / stigmation (AutoTuner, sharpness)
    engine/   threaded ImagingEngine: settings, source, program, assembler, frames, core
    sem/      SEM GUI: window, view (data bar), panels (column via easyebl.microscope), advanced dialog
    cli.py    text commands (ImagingShell); export.py  TIFF/PNG/JSON writers
  hal/dp5/    vendored Amptek DP5 USB driver (+ mock device); hal/mca.py pulse-processor HAL
  hal/devlock.py  process lock on the NI device
  microscope/ Hitachi S-3000 RS-232: link (one per port, priorities), sem (column HAL), stage (stage HAL),
              coupling (field ↔ magnification), sim_optics (simulated focus / stigmator blur),
              gui; s3000/ vendored driver + simulator
  xray/       X-ray lines/edges/attenuation (xraydb tables) and the generation model
tools/        gen_xray_data.py: regenerates easyebl/xray/data/xray_data.npz (needs xraydb)
tests/        unit/, system/ (simulator pipelines), gui/ (offscreen Qt); data/ real DP5 spectra
  eds/        EDSController (spectra, images, maps), spectrum/map data, analysis/, gui/
  alignment/  templates + NCC matching, transform fitting, MarkerAligner
  litho/      dose maths, geometry, fills, VectorScanCompiler, LithoWriter, GDS import;
              coords (SCS/WCS/BCS), schedule, fracture (importer), runner, settings, demo; module/ (window)
  gui/        the DAQ output (scan) monitor widget; maingc: garbage collection on the main thread only
  app/        the easyEBL program: SystemConfig, SystemBackend (all hardware), main window, hardware dialog
```

See [`docs/architecture.md`](docs/architecture.md) for the design rationale (timing model,
handle sharing, lag handling, dose quantisation).

### Key behaviours

| Subsystem | Highlights |
|---|---|
| **EDS** | Point/area/live-time spectra, electron image, line scans, scheduled step-scan maps; SNIP background, calibration, AutoID (escape/sum/flank artefacts rejected), non-negative least-squares fit with refined resolution, iterative standardless ZA quant, window/fitted/quant/phase maps. |
| **HAL** | One hardware‑timed stream at a time per device; exclusive **lease** with preemption of the live image; per‑module handles; exclusive claims for relays and other resources; automatic **blank + park** after every stream, including errors and aborts; voltage, rate and channel validation; event listeners for GUIs. |
| **Imaging** | Pixel staircase with configurable **pre‑line** (overscan ramp or hold, optionally blanked), **flyback** (linear/cosine/step, blanked by default), frame settle, bidirectional scans, scan rotation, frame averaging, per‑pixel settle discard, fractional **lag compensation**, live rows, sync marker lines for EDS. |
| **Alignment** | Sub‑pixel normalised cross‑correlation; cross/square/image templates; **bidirectional averaging** cancels deflection/video lag (the lag is reported as a health check); translation/rigid/similarity/affine fits; rejection of weak or inconsistent marks. |
| **Vector litho** | Grid‑aligned raster fill (even–odd, so holes and keyhole polygons work), serpentine or unidirectional fill along x or y; single‑pass lines; dots; blanked jumps with distance‑dependent settle; step‑and‑blank mode; **beam‑delay compensation**; dose **error diffusion**; streaming in chunks; abort. **Compiling** a field: every polygon's scan-line runs worked out at once (numpy, no point yet), then the points, the transform, the whole samples and the field check in pieces of 8192 points; a field of a million points or more on **worker processes** (half the logical CPUs – the compile is bound by memory traffic) writing straight into shared memory, started when a run starts. A field of 20 000 polygons / 94 million points: about 2.5 s (it was about 100 s). **Streaming** a field: a 10 s output buffer (`litho_buffer_s` in the DAQ configuration; nothing changes during an exposure, so the latency costs nothing) – the clock starts with 1 s queued and the rest fills while the beam writes; the thread making and feeding the samples runs at high OS priority with a 1 ms GIL switch interval, so a busy GUI or serial polling cannot starve it. Abort with more than 1 s still queued stops the output at once (then blank and park). Each field's log line gives the buffer, the least ever queued and the longest host gap. |
| **GDS** | Flattened hierarchy and arrays; layer/datatype filter; dose factor from the **datatype, per layer** (datatype 0 only: uniform; else datatype / 1000; written back the same way); paths become polygons. |
| **Dose utility** | Area/line/dot dose ↔ dwell, step from field and points, DAC resolution, clock quantisation, write time, plus warnings. |

## Tests

```bash
pytest                    # everything (unit + subsystem + GUI smoke tests, ~2 min)
pytest tests/unit         # fast unit tests
pytest -m system          # subsystem tests: full pipelines on the simulator
pytest -m gui             # offscreen Qt smoke tests
```

Subsystem tests check physical outcomes on the simulator. For example:
* images match the specimen, and the measured lag shift and its compensation are correct;
* alignment recovers a known transform to well below a pixel, and a unidirectional scan is biased;
* exposed dose is uniform and correct inside polygons, and **zero** outside;
* dose factors from GDS datatypes scale the delivered dose;
* a late blanker leaves dose trails, and compensating for it removes them;
* imaging, alignment and lithography share one device without conflicts.

The NI backend is tested against an in‑memory fake of `nidaqmx`. These tests cover sample
alignment of AO/DO/AI, the clock routing, the start order, blanker polarity, the safe tail and abort.

**Hardware tests** (`tests/hardware`, marker `hardware`) talk to the real DP5 (USB) and S-3000
(the serial port saved in the easyEBL configuration, else COM4).  They run with every `pytest`
and skip by themselves when a device is not connected, switched off or in use (close easyEBL
first).  They check communication and settings, not spectra: DP5 identity, slow threshold,
shaping preset, preset real time, counting and clearing, the EDS live monitor; SEM readbacks,
magnification, WD, focus, stigmator, condenser, contrast / brightness, freeze, beam presets,
priorities, coalescing, stage reads, small X / Y moves and STOP.  Every changed setting and the
X / Y position are restored.  They never set or switch the high voltage, run automatic routines,
touch the DP5 detector bias or cooler, or move Z / R / T.

```bash
pytest tests/hardware                         # on the instrument
EASYEBL_HW_NO_STAGE=1 pytest tests/hardware   # without stage moves
EASYEBL_NO_HARDWARE_TESTS=1 pytest            # never touch the instrument
EASYEBL_HW_DRY_RUN=1 pytest tests/hardware    # check the tests on the mock DP5 / S-3000 simulator
```

## Hardware notes

* Default `DAQConfig`: `ao0/ao1` = X/Y (±10 V), `port0/line0` = blanker (active high), AI `ai0`
  = video (single-ended RSE; switch to DIFF in Advanced… or with `--ai-terminal DIFF` when AI0− is wired), `port1/line0` = external control. Save a config with
  `DAQConfig(...).to_json()` and pass it with `--config`.
* **External control** (SEM internal/external scan) is a HAL function. Applications call
  `handle.set_external_control(True/False)` and never see the wires. The wires and their polarity are set
  in the config, e.g. `external_control_lines={"PFI6": True, "PFI7": True}` (the 6363 preset: both HIGH =
  external). `{"PFI6": True, "PFI7": False}` would make PFI7 active-low. A list uses
  `external_control_active_high` (default True) for every wire. The HAL selects **internal** scan when it opens
  the device, when the handle holding external control closes, when the manager closes, and at program exit.
  Switching is refused while a stream runs and always blanks the beam first. A hard crash cannot run cleanup, and
  X‑series lines keep their level until the next start or a device reset. After a reset the lines are
  high‑impedance, so give the relay inputs a **pull-down** so that undriven = internal and the SEM's own controls always work.
* Keep **port0** for hardware‑timed lines only: the DO task drives the whole port, and the
  config validation rejects static lines placed there.
* Choose sample rates that divide 100 MHz (e.g. 400 k or 500 kS/s). Other rates are coerced by
  the device, and easyEBL warns when that happens.
* The S‑3000N DBC input is scaled by the SEM magnification.  easyEBL assumes field = K / magnification
  with one `K`; check the calibration at the magnifications you write at (the SEM's own magnification
  steps may not be exactly proportional), and match the voltage range to the SEM's X‑OUT/Y‑OUT signals.
