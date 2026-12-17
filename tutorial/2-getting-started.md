---
title: "2. Getting started"
---

# 2. Getting started

[Tutorial home](index.md) · Back: [EBL basics](1-basics.md) · Next: [Dose test](3-dose-test.md)

## Start the simulated instrument

You need Python 3.10 or newer. In a terminal, in the folder where you want easyEBL:

```bash
git clone -b main https://github.com/caoyuan96421/easyEBL.git
cd easyEBL
python -m venv .venv
.venv\Scripts\activate            # Linux or macOS: source .venv/bin/activate
pip install -r requirements.txt
pip install -e .
python examples/litho/make_dose_test.py
python examples/tutorial/simulated_lab.py --plain
```

The second-to-last line makes the dose test pattern for Example 1. The last line opens easyEBL on simulated devices only, with a plain chip for Example 1. It cannot reach a real instrument, and it keeps its settings in their own folder (`easyEBL-tutorial` in your home folder). Delete that folder to start afresh.

Examples 2 and 3 use a design file, `Chip_prime_contact_test_small.gds`. Put it in `examples/tutorial` and start the simulator **without** `--plain`, or name the file yourself:

```bash
python examples/tutorial/simulated_lab.py --gds path/to/Chip_prime_contact_test_small.gds
```

The simulator reads the alignment markers from this file and places them on the simulated chip. Without it you can still do Example 1.

Finished schedules for all three examples are in `examples/tutorial` (*Schedule → Open…*) if you want to compare them with yours.

## The main window

![The main window](images/window.png)

1. **Column:** voltage, magnification, the focus as a working distance (WD), and beam presets.
2. **Stage:** where the sample is, and buttons to go to saved places. The red square button stops any movement. **Exchange Out** takes the stage to where you change the sample. **Exchange In** takes it back to the Faraday cup and corrects the rotation of the sample.
3. **Beam monitor:** the live beam current, the **last measured** current, and where the beam is now.
4. **Tabs:** *SEM* for imaging, *EDS* for X-ray analysis, *Lithography* for writing.
5. **Schedule:** what will be written, as a tree. The settings of the selected row appear below it.
6. **Plot:** your pattern in stage coordinates. The green square is the write field; the red one is the area being imaged.
7. **Messages:** everything the program does. Look here first when something is wrong.
8. **Status lights:** one for each device. Blue means simulated. On the real instrument they should be green.

**Esc stops everything:** the stage, the scan and a running exposure.

## The sample holder

The simulated holder is laid out like a real one:

| Place | Stage X, Y (µm) | What it is for |
|---|---|---|
| **Calibration Position** | 74000, 25600 | A grid with lines exactly 1 µm apart |
| **Faraday Cup** | 73850, 31450 | A hole that measures the beam current |
| Your chip | 56000, 25600 | The sample |

Press **Goto** beside a saved position to move there.

## The knobs

**You focus and stigmate with the knobs on the microscope, not on the screen.** Your hand is faster and finer than a mouse, and you can keep your eyes on the image. The S-3000 has a small box of knobs, the *manual controller*. The simulator shows one with the same layout:

![The simulated manual controller](images/knobs.png)

1. **FOCUS** changes the focus, and with it the WD.
2. **STIGMATOR X and Y** correct astigmatism.
3. **MAGNIFICATION** moves one step per notch. Do not touch it during a run.
4. **CONTRAST** and **BRIGHTNESS** set the detector signal.

On the simulator, turn a knob with the **mouse wheel** while the pointer is over it, or drag it round. Turn FOCUS slowly for fine steps and quickly for large ones; clockwise makes the WD longer. For the finest steps, click the knob and use the arrow keys.

The real knobs may feel different, and may turn the other way. Watch *Focus (WD)* to see which way you are going.

The knobs act on the microscope itself. easyEBL reads the result back, so after you stop turning, **wait about a second until *Focus (WD)* in the Column group shows the new value** before you press a button that uses it.

> On the real controller the stigmator knobs also serve for *alignment*. Make sure that the microscope is set to stigmator, not alignment, before you turn them.

## The Tutorial menu

Only the simulator has this menu:

- **SEM manual controller** opens the knobs if you closed them.
- **Develop the chip** shows what you wrote. Go to the chip in the **SEM** tab; cleared resist is bright.
- **New chip** gives you fresh resist.

## Three things to practise first

1. Open the **SEM** tab and press **Run**. The image is noisy and blurred: you are not in focus yet.
2. Turn the **FOCUS** knob and watch the image and the *Focus (WD)* value. Use **Auto levels** on the right whenever it becomes too dark or too bright.
3. Press **Stop**. The beam is now *blanked*, so it no longer reaches the sample. Make this a habit.

Next: [Example 1, the dose test](3-dose-test.md)
