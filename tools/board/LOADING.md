# Atlas on Puffin • Thursday handoff

**READ** Nicolas's Dec 16 bring-up update supersedes the Dec 1 stuck-bit handover. Serial TL and chip DRAM access work on A2 and A3. Emma supplies Friday's bitstream. No Friday bitstream, clock, port, or silicon result has been verified in this lane.

## Four questions for Emma

1. Does the Atlas build use UART-TSI at 921,600 baud or FTDI SPI TSI? The runner supports both offline. Please confirm the FPGA FTDI serial, interface and, for SPI, SCK in Hz and CS. Does ROM require writing the entry to 0x1000 before hart0 MSIP, or MSIP alone?
2. Which bitstream path, SHA-256 and Chipyard config/build revision should we use for Atlas A2/A3 on Puffin?
3. What is the serial-TL clock for this build?
4. How large is DRAM from 0x80000000 and which addresses are reserved?

**DDR decision** Set `ddr_transport` in board.json from Emma's answer. Use `uart_tsi` for the recorded FPGA UART link or `spi_tsi` for George's FTDI SPI link. Neither is verified on Friday's hardware. Both use the FPGA FT2232H channel B and a separate SoC UART0. Stop on any other wiring, ambiguous identity, unsupported clock, alias or timeout. Keep USB connections fixed. Do not run FTDI probes against JTAG.

## SPI TSI • READ and emulated offline

