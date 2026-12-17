# Puffin • Dec 18 20:00 to Dec 19 04:00 PST

**Host and GO** Linux x86-64, Python 3.10+, approved OpenOCD absolute path for JTAG. SPI needs bundled PyFtdi 0.56.0 and PyUSB 1.3.1, host libusb 1.x and udev read/write access to the FPGA adapter. Once Nicolas names the host, verify the approved archive, unpack fresh, check `sha256sum images/index.json` against `3a084eeaa1d5a3c541def4b0effeb73be9f21f4234b376b36a7888eba4c4a0fc` and rehearse `./bench two_mlp` offline. Friday noon freeze, Sol GO by 18:00.

1. **20:00 hands on** Record A2/A3, Puffin and SophiaLake IDs, cables, switches and default clock. Curtis guide and fixes _____. Carolyn solder and continuity _____. Confirm rails, power and reset order. Leave the external clock alone.
2. **JTAG smoke** Copy profile.example.json to board.json. Set package, clock Hz, verified OpenOCD path and SoC Dual RS232-HS if01 by-id UART0. Never use if00 as serial. Confirm Puffin wiring and UART0 8N2 at clock/(divisor+1), JTAG divisor 867 and DDR 4339. Run `./bench torchao_linear-jtag --live board.json` (65,536 B host limit).
3. **Select one DDR link for steps 4–5** Record Emma's bitstream SHA-256, config, serial-TL clock and free DRAM. Check FPGA DONE. Set `ddr_transport` as below. Follow LOADING.md and README.md. Confirm scratch readback, boot procedure and chip DDR hello before enabling the selected confirmed flag and chip_ddr_test_passed.
   - **UART** Set `uart_tsi`, SophiaLake FPGA if01 by-id, 921600 baud. With lab permission set and verify 1 ms on that FPGA tty only. From the bundle, with TSI_PORT set to its confirmed by-id path, run the command below. A 16 ms delay per read adds 26.4 min per decoder pair.
   - **SPI** Set `spi_tsi`, FPGA USB port chain and serial, interface 2 (B), confirmed clock_hz, mode 0, CS0 and boot `entry_msip` or `msip_only`. The runner uses FTDI USB control requests to set the latency timer to 1 ms and read it back. Never use a default FTDI URL.
4. **Exactness first** Run `./bench two_mlp --live board.json`, then torchao_linear, mlp_cumsum_mlp and llama_attention. Reset to clean ROM wait before each DDR arm and type READY within 120 s. Require EXACT and executed one-byte MISMATCH against Penguin 6184baa. Save Atlas CYCLES, RETIRED, launches and host rdcycle. Stop on any error and preserve runs/ before reset.
5. **Kits and models** Short kits then tinyllama_k (layer 0 RMSNorm and K projection). **02:15 hard cutoff to start decoder pair**. Reserve 75 min, defer kits or skip decoder if late. Full TinyLlama weight codes alone take an estimated 3.4 h UART or 15 min SPI to write once. They exceed the 805,306,368 B window. More DRAM requires a revised mapping and requalification. No optimization pair admitted. Use only measured, reviewed pairs in the freeze at identical inputs and clock.
6. **03:30 wrap** Save profile, hashes, loader logs, UARTs, results, resets and failures. Agree safe power state and remote access. Continue offline comparisons after 04:00. Further board work needs a renewed slot.

**UART only • latency** Use an authorized lab shell with write access. Stop if verification fails.

```sh
dev=$(PYTHONPATH=repos/atlascc/tools/board python3 -B -c 'import sys,tsi; print(tsi.port(sys.argv[1], True))' "$TSI_PORT") &&
timer="/sys/bus/usb-serial/devices/${dev##*/}/latency_timer" &&
printf '1\n' >"$timer" && grep -x 1 "$timer"
```

**35 DDR cases • estimated verified seconds per ELF** Read down columns. Both arms use equal transfers. UART at 90,000 B/s totals 110.1 min for all pairs. SPI at 10 MHz totals 8.0 min with entry_msip. These estimates include packet overhead and zero fill. Add USB delays, reset, execution and output reads. LOADS.csv includes write-only times and ELF hashes. Untested on silicon.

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
