# Caihong SM8650 `s2idle` / CXSD / AOSD Staged Bringup & Testing Guide

This guide describes how to validate Qualcomm SoC deep power collapse (`cxsd` / `aosd`) in `s2idle`, safely retire the three early-bringup kernel command-line flags in `config/caihong-direct-root-cmdline.txt`, and switch the default sleep mode to `mem_sleep_default=s2idle` only once power collapse is confirmed.

> For installations booting from `PARTLABEL=userdata`, apply the same command-line edits to `config/caihong-direct-root-userdata-cmdline.txt` as well.

---

## Stage 1: Verify `s2idle`, CXSD/AOSD, and Genpd State

Before editing any boot command-line flags, test `s2idle` at runtime on the running kernel.

1. Confirm `debugfs` is mounted:
   ```sh
   mountpoint -q /sys/kernel/debug || sudo mount -t debugfs none /sys/kernel/debug
   ```
2. Check available sleep modes and switch temporarily to `s2idle`:
   ```sh
   cat /sys/power/mem_sleep
   echo s2idle | sudo tee /sys/power/mem_sleep
   ```
3. Record baseline sleep and power-domain counters before suspending:
   ```sh
   sudo cat /sys/kernel/debug/qcom_stats/system_stats
   sudo cat /sys/kernel/debug/qcom_stats/subsystem_sleep_stats
   sudo cat /sys/kernel/debug/pm_genpd/pm_genpd_summary
   ```
4. Suspend for 20–30 seconds and wake (via RTC alarm or power button):
   ```sh
   sudo rtcwake -m mem -s 20
   ```
   If `rtcwake` is unavailable or blocked, run `systemctl suspend` and press the power button after 20–30 seconds.
5. Immediately re-read the counters after resume:
   ```sh
   sudo cat /sys/kernel/debug/qcom_stats/system_stats
   sudo cat /sys/kernel/debug/qcom_stats/subsystem_sleep_stats
   sudo cat /sys/kernel/debug/pm_genpd/pm_genpd_summary
   ```
6. Interpret the results:
   - **`system_stats`**: Look at `aosd` (Always-On Sleep Domain) and `cxsd` (CX Shutdown). Both `count` and accumulated sleep duration must increment (`> 0`) across the `s2idle` cycle.
   - **`subsystem_sleep_stats`**: Confirm active remote processors/subsystems (such as `adsp`, `cdsp`, `wpss`/`wlan`) also increment their sleep counts instead of holding CX active.
   - **`pm_genpd_summary`**: Check for any power domains (`gdsc`, `rpmhpd`) stuck `on` with `0` active devices or active consumers preventing CX collapse.

If `cxsd` or `aosd` stays at `0`, proceed to Stage 2 carefully to diagnose whether the early-bringup kernel flags or a driver runtime-PM vote is blocking CX collapse.

---

## Stage 2: Remove the 3 Bringup Flags One by One (with A/B Rollback)

`config/caihong-direct-root-cmdline.txt` currently includes three bringup workarounds:

```text
clk_ignore_unused pd_ignore_unused regulator_ignore_unused
```

These keep unused clocks, power domains, and regulators enabled past `late_initcall`, which can prevent unused hardware blocks from idling into CXSD/AOSD.

### Pre-flight A/B Backup

1. Identify your running Linux slot and active slot metadata:
   ```sh
   sudo caihong-slot status
   ```
2. Back up the currently working boot partition image (`boot_a` or `boot_b`, matching your running Linux slot `<slot>`):
   ```sh
   sudo dd if=/dev/disk/by-partlabel/boot_<slot> of=/root/boot_backup_<slot>.img bs=4M status=progress
   ```
   Also keep a copy of a known-good `caihong-boot-linux-*.img` on a host PC with `fastboot` ready.
3. **Note on dual-boot A/B layout**: If the other slot holds Android, do **not** overwrite the Android boot partition; test on the Linux slot and recover via `fastboot` if early boot hangs. If both slots are dedicated to Linux testing (both `boot_a` and `boot_b` contain Linux boot images), you can flash the test image to the inactive slot without marking it successful and switch using `caihong-slot <test_slot> --reboot`.

### Incremental Removal Order

Remove **strictly ONE flag per build-flash-boot test cycle**, in this exact order:

