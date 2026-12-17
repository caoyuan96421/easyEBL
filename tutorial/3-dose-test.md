---
title: "3. Example 1: a dose test"
---

# 3. Example 1: a dose test

[Tutorial home](index.md) · Back: [Getting started](2-getting-started.md) · Next: [Example 2](4-single-field.md)

**Goal:** write the same pattern 12 times at 12 doses, then choose the best one. There is nothing on the chip to align to, so this is the simplest complete EBL run.

Start the simulator with `--plain` ([how](2-getting-started.md#start-the-simulated-instrument)).

**You will:** focus on the chip → build the schedule → run it → calibrate the beam → measure the current → write → read the result.

## Step 1. Choose the beam

Press **Beam Preset…** in the Column group, select **300 pA** and press **Recall**.

![Beam presets](images/presets.png)

A preset stores the condenser setting (*Beam C* and *Beam F*, which control the current), the stigmator, the contrast and the brightness. Its name is only a label. The real current is measured later.

## Step 2. Focus on your chip

1. Check that the stage **Z is 27000**. The 500 µm field is written at this height, so you must focus here too.
2. Open the **SEM** tab, set the magnification to **×5k** and press **Run**.
3. Find a speck of dust or a scratch. Clean resist shows nothing, so you need *something* to focus on. Press **Auto levels** if the image is too dark or bright.
4. Turn the **FOCUS** knob until the speck is sharp: go slightly past the best focus, then back. On the simulated chip it is near **27.08 mm**.
5. Press **Stop** to blank the beam.

| Before: WD 27.00 mm | After: WD 27.08 mm |
|---|---|
| ![Blurred speck](images/chip-blur.png) | ![Sharp speck](images/chip-focus.png) |

> **Focus away from where you will write.** We broke this rule on purpose here, by focusing in the middle of the pattern area. Look for the consequence in the results.

## Step 3. Add the chip and save its focus

Open the **Lithography** tab.

1. Press **Add ▾ → Chip**.
2. Under **Placement**, check the **Origin**. This is where the (0, 0) point of your design will go. A new chip starts at the current stage position.
3. Wait until *Focus (WD)* in the Column group shows the value you found. Then, under **Focus**, choose **Single height** and press **Set** to save it. A new chip shows 0.0000 mm, which means *not set*: the schedule refuses to run until you do this.

![The chip's placement and focus](images/chip-settings.png)

> **The run uses this saved WD, not whatever the microscope happens to show.** If you refocus later, press **Set** again.

## Step 4. Add the pattern and make the array

1. With the chip selected, press **Ctrl+I** (*Step → Add Exposure of a GDS file…*) and choose `examples/litho/dose_test.gds`.
2. Set **Dose** to **200 µC/cm²** and **Point step** to **20 nm**.
3. Tick **Array** and enter:

| Setting | Value | Meaning |
|---|---|---|
| Copies | 4 × 3 | 12 copies |
| Shift (dx, dy) | 100, 150 µm | Distance between copies |
| Dose factor increment Δ | 0.1 | Each copy gets 10 % of 200, so 20 µC/cm², more than the one before |
| Array within the same field | On | All copies in one field, with no stage moves |
| Centre the array | On | The array is centred on the chip's origin |

![Dose and array settings](images/array-settings.png)

1. The dose of the first copy and the point step.
2. The array. The line at the bottom confirms the range: 200 to 420 µC/cm².
3. All 12 copies fit inside the green field.
4. The estimated beam time, about 4 minutes.

Press **Color by Dose** to check which copy gets which dose. The lowest dose is at the bottom left. The dose rises to the right, then row by row upwards.

![The copies coloured by dose](images/array-by-dose.png)

## Step 5. Check the field setting

Select **Field setting** at the top of the schedule. Its four steps run before anything is written.

![The field setting](images/field-setting.png)

1. **Field size:** 500 µm. This sets the magnification (×250), the WD range and the stage Z.
2. **Beam setting:** tick *Recall a beam preset* and choose **300 pA**.
3. **Beam calibration:** **Measure**.
4. **Field calibration:** **Measure**. It needs a stage position, chosen once per field size in *Calibration → Field sizes… → Field calibration setting…*, for example the Faraday cup.
5. **Beam current** (scroll down): **Measure at centre**. Also type **300 pA** as the *Typed value*. It is only an estimate used for planning until the current has been measured.

Press **F7** (*Schedule → Validate*) to check for problems, and **Ctrl+S** to save.

## Step 6. Run, and focus on the calibration grid

Press **Run**. The stage goes to the calibration grid, the magnification changes to ×10,000, and **easyEBL normally focuses and stigmates by itself**. A window with a plot of the sharpness shows what it does. It searches up to 1 mm of WD either way, and asks you only if it finds no best focus.

It is worth doing once by hand, as in the example below: clear **Use autofocus and auto stigmation** in the beam calibration's settings before you press Run. Then easyEBL waits for you:

![The focus prompt with the grid out of focus](images/focus-prompt.png)

1. This window waits until you press **Continue**. The rest of the program stays usable.
2. Turn the **FOCUS** and **STIGMATOR** knobs to make the grid sharp.
3. The WD that easyEBL reads back. The rest of the column is locked during a run.

**Where is the grid?** It is there, but out of focus: the grid chip is 0.34 mm lower than your chip. Beginners often think they are in the wrong place. Turn **FOCUS** slowly and it will appear:

![Focusing on the grid step by step](images/focus-series.png)

| Picture | What you see | What to do |
|---|---|---|
| 27.00 mm | Grey, with a vague blob | Far out of focus. Turn FOCUS so that the WD goes up |
| 27.25 mm | The blob (dust) gets smaller | Right direction. Keep going, more slowly |
| 27.38 mm | Lines in **one** direction only | Just *below* focus, with astigmatism |
| 27.47 mm | Lines in the **other** direction | Just *above* focus, with astigmatism |
| 27.42 mm | Both directions equal, but soft | Best focus. Now turn the STIGMATOR knobs |
| 27.42 mm, stigmator corrected | Sharp squares | Press **Continue** |

**To correct astigmatism:**

1. With **FOCUS**, stop halfway between the two line directions.
2. Turn **STIGMATOR X** until the image is sharpest. Go past the best point and come back.
3. Do the same with **STIGMATOR Y**.
4. Refocus, and repeat once.

![The grid in focus, with the knobs](images/focus-sharp.png)

1. The three knobs you need: STIGMATOR X, STIGMATOR Y and FOCUS.
2. The WD that easyEBL has read back. Wait until it stops changing, then press **Continue**: easyEBL uses this value.

> **Leave the MAGNIFICATION knob alone during a run.** easyEBL checks the magnification before every step and field. If it has changed, easyEBL sets it back and writes a warning in Messages.

**Next time it is easier.** easyEBL remembers the focus last used on the calibration grid and starts there, so the grid is normally close to sharp from your second run on.

### It asks again. Is something wrong?

No. Having learned the grid's height, easyEBL sets the WD to *your chip's* 27.08 mm and moves the stage so that the grid is in focus there ([why?](1-basics.md#focus-and-working-distance)). Only a fine adjustment is left. With **Use autofocus and auto stigmation** on, easyEBL makes it by itself: it focuses, and stigmates again only if the image is clearly less sharp than the first time. With it off, as in this example, it asks again:

![The second focus prompt, nearly in focus](images/focus-prompt-2.png)

In our run it asked four times:

| Prompt | Stage Z (µm) | Focus found (mm) | Distance from 27.0808 |
|---|---|---|---|
| 1 | 27000.0 | 27.4242 | 343 µm |
| 2 | 26656.6 | 27.0737 | 7.1 µm |
| 3 | 26663.7 | 27.0847 | 3.9 µm |
| 4 | 26659.8 | 27.0806 | 0.2 µm: accepted |

It stops asking once you are within the tolerance, shown in Messages (2 µm here). After 6 tries without success it asks you to focus by hand, then goes on. Two habits help: **never touch Z**, and always come to focus the same way.

## Step 7. Check the beam calibration

easyEBL now photographs the grid across the whole field (about 2 minutes) and works out how the scan is distorted.

![The beam calibration result](images/beamcal.png)

Check these before you press **Accept**:

| Check | Our result | What you want |
|---|---|---|
| 1. The message | Green, "Measured" | Not red or "REFUSED" |
| 2. **Fit rms** | 11.6 nm | Well below the 50 nm limit, and much smaller than your alignment needs |
| 3. **Image used** | 89 % | Most of the image. The edges are always left out |
| 4. **X / Y scale**, **shear** | +3500 ppm, −2800 ppm, +4.1 mrad | Similar to last time. A sudden change means something moved or the field size is wrong |
| 5. **Largest distortion** | 369 nm | Similar to last time |

Zoom into the picture with the mouse wheel: the squares should be sharp. Then open the **Fit residual** tab, which shows what the calibration could *not* explain:

![Zoomed grid and the fit residual](images/beamcal-residual.png)

Short arrows with no overall trend are good. If they all point the same way, or grow towards one side, press **Discard**. That ends the run with nothing written: fix the cause and press **Run** again. Usual causes are poor focus, charging, vibration, or dirt on the grid.

> **Use anyway** accepts a refused calibration. Avoid it for anything that has to line up.

## Step 8. The beam current is measured

This step is automatic. The stage goes to the Faraday cup, easyEBL finds the dark hole, parks the beam in it and reads the current.

![The Faraday cup and the measured current](images/cup.png)

1. The cup must look like one dark, round hole.
2. **Last measured** shows the result, 303 pA. The dose is calculated from this number.

If the value is far from what you expect (say, a 300 pA preset measuring 100 pA), press **Abort** and find out why before you write.

## Step 9. Writing

![The exposure in progress](images/writing.png)

1. Finished shapes are filled in.
2. Progress and time left.
3. **Pause** waits for the field being written to finish. **Abort** (or **Esc**) stops now.

Messages lists what was really used:

```
step 4: 200 µC/cm² at 303 pA: dwell 2.5 µs/point (5 samples at 2 MS/s), point step 19.46 nm (nominal 20 nm)
```

easyEBL can only wait for a whole number of clock ticks, so it rounds the dwell time and adjusts the step slightly. The dose stays exact. It also corrects for the [beam delay](SOP.md#beam-delay), so that lines start and end where they should.

When the write ends, the stage parks at the Faraday cup with the beam blanked.

**Save your stigmator setting now.** Open **Beam Preset…**, select **300 pA** and press **Update from SEM**. Otherwise the next run recalls the old values and undoes your correction.

## Step 10. Develop and read the result

On a real chip you would now develop the resist and look at it under an optical microscope, then in an SEM. In the simulator, choose **Tutorial → Develop the chip**, go back to the chip and look at it in the **SEM** tab:

![The developed chip in the SEM tab](images/dose-sem.png)

Here is the whole array from our run, with the doses added. Light areas are cleared resist:

![The developed dose test](images/dose-result.png)

**First, the mistake.** The rectangle in the middle of the array is not part of the design. It is where we focused in step 2, and the imaging exposed the resist. On a real device it could have destroyed your sample.

Now compare the doses. In each row of the pattern the shapes get wider from left to right: their narrowest part is 0.5, 1, 2, 5, 10 and 20 µm.

![Small features at four doses](images/dose-detail.png)

| Dose (µC/cm²) | What you see | Width of the 2 µm line |
|---|---|---|
| 200 | Speckle: resist is left in most shapes, and the smallest are missing | Not cleared |
| 240 | Large shapes clear, the smallest do not | 1.70 µm |
| 260 | Nearly everything clears | 1.76 µm |
| **300** | **Everything clears, with some margin** | **1.90 µm** |
| 360 | On size | 2.00 µm |
| 420 | Slightly too wide | 2.10 µm |

**How to choose:**

1. Find the lowest dose that clears everything you need, here about 260.
2. Go some way above it, so that a small error in current or resist thickness does not ruin the sample.
3. Check the size of the features that matter to you. Too high a dose makes them too wide.

We use **300 µC/cm²** in the next examples. If the size of the 2 µm line were critical, we would choose about 360.

## What you learned

- The chip's focus must be **saved** with **Set**.
- Focusing on the grid takes several rounds, and that is normal. You do the first one, easyEBL the others.
- Focus and stigmate with the knobs, then wait for the WD readout.
- Check the fit rms and the residual before accepting a calibration.
- The measured current sets the dose.
- Imaging exposes resist.

Next: [Example 2, one field with global alignment](4-single-field.md)
