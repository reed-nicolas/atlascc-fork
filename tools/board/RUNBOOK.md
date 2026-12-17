# Puffin • Dec 18 20:00 to Dec 19 04:00 PST

**GO gate** Friday noon freeze, Sol GO by 18:00. Verify the archive against the approved SHA-256, then compare `sha256sum images/index.json` with `3a084eeaa1d5a3c541def4b0effeb73be9f21f4234b376b36a7888eba4c4a0fc`. Linux x86-64 Python 3.10+. From the bundle run `./bench two_mlp` offline and copy `profile.example.json` to `board.json`. See README.md for fields.

1. **20:00 hands on** Record A2/A3, Puffin and SophiaLake IDs, cable labels, switch positions and default clock. Curtis guide/rev and fixes _____. Carolyn solder and continuity _____. Confirm rails, power and reset order with the board team. Leave the external clock alone.
2. **JTAG smoke** Confirm SoC Dual RS232-HS if00 for OpenOCD only, if01 for UART0. Never open if00 as serial. Enter package, clock Hz, by-id console and pinned OpenOCD path. After confirming Puffin JTAG wiring, run `./bench torchao_linear-jtag --live board.json` (65,536 B host limit). Confirm UART0 8N2 at clock/(divisor+1), JTAG divisor 867 and DDR 4339.
3. **DDR gate** Use LOADING.md with Emma. Record bit path, digest, config, link clock and free DRAM bounds. Confirm FPGA DONE, SophiaLake if01 UART-TSI at 921600, pattern readback and chip DDR hello. Enable both confirmation flags only after success. Stop for SPI, aliases or timeouts.
4. **Exactness first** Run `./bench two_mlp --live board.json`, then torchao_linear, mlp_cumsum_mlp and llama_attention. At each prompt return the hart to clean ROM wait and type READY within 120 s. Require positive EXACT and executed one-byte MISMATCH against Penguin 6184baa. Save Atlas CYCLES, RETIRED, launch count and host rdcycle. Stop on any error and preserve runs/ before reset.
5. **Kits and models** Run the short kits, then tinyllama_k (layer 0 RMSNorm and K projection). **02:15 hard cutoff to start the decoder pair** (TinyLlama layer 0). Reserve 75 min. Run other kits in ascending time only if they fit, defer any that risk the cutoff. If missed, skip decoder. A 16 ms delay per read adds 26.4 min to the pair. Full TinyLlama exceeds 768 MiB. Its raw weight codes alone would take 3.4 h to write once. No optimization pair admitted. Only run measured, reviewed pairs in the noon freeze, identical inputs, board and clock.
6. **03:30 wrap** Save profiles, loader logs, UARTs, results, resets and failures with the digests. Agree safe power state and remote access with the lab owner. After 04:00 continue offline analysis and model comparisons. Remote board work needs a renewed slot.

**35 DDR cases • estimated seconds per ELF** Read down columns. W writes, V writes plus full verification, same for each arm. At 90,000 B/s including 20-byte TSI headers and zero tails, all verified pairs take about 110.1 min before USB delays, resets, execution and output reads. See LOADS.csv for bytes and hashes. Untested on silicon.

| Case | W / V | Case | W / V | Case | W / V |
|---|---:|---|---:|---|---:|
| qlinear_silu | 0.4 / 0.7 | add_inputs | 10.2 / 20.4 | silu_input | 29.0 / 58.0 |
| qlinear_gelu_none | 0.4 / 0.7 | add_residual | 11.1 / 22.1 | mul_inputs | 30.1 / 60.2 |
| qlinear_gelu_tanh | 0.4 / 0.7 | relu | 14.7 / 29.5 | silu | 30.5 / 61.0 |
| two_mlp | 0.4 / 0.8 | affine | 14.8 / 29.7 | mul_gate | 31.6 / 63.2 |
| torchao_linear | 0.5 / 0.9 | relu_after_add | 14.8 / 29.7 | quick_gelu | 31.9 / 63.9 |
| mlp_cumsum_mlp | 0.5 / 1.0 | qconv2d | 16.0 / 31.9 | maxpool | 32.5 / 65.1 |
| qlinear_k32 | 0.7 / 1.4 | qlinear | 16.0 / 32.0 | add_of_products | 32.6 / 65.2 |
| modulate | 5.5 / 11.0 | mul_scalar | 17.1 / 34.2 | add_bias | 115.5 / 230.9 |
| rope | 6.0 / 12.0 | gelu_tanh_input | 17.6 / 35.3 | silu_after_cat | 158.0 / 315.9 |
| attention | 8.1 / 16.1 | gelu_tanh | 18.4 / 36.7 | gelu_tanh_after_bias | 353.8 / 707.6 |
| llama_attention | 8.1 / 16.1 | relu_after_affine | 20.0 / 40.0 | decoder | 575.1 / 1150.2 |
| relu_after_residual | 8.4 / 16.9 | tinyllama_k | 20.7 / 41.4 | | |
