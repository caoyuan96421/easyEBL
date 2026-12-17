---
title: "S-3000 stage controller on its own serial port – findings"
---

# S-3000 stage controller on its own serial port – findings

Status: **in use by easyEBL** (2026-12-10). The traffic from the SEM PC to the stage
controller was captured and decoded (2026-12-07). On 2026-12-10 the controller answered framed
reads from easyEBL's PC on COM7 (FTDI serial A94F4ASEA), and a Z move of +10 µm and back ran
with its acknowledgements and completion events. The adapter first used (COM6, FTDI serial A9P3Z1EPA) does not transmit.

## Background

Until now easyEBL drove the stage through the SEM's text port (COM4, 9600 8N1): stage lines were
sent as `#uabc …`, and the SEM relayed them only between `#STAGE ON` and `#STAGE OFF`
(see `easyebl/microscope/stage.py`). The goal is to talk to the stage controller on its own
port, so that the SEM and the stage are polled independently and `#STAGE ON/OFF` is no longer
needed.

## What the SEM PC sends to the stage controller

This was captured by plugging a PC port in place of the stage controller on the SEM PC's stage
port and starting the SEM software. Our port only listened, so only the SEM → controller
direction is known.

* **Line settings: 4800 baud, 8 data bits, no parity, 1 stop bit.** At 9600, 2400 or 1200 the
  bytes are garbage; at 4800 they are clean ASCII. It is not 7E1 or 7O1: `*`, `0` and `1` arrive
  with the high bit clear.
* **Handshake:** the SEM PC raises RTS and DTR (our CTS and DSR went high) when its software
  starts, about 35 s before the first line.
* **Frame** (one line per command, CR-terminated):

  ```
  *0D001A <seq> -- <stage command, without '#'> CR
  ```

  * `*0D001A` – fixed: the same for every command and every length (so it is not a length
    field). Probably a start mark plus an address/header.
  * `<seq>` – one letter, one higher per message (H, I, J … R seen).
  * `--` – separator.
  * the stage command – exactly the commands of `easyebl/microscope/s3000/stage.py` without the
    leading `#` (`00R3`, `10O2 1`, …).
* **No reply → retry pacing:** with nothing answering, the SEM sends the next line 10 s later.

### Start-up sequence

These are the lines the SEM software sends while it initialises the stage. The sequence letters
K–M were missed while the listener changed baud rate.

| seq | line | meaning |
|-----|------|---------|
| H | `*0D001AH--00R3` | read X / Y (controller 0, R3: both positions + trackball speed) |
| I | `*0D001AI--10O2 1` | R: limit mode 1, "enhance" (endless rotation) |
| J | `*0D001AJ--20R3` | read Z / T (controller 2) |
| K–M | (not captured) | |
| N | `*0D001AN--00I0 FF0004` | X: trackball sensitivity, mask FF, gain 4 |
| O | `*0D001AO--00R3` | read X / Y |
| P | `*0D001AP--01I0 FF0004` | Y: trackball sensitivity, mask FF, gain 4 |
| Q | `*0D001AQ--00O1 1` | X: trackball speed 1 (medium) |
| R | `*0D001AR--00R3` | read X / Y |

Raw bytes (as received):

```
2a 30 44 30 30 31 41 48 2d 2d 30 30 52 33 0d                    *0D001AH--00R3<CR>
2a 30 44 30 30 31 41 49 2d 2d 31 30 4f 32 20 31 0d              *0D001AI--10O2 1<CR>
2a 30 44 30 30 31 41 4e 2d 2d 30 30 49 30 20 46 46 30 30 30 34 0d  *0D001AN--00I0 FF0004<CR>
```

Note: the SEM puts R into endless-rotation mode (`10O2 1`) at start-up. Tested through COM4
(2026-12-07):

* R's coordinate does not wrap: M0 to 370.5° turned R up through 360° and read back 370.5°.
* It is signed, 24-bit two's complement: M0 `FFF8C7` turned R to −1° the short way.
* The soft limits refuse targets past them with E1, and each is checked only in its direction. The
  SEM leaves the lower one (I3) somewhere between 30° and 35.3°, so any turn down to below that
  was refused. I2 is at least 370.5°. `#10I3 <hex>` / `#10I2 <hex>` set them; they can't be read back.
* C2 on R doesn't reliably set the value sent (2026-12-08). Usually it keeps the low 16 bits of
  the current coordinate and changes only the bits above. The result is the value nearest the
  one sent with the current low 16 bits: from `FFF8C7` (−1°), C2 `0A20EF` (359°) gave
  `09F8C7` (353.44°), and C2 `000000` left `FFF8C7`. A few C2s did set the exact value
  (`FFFFFD` → `0A2825`, `09F8CE` → `FFF8C6`), and the condition for that wasn't found. No
  motion happens either way; only the reading is wrong.

