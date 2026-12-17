# Atlas on Puffin • Thursday handoff

**READ** Nicolas's Dec 16 bring-up update supersedes the Dec 1 stuck-bit handover. Serial TL and chip DRAM access work on A2 and A3. Emma supplies Friday's bitstream. No Friday bitstream, clock, port, or silicon result has been verified in this lane.

## Six questions for Emma

1. Can you confirm Friday’s bitstream has the FTDI SPI TSI client on FPGA channel B? Which FTDI serial, SCK in Hz and CS should we use? Does ROM require the 64-bit entry write at 0x1000 then hart0 MSIP (`entry_msip`) or MSIP alone (`msip_only`)? UART-TSI at 921600 is the fallback only if you confirm that build.
2. Which bitstream, SHA-256, Chipyard config and build revision for A2/A3 on Puffin? Who checks pin constraints, reset routing, DONE and VIO after flashing?
3. What is the serial-TL frequency for that build?
4. How much DRAM is accessible from 0x80000000? Where is the first reservation or alias?
5. Who programs the Si5351 over I²C, in which order relative to flash and reset, to what core Hz and how do we verify it? We need measured default_clock_hz for UART0 baud and clock-based JTAG timeout. DDR now has its own wall deadline.
6. What exact controls, pulse sequence and observable ROM-wait indication restore a clean hart, caches and cleared MSIP after flash and between **every** DDR arm? What survives that reset? Confirm the address, boot sequence and how to recover from a stalled access.

## Nicolas’s rehearsal on bwrc-lab01

Run locally as your own user on bwrc-lab01 (Linux x86-64, Python 3.10+). The compute hosts cannot SSH there. Stop on a failed check.

- Compare the archive receipt with the approved fork. Run `sha256sum -c Puffin.tar.gz.sha256`, unpack in a fresh directory using the steps below, enter Puffin and match `sha256sum images/index.json` to RUNBOOK.md.
- Run `./bench two_mlp` offline. Expect SPIKE REPLAY with EXACT then MISMATCH.
- Check bundled PyUSB and the native libusb backend with `PYTHONPATH="$PWD/runtime" python3 -BS -c 'import usb.core, usb.backend.libusb1 as u; assert u.get_backend() is not None'`.
- At authorized connection, check the cable map against `lsusb -t` and `lsusb -v -d 0403:6010`. Require one SoC Dual RS232-HS and readable UART0 if01. Set FPGA_USB to the confirmed FPGA node (e.g. /dev/bus/usb/001/007) and run `test -r "$FPGA_USB" && test -w "$FPGA_USB"`. Ask the lab owner for scoped udev access if missing.

<details>
<summary>Unpack the verified archive and replay offline</summary>

```sh
set -eu
sha256sum -c Puffin.tar.gz.sha256
python3 -B - <<'PY'
import pathlib, re, tarfile
pathlib.Path('Puffin').mkdir()
with tarfile.open('Puffin.tar.gz') as archive:
    for item in archive:
        path = pathlib.Path(item.name)
        if (not item.isreg() or path.parts[:1] != ('Puffin',) or '..' in path.parts
                or re.search('hammer|vlsi|tstech16[ci]', item.name, re.I)):
            raise ValueError('unexpected archive member')
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as out:
            out.write(archive.extractfile(item).read())
        path.chmod(item.mode & 0o755)
PY
cd Puffin
sha256sum images/index.json   # compare with RUNBOOK.md
unset PYTHONPATH
./bench two_mlp             # SPIKE REPLAY, EXACT then MISMATCH
PYTHONPATH="$PWD/runtime" python3 -BS -c 'import usb.core, usb.backend.libusb1 as u, pyftdi.spi, pyuartsi; assert u.get_backend() is not None'
```

</details>

**UART fallback only** Set TSI_PORT to the independently verified SophiaLake FPGA if01 by-id path. Check its tty and timer access below. Use only the lab-authorized account, with no other user of this adapter. No changes to UART0 or JTAG.

```sh
set -eu
case "$TSI_PORT" in /dev/serial/by-id/usb-FTDI_SophiaLake_Bringup_Platform*-if01-port0) ;; *) exit 1 ;; esac
dev=$(readlink -f "$TSI_PORT")
[[ "$dev" =~ ^/dev/ttyUSB[0-9]+$ ]]
test -r "$dev" && test -w "$dev" || exit 1
iface=/sys/class/tty/${dev##*/}/device/..
grep -qx 01 "$iface/bInterfaceNumber"
grep -qx 0403 "$iface/../idVendor"
grep -qx 6010 "$iface/../idProduct"
grep -Exq 'SophiaLake[ _]Bringup[ _]Platform' "$iface/../product"
test "$TSI_PORT" = "/dev/serial/by-id/usb-FTDI_SophiaLake_Bringup_Platform_$(cat "$iface/../serial")-if01-port0"
timer=/sys/bus/usb-serial/devices/${dev##*/}/latency_timer
test -r "$timer"
if ! grep -qx 1 "$timer"; then
    test -w "$timer"
    printf '1\n' >"$timer"
fi
grep -x 1 "$timer"
```

