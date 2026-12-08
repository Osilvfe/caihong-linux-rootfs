# Caihong Turnip compute profile

This patch targets [Mesa commit 42ebaf851fe811b893a620b32b3385f322e97ace](https://gitlab.freedesktop.org/mesa/mesa/-/commit/42ebaf851fe811b893a620b32b3385f322e97ace) and was tested on the OnePlus Pad Pro (OPD2404) with Adreno 750. The profile selects the patched Vulkan ICD for one application at a time.

## Build and run

From the Mesa source tree at the pinned commit, apply the patch and build the Turnip Vulkan ICD. The commands below assume the Mesa build dependencies are installed on AArch64 Linux.

```sh
git apply /path/to/caihong-linux-rootfs/packaging/mesa-turnip/0001-a7xx-compute.patch
meson setup build-turnip --buildtype=release \
    -Dvulkan-drivers=freedreno -Dfreedreno-kmds=msm,kgsl \
    -Dplatforms=wayland -Dgallium-drivers=[] -Dllvm=disabled \
    -Dopengl=false -Degl=disabled -Dgbm=disabled -Dglx=disabled \
    -Dgles1=disabled -Dgles2=disabled \
    -Dshader-cache=enabled -Dzlib=enabled -Dzstd=disabled -Dexpat=disabled
meson compile -C build-turnip
```

Select the build-tree ICD and the validated compiler options for a Vulkan application.

```sh
VK_DRIVER_FILES="$PWD/build-turnip/src/freedreno/vulkan/freedreno_devenv_icd.aarch64.json" \
IR3_SHADER_DEBUG=cs_branch_sink,cs_loop_ldib,cs_byte_isam,noearlypreamble \
    vulkaninfo --summary
```

The profile keeps expensive compute branches, moves read-only storage-buffer loads into their use branches, and selects load instructions for two-component and byte reads inside compute loops. The patch also caps the advertised workgroup size at 1024 invocations for compatibility with Geekbench Face Detection.

## Validation

At the Linux GPU ceiling of 834 MHz, Geekbench 6.7.1 Vulkan increased from [11,242](https://browser.geekbench.com/v6/compute/7009848) to [13,857](https://browser.geekbench.com/v6/compute/7009884) on the test device. Particle Physics and Stereo Matching replay outputs matched byte for byte. A 17-byte descriptor test covered out-of-range reads and a nonzero instruction offset. mpv played the test clip through Vulkan on Wayland.
