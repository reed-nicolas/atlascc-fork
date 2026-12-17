"""Instrument only the board harness before the stock object, binding and exactness gates."""
from pathlib import Path
from atlas_mlir import deployment_link as link
from atlascc.cli import main


def instrument(source):
    changes = [
        ("static void fence(void)", Path(__file__).with_name("counters.c").read_text() + "\nstatic void fence(void)"),
        ("atlas_host_direct_write32,0}", "bench_write,0}"),
        ("atlas_host_set_clock(&host,cycles,0)", "atlas_host_set_clock(&host,bench_clock,0)"),
        ('  emit(RECORD_TAG " STATUS ");',
         '  if(!result && (ambiguous || !samples || samples != host.launches)) result=-101;\n'
         '  emit(RECORD_TAG " STATUS ");'),
        ("  if(result) return 1; fence();", "  if(result) return 1; fence(); report_counters();"),
    ]
    for old, new in changes:
        if source.count(old) != 1:
            raise ValueError(f"unexpected board harness near {old}")
        source = source.replace(old, new)
    return source


if __name__ == "__main__":
    link._HARNESS = instrument(link._HARNESS)
    raise SystemExit(main())
