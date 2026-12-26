# bluez

`0001-gatt-client-allow-large-attribute-values.patch` fixes HID over GATT for
the OnePlus Pad Pro keyboard (OPK2402).

## Problem

The keyboard's HID Report Map is 516 bytes.  With the negotiated ATT MTU of
517 it is transferred in one ATT Read Response (`Read Response len 516`).
BlueZ 5.88's GATT client keeps the specification limit
`BT_ATT_MAX_VALUE_LEN` (512) in `src/shared/gatt-client.c` and truncates the
value.  The kernel HID parser then stops at the cut item:

```text
hid-multitouch 0005:22D9:3869.0001: item fetching failed at offset 511/512
hid-multitouch 0005:22D9:3869.0001: probe with driver hid-multitouch failed with error -22
```

The keyboard is paired and connected (`org.bluez.Device1 Connected: yes`) but
no input device (`OnePlus Pad Pro Keyboard`) is created, so it cannot type.

The patch raises the long-read limit used by `read_long_op` to 4096 bytes, but
only for the HID Report Map characteristic (`0x2A4B`); all other attributes
keep the stock 512-byte `BT_ATT_MAX_VALUE_LEN`.  A following Read Blob
`Invalid Offset` reply is treated as end-of-value only for that characteristic
and only after more than 512 bytes have already been read, because after the
full 516 bytes BlueZ asks for the next chunk at offset 516 and the keyboard
rejects it.  Errors on the first read (including a nonzero initial offset) are
still reported to the caller.

## Integration

`scripts/install-caihong-bluez-stage.sh` downloads the upstream bluez 5.88
tarball (SHA-256 pinned), applies this patch and builds `bluetoothd` inside the
shared AArch64 build root.  The binary is staged in `caihong-platform` as
`/usr/lib/bluetooth/bluetoothd-caihong`; a vendor drop-in
(`/usr/lib/systemd/system/bluetooth.service.d/10-caihong-bluez.conf`) starts it
through the stock `bluetooth.service`.  The distribution `bluez` package is
not replaced or conflicted with, so package updates and `bluez-utils`
(`bluetoothctl`, `btmon`, ...) keep working.

## Verification

Built on the OnePlus Pad Pro (Arch Linux ARM rootfs, kernel
`7.4.0-g13eb708bbb65`, bluez 5.88, MTU 517) with the same configure flags as
`scripts/install-caihong-bluez-stage.sh`.  The first end-to-end test used a
build of the earlier, broader version of the patch; the final patch was then
applied to the stock 5.88 tarball, built, and tested on the tablet through the
distribution layout:

- stock `/usr/lib/bluetooth/bluetoothd` was restored from the `bluez-5.88-1`
  package and the patched binary was installed as
  `/usr/lib/bluetooth/bluetoothd-caihong` with the vendor drop-in;
- `bluetooth.service` restarted on `bluetoothd-caihong` and the keyboard
  reconnected (HID instance `0005:22D9:3869.0002`);
- the kernel log had no `item fetching failed` / report descriptor errors,
  `hid-multitouch` bound the device and created the keyboard, consumer control
  and touchpad input nodes.

The kernel log shows:

```text
input: OnePlus Pad Pro Keyboard as /devices/virtual/misc/uhid/...
input: OnePlus Pad Pro Keyboard Consumer Control ...
input: OnePlus Pad Pro Keyboard Touchpad ...
hid-multitouch ...: input,hidraw0: BLUETOOTH HID v3.00 Keyboard [OnePlus Pad Pro Keyboard]
```

After removing and re-pairing the keyboard (the first-time pairing path),
BlueZ created the HOG uHID device as `0005:0000:0000.xxxx` because the
deviceinfo PnP ID read failed; `HID_UNIQ=7c:6c:f0:b7:37:8d` was still present,
the kernel log had no `item fetching failed`, and `hid-multitouch` bound it
with the keyboard, consumer control and touchpad input nodes.
`caihong-keyboard-bt` therefore matches the keyboard by `HID_UNIQ` rather than
by the vendor/product part of the HID name.

The same daemon reads the keyboard's state from typed
`org.bluez.Device1` D-Bus boolean properties
(`busctl --system get-property ... Paired` and friends) instead of grepping
`bluetoothctl info` output: BlueZ prints the peer's advertised name verbatim
(newlines included, `str2utf8()` only strips leading/trailing whitespace), so
a nearby device spoofing the keyboard's address could otherwise inject fake
`Paired: yes` / `Blocked: yes` lines and, for example, get its address
recorded as already paired. Before pairing, the peer must advertise the
keyboard's `Name` and `Icon: input-keyboard`; after pairing, the uHID device's
`HID_NAME` must be `OnePlus Pad Pro Keyboard`, otherwise the fresh bond is
removed again instead of being trusted. These advertisement fields are public
and can be copied by a dedicated impersonator, so this raises the bar rather
than authenticating the keyboard.

The `caihong-platform` packaging pipeline itself has not been rebuilt
end-to-end with this script yet.
