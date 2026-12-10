# angle (`8127.20261125`)

ANGLE's `libEGL` and `libGLESv2` shared libraries built from source: OpenGL ES
on top of Vulkan (the host GPU's driver or lavapipe). b/587428176.

- **Source**: ANGLE (`https://chromium.googlesource.com/angle/angle`), branch
  `chromium/8127` (Chrome 158), commit
  `5325970247c108762b103c803fda46d81ce23c67` of 2026-11-25. `source.json`
  takes the archive of that commit from the GitHub mirror `google/angle`,
  because Gitiles archives are not byte-stable.
- **Version**: `<Chrome branch>.<date of the commit>`. ANGLE itself reports
  `2.1.29279 git hash: 5325970247c1`.
- **Platforms**: Linux x64 (`@goldfish_build//platforms:is_linux_x64`), macOS
  (`@platforms//os:macos`) and Windows (`@platforms//os:windows`, x64 and
  arm64). On other platforms its targets are incompatible, so Bazel skips
  them.

## What is built

ANGLE builds with GN, not Bazel. `overlay/BUILD.bazel` is generated from what
GN reports (`gn desc`) for the configurations in
[`tools/args.linux_x64.gn`](tools/args.linux_x64.gn) (Linux x64 release,
Vulkan back end only, offscreen display, no X11 or Wayland),
[`tools/args.mac_arm64.gn`](tools/args.mac_arm64.gn) (macOS release, Vulkan
back end only, native `DisplayVkMac` with `VK_EXT_metal_surface`, no Metal or
CGL; `mac_x64` produces the same ANGLE target graph) and
[`tools/args.win_x64.gn`](tools/args.win_x64.gn) (Windows release, Vulkan
back end only, native `DisplayVkWin32`, no Direct3D or desktop GL back end;
the same rules build arm64): share-context lock on, no desktop GL or OpenCL
front end, no tests.

- `@angle//:libEGL.so` / `@angle//:libGLESv2.so` on Linux x64,
  `@angle//:libEGL.dylib` / `@angle//:libGLESv2.dylib` on macOS and
  `@angle//:libEGL.dll` / `@angle//:libGLESv2.dll` on Windows, also
  reachable as `@angle//:libEGL` and `@angle//:libGLESv2`. `libEGL` loads
  `libGLESv2` from its own directory, so ship them together:
  `@angle//:gles_drivers` selects both for the target OS.
- They export the symbols of ANGLE's own `.def` files
  (`src/libEGL/libEGL_autogen.def`, `src/libGLESv2/libGLESv2_autogen.def`)
  and nothing else, through `cc_exported_shared_library` of
  `@goldfish_build//rules:symbol_exports.bzl`.
- The Vulkan loader is not linked in. On Linux, ANGLE opens `libvulkan.so` /
  `libvulkan.so.1` through the library search path (run path `$ORIGIN`). On
  macOS and Windows, `angle_use_custom_libvulkan = true` makes ANGLE open
  `libvulkan.dylib` or `vulkan-1.dll` from its own directory
  (`SearchType::ModuleDir`; on macOS plus run path `@loader_path`).
- On Windows the two DLLs use the C runtime DLLs of the Bazel toolchain (GN
  links the C runtime statically) and have no version resource:
  `src/libEGL/libEGL.rc` and `src/libGLESv2/libGLESv2.rc` are not compiled.

## Overlay

`tools/gn_to_bazel.py` writes everything in `<version>/overlay/`; of
`MODULE.bazel` it writes the lines between the two markers.

- `BUILD.bazel`: one rule per GN target (plus non-ARC `objc_library` helpers
  for ANGLE's macOS `.mm` sources), merging per-platform differences with
  `select()`. Of GN's compiler flags only the ones that select the language or
  the instruction set, or change what the code means, are kept (`KEPT_CFLAGS*`
  in the script, in the spelling of clang and of clang-cl); warnings are off
  (`-w`). Chromium's own C++ library is not used: the code builds with the
  toolchain's.
- `gen/angle/angle_commit.h`,
  `gen/<platform>/angle/ANGLEShaderProgramVersion.h`: the outputs of two GN
  actions that run Python (and git) at build time.
- `third_party/vulkan_memory_allocator/vma.cpp`: compiles the implementation
  of the `vulkan_memory_allocator` module's header with ANGLE's settings.

No third-party source is in the overlay. ANGLE also needs Chromium's wrapper
around zlib (`third_party/zlib/google/compression_utils_portable.{cc,h}`),
which the `zlib` module does not have. `MODULE.bazel` downloads those two
files with `http_file`, at the revision in ANGLE's `DEPS`, from
`chromium.googlesource.com`. That host's archives are not byte-stable, but
the single files it serves are: as base64 text, which a `genrule` decodes
with the `base64` of the build's shell (`--decode`, or `-d` for BusyBox on
the Windows build hosts).

## Dependencies

ANGLE's `DEPS` file pins its own revisions of these. The build uses the
modules the emulator already has, which are older for the first three; ANGLE
`8127` compiles against them.

| ANGLE `DEPS` entry | at `8127` | module used |
| --- | --- | --- |
| `third_party/vulkan-headers/src` | `73814d00` (1.4.366) | `vulkan-headers` 1.4.354 |
| `third_party/spirv-headers/src` | `fbf86836` | `spirv_headers` 1.4.341.0 |
| `third_party/spirv-tools/src` | `066042ec` | `spirv_tools` 2026.1 |
| `third_party/abseil-cpp` | `9a0a43cb` | `abseil-cpp` 20260526.0 |
| `third_party/zlib` | `9f9f52c6` | `zlib` 1.3.2, plus the two wrapper files at `9f9f52c6` |
| `third_party/vulkan_memory_allocator` | `7e55b011` | `vulkan_memory_allocator` 3.1.0-dev.7e55b011 (the same header) |

## Moving to another ANGLE revision

Needs Linux x64, Python 3, `buildifier`, and anonymous HTTPS access to
`github.com`, `*.googlesource.com` and `chrome-infra-packages.appspot.com`.
No ANGLE checkout, depot_tools or compiler.

1. Pick the commit: the tip of the branch of the current Chrome stable
   release (see ANGLE's `doc/ChoosingANGLEBranch.md`). Its date and commit
   count come from a clone without file contents:

   ```sh
   BRANCH=chromium/8127
   git clone --bare --filter=tree:0 --single-branch --branch $BRANCH \
       https://chromium.googlesource.com/angle/angle /tmp/angle.git
   COMMIT=$(git --git-dir=/tmp/angle.git rev-parse $BRANCH)
   DATE=$(git --git-dir=/tmp/angle.git show -s --format=%ci $COMMIT)
   POSITION=$(git --git-dir=/tmp/angle.git rev-list --count $COMMIT)
   ```

2. Get the source and let GN describe each platform (runs on Linux x64;
   `gn_desc.py` creates placeholders for the files of Xcode, Visual Studio
   and the Windows SDK that GN looks at). Windows is described twice: the
   rules come from x64, and arm64 is only compared with it in step 4.

   ```sh
   curl -L -o /tmp/angle.tar.gz \
       https://github.com/google/angle/archive/$COMMIT.tar.gz
   tar -xzf /tmp/angle.tar.gz -C /tmp
   tools/gn_desc.py --angle-root /tmp/angle-$COMMIT \
       --args tools/args.linux_x64.gn --gn-out out/linux_x64 \
       --out /tmp/angle_desc_linux_x64.json
   tools/gn_desc.py --angle-root /tmp/angle-$COMMIT \
       --args tools/args.mac_arm64.gn --gn-out out/macos \
       --out /tmp/angle_desc_macos.json
   tools/gn_desc.py --angle-root /tmp/angle-$COMMIT \
       --args tools/args.win_x64.gn --gn-out out/windows \
       --out /tmp/angle_desc_windows.json
   tools/gn_desc.py --angle-root /tmp/angle-$COMMIT \
       --args tools/args.win_x64.gn --target-cpu arm64 \
       --gn-out out/windows_arm64 \
       --out /tmp/angle_desc_windows_arm64.json
   ```

3. Copy the previous version directory to the new version, without its
   `overlay/BUILD.bazel`, `overlay/gen` and `overlay/third_party`. In
   `MODULE.bazel` and `overlay/MODULE.bazel` set the version; in
   `source.json` set `url`, `strip_prefix` and `integrity`
   (`echo sha256-$(openssl dgst -sha256 -binary /tmp/angle.tar.gz | base64)`).

4. Generate the overlay; this also writes the `http_file` rules into both
   copies of `MODULE.bazel`, formats `BUILD.bazel` and refreshes the
   `overlay` hashes in `source.json`. `--parity` stops the script if Windows
   arm64 does not translate to the same rules as x64:

   ```sh
   tools/gn_to_bazel.py \
       --platform linux_x64=/tmp/angle_desc_linux_x64.json=//out/linux_x64 \
       --platform macos=/tmp/angle_desc_macos.json=//out/macos \
       --platform windows=/tmp/angle_desc_windows.json=//out/windows \
       --parity \
       windows=/tmp/angle_desc_windows_arm64.json=//out/windows_arm64 \
       --angle-root /tmp/angle-$COMMIT \
       --commit $COMMIT --commit-date "$DATE" --commit-position $POSITION \
       --out <version>/overlay \
       --module-bazel <version>/MODULE.bazel \
       --module-bazel <version>/overlay/MODULE.bazel \
       --buildifier "$(command -v buildifier)" \
       --source-json <version>/source.json
   ```

5. Add the version to `metadata.json`, and change the `bazel_dep` in
   `toplevel.MODULE.bazel`.

The script stops, and says what to do, when the new revision needs a decision:
a dependency outside ANGLE that `EXTERNAL_DEPS` does not know, a GN action
other than the two above, or a change in the two Chromium targets that the
build file has its own rules for (the zlib wrapper and the allocator). When
`DEPS` moves `third_party/vulkan_memory_allocator`, add a version of that
module first (see its `README.md`).