[George main](https://github.com/naichenzhao/george/blob/main/fpga/src/main/scala/SophiaLake/Configs.scala#L105-L112) selects WithSophiaLakeFTDISPITSI and WithSPITSIClient with both UART mixins commented out. Its [binder](https://github.com/naichenzhao/george/blob/main/fpga/src/main/scala/SophiaLake/HarnessBinders.scala#L434-L453) maps SCK/MOSI/MISO/CSn to T21/U21/V22/AB20. The 30 MHz timing constraint does not establish a working clock. George pins [doihead/testchipip 0e910ea](https://github.com/doihead/testchipip/blob/0e910ea4c5ebd2e0392c33774e21f87bd8bd3688/src/main/scala/tsi/PeripherySPITSI.scala) with SPIToSerial and TSIToTileLink in the FPGA.

The runner uses [doihead/pyuartsi spitsi-refactor 4a5b8dd](https://github.com/doihead/pyuartsi/blob/4a5b8dd60cfee75026ae3f226e989e8395a25e6b/pyuartsi/spi_tsi.py) in a separate namespace. spi_pin.py locks the two original sources and MIT license by SHA-256. It uses the fork's packet codec with PyFtdi 0.56.0, MSB first, mode 0, CS0. **Never use the fork's default ftdi:///1.** The Nov 17 survey line 113 suggests FPGA FT2232H channel B, [PyFtdi interface 2](https://eblot.github.io/pyftdi/urlscheme.html), Linux if01. Both adapters' channel A ports are reserved for JTAG.

Obtain the exact physical USB path from the operator's cable map and `lsusb -t`. For example, bus 1, port 2, downstream port 3 is `1-2.3`. Check the FPGA label against the product and serial at that node before entering them in the SPI profile. The runner checks sysfs VID:PID 0403:6010, product, serial, interface and bus. It matches that device's full port chain and address in PyUSB, rechecks the physical identity and descriptors, then configures only that device's channel B. The SCK must be exactly realizable and the latency timer must read back 1 ms. [PyFtdi installation](https://eblot.github.io/pyftdi/installation.html) describes the native libusb and udev prerequisites. Obtain lab-approved read/write access for the FPGA adapter. Keep Vivado and serial tools off the adapter while SPI is active.

For SPI set `spi_tsi.boot` only after Emma confirms the sequence. `entry_msip` writes the 64-bit entry 0x80000000 at 0x1000 then 1 at 0x02000000. `msip_only` skips the first write as in the [fork CLI](https://github.com/doihead/pyuartsi/blob/4a5b8dd60cfee75026ae3f226e989e8395a25e6b/pyuartsi/__main__.py). UART uses entry_msip. Both transports write all physical PT_LOADs including zero fill and verify every segment before starting. Each arm requires a clean reset to ROM wait, tohost=1, the predicted DDR hashes and a complete matching UART0 transcript.

**MEASURED offline** verify_spi.py runs the fork and PyFtdi through the loader against an emulated MPSSE device and a PTY replaying Spike UART. It checks commands, payloads, the [RTL 0x88 marker](https://github.com/doihead/testchipip/blob/0e910ea4c5ebd2e0392c33774e21f87bd8bd3688/src/main/scala/spi/SPIToSerial.scala#L95), boot writes and wire counts. USB access, electrical timing, FIFO behavior, reset, ROM and actual throughput require the bench. Confirm scratch patterns and a chip DDR hello with the board team before enabling live runs.

## Recorded UART path only

**MEASURED by the Nov 10 bench team** FPGA-side DRAM write and read. Host pyuartsi → FPGA FTDI if01 UART-TSI → SophiaLake TSI-to-TileLink bridge → FPGA-owned DRAM at 0x80000000. The chip reaches it over serial TL. The plan and atlascc use “spi” for DDR placement. The actual recorded transport is UART. The SoC FTDI if01 carries UART0 separately. **Never open SoC if00 as a serial port.** It is chip JTAG.

**READ** Under Chipyard `.agents/notes/older/nov2026`, see `nov17/lab-spi-survey-results.md` lines 5–40 and 69–76 (BENCH-nov10), `nov24/puffin/SophiaLakeRegProg.ipynb` (UARTTSI at 921600, write_word/read_word at 0x80000000) and `nov24/puffin/BRINGUP-PLAN.md`. Historical commands follow. A by-id name alone cannot confirm the actual USB interface. Verify the resolved FPGA product and interface 01 independently before use, with a fresh ROM-waiting hart and a disposable test region. Use the board runner for timed loads. This example overwrites the first word of DRAM.

```sh
export TSI_PORT=$(ls /dev/serial/by-id/*SophiaLake_Bringup_Platform*-if01-port0)
timeout -k 2s 15s python -m pyuartsi --port "$TSI_PORT" --baudrate 921600 --init_write 0x80000000=0x12345678 --init_read 0x80000000
timeout -k 2s 1800s python -m pyuartsi --port "$TSI_PORT" --baudrate 921600 --elf program.elf --load --hart0_msip
```

Use `--fesvr` only for programs needing host service. The kits report over UART0 and signal exit via tohost. They require no syscall server. The Nov 10 parameters ELF reportedly took about nine minutes.

**READ** The survey describes PT_LOAD in 1,024-byte chunks. The [pyuartsi 2026.1.20 wheel](https://pypi.org/project/pyuartsi/2026.1.20/) SHA-256 2548c8601cef710682be47e4932407bbe3665a040cf743557f43acb410befef7 actually iterates addressed SHT_PROGBITS in uart_tsi.py lines 301–322. The runner uses UARTTSI.write_bytes on PT_LOAD physical addresses in 1,024-byte chunks including zero tails, finishes all segments before reading back every chunk, then writes 0x80000000 to 0x1000 (64 bit) and 1 to 0x02000000 (32 bit) like __main__.py --hart0_msip. Before each arm restore a clean reset state, including caches and MSIP, waiting in ROM. MSIP alone does not reset a finished hart. Require tohost=1, matching DDR readbacks and a complete, matching UART0 transcript.

## Config evidence • READ

[George Configs](https://github.com/naichenzhao/george/blob/main/fpga/src/main/scala/SophiaLake/Configs.scala) and [HarnessBinders](https://github.com/naichenzhao/george/blob/main/fpga/src/main/scala/SophiaLake/HarnessBinders.scala) are harness references. [bringup-chipyard main 245f2a9](https://github.com/ucb-ee194-tapeout/bringup-chipyard/blob/245f2a9d203be685176cc01e26e28029c5593202/fpga/src/main/scala/SophiaLake/Configs.scala) has no Atlas-specific config. [fa26-bringup fa72dea](https://github.com/ucb-ee194-tapeout/bringup-chipyard/blob/fa72dea2c110edca5499ae3ff6cd6e752a94ea87/fpga/src/main/scala/SophiaLake/Configs.scala#L136-L218) defines SophiaLakeFA26Link10MHzPulldownConfig and SophiaLakeFA26PulldownConfig (50 MHz), UART-TSI 921600 and 1 GiB MIG. These are candidates only. The chip-side EE290TapeoutConfig and the historical 10/50 MHz builds do not identify Friday's image or default core clock.

**Untested on silicon here** Verify the programmed build, DONE, reset sequence, UART0 clock/divisor, scratch readbacks with distinct values, and chip-originated DRAM hello before running. Stop for a mismatched interface, address reservation, alias or timeout. Preserve logs and consult the board team before resetting or reflashing.
