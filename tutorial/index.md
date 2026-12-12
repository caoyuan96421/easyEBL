---
title: "easyEBL tutorial"
---

# easyEBL tutorial

Learn electron-beam lithography (EBL) with easyEBL, from a first dose test to a 27-field pattern aligned to existing markers. You need no EBL experience and no microscope: every example runs on a **simulated instrument** that goes out of focus, drifts off position and over-exposes resist much like the real one.

![What you will write: a multi-field pattern aligned to markers](images/multi-result.png)

## Read in this order

| | Page | What you learn | Time |
|---|---|---|---|
| 1 | [EBL basics](1-basics.md) | Dose, beam current, fields, focus and alignment | 15 min |
| 2 | [Getting started](2-getting-started.md) | Start the simulated instrument and find your way around the window | 10 min |
| 3 | [Example 1: dose test](3-dose-test.md) | Focus, beam calibration, beam current, and a 4 × 3 dose array. No alignment | 45 min |
| 4 | [Example 2: one field with global alignment](4-single-field.md) | Write fine contacts onto a chip that already has markers | 30 min |
| 5 | [Example 3: many fields with global and local alignment](5-multi-field.md) | Write bond pads across 27 fields | 60 min |

## On the real instrument

- [**Standard operating procedure**](SOP.md): the checklist to keep next to the microscope.
- [**Troubleshooting and glossary**](troubleshooting.md): what went wrong, and what the words mean.

Get trained by your lab's instrument owner before you use the real microscope. The simulator cannot teach sample loading, vacuum, or how close the sample may come to the lens.

## For AI assistants

[docs/DETAILS.md](../DETAILS.md) is a dense technical reference to how easyEBL works inside, written for AI agents that answer users' questions. People will usually find the pages above easier.

## About the simulated results

The screenshots come from real runs of easyEBL on its simulators, with the sample in [`examples/tutorial/simulated_lab.py`](https://github.com/caoyuan96421/easyEBL/blob/main/examples/tutorial/simulated_lab.py). The software is the real thing; the physics is simplified. In particular:

- The "developed" pictures use a simple resist model. **Do not copy doses from this tutorial.** Your resist, thickness, substrate and voltage need their own dose test.
- The screenshots show easyEBL 0.9.5.
- The simulated beam has the same sharpness at every current. A real high-current beam is wider.
