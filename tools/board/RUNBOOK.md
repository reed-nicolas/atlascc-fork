# Puffin • Dec 18 20:00 to Dec 19 04:00 PST

**Before the slot** Nicolas runs the LOADING.md checklist locally as his user on bwrc-lab01 (Linux x86-64). Require approval, Python 3.10+, matching archive and index SHA-256 `3a084eeaa1d5a3c541def4b0effeb73be9f21f4234b376b36a7888eba4c4a0fc` and offline `./bench two_mlp` EXACT then MISMATCH. SPI needs bundled PyFtdi 0.56.0 and PyUSB 1.3.1, host libusb 1.x and udev read/write access.

1. **20:00 before smoke** Record A2/A3, Puffin and SophiaLake IDs, Curtis fixes _____ and Carolyn solder/continuity _____. With power off check R30 fitted, R28 open, P1 empty and approved switches. Have the board team confirm rails, reset route and pinout, program Emma’s verified bitstream, check DONE and recheck VIO. Confirm Si5351 programming over I²C, measure CLK_IN_TP Hz and check CLK_OUT_TP after post-flash reset. Require clean ROM wait per Emma. Copy profile.example.json to board.json. Record package, measured default_clock_hz, config, bitstream SHA-256, serial_tl_hz and usable DRAM.
2. **Optional JTAG** Require exactly one 0403:6010 Dual RS232-HS in `lsusb -v`, with UART0 on its if01 by-id. Never open if00 as serial. Check 8N2 at core Hz / 868 for JTAG or / 4340 for DDR. Skip smoke if identity, wiring, speed, libraries or pinned binary uncertain. Resolve UART0 ambiguity before DDR. Use conda-forge linux-64 openocd-0.12.0-h6376dc9_0, SHA-256 `37be76bfaaaa8c9e57ad70a6130eb7420ead18ebc65aede1399c2eafd36fdb5b`. Set absolute path and run `./bench torchao_linear-jtag --live board.json` (65,536 B limit).
3. **SPI TSI by default** Confirm Emma’s FTDI SPI TSI build. Keep `ddr_transport` at `spi_tsi`. Enter FPGA USB path, serial, interface 2 (B), confirmed clock_hz, mode 0 and CS0. PyFtdi sets and checks 16 ms via FTDI USB control requests. For a confirmed **UART-TSI fallback** select `uart_tsi`, SophiaLake FPGA if01 by-id, 921600 baud and verified tty latency_timer 1 ms per LOADING.md. Keep cables fixed. Set the selected link’s boot to Emma’s `entry_msip` or `msip_only`, confirm only that link and leave chip_ddr_test_passed false.
4. **DDR hello on either link** Run `./bench two_mlp --live board.json`. The runner announces each arm’s execution limit before loading. The execution timer starts after hart0 MSIP. Allow 30 s for hello. Examples and kits get 2 s per sealed launch, bounded to 30–300 s and capped by run_seconds. Only decoder and tinyllama_k use the full 3600 s default. Silicon timing is unmeasured. Ctrl-C stops a stalled worker. At every prompt reset to clean ROM wait, then type READY within 120 s. Expect full PT_LOAD readback, hart0 MSIP, tohost=1, two matching DDR reads, UART STATUS 0, LAUNCHES 1 and COMPLETE. Require EXACT then executed one-byte MISMATCH against Penguin 6184baa. Only then set chip_ddr_test_passed true. On any error stop, preserve runs/, check link, clock, boot and DRAM with Emma, reset and repeat hello with flag false.
5. **Models before kits** Run `./bench tinyllama_k --live board.json` immediately, then `./bench decoder --live board.json`. Set the selected link’s `load_seconds` before **each pair**. These latest positive / negative starts reserve both pairs through 03:30.
   - **SPI at 10 MHz** Set 60 s for tinyllama_k (3.01 s estimated verified load per arm), start by **23:00 / 00:05**. Set 300 s for decoder (83.53 s estimated), start by **01:10 / 02:20**. Reserve 65 and 70 min per arm respectively.
   - **UART fallback** Set 120 s for tinyllama_k (41.4 s estimated), start by **21:48 / 22:54**. Set 2400 s for decoder (1150.2 s estimated), start by **00:00 / 01:45**. Reserve 66 and 105 min per arm respectively.
   - Each arm includes 120 s reset, the selected load limit, 3600 s execution, up to 45 s output and margin. Check measured verified throughput first. For longer limits, including an unchanged 2400 s profile, advance starts by the extra time for every remaining arm or skip. Restore the normal load budget for kits. Fill spare time with torchao_linear, mlp_cumsum_mlp, llama_attention and kits that fit. No optimization pair admitted. Full TinyLlama exceeds 768 MiB.
6. **03:30 wrap** Save hashes, profiles, resets, loader logs, UARTs, Atlas CYCLES, RETIRED, launches, host rdcycle and failures. Confirm safe power state. Continue offline comparisons remotely after 04:00. Further board work requires a renewed slot.

**35 DDR cases • estimated verified seconds per ELF** Read down columns. SPI at 10 MHz totals 8.0 min with entry_msip for all pairs. UART at 90,000 B/s totals 110.1 min. Add USB delays, reset, execution and output reads. An extra 16 ms per read adds 26.4 min per decoder pair. LOADS.csv includes write-only times and ELF hashes. Untested on silicon.

| Case | SPI / UART | Case | SPI / UART | Case | SPI / UART |
|---|---:|---|---:|---|---:|
| qlinear_silu | 0.05 / 0.7 | add_inputs | 1.48 / 20.4 | silu_input | 4.21 / 58.0 |
| qlinear_gelu_none | 0.05 / 0.7 | add_residual | 1.61 / 22.1 | mul_inputs | 4.37 / 60.2 |
| qlinear_gelu_tanh | 0.05 / 0.7 | relu | 2.14 / 29.5 | silu | 4.43 / 61.0 |
| two_mlp | 0.06 / 0.8 | affine | 2.15 / 29.7 | mul_gate | 4.59 / 63.2 |
| torchao_linear | 0.07 / 0.9 | relu_after_add | 2.16 / 29.7 | quick_gelu | 4.64 / 63.9 |
| mlp_cumsum_mlp | 0.07 / 1.0 | qconv2d | 2.32 / 31.9 | maxpool | 4.73 / 65.1 |
| qlinear_k32 | 0.10 / 1.4 | qlinear | 2.33 / 32.0 | add_of_products | 4.74 / 65.2 |
| modulate | 0.80 / 11.0 | mul_scalar | 2.48 / 34.2 | add_bias | 16.77 / 230.9 |
| rope | 0.87 / 12.0 | gelu_tanh_input | 2.56 / 35.3 | silu_after_cat | 22.94 / 315.9 |
| attention | 1.17 / 16.1 | gelu_tanh | 2.67 / 36.7 | gelu_tanh_after_bias | 51.38 / 707.6 |
| llama_attention | 1.17 / 16.1 | relu_after_affine | 2.90 / 40.0 | decoder | 83.53 / 1150.2 |
| relu_after_residual | 1.23 / 16.9 | tinyllama_k | 3.01 / 41.4 | | |
