# Puffin • Dec 18 20:00 to Dec 19 04:00 PST

**Before the slot** Nicolas names the Linux x86-64 host and rehearses LOADING.md from a clean unpack. Require approval, Python 3.10+, matching archive and index SHA-256 `3a084eeaa1d5a3c541def4b0effeb73be9f21f4234b376b36a7888eba4c4a0fc` and offline `./bench two_mlp` EXACT then MISMATCH. SPI needs bundled PyFtdi 0.56.0 and PyUSB 1.3.1, host libusb 1.x and udev read/write access.

1. **20:00 before smoke** Record A2/A3, Puffin and SophiaLake IDs, Curtis fixes _____ and Carolyn solder/continuity _____. With power off check R30 fitted, R28 open, P1 empty and approved switches. Have the board team confirm rails, reset route and pinout, program Emma’s verified bitstream, check DONE and recheck VIO. Confirm Si5351 programming over I²C, measure CLK_IN_TP Hz and check CLK_OUT_TP after post-flash reset. Require clean ROM wait per Emma. Copy profile.example.json to board.json. Record package, measured default_clock_hz, config, bitstream SHA-256, serial_tl_hz and usable DRAM.
2. **Optional JTAG** Require exactly one 0403:6010 Dual RS232-HS in `lsusb -v`, with UART0 on its if01 by-id. Never open if00 as serial. Check 8N2 at core Hz / 868 for JTAG or / 4340 for DDR. Skip smoke if identity, wiring, speed, libraries or pinned binary uncertain. Resolve UART0 ambiguity before DDR. Use conda-forge linux-64 openocd-0.12.0-h6376dc9_0, SHA-256 `37be76bfaaaa8c9e57ad70a6130eb7420ead18ebc65aede1399c2eafd36fdb5b`. Set absolute path and run `./bench torchao_linear-jtag --live board.json` (65,536 B limit).
3. **Choose one DDR link for all remaining steps** Keep cabling fixed. Set ddr_transport, selected link confirmed and its boot to Emma’s `entry_msip` or `msip_only`. Leave chip_ddr_test_passed false. For **uart_tsi** use SophiaLake FPGA if01 by-id, 921600 baud and verified Linux tty latency_timer 1 ms per LOADING.md. For **spi_tsi** enter FPGA USB path, serial, interface 2 (B), exact clock_hz, mode 0 and CS0. PyFtdi sets and checks 16 ms via FTDI USB control requests.
4. **DDR hello on either link** Run `./bench two_mlp --live board.json`. The runner prints the expected execution bound after load for each arm. Allow 30 s for hello. Examples and kits get 2 s per sealed launch, bounded to 30–300 s and capped by run_seconds. Only decoder and tinyllama_k use the full 3600 s default. Silicon timing is unmeasured. Ctrl-C stops a stalled worker. At every prompt reset to clean ROM wait, then type READY within 120 s. Expect full PT_LOAD readback, hart0 MSIP, tohost=1, two matching DDR reads, UART STATUS 0, LAUNCHES 1 and COMPLETE. Require EXACT then executed one-byte MISMATCH against Penguin 6184baa. Only then set chip_ddr_test_passed true. On any error stop, preserve runs/, check link, clock, boot and DRAM with Emma, reset and repeat hello with flag false.
5. **Models before kits** Run `./bench tinyllama_k --live board.json` immediately, then `./bench decoder --live board.json`. Start decoder positive by **00:00**, negative by **01:45** or skip. Reserve 105 min per arm including 120 s reset, 2400 load, 3600 execution, 45 output and margin. Use measured verified load times from the shorter runs. If projected load approaches budget, raise it before starting (7200 s cap per phase) and advance both cutoffs by the added time per remaining arm. Never shorten model waits to fit. Fill spare time with torchao_linear, mlp_cumsum_mlp, llama_attention and kits that fit. No optimization pair admitted. Full TinyLlama exceeds 768 MiB even with SPI.
6. **03:30 wrap** Save hashes, profiles, resets, loader logs, UARTs, Atlas CYCLES, RETIRED, launches, host rdcycle and failures. Confirm safe power state. Continue offline comparisons remotely after 04:00. Further board work requires a renewed slot.

**35 DDR cases • estimated verified seconds per ELF** Read down columns. UART at 90,000 B/s totals 110.1 min for all pairs. SPI at 10 MHz totals 8.0 min with entry_msip. Add USB delays, reset, execution and output reads. An extra 16 ms per read adds 26.4 min per decoder pair. LOADS.csv includes write-only times and ELF hashes. Untested on silicon.

| Case | UART / SPI | Case | UART / SPI | Case | UART / SPI |
|---|---:|---|---:|---|---:|
| qlinear_silu | 0.7 / 0.05 | add_inputs | 20.4 / 1.48 | silu_input | 58.0 / 4.21 |
| qlinear_gelu_none | 0.7 / 0.05 | add_residual | 22.1 / 1.61 | mul_inputs | 60.2 / 4.37 |
| qlinear_gelu_tanh | 0.7 / 0.05 | relu | 29.5 / 2.14 | silu | 61.0 / 4.43 |
| two_mlp | 0.8 / 0.06 | affine | 29.7 / 2.15 | mul_gate | 63.2 / 4.59 |
| torchao_linear | 0.9 / 0.07 | relu_after_add | 29.7 / 2.16 | quick_gelu | 63.9 / 4.64 |
| mlp_cumsum_mlp | 1.0 / 0.07 | qconv2d | 31.9 / 2.32 | maxpool | 65.1 / 4.73 |
| qlinear_k32 | 1.4 / 0.10 | qlinear | 32.0 / 2.33 | add_of_products | 65.2 / 4.74 |
| modulate | 11.0 / 0.80 | mul_scalar | 34.2 / 2.48 | add_bias | 230.9 / 16.77 |
| rope | 12.0 / 0.87 | gelu_tanh_input | 35.3 / 2.56 | silu_after_cat | 315.9 / 22.94 |
| attention | 16.1 / 1.17 | gelu_tanh | 36.7 / 2.67 | gelu_tanh_after_bias | 707.6 / 51.38 |
| llama_attention | 16.1 / 1.17 | relu_after_affine | 40.0 / 2.90 | decoder | 1150.2 / 83.53 |
| relu_after_residual | 16.9 / 1.23 | tinyllama_k | 41.4 / 3.01 | | |