1. **Remove `clk_ignore_unused`**
   - Edit `config/caihong-direct-root-cmdline.txt` to drop only `clk_ignore_unused`.
   - Rebuild the boot image (see `scripts/build-boot-v2.sh` or `scripts/build-kernel-release.sh`):
     ```sh
     FORCE=1 ./scripts/build-boot-v2.sh release/caihong-boot-test.img
     ```
   - Flash to the target slot (`sudo dd if=release/caihong-boot-test.img of=/dev/disk/by-partlabel/boot_<slot> bs=4M conv=fsync` and `sudo blockdev --flushbufs /dev/disk/by-partlabel/boot_<slot>`), then reboot.
   - Verify clean boot, display/GPU, UFS, Wi-Fi/BT, audio, cameras, sensors, USB, `dmesg` warnings, and Stage 1 `s2idle` + `deep` suspend/resume.
2. **Remove `pd_ignore_unused`** *(only after Step 1 passes)*
   - Edit `config/caihong-direct-root-cmdline.txt` to drop `pd_ignore_unused`.
   - Rebuild, flash, reboot, and re-verify all subsystems, `/sys/kernel/debug/pm_genpd/pm_genpd_summary`, and suspend/resume.
3. **Remove `regulator_ignore_unused`** *(only after Step 2 passes)*
   - Edit `config/caihong-direct-root-cmdline.txt` to drop `regulator_ignore_unused`.
   - Rebuild, flash, reboot, and re-verify all hardware (watch closely for brownouts on panel, touch, Wi-Fi, audio codecs, or camera sensors) and re-run Stage 1 `qcom_stats` checks.

### Rollback via A/B Slots

- **If Linux boots to a shell/SSH**:
  - Restore the backed-up boot partition on the active slot:
    ```sh
    sudo dd if=/root/boot_backup_<slot>.img of=/dev/disk/by-partlabel/boot_<slot> bs=4M conv=fsync
    sudo blockdev --flushbufs /dev/disk/by-partlabel/boot_<slot>
    sudo systemctl reboot
    ```
  - Or, if your other slot holds a known-good Linux image:
    ```sh
    sudo caihong-slot <good_slot> --reboot
    ```
- **If the test kernel hangs or panics before userspace** (`caihong-mark-boot-successful.service` will not mark the broken boot successful):
  1. Force reboot into bootloader (`Volume Down + Power`).
  2. From the host PC over USB:
     - If the alternate slot has a known-good Linux boot image:
       ```sh
       fastboot --set-active=<good_slot>
       fastboot reboot
       ```
     - Otherwise (Linux + Android dual-boot), re-flash the known-good Linux boot image to your Linux slot:
       ```sh
       fastboot flash boot_<linux_slot> caihong-boot-linux-<known-good>.img
       fastboot --set-active=<linux_slot>
       fastboot reboot
       ```

---

## Stage 3: Switch Default Sleep to `mem_sleep_default=s2idle`

> **Mandatory Gate:** Do **NOT** set `mem_sleep_default=s2idle` in `config/caihong-direct-root-cmdline.txt` until Stage 1 and Stage 2 confirm that **both `cxsd > 0` and `aosd > 0`** in `/sys/kernel/debug/qcom_stats/system_stats` during `s2idle` (and idle power drain is verified). Enabling `s2idle` without `cxsd` and `aosd` will cause heavy standby battery drain.

Once `cxsd > 0` and `aosd > 0` are confirmed in `s2idle`:

1. Append `mem_sleep_default=s2idle` to `config/caihong-direct-root-cmdline.txt` (and `config/caihong-direct-root-userdata-cmdline.txt` if applicable).
2. Rebuild and flash the boot image (`scripts/build-boot-v2.sh` / `scripts/build-kernel-release.sh`), then reboot.
3. Verify the default sleep mode and suspend/resume path:
   ```sh
   cat /sys/power/mem_sleep   # expected: [s2idle] deep
   sudo rtcwake -m mem -s 20
   sudo cat /sys/kernel/debug/qcom_stats/system_stats
   ```
4. Confirm `cxsd` and `aosd` counters increment and Wi-Fi, Bluetooth, display, input, and IRQ affinities (`/usr/lib/systemd/system-sleep/caihong-perf-tune`) recover cleanly after resume.
