# Atlas on Puffin • Thursday handoff

**READ** Nicolas's Dec 16 bring-up update supersedes the Dec 1 stuck-bit handover. Serial TL and chip DRAM access work on A2 and A3. Emma supplies Friday's bitstream. No Friday bitstream, clock, port, or silicon result has been verified in this lane.

## Nicolas can forward these four questions to Emma

1. Which bitstream path, SHA-256 and Chipyard config/build revision should we use for Atlas A2/A3 on Puffin?
2. Is TSI on SophiaLake FPGA FTDI if01 UART at 921,600 baud for pyuartsi, or FTDI SPI? SPI needs a different client.
3. What is the serial-TL clock for this build?
4. How large is DRAM from 0x80000000 and which addresses are reserved?

## Recorded path

**MEASURED by the Nov 10 bench team** FPGA-side DRAM write and read. Host pyuartsi → FPGA FTDI if01 UART-TSI → SophiaLake TSI-to-TileLink bridge → FPGA-owned DRAM at 0x80000000. The chip reaches it over serial TL. The plan and atlascc use “spi” for DDR placement. The actual recorded transport is UART. The SoC FTDI if01 carries UART0 separately. **Never open SoC if00 as a serial port.** It is chip JTAG.

**READ** Under Chipyard `.agents/notes/older/nov2026`, see `nov17/lab-spi-survey-results.md` lines 5–40 and 69–76 (BENCH-nov10), `nov24/puffin/SophiaLakeRegProg.ipynb` (UARTTSI at 921600, write_word/read_word at 0x80000000) and `nov24/puffin/BRINGUP-PLAN.md`. With one confirmed SophiaLake if01, a fresh ROM-waiting hart and a disposable test region, the recorded procedure is below. Use the board runner for timed loads. This example overwrites the first word of DRAM.

```sh
export TSI_PORT=$(ls /dev/serial/by-id/*SophiaLake_Bringup_Platform*-if01-port0)
timeout -k 2s 15s python -m pyuartsi --port "$TSI_PORT" --baudrate 921600 --init_write 0x80000000=0x12345678 --init_read 0x80000000
timeout -k 2s 1800s python -m pyuartsi --port "$TSI_PORT" --baudrate 921600 --elf program.elf --load --hart0_msip
```

Use `--fesvr` only for programs needing host service. The kits report over UART0 and signal exit via tohost. They require no syscall server. The Nov 10 parameters ELF reportedly took about nine minutes.

**READ** The survey describes PT_LOAD in 1,024-byte chunks. The [pyuartsi 2026.1.20 wheel](https://pypi.org/project/pyuartsi/2026.1.20/) SHA-256 2548c8601cef710682be47e4932407bbe3665a040cf743557f43acb410befef7 actually iterates addressed SHT_PROGBITS in uart_tsi.py lines 301–322. The runner uses UARTTSI.write_bytes on PT_LOAD physical addresses in 1,024-byte chunks including zero tails, reads back every chunk, then writes 0x80000000 to 0x1000 (64 bit) and 1 to 0x02000000 (32 bit) like __main__.py --hart0_msip. Before each arm restore a clean reset state, including caches and MSIP, waiting in ROM. MSIP alone does not reset a finished hart. Require tohost=1, matching DDR readbacks and a complete, matching UART0 transcript.

## Config evidence • READ

[George Configs](https://github.com/naichenzhao/george/blob/main/fpga/src/main/scala/SophiaLake/Configs.scala) and [HarnessBinders](https://github.com/naichenzhao/george/blob/main/fpga/src/main/scala/SophiaLake/HarnessBinders.scala) are harness references. In George Configs.scala lines 105–112 the live mixins select FTDI SPI despite the preceding UART comment. HarnessBinders.scala defines UART at line 255 and FTDI SPI at 434. This is why Emma must identify Friday’s build. [bringup-chipyard main 245f2a9](https://github.com/ucb-ee194-tapeout/bringup-chipyard/blob/245f2a9d203be685176cc01e26e28029c5593202/fpga/src/main/scala/SophiaLake/Configs.scala) has no Atlas-specific config. [fa26-bringup fa72dea](https://github.com/ucb-ee194-tapeout/bringup-chipyard/blob/fa72dea2c110edca5499ae3ff6cd6e752a94ea87/fpga/src/main/scala/SophiaLake/Configs.scala#L136-L218) defines SophiaLakeFA26Link10MHzPulldownConfig and SophiaLakeFA26PulldownConfig (50 MHz), UART-TSI 921600 and 1 GiB MIG. These are candidates only. The chip-side EE290TapeoutConfig and the historical 10/50 MHz builds do not identify Friday's image or default core clock.

**Untested on silicon here** Verify the programmed build, DONE, reset sequence, UART0 clock/divisor, scratch readbacks with distinct values, and chip-originated DRAM hello before running. Stop for a mismatched interface, address reservation, alias or timeout. Preserve logs and consult the board team before resetting or reflashing.