So easyEBL doesn't rename R with C2 (when it tried, after a move, R read 5.56° off).

**The controller wraps R itself** in the enhance mode as the manual says (section 13.8): `10I2 0A2827` (360° less one
pulse), `10I3 000000`, then `10O2 1` (tested 2026-12-17 on COM7). Its coordinate then stays within 0 … 360°, also
during a move, and targets beyond that are taken either way: it turns by the target less the present coordinate
(350° → 370°: +20°, reads 10°; 20° → −10°: −30°, reads 350°; 5° → 725°: two turns). The tests above had the mode
on but other limits. easyEBL sets this at connect.

## What the controller answers (2026-12-10, COM7)

Same line settings (4800 8N1, RTS and DTR raised; the controller's side raises our CTS). Only
reads were sent. Bare commands (`00R3` CR, no frame) get **no** reply; framed ones do.

| sent | received |
|------|----------|
| `*0D001AH--00R3` | `*0C010AH--0Q1CD8D20C487F0` |
| `*0D001AI--20R3` | `*0C010AI--2Q0932100000881` |
| `*0D001AJ--10R1` | `*0C010AJ--1P0001BC` |
| `*0D001AM--10R3` | `*0C010AM--1Q0001BC8A19E30` |
| `*0D001AN--00R1` | `*0C010AN--0P1CD8D2` |
| `*0D001AK--00R0` | `*0D010AB--00A` then `*0C010AK--0E0` |
| `*0D001AL--20R4` | `*0D010AC--20L` then `*0C010AL--2E0` |

* **The reply to a command** is `*0C010A` + **the command's own sequence letter** + `--` + the
  reply line. The payloads are exactly the lines the SEM used to relay, so the parser in
  `easyebl/microscope/s3000/stage.py` reads them unchanged (`0Q1CD8D20C487F0`: X `1CD8D2`,
  Y `0C487F`; `2Q093210…`: Z `093210` = 27 000 µm).
* **Lines the controller sends on its own count** use `*0D010A` + **the controller's own
  sequence letter** (B, C … here) – R0's limit-sensor line and R4's touch-sensor line came this
  way, before the `uE0` acknowledgement, which is a reply (`*0C010A` + our letter). So
  `*0D` = a message that starts an exchange, `*0C` = its answer; `001` / `010` = which side sent
  it. The motion events (`ua0` …) will most likely come as `*0D010A` lines too (not yet seen).
* Not known yet: whether the controller expects the PC to answer its `*0D010A` lines (the SEM PC
  may acknowledge them with `*0C001A<its letter>--…`), and what it does if nobody does. It did
  not repeat B or C. The first time the port was opened, a leftover `…10AU--2Q0932100000881`
  (with two garbled header bytes) was waiting – probably a reply addressed to the SEM PC.
* The sequence letters wrap at some point (A … Z?) – not yet seen.

## A move on this link (2026-12-10, COM7)

Z +10 µm (223 pulses) and back, T re-targeted where it was (C0 starts both motors of
controller 2). Times are seconds from opening the port.

```
 1.24 TX *0D001AV--20M0 093210        Z target
 1.43 RX *0C010AV--2E0                accepted
 3.30 TX *0D001AW--21M0 000088        T target (unchanged)
 3.48 RX *0C010AW--2E0
 5.35 TX *0D001AX--20C0               start controller 2
 5.48 RX *0C010AX--2E0                accepted
 5.54 RX *0D010AH--210                T: normal completion (ua0)
 5.73 RX *0D010AI--200                Z: normal completion, 0.25 s after C0
 6.98 RX *0C010AY--2Q0932100000881    Z read 093210 = on target at once (and on 4 more reads)
 7.85 RX *0C010AD--2E0                S2 (motors free) accepted
```

* **Motion events** (`uaN`: 0 done, 4 halted, …) come as controller-initiated lines,
  `*0D010A` + the controller's own letter. An S0 sent after the move had already ended still
  answered `E0` and then `*0D010A…--204` (halted).
* **Nothing has to be acknowledged:** the controller's own lines (D … I) were never answered
  and none was repeated. Its letter keeps counting across port openings (B, C, then D … I).
* **Sequence letters:** after Z the PC sent A, B, C … and the controller answered them normally,
  so the PC's letter wraps Z → A (whether it may repeat a recent letter is not known; it only
  has to differ from the previous one as far as seen).
* **Round trip:** a reply arrives 0.13–0.19 s after the command – much faster than through the
  SEM relay (0.25–1 s).
* After this 10 µm move Z read exactly on target straight after `ua0`. The 17–25 µm shortfall
  seen on ~300 µm moves through the SEM (2026-12-08) was not reproduced with this small move.