Use Bash for the UART check. The runner rechecks the FPGA tty timer before opening. The Linux FTDI serial driver exposes this separate UART setting. A 16 ms delay on each of 49,580 reads per arm would add 26.4 minutes per decoder pair. PyFtdi 0.56.0 warns of data loss below its **MPSSE** default of 16 ms (bundled runtime/pyftdi/ftdi.py lines 689 and 716–718). SPI requests and verifies 16 ms through USB control transfers. Stop for either failed check. Measure actual verified load seconds in each loader log before committing to a long pair.

**Optional JTAG** The atlascc src/atlascc/runner/openocd-builds.json Linux entry pins conda-forge linux-64 `openocd=0.12.0=h6376dc9_0`. Stage with its libraries on bwrc-lab01 if available. Set OPENOCD to the absolute binary path. Require `sha256sum "$OPENOCD"` to equal `37be76bfaaaa8c9e57ad70a6130eb7420ead18ebc65aede1399c2eafd36fdb5b`, then check `ldd "$OPENOCD"` for missing libraries and `timeout 5s "$OPENOCD" --version` for 0.12.0-gc66e1e0-dirty. Skip if missing, ambiguous or unverified, including the sealed Albatross wiring assumptions and 2000 kHz adapter speed on Puffin. DDR uses no OpenOCD.

**Board team before any smoke** READ nov24/puffin/BRINGUP-PLAN.md lines 27, 31 and 51–61. U3 has no guaranteed power-up frequency. With power off check the onboard path R30 fitted, R28 open and P1 empty. Stop for another population. Confirm rails, switches, XDC and reset routing with the team. Have them program Emma's approved image on xc7a100t_0, verify DONE and remeasure VIO. Confirm Si5351 lock and frequency on CLKGEN_BUF_TP and CLK_IN_TP with a scope or counter. After clock setup require a new reset pulse, toggling CLK_OUT_TP and Emma's ROM-wait indication. The earlier plan suggests PC 0x10038 if debug is available. Never infer a clean reset from MSIP or reuse the simulated 500 MHz assumption.

**DDR hello on either link** Use the bundle alone for all runner steps. Fill the selected profile including `boot`, set its confirmed flag and leave chip_ddr_test_passed false. Run `./bench two_mlp --live board.json`. At every prompt reset per Emma and type a fresh READY within 120 s. The full write and readback of all segments at and above 0x80000000 is the scratch check. Only success releases hart0. Look for PT_LOAD, hart0 MSIP sent, tohost=1 and two matching DDR op7_0 reads in each loader log. Both UARTs must show STATUS 0, LAUNCHES 1, HASH op7_0 (positive e494de1c…, negative 92cf75f6…) and COMPLETE. Expect EXACT then MISMATCH. Only then set chip_ddr_test_passed true. No separate diagnostic or FESVR is needed. Stop on failure, save runs/, recheck identity, boot, clock and memory with Emma, reset and repeat hello with the flag false. Repeat after any link or board change.

**DDR decision** Keep the example’s `ddr_transport` set to `spi_tsi` for the default SPI link. Select `uart_tsi` only for Emma’s confirmed fallback, then repeat the DDR hello. Neither is verified on Friday's hardware. Both use the FPGA FT2232H channel B and a separate SoC UART0. Stop on any other wiring, ambiguous identity, unsupported clock, alias or timeout. Keep USB connections fixed. Do not run FTDI probes against JTAG.

## SPI TSI • READ and emulated offline

