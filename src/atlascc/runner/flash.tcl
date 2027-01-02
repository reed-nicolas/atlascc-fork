# vivado -mode batch -source flash.tcl -tclargs SERIAL BITSTREAM
lassign $argv serial bitstream
open_hw_manager
connect_hw_server -allow_non_jtag
set target [get_hw_targets */${serial}A]
if {[llength $target] != 1} { error "FPGA $serial not found in [get_hw_targets]" }
open_hw_target $target
set device [get_hw_devices -of_objects $target -filter {PART =~ xc7a100t*}]
if {[llength $device] != 1} { error "expected one xc7a100t on $serial, found '$device'" }
current_hw_device $device
set_property PROGRAM.FILE $bitstream $device
program_hw_devices $device
refresh_hw_device $device
puts "DONE=[get_property REGISTER.CONFIG_STATUS.BIT14_DONE_PIN $device]"
close_hw_target
disconnect_hw_server
close_hw_manager
