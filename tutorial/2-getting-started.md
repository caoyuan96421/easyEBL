---
title: "2. Getting started"
---

# 2. Getting started

[Tutorial home](index.md) · Back: [EBL basics](1-basics.md) · Next: [Dose test](3-dose-test.md)

## Start the simulated instrument

You need Python 3.10 or newer. In a terminal, in the folder where you want easyEBL:

```bash
git clone https://github.com/caoyuan96421/easyEBL.git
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

1. **Column:** voltage, magnification, focus (WD) and beam presets.
2. **Stage:** where the sample is, and buttons to go to saved places. **STOP ALL AXES** stops any movement.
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

## The Tutorial menu

Only the simulator has this menu:

- **Develop the chip** shows what you wrote. Go to the chip in the **SEM** tab; cleared resist is bright.
- **New chip** gives you fresh resist.

## Three things to practise first

1. Open the **SEM** tab and press **Run**. The image is noisy and blurred: you are not in focus yet.
2. Change **Focus (WD)** in small steps and watch the image. Use **Auto levels** on the right whenever it becomes too dark or too bright.
3. Press **Stop**. The beam is now *blanked*, so it no longer reaches the sample. Make this a habit.

Next: [Example 1, the dose test](3-dose-test.md)
