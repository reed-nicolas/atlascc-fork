# Final ELF errata checks

**READ** The Chipyard checkout has no top-level notes directory here. Under `.agents/notes` the newest dated directory checked was dec2026/dec14. Relevant guidance is in dec2026/dec4/current_state.md §3.5, older/nov2026/nov29/SATURN-SHUTTLE-FOLLOWUP.md and older/nov2026/nov19/MESSAGE-jonathan-pr4-shuttle24.md. See also STREAMS/SHUTTLE-impact/REPORT.md and atlas-mlir 5f8095e docs/deployment.md.

**MEASURED offline** The guard checks the actual ELF bytes. It walks executable sections, their PT_LOAD mappings, decoded 16/32-bit host words, and each embedded Atlas instruction image. The stock linker also checks trap-vector and startup behavior. For each arm scripts/plant-all.sh runs tools/board/scan.py with --plant in the compiler environment. Each new control copy must trigger the expected diagnostic before any file seal could trigger. The originals stay unchanged. For the final sweep see lane evidence/r3/check.log (72 ELF and scanner identities, including 288 SIE alias refusals), evidence/r3/plant.log and evidence/review/plant-CASE.log. The 36 controls per ELF total 2,592 refusals. These logs are outside the bundle. The scanner source is in the fork at tools/board/scan.py.

| Hazard | Guard and planted controls per ELF |
|---|---|
| Shuttle #19/#25 and #22 | Refuse fence.i, including nonzero immediate, and vfmv.f.s. Two controls. |
| Shuttle #20/#26 | Refuse FP write followed by a conflicting FP load in the issue group. Three controls including compressed loads. |
| Shuttle #24 | Require the interrupt-clearing startup. Refuse CSR writes that can re-enable interrupts. Eighteen controls including CSRRWI and CSRRSI setting MIE (bit 3) or SIE (bit 1, including its mstatus alias) before FP divide or square root. The Nov 19 note confirms an interrupt at commit can corrupt the destination on this chip. The guard conservatively rejects the enable even if individual sources are masked. |
| Saturn and Shuttle #27 | Refuse all host vector compute, setup and memory. Ten controls exercise OP-V, scalar FP sources, widening, masking, divide/sqrt, reduction, conversion, compare, load and store. |
| Unsupported host CSR | Refuse 0x401. One control. |
| FP units PR 19 | Refuse device MXU FP8 pops for either unit. Two controls. |

The scalar rule covers Saturn #74, #88, #92/#113, #95, #96, #101, #102, #106 and #114–117 by excluding the vector instruction families. This is deliberately conservative. An interrupt-enabled debugger, changed code, jumps into instruction interiors or other external state changes are outside the static check. No erratum was exercised on hardware.