[George main](https://github.com/naichenzhao/george/blob/main/fpga/src/main/scala/SophiaLake/Configs.scala#L105-L112) selects WithSophiaLakeFTDISPITSI and WithSPITSIClient with both UART mixins commented out. Its [binder](https://github.com/naichenzhao/george/blob/main/fpga/src/main/scala/SophiaLake/HarnessBinders.scala#L434-L453) maps SCK/MOSI/MISO/CSn to T21/U21/V22/AB20. The 30 MHz timing constraint does not establish a working clock. George pins [doihead/testchipip 0e910ea](https://github.com/doihead/testchipip/blob/0e910ea4c5ebd2e0392c33774e21f87bd8bd3688/src/main/scala/tsi/PeripherySPITSI.scala) with SPIToSerial and TSIToTileLink in the FPGA.

The runner uses [doihead/pyuartsi spitsi-refactor 4a5b8dd](https://github.com/doihead/pyuartsi/blob/4a5b8dd60cfee75026ae3f226e989e8395a25e6b/pyuartsi/spi_tsi.py) in a separate namespace. spi_pin.py locks the two original sources and MIT license by SHA-256. It uses the fork's packet codec with PyFtdi 0.56.0, MSB first, mode 0, CS0. **Never use the fork's default ftdi:///1.** The Nov 17 survey line 113 suggests FPGA FT2232H channel B, [PyFtdi interface 2](https://eblot.github.io/pyftdi/urlscheme.html), Linux if01. Both adapters' channel A ports are reserved for JTAG.

Obtain the exact physical USB path from the operator's cable map and `lsusb -t`. For example, bus 1, port 2, downstream port 3 is `1-2.3`. Check the FPGA label against the product and serial at that node before entering them in the SPI profile. The runner checks sysfs VID:PID 0403:6010, product, serial, interface and bus. It matches that device's full port chain and address in PyUSB, rechecks the physical identity and descriptors, then configures only that device's channel B. The SCK must be exactly realizable and the latency timer must read back 16 ms. [PyFtdi installation](https://eblot.github.io/pyftdi/installation.html) describes the native libusb and udev prerequisites. Obtain lab-approved read/write access for the FPGA adapter. Keep Vivado and serial tools off the adapter while SPI is active.

Set the selected link’s `boot` only after Emma confirms the sequence. `entry_msip` writes the 64-bit entry 0x80000000 at 0x1000 then 1 at 0x02000000. `msip_only` skips the first write as in the [fork CLI](https://github.com/doihead/pyuartsi/blob/4a5b8dd60cfee75026ae3f226e989e8395a25e6b/pyuartsi/__main__.py). Both transports write all physical PT_LOADs including zero fill and verify every segment before starting. Each arm requires a clean reset to ROM wait, tohost=1, the predicted DDR hashes and a complete matching UART0 transcript.

**MEASURED offline** verify_spi.py runs the fork and PyFtdi through the loader against an emulated MPSSE device and a PTY replaying Spike UART. It checks commands, payloads, the [RTL 0x88 marker](https://github.com/doihead/testchipip/blob/0e910ea4c5ebd2e0392c33774e21f87bd8bd3688/src/main/scala/spi/SPIToSerial.scala#L95), boot writes and wire counts. USB access, electrical timing, FIFO behavior, reset, ROM and actual throughput require the bench. Prove the link with the guarded hello before larger runs.

## Recorded UART path only

**MEASURED by the Nov 10 bench team** FPGA-side DRAM write and read. Host pyuartsi → FPGA FTDI if01 UART-TSI → SophiaLake TSI-to-TileLink bridge → FPGA-owned DRAM at 0x80000000. The chip reaches it over serial TL. The plan and atlascc use “spi” for DDR placement. The actual recorded transport is UART. The SoC FTDI if01 carries UART0 separately. **Never open SoC if00 as a serial port.** It is chip JTAG.

**READ** Under Chipyard `.agents/notes/older/nov2026`, see `nov17/lab-spi-survey-results.md` lines 5–40 and 69–76 (BENCH-nov10), `nov24/puffin/SophiaLakeRegProg.ipynb` (UARTTSI at 921600, write_word/read_word at 0x80000000) and `nov24/puffin/BRINGUP-PLAN.md`.

**READ** The published pyuartsi 2026.1.20 CLI loops over addressed SHT_PROGBITS (uart_tsi.py lines 301–322). The bundle uses UARTTSI.write_bytes directly for 1,024-byte physical PT_LOAD chunks including zero fill. The original entry_msip transfer estimates conservatively include 28 additional UART bytes when using msip_only.

## Exit visibility • MEASURED offline

Lane evidence/final/exit.log records objdump of __wrap_main for every DDR ELF. Both two_mlp arms execute `slli a5,a0,1` at 0x80001fa8, `ori a5,a5,1`, `sd` to tohost (0x80002940) at 0x80001fb0, then `fence` at 0x80001fb4. After range setup, 0x80001fc8–0x80001fd0 execute `ld`, `addi a5,a5,64`, `bne` over [0x80000000,0x80100000), then `fence` at 0x80001fd4. Decoder stores at 0x8000ea50 to 0x80020700, fences at 0x8000ea54, loops at 0x8000ea68–0x8000ea70 and fences at 0x8000ea74.

The flag can arrive early. Host retries suffice because every output has an independent qualified hash for each arm. Require two consecutive complete matching passes at least 20 ms apart plus the chip UART hashes. A mismatch resets the count. The output deadline stays fixed at 10 s plus twice the output bytes divided by 15,000 B/s. Unavailable or persistently stale data fails closed. This preserves the qualified ELFs.

## Config evidence • READ

[George Configs](https://github.com/naichenzhao/george/blob/main/fpga/src/main/scala/SophiaLake/Configs.scala) and [HarnessBinders](https://github.com/naichenzhao/george/blob/main/fpga/src/main/scala/SophiaLake/HarnessBinders.scala) are harness references. [bringup-chipyard main 245f2a9](https://github.com/ucb-ee194-tapeout/bringup-chipyard/blob/245f2a9d203be685176cc01e26e28029c5593202/fpga/src/main/scala/SophiaLake/Configs.scala) has no Atlas-specific config. [fa26-bringup fa72dea](https://github.com/ucb-ee194-tapeout/bringup-chipyard/blob/fa72dea2c110edca5499ae3ff6cd6e752a94ea87/fpga/src/main/scala/SophiaLake/Configs.scala#L136-L218) defines SophiaLakeFA26Link10MHzPulldownConfig and SophiaLakeFA26PulldownConfig (50 MHz), UART-TSI 921600 and 1 GiB MIG. These are candidates only. The chip-side EE290TapeoutConfig and the historical 10/50 MHz builds do not identify Friday's image or default core clock.
