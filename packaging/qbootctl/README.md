# qbootctl

`0001-bootctrl-give-active-type-guids-to-activated-slot.patch` 移植自上游
[linux-msm/qbootctl PR #10](https://github.com/linux-msm/qbootctl/pull/10)
（提交时上游尚未合并）。

## 问题

上游 `boot_ctl_set_active_slot_for_partitions()` 在切换 active 槽时，固定把当前
active 分区的 type GUID 写回 `_a`、把 inactive 的写回 `_b`，与目标槽无关。
从 `_a` 切换到 `_b` 时，`_b` 没有拿到 active 的 type GUID，ABL 校验槽位 GUID
失败，设备重启后进入 fastboot 而不是目标系统。从 `_b` 切回 `_a` 时这段逻辑
恰好正确，所以只有 `_a` → `_b` 方向暴露问题。

补丁按目标槽分配 `active_guid` / `inactive_guid`，两个方向都会正确交换
A/B 分区的 type GUID。

## 应用方式

`scripts/install-caihong-qbootctl-stage.sh` 在编译前对 `external/qbootctl`
的副本应用该补丁，补丁基于 `bootctrl_impl.c` blob `5586f72`（上游 `main`）。

## 验证情况

已核对补丁上下文与上游 `main`（`5002490`）的 `bootctrl_impl.c` 一致；同一补丁
在 Android 侧同源 qbootctl 上编译通过。提交时尚未在 Caihong rootfs 构建流程中
重建并实机验证 `_a` → `_b` 切换。
