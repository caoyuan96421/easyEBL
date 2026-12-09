# S-3000 stage controller on its own serial port – findings

Status: **incomplete** (2026-12-07). The traffic from the SEM PC to the stage controller has been
captured and decoded. No reply from the controller has been seen yet: the USB–RS232 adapter used
for the tests (COM6, FTDI serial A9P3Z1EPA) does not transmit.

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

So easyEBL doesn't rename R with C2 (when it tried, after a move, R read 5.56° off). It opens
R's soft limits to ±720° at connect, turns R the short way and shows the reading modulo 360. A
short way that would take the coordinate beyond ±360° turns the long way instead, back towards 0.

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

## Next steps

1. Use a working USB–RS232 adapter: check it first with a loopback (bridge pins 2–3, send, expect
   the same bytes back).
2. Through a cross cable (as the SEM PC's), at 4800 8N1, send one framed read:
   `*0D001AH--00R3` CR. Record the reply. Its frame, and whether it echoes the sequence letter,
   is the main unknown.
3. If the reply is unclear, tap both directions while the SEM software drives the stage. Use a
   Y-cable with one PC port receiving each direction and both listen-only; this also shows the
   handshake lines and the start-up replies.
4. Then design the separate stage link in easyEBL:
   * its own port setting and link (worker, queue, polling);
   * framed commands with a sequence letter;
   * no `#STAGE ON/OFF`, relay recovery or E2 handling.

The capture logs are in `logs/com6_sniff.log` (not committed). The test scripts are not kept.
