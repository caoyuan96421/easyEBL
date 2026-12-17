---
title: "Troubleshooting and glossary"
---

# Troubleshooting and glossary

[Tutorial home](index.md) · [SOP](SOP.md)

Look at the **Messages** box first. It usually names the problem. For an unusual message, give its exact text and [docs/DETAILS.md](../DETAILS.md) to an AI assistant.

## Focus and the calibration grid

| What you see | Likely cause | What to do |
|---|---|---|
| The calibration chip but no pattern | Magnification too low: the lines are only 1 µm apart | Go to ×5k, then ×10k |
| Grey image at ×10k | Out of focus | Turn the **FOCUS** knob slowly while watching the WD, up to about 0.5 mm either way. Use dust to see which way is better |
| Focus was good before the run, bad at the prompt | The run moved Z to the field size's height, and recalled the preset's stigmator values | Refocus. Before the next run, focus at the right Z and press **Update from SEM** for the preset |
| Dust is sharp but there is no grid | You are beside the patterned area | Press **Abort**, find the grid, and save it with **Set** beside *Calibration Position* |
| It keeps asking me to focus | Auto focus or stigmation found no peak (the prompt says why; often no detail in view, or more than 1 mm out of focus), or *Use autofocus and auto stigmation* is off: then 2 to 4 rounds are normal. More means that the focus found varies too much | Use fine steps, correct the stigmator in the first round, and do not touch Z |
| Lines look sharp in one direction only | Astigmatism | Focus halfway between the two directions, then turn **STIGMATOR X** and **Y** |
| The stigmator knobs do not change the sharpness, or the image moves sideways | The knobs are set to alignment | Switch the microscope from alignment to stigmator |
| The focus saved is not the one I found | *Set* or *Continue* was pressed before easyEBL had read the knob | Wait until *Focus (WD)* stops changing, then press it again |
| Refused: "no focus (WD) set" | The chip's focus is still 0.0000 mm | Focus on the chip and press **Set** |

## Calibration and current

| What you see | Likely cause | What to do |
|---|---|---|
| Calibration **REFUSED** | Poor focus, dirt, vibration or charging; or the wrong grid pitch | Press **Discard**, then choose **Retry**. Refocus, or try a clean part of the grid |
| Scale or shear very different from last time | Wrong field size or magnification, or the beam changed | Check the field size, then measure again |
| Cup not found | The stage position of the cup is wrong, or it is out of focus | Click the centre of the hole when asked, or abort and correct the position |
| Current far from the preset's name | The name is only a label. Condenser, aperture or gun alignment changed | Find out why before writing |
| The schedule shows "100 pA (ref.)" | Not measured yet: this is the typed value | Normal before a run. Type a realistic value for a better time estimate |

## Magnification and beam delay

| What you see | Likely cause | What to do |
|---|---|---|
| A warning that the magnification was set back | Someone turned the **MAGNIFICATION** knob during the run | Nothing: easyEBL corrected it. Keep off the knob |
| A calibration is refused because the magnification changed | The knob was turned while it was measured | Press **Retry** and keep off the knob |
| "not moved: … has changed since this image" | The magnification, scan rotation or stage changed after the picture you clicked in | Take a new picture, then click |
| "never calibrated: no correction" beside the beam delay | The beam delay was never measured | Ask the instrument owner, or see [Beam delay](SOP.md#beam-delay) |
| Lines start too heavy and end short | Beam delay missing or wrong | Measure it again |

## Alignment

| What you see | Likely cause | What to do |
|---|---|---|
| Marker not in the picture | The chip is further off than the marker view | **Cancel** aborts the run. Then correct the chip's origin, or use a wider **Marker view** |
| The two rounds disagree | An inexact click, or the stage or sample is drifting | Press **Repeat**. If it still disagrees, wait for drift to settle or check the sample clamp |
| Scale far from 1, or a large rms | A wrong marker was clicked, or the marker positions are wrong | **Reset** the alignment and repeat |
| One field is off by about 1 µm, the rest are good | The stage stopped short in that field | Add a local marker to every field where 1 µm matters |
| Outer fields are off, the centre is good | A small error grows with distance from the global markers | Add local markers there |

## After development

| What you see | Likely cause | What to do |
|---|---|---|
| Resist left in all shapes | Dose too low, or the current was lower than measured | Raise the dose; check the current |
| Everything too wide, small gaps closed | Dose too high, or out of focus | Lower the dose; check the chip's focus |
| Good on one side of the chip, poor on the other | The chip is tilted | Use a **Height map** |
| A cleared rectangle that is not in the design | Someone imaged there | Focus and search away from the pattern |
| Fields do not join up | Wrong beam calibration, or no alignment | Measure the calibration again; use local markers |
| Nothing was written | Beam blanked or off, wrong layer, or the wrong place | Check the layers, the high voltage, and the messages of the run |

## Glossary

| Word | Meaning |
|---|---|
| **Astigmatism** | An oval beam, which makes details smear in one direction |
| **Beam blanker** | Switches the beam off the sample quickly, without turning off the high voltage |
| **Beam calibration** | Measures how the scan is stretched, skewed and bent |
| **Beam delay** | How long the beam lags behind its steering signal, in µs |
| **CCS / SCS** | Chip coordinates / stage coordinates |
| **Condenser** | The lens that sets the beam current (*Beam coarse* and *Beam fine*) |
| **Datatype** | A number on each GDS shape. easyEBL reads it as dose factor × 1000 |
| **Dose** | Charge per area, in µC/cm² |
| **Dwell time** | How long the beam waits at each point |
| **Faraday cup** | A hole that traps the whole beam, used to measure its current |
| **Field (write field)** | The square the beam can reach without moving the stage |
| **Field calibration** | Measures the angle between the stage axes and the beam axes. Done rarely, by the instrument owner |
| **GDS** | The file format of the design |
| **Global / local alignment** | Finding the whole chip / correcting one field |
| **Manual controller** | The box of knobs on the SEM: focus, stigmator, magnification, contrast, brightness |
| **mrad** | Milliradian. 1 mrad is 1 µm over 1 mm, or 0.057° |
| **Overlay** | How well a new layer lands on the old one |
| **Point step** | Distance between neighbouring exposure points |
| **ppm** | Parts per million. 1000 ppm is 0.1 %, or 0.5 µm over a 500 µm field |
| **Proximity effect** | Extra dose from electrons scattered back by nearby shapes |
| **Residual / rms** | What is left after a fit / its typical size |
| **Stitching** | Joining neighbouring fields |
| **WD** | Working distance: from the lens to the plane in focus, in mm |
| **Z** | Stage height, in µm |
