---
title: "4. Example 2: one field with global alignment"
---

# 4. Example 2: one field with global alignment

[Tutorial home](index.md) · Back: [Dose test](3-dose-test.md) · Next: [Example 3](5-multi-field.md)

**Goal:** write fine contacts in the middle of a chip that already has gold alignment markers. The contacts must land in the right place relative to the markers.

**New here:** choosing a layer, reading dose factors from the file, and global alignment.

You need `Chip_prime_contact_test_small.gds` ([where to put it](2-getting-started.md#start-the-simulated-instrument)).

## The design

| Layer | What it is | In this example |
|---|---|---|
| **1** | Bond pads and alignment markers | The markers are already on the chip |
| **3** | Fine contacts near the centre | **We write this** |

Each marker is a large square and a small square that touch at one corner. **The touching point is the marker position.** It is easy to find precisely, however large the marker looks on the screen. The design has markers at ±200, ±400, ±1000 and ±5000 µm from the centre. We use the four at ±200 µm because they all fit in the same field as the contacts.

## Step 1. Find a marker and focus on it

1. The markers at ±200 µm lie 200 µm from the chip's centre. In this design, chip X runs *against* stage X, so the marker at chip (200, 200) is at stage X = 55800, Y = 25800. Move there.
2. In the **SEM** tab, choose **×1k** and press **Run**.
3. Turn **FOCUS** until the edges are sharp, then correct the stigmator with **STIGMATOR X** and **Y**.

| Out of focus | In focus |
|---|---|
| ![Blurred marker](images/marker-blur.png) | ![Sharp marker](images/marker-focus.png) |

The touching point is about 8 µm away from the centre of the image. That is normal: the chip is never placed perfectly by hand. Alignment will correct it.

4. Press **Stop**.
5. In the **Lithography** tab, add a chip with its **Origin** at (56000, 25600). Under **Focus**, press **Set**.

> If you changed the stigmator, save it: open **Beam Preset…**, select **300 pA** and press **Update from SEM**. Otherwise the run recalls the old ones.

## Step 2. Add the pattern and choose the layer

Press **Ctrl+I** and choose the GDS file. At first it shows everything:

![All layers of the design](images/all-layers.png)

1. 27 fields, and more than 11 hours of beam time.
2. **Layers** is empty, which means *all layers*.

Always look at these two numbers before you run. Here, type **3** in **Layers**. Now there is one field, taking about 37 seconds.

## Step 3. Set the dose

Set **Dose** to **300 µC/cm²**, from the dose test, and **Point step** to **20 nm**.

The **Dose factor** line reads *Layer 3: dose factor 0.726 … 1.442 (16 levels)*. The design has already been corrected for the [proximity effect](1-basics.md#dose-how-much-is-enough). Each small piece has its own factor, stored as the GDS datatype, and easyEBL multiplies your dose by it. The edges get more and the middle of wide areas gets less.

## Step 4. Turn on Global Align

![The exposure with four global markers](images/global-settings.png)

1. Tick **Global Align** and set **Markers** to 4. Type the positions, or press **Pick** and click a marker's corner on the plot. The click snaps to the nearest corner.
2. Set **Marker view** to **40 µm**. This is the width of the picture you get of each marker. It must be wide enough to show the marker even when the chip is several µm off.
3. The four markers appear as pink crosses on the plot, inside the green field.

**How many markers?** Two are enough for shift, rotation and scale. Use four when you can: they also measure stretch and shear, and one poor click does less harm.

## Step 5. Run

Check the field setting as in Example 1 (**300 pA**, **Measure**, **Measure at centre**), then press **Run**. easyEBL focuses on the grid (or asks you to, if you switched that off); accept the calibration and wait for the current measurement.

This time the grid is nearly sharp at once, as you see if you focus by hand: easyEBL starts at the focus you used on it before.

![The first focus prompt of the second run](images/focus-second-run.png)

> **Already calibrated today, with the same beam and focus?** You can set *Beam calibration* to **Use stored** and skip the grid.

## Step 6. Click the markers

easyEBL moves to the field, zooms in to where marker 1 *should* be, and waits. **It does not start scanning by itself**, because scanning exposes resist.

1. Set the scan speed to **Slow 1** and press **Single**. Wait for the whole picture.

   ![Marker 1 before clicking](images/marker1-before.png)

   1. The green crosshair meets at the centre of the picture. For now that is also where the marker was expected.
   2. The touching point of the two squares is the real marker.
   3. This bar shows how far you have moved from the prediction.

2. **Click exactly on the touching point.** The picture re-centres there. Press **Single** again and click once more to refine it.

   ![Marker 1 after clicking](images/marker1-after.png)

   1. The centre of the green crosshair is now on the touching point.
   2. The pink cross stays at the prediction, so you can see the error: about 8 µm.

3. Press **Confirm** (Enter).

Repeat for markers 2, 3 and 4. Each one is predicted better than the last, because easyEBL learns from every click:

| Marker | Distance from the prediction | What easyEBL has learned |
|---|---|---|
| 1 | 7.9 µm | Nothing yet |
| 2 | 1.6 µm | The shift |
| 3 | 0.05 µm | The shift, rotation and scale |
| 4 | 0.1 µm | Also stretch and shear |

![Marker 3 is already almost centred](images/marker3-before.png)

Then it asks for **all four again**. This is a check: if both rounds agree within the *Alignment tolerance* (0.5 µm), it goes on. If not, it asks:

- **Repeat:** do one more round. Choose this first.
- **Continue anyway:** only if you understand why they differ.
- **Abort:** stop without writing.

**Tips for good clicks**

- Take as few pictures as you can. At this zoom and current, each Slow 1 picture gives the resist about 39 µC/cm².
- Use a *slow* scan speed. Fast scans shift the picture slightly sideways.
- Always click the same feature. The touching point is better than the middle of a square.

## Step 7. Check the result of the alignment

The contacts are now written. Select the chip to see what was measured, in green:

![The measured chip placement](images/alignment-result.png)

| Value | Measured | True value in the simulator |
|---|---|---|
| Rotation | 4.09 mrad | 4.00 mrad |
| Scale | 1.0000 | 1.0000 |
| rms | 6 nm | |

**What to check:** scale close to 1 (within about 0.001), a rotation that matches how straight the chip looks, and an **rms** well below the overlay you need. With only two markers there is nothing left over to check against, so the rms tells you nothing.

## Step 8. The result

Light areas are developed resist. The gold squares are the markers that were already there.

![The developed contacts and the markers](images/single-result.png)

In the simulator we can measure the true error: the contacts landed **24 nm in X and 9 nm in Y** from where they should be. Without alignment they would have been about 8 µm off.

Look at the corners: **the resist around every marker is cleared too**. That is the dose from the pictures you took. If you now deposit metal, it will stick there as well. This is usually harmless around markers, but never put anything delicate inside the marker view.

## What you learned

- Check the layer, the number of fields and the beam time before running.
- Global alignment measures shift, rotation, scale and shear from markers you click.
- The second round checks your own clicking.
- Marker pictures expose the resist around the markers.

Next: [Example 3, many fields](5-multi-field.md)
