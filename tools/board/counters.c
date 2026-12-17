/* Sample each launch separately. CYCLES free-runs even when halted.
 * The runtime calls the clock after wait_program drops host.active. */
static uint32_t begin_c, begin_r;
static uint64_t begin_host, total_c, total_r, samples;
static int ambiguous;
static uint32_t counter(uintptr_t offset) {
  return atlas_host_direct_read32(0, MERLIN_DEPLOYMENT_CSR_BASE + offset);
}
static void bench_write(void *ctx, uintptr_t addr, uint32_t value) {
  if (addr == MERLIN_DEPLOYMENT_CSR_BASE + ATLAS_CSR_EXEC_CONTROL && value == 1) {
    begin_host = cycles(0);
    begin_r = counter(ATLAS_CSR_RETIRED);
    begin_c = counter(ATLAS_CSR_CYCLES);
  }
  atlas_host_direct_write32(ctx, addr, value);
}
static uint64_t bench_clock(void *ctx) {
  if (!host.active && samples < host.launches) {
    total_c += (uint32_t)(counter(ATLAS_CSR_CYCLES) - begin_c);
    total_r += (uint32_t)(counter(ATLAS_CSR_RETIRED) - begin_r);
    ++samples;
    /* Shared core/Atlas clock. A whole counter period cannot be disambiguated. */
    if (cycles(ctx) - begin_host >= (UINT64_C(1) << 32)) ambiguous = 1;
  }
  return cycles(ctx);
}
static void report_counters(void) {
  emit(RECORD_TAG " DEVICE CYCLES "); number(total_c);
  emit(" RETIRED "); number(total_r);
  emit(" LAUNCHES "); number(samples); emit("\n");
}
