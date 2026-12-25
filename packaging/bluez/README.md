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

The patch raises the GATT read limit used by `read_long_op` to 4096 bytes and
treats a following Read Blob `Invalid Offset` error as end-of-value, because
after the full 516 bytes BlueZ asks for the next chunk at offset 516 and the
keyboard rejects it.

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

Built and tested on the OnePlus Pad Pro (Arch Linux ARM rootfs, kernel
`7.4.0-g13eb708bbb65`, bluez 5.88, MTU 517).  With the patched `bluetoothd`
the keyboard connects and the kernel creates:

```text
input: OnePlus Pad Pro Keyboard as /devices/virtual/misc/uhid/...
input: OnePlus Pad Pro Keyboard Consumer Control ...
input: OnePlus Pad Pro Keyboard Touchpad ...
hid-multitouch ...: input,hidraw0: BLUETOOTH HID v3.00 Keyboard [OnePlus Pad Pro Keyboard]
```

The same binary was not rebuilt through the `caihong-platform` pipeline yet;
the build flags match the successful manual build (see
`scripts/install-caihong-bluez-stage.sh`).