## Reading during a move (2026-12-10, COM7)

Z 27 000 → 26 700 µm and back, then X +500 µm and back. After C0, the PC sent R3 / R3 / R1 to
all three controllers back to back until the move's completion event:

* **Every read was answered during the move**, also on the moving controller, and the moving
  axis read its live position (Z `093212` → `093155` → `091A4A` → done at `0917E8`; X `1CD8D2` →
  `1CDBEC` → `1D0A54` → done at `1D0AD2`). The other controllers answered as usual.
* **The completion events still came**, between the replies (`*0D010A…--200`, `--000`); no
  read was lost or late because of them.
* Each 300–500 µm move took 0.93–0.96 s from C0 to its event; a reply came 0.13–0.19 s after
  its read.
* After the event, X read exactly on target at once. Z read 6 and 20 pulses (0.3 and 0.9 µm)
  short at once and exactly on target 0.5 s later.
* The PC's letters wrapped Z → A again without trouble.

So polling can go on during a move on this link.

## Cabling

* The SEM PC ↔ stage controller cable is a **cross (null-modem) cable**: pins 2 ↔ 3 (RxD/TxD)
  and 7 ↔ 8 (on DB-9: RTS ↔ CTS) are crossed. So the controller probably uses RTS/CTS.
* To stand in for the SEM PC, our port needs the same wiring as the SEM PC's: a cross cable
  (or straight cable + null modem).

## Tests that got no reply (and why)

All of these sent **only reads** (R1 / R3); nothing moved.

* COM6 straight to the controller, and with a null modem: 1200 … 38400 baud, 8N1 / 7E1 / 7O1 / 8E1,
  1 or 2 stop bits, CR / LF / CR LF, framed and bare (`00R3`, `#00R3`), RTS/CTS and DSR/DTR on
  and off. No byte came back. The controller was also frozen for part of this time and was
  rebooted.
* **Loopback on COM6** (pins 2–3 bridged at its plug): bytes leave the adapter (its send buffer
  empties) but none come back, at 4800 or 9600. **COM6's transmit is broken**, so the
  controller has probably never received anything; the tests above say nothing about the
  controller.

## In easyEBL (2026-12-10)

The stage now runs on this link: `FramedLineChannel` (`easyebl/microscope/s3000/channel.py`) frames
and unframes the lines and matches answers by letter; the stage has its own `MicroscopeLink`
(worker, queue, poller, state, Resync, failure log), polls X/Y, Z/T and R back to back also during
moves, tries a read with no answer again after 10 s (three tries), and sends the start-up settings
(`10I2 0A2827`, `10I3 000000`, `10O2 1`, T soft limits −0.5° … 60°, T speed 4°/s, trackball gain and speed) when it connects.  Checked on COM7 the same
day: start-up accepted, a poll round ≈ 0.5 s, live positions during Z / X
moves, the X approach from below, STOP mid-move in 0.45 s, no late answers.

The capture logs and the test scripts are not kept.

## T would not tilt down (2026-12-15, COM7)

T moved up but every downward target was refused with E1, and R0 on T read `21C` (beyond CCW). It
looked like a stuck limit switch, but it was T's lower soft limit (I3): the controller held a value
above 18° (from 23°, even 18° was refused). `21I3 000000` let T step down to 0° normally.

* T's coordinate is signed, like R's: with I3 `FFF91C` (−0.5°), `M0 FFFC8E` took T to −0.25° and it
  read back `FFFC8E`; setting that I3 at 0.03° gave the event `217` (within CCW limit) at once.
* easyEBL now sets T's soft limits to −0.5° … 60° (`21I2 033AE0`, `21I3 FFF91C`) at connect.
* The controller keeps its position counts through a power cycle (all five unchanged).
* There is no homing command: only C2 renames the present count.
* In limit mode 1 (`21O2 1`) T once stopped with event `219` (motor error, no encoder return) and
  the top byte of its count jumped (0x00 → 0x12). After the T cable was reseated, T moved normally,
  and leaving the CW limit brought the count back to a sane value. Don't use `21O2 1`.

### T stopped part way: overcurrent

With the limits fixed, T often stopped in the middle of a move up: event `218` (overcurrent
protection), always while slowing down (0 → 55° stopped at 27.7°, the middle; 27.7 → 55° at
54.3°). The controller's own speed, from the timing, is about 7°/s with a short ramp. With
`21I1 <speed> <ramp>` (pulses/s, 10 ms units) at 3°/s / 0.5 s and 5°/s / 1 s, 0 ↔ 55° ran clean
every time. easyEBL sets 4°/s with a 1 s ramp (`21I1 003720 000064`) at connect.
