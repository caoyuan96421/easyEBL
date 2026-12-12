---
title: "5. Example 3: many fields with global and local alignment"
---

# 5. Example 3: many fields with global and local alignment

[Tutorial home](index.md) · Back: [One field](4-single-field.md) · [SOP for the real instrument](SOP.md)

**Goal:** write the bond pads around the chip. They are spread over 10 mm, so they need 27 fields, and the stage moves between them.

**New here:** a larger beam current, a height map, many fields, and local alignment.

## The plan

We use the same file as in Example 2, but write **layer 1**: the bond pads and the marker squares. Writing the markers again is harmless here, because new metal lands on old metal.

### Why change the beam?

At 100 pA this file would take **11 hours 34 minutes**. The pads are large and simple, so they do not need a fine beam. At **5 nA** the beam time is **14 minutes**.

| | Example 2, contacts | Example 3, pads |
|---|---|---|
| Smallest feature | A few µm, precise edges | Tens of µm |
| Beam | 300 pA | 5 nA |
| Point step | 20 nm | 60 nm |

> A new beam means a **new beam calibration, a new current measurement and a new focus**. They belong to one beam setting only.

## Step 1. Focus at several points: the height map

A chip is never perfectly level. Ours is tilted by about 5 µm for each mm, so the focus changes by some 70 µm of WD between the far corners. One focus value is not enough.

1. Recall the **5 nA** preset. Focus and correct the stigmator with the knobs, and press **Update from SEM**.
2. In the chip's **Focus** group choose **Height map**.
3. Go to a marker near a corner of the chip, focus on it and press **Record here**. Repeat at the other corners and near the centre.

![The height map](images/height-map.png)

easyEBL fits a flat plane through the points and uses it to set the focus in every field. Check the line below the table: the **rms** is how well the points agree with the plane. Ours is 0.3 µm. If it is several µm, one of the points was badly focused.

You need at least three points, not in a line. Keep the stage at the same Z for all of them.

## Step 2. Set up the exposure

1. Press **Ctrl+I** and choose the GDS. Type **1** in **Layers**.
2. Set the dose to **300 µC/cm²** and the point step to **60 nm**.
3. Turn on **Global Align** with the same four markers at (±200, ±200) µm.
4. Turn on **Local markers** and add the twelve markers at (±400, ±400), (±1000, ±1000) and (±5000, ±5000) µm. Use **Pick & Add** and click them on the plot, or **Add manually**.

![Global and local markers](images/multi-settings.png)

1. The local markers. The **Field** column shows which field uses each one. A dash would mean that the marker is in no field.
2. The marker view, 40 µm.
3. A warning: 14 fields have no local marker.
4. Pink crosses are global markers, cyan crosses are local ones.
5. The beam time.

### Is that warning a problem?

Not here. Those fields rely on the global alignment alone. Ask yourself whether the error that leaves is acceptable:

- **The global alignment is measured over a small square, 400 µm wide.** A small error in each click becomes a small error in rotation and scale, and its effect grows with the distance from the centre.
- **The stage does not always stop exactly where it says.** After any move it can be off by up to about 1 µm, and only a local marker shows this.

For pads tens of µm wide, an error of 1 µm does not matter. For fine features it would.

**Rule of thumb:** place the global markers as far apart as one field allows, and give local markers to the fields that are far out or need good overlay.

## Step 3. Run

In the field setting choose the **5 nA** preset, **Measure** and **Measure at centre**, with 5000 pA as the typed value. Press **Run**. The warning appears again; choose **Yes**.

1. Focus on the grid and accept the calibration, as before.
2. The current is measured: **5045 pA**.
3. The stage goes to the field with the global markers. Click all four, twice, as in Example 2. That field is written first.
4. Then easyEBL goes through the other fields in order of their names. **In every field that has a local marker, it stops and asks you to click it.**

![A local marker in a far corner](images/local-before.png)

This is a corner field, 7 mm from the centre. The touching point is **1.2 µm** away from the cross. One click removes that error.

These are the errors the local markers found in our run:

| Local markers at | Error before the local click |
|---|---|
| ±400 µm (4 fields) | 0.05 to 0.29 µm |
| ±1000 µm (4 fields) | 0.06 to 1.00 µm |
| ±5000 µm (4 fields) | 0.25 to 1.21 µm |

Most are small, but two fields are off by about 1 µm, and **nothing warned us about them before we looked at the markers.** That is the argument for local alignment.

> **Pictures cost far more at 5 nA.** One Slow 1 picture with a 40 µm view now gives about 650 µC/cm², twice the dose we write with. The area around every marker *will* be cleared. Keep anything delicate out of it, and consider aligning with a small beam instead.

> **Stay near the instrument.** With local markers the run waits for you at each of those fields.

## Step 4. Watch the progress

![Writing the fields](images/multi-writing.png)

1. Finished fields are filled in. The outlines are still to come.
2. The progress, and the time that is left.

**Pause** waits until the field being written is finished. To stop at once, press **Abort**: the fields already written stay written.

## Step 5. The result

![The pads after development](images/multi-result.png)

Light areas are developed resist and gold squares are the markers that were there before. Thin red lines show the design.

We can measure where each field really landed on the simulated chip:

| Fields | Average overlay error | Largest |
|---|---|---|
| Pad fields with a local marker (4) | 0.07 µm | 0.13 µm |
| Pad fields without one (14) | 0.16 µm | **0.99 µm** |

Thirteen of the fourteen fields without a marker are also good, within about 0.25 µm. But one of them, `Field_0019`, is 1 µm off: the stage stopped short there, and no marker was there to catch it. For these pads that is harmless. If that field had held a fine contact, the device could have failed.

**The lesson:** global alignment alone is usually good, but not always. Wherever 1 µm would matter, put a local marker in that field.

## Check your own work

Before you unload a real sample, go through these questions:

- Did every field finish? Look for a tick on each step, and for errors in **Messages**.
- Was the alignment rms small, and did the two rounds agree?
- Did the current stay the same? For long writes, measure it again at the end.
- Did you write down the dose, current, calibration and alignment numbers? You will want them when you look at the result.

## Where to go next

- [The SOP](SOP.md) puts all of this on one checklist.
- [Troubleshooting and glossary](troubleshooting.md)
- Try it yourself: give the simulator a wrong chip origin, skip the stigmator correction, or type the wrong current, and see what happens to the result. Mistakes are free here.
