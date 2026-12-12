---
title: "1. EBL basics"
---

# 1. EBL basics

[Tutorial home](index.md) · Next: [Getting started](2-getting-started.md)

## What EBL does

EBL draws a pattern with a focused beam of electrons, like a very fine pen. The "paper" is a thin film called **resist** that changes where electrons hit it. No mask is needed, so you can change your design whenever you like.

A common way to make metal patterns has five steps:

![Coat, expose, develop, deposit metal, lift off](images/concept-process.png)

easyEBL does step 2. It turns an ordinary scanning electron microscope (SEM) into a pattern writer by steering the beam itself and switching it on and off with a **beam blanker**.

**Remember:** resist cannot tell writing from looking. *Every time you image the resist, you also expose it.* This one fact explains many of the habits in this tutorial.

## Dose: how much is enough

**Dose** is the electric charge you put into each area of resist, in µC/cm².

![Too little, right and too much dose](images/concept-dose.png)

The right dose depends on the resist, its thickness, the substrate, the voltage and the size of the feature. You find it by writing the same pattern at several doses: a **dose test** ([Example 1](3-dose-test.md)).

Electrons also scatter back up from the substrate and expose resist a few µm away. This is the **proximity effect**. A large shape gets extra dose from its own surroundings, while a small isolated one does not, so small features need more dose. Design software can correct for it by giving each piece of the pattern its own dose factor.

## Beam current, dwell time and step

easyEBL fills each shape with a grid of points. The beam waits at each point for the **dwell time**, then moves on by the **point step**.

> dwell time = dose × step² ÷ beam current

With a dose of 300 µC/cm², a 20 nm step and 303 pA, that is 4 µs per point.

easyEBL works this out for you, but only from the beam current it has been told. **If the current is wrong, the dose is wrong by the same factor.** That is why every run measures the current in a **Faraday cup**, a small hole that traps the whole beam.

Current also sets how long a write takes:

> writing time = dose × area ÷ beam current

| | Small current (about 300 pA) | Large current (several nA) |
|---|---|---|
| Beam size | Narrow: use for fine features | Wider: use for large features |
| Speed | Slow | Fast |

## Fields and stitching

The beam can only reach a limited square without moving the sample: the **write field**. In this tutorial it is 500 × 500 µm. For anything larger, the stage moves the sample from field to field.

The stage is only accurate to about a µm, and the beam's own scan is slightly stretched, skewed and bent. Two things correct for this:

- **Beam calibration** measures the scan's distortion on a grid whose spacing is known exactly.
- **Alignment** measures where your chip really is.

## Focus and working distance

The **working distance (WD)** is the distance from the lens to the plane in focus, in mm. Changing the focus changes the WD.

Your chip and the calibration grid sit at slightly different heights. The grid has to be measured at the *same* WD as your chip, because the scan's size depends on the focus. So during a run easyEBL raises or lowers the grid until it is sharp at your chip's WD. This is why it asks you to focus **more than once**:

![Focus on the grid, bring it to the chip's focus, then write](images/concept-focus.png)

**Astigmatism** makes the beam oval instead of round. Details smear in one direction just above focus, and in the other direction just below it. You correct it with the two **STIGMATOR** knobs on the SEM (X and Y).

## Alignment

If the chip already has a pattern, the new layer must land on it. You do this with **alignment markers** made in an earlier step.

![No alignment, global alignment, and global plus local](images/concept-alignment.png)

- **Global alignment** finds the whole chip. Two markers give shift, rotation and scale. Three or four also give stretch and shear.
- **Local alignment** corrects the small shift left in one field, using one marker in that field.

## Coordinates you will see

| Name | Meaning |
|---|---|
| **SCS** | Stage coordinates, in µm. What the stage readout shows |
| **CCS** | Chip coordinates, in µm. The same as your GDS file, plus any offset |
| **Field** | One write field. easyEBL makes one for each cell placed in the top cell of the GDS |

A **GDS** file holds your design. It is made of *layers*, so one file can hold several lithography steps. Each shape also has a *datatype*, which easyEBL can read as a dose factor: datatype 1200 means 1.2 × the dose you type.

Next: [Getting started](2-getting-started.md)
