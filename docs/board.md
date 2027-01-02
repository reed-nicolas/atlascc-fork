# Running on the chip

`atlascc run OUT` switches the chip on, programs the FPGA, loads the deployment, runs it, checks every output byte, and switches the chip off.

## What you need

| Part | Used for |
| --- | --- |
| The chip on its carrier, in a SophiaLake FPGA board | The FPGA holds the DDR that the chip runs from |
| Keysight E3631A, 6 V output | Core supply of the chip, over GPIB. Connect nothing to its other outputs, since they switch on and off together. |
| Keysight 81134A, channel 1 | Clock of the chip, over GPIB |
| A LAN to GPIB gateway | Reaches both instruments from the computer |
| USB from the carrier to the computer | JTAG, reset, and UART |
| USB from the FPGA board to the computer | Programs the FPGA and loads the chip over SPI |
| Vivado | Programs the FPGA |

Set channel 1 of the clock generator by hand to a square wave from 0 to 0.9 V with divider 1. atlascc checks this and never changes it. These are the levels that the instrument shows for a 50 Ohm load.

Your user must be allowed to open both USB devices and the UART. If not, ask whoever administers the computer for a udev rule for USB ID `0403:6010`. The computer also needs libusb 1.0, `pgrep`, and `fuser`.

## Settings

Install atlascc on the computer that the board is plugged into, or on a disk that it shares. Then copy the example and fill it in.

```bash
cp board.example.toml board.toml
```

| Setting | Where it comes from |
| --- | --- |
| `supply`, `clock` | The VISA addresses of the two instruments. Put the address of the gateway and the GPIB address that each instrument shows into the example. |
| `fpga` | The USB serial number of the FPGA board. `ls /dev/serial/by-id` shows it at the end of the name with `SophiaLake`, before `-if`. |
| `console` | The UART of the chip, which is the second port of the carrier in `/dev/serial/by-id` |
| `bitstream` | A SophiaLake bitstream with TSI over SPI, for example built from [this bringup-chipyard branch](https://github.com/ucb-ee194-tapeout/bringup-chipyard/pull/14) |
| `vivado` | The path of the `vivado` program |
| `volts`, `mhz` | What `run` and `board on` use without `--volts` and `--mhz` |

`atlascc board status` then shows whether both addresses are right. It only reads.

## One run

```bash
atlascc run out/k32
atlascc run out/k32 --volts 0.95 --mhz 450
```

It worked if the last line starts with `RUN PASS`. The `BOARD` line shows the measured voltage, current, and clock, and the other lines are those of [a run in simulation](deployment.md#run-in-simulation). The folder in the last line has the UART text, the outputs, and the measured voltage and current.

atlascc refuses more than 1.0 V or 500 MHz, and less than 0.7 V or 15 MHz. Before the clock starts, it reads back every setting and measures the voltage.

The supply and the clock are off when the command ends, also after an error or a closed terminal. To stop a run, press Ctrl-C once and wait until the command ends.

If atlascc can't confirm that both are off, it fails with `THE CHIP MAY STILL BE ON`. Then switch off the clock output and the supply output at the instruments. After `kill -9` or a crash of the computer, nothing has switched them off, so run `atlascc board off`.

## Single steps

These are for other tools, and for deployments with `--jtag`, which need the chip to be on already.

| Command | What it does |
| --- | --- |
| `atlascc board on` | Switches the supply and then the clock on. A deployment with `--jtag` is built for 100 MHz, so use `--mhz 100` for it. |
| `atlascc board flash` | Programs the FPGA, resets the chip, and checks the link between them |
| `atlascc board reset` | Resets the chip |
| `atlascc board status` | Shows voltage, current, and clock, and changes nothing |
| `atlascc board off` | Switches the clock and then the supply off |

`on`, `flash`, and `reset` leave the chip on when they succeed and switch it off when they fail after they started. Run `atlascc board off` when you are done, also after `atlascc run` of a deployment with `--jtag`. `atlascc run` from DDR switches the chip on by itself, so it refuses after `atlascc board on`.

## Sharing the board

Only one atlascc can use the board at a time. `run` and `board on` also refuse if the chip is already on, since somebody may be using it. Every command except `status` and `off` refuses while OpenOCD, the Vivado hardware server, or another SPI program is running, or while the UART is open. A refused command changes nothing.

Other tools don't know about atlascc, so tell the others before you start. `atlascc board off` doesn't check whether another tool is using the chip, so ask first.

## Common problems

| Message | What to do |
| --- | --- |
| `the chip is already on` | Ask who uses it. If nobody does, run `atlascc board off`. |
| `clock channel 1 gives` | Somebody changed the clock generator. Set the levels above again. |
| `the supply did not take`, `the supply is on and gives` | The voltage is off, or the current is at the 1 A limit. Check the cables and that the chip sits right. |
| `openocd failed` | The chip doesn't answer over JTAG. Check its USB cable. |
| `vivado failed`, `the FPGA did not start` | Check the USB cable and power of the FPGA board, and `fpga` and `bitstream` in `board.toml`. |
| `SPI link`, `the link to the chip changed` | Check that you may open the USB device of the FPGA board and that the bitstream has TSI over SPI. Then run again. |
| `another atlascc is using the board`, `bench process`, `UART ownership`, `has the SPI link` | Somebody is using the board. Ask them. |
| `did not finish in`, `the timer of the chip does not run`, `did not write its exit word` | Run it again. If it repeats, check the cables and the bitstream. |
| `the FPGA is in use` | Somebody has Vivado connected to it. After a run of your own, atlascc waits up to 30 s for this to end. |
| `UART completion timeout` | The program didn't finish, or `console` is the wrong port. Run it with `--simulate` first. |
| `output differs` | The chip computed something else. Run it again at 1.0 V, and then at a lower clock. |
