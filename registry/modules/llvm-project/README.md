# llvm-project (`21.1.8.aemu`)

Configured from upstream `llvm/llvm-project` `llvmorg-21.1.8` (`https://github.com/llvm/llvm-project/releases/tag/llvmorg-21.1.8`) using LLVM's `utils/bazel/llvm-project-overlay/` to build a shared `libLLVM.so` from source for `third_party/mesa3d` (`lavapipe` and `llvmpipe`), plus the compiler-rt profile runtime for `bazel coverage` on Windows.

## Custom Overlays (`21.1.8.aemu/overlay/`)

- **`MODULE.bazel` & `vars.bzl`**: Declares `llvm-project` `21.1.8.aemu` and sets `LLVM_VERSION_MAJOR = 21`, `LLVM_VERSION_MINOR = 1`, `LLVM_VERSION_PATCH = 8`.
- **`BUILD.bazel`**: Defines `//:libLLVM.so` (`linkshared = True`, `soname = libLLVM.so`, `-Wl,-Bsymbolic`, `-Wl,-Bsymbolic-functions`, `-Wl,-z,nodelete`, and a `LLVM_AEMU_21.1` symbol version script restricting exports to Mesa's needed LLVM symbols with `local: *;` to isolate from any host `libLLVM.so` and allow `--gc-sections` dead-stripping), selects only the host-architecture CodeGen/Disassembler backend (`X86` on `x86_64`, `AArch64` on `arm64`), and exposes `@llvm-project//:llvm` via `cc_opt_alias` (wrapping `//llvm:llvm_shared` in `compilation_mode = "opt"`).
- **`llvm/libllvm_exports.bzl`**: Maintains the explicit `LLVM_AEMU_21.1` export allowlist used to generate `//llvm:llvm_version_script`.
- **`llvm/targets.bzl`**:
  - Restricts `llvm_targets` to `["X86"]` for `linux-x86_64` software rasterization instead of compiling all backend architectures.
  - Wraps `cc_library` with `alwayslink = True` so all LLVM component object files are included when linking the shared `//:libLLVM.so`.
  - Defines `cc_opt_alias` using `with_cfg` (`compilation_mode = "opt"`) so the entire LLVM subgraph is always built optimized even under `--config=debug`.
- **`llvm/BUILD.bazel`**:
  - Exposes `//llvm:libLLVM.so` via `cc_opt_alias` (pointing to `//:libLLVM.so`) and defines `//llvm:llvm_shared` (`srcs = ["//:libLLVM.so"]`, `deps = [":llvm_headers"]`), allowing `lavapipe` (`libvulkan_lvp.so`), `llvmpipe` (`libgallium_dri.so`), and emulator packaging targets to share a single `opt`-built `libLLVM.so`.
  - Adds `-std=c++17` and `-fno-rtti` to `llvm_copts` (matching `mesa3d`'s `-fno-rtti` ABI) and splits C/assembly sources in `lib/Support` into `:Support_c`.
- **`compiler-rt/BUILD.bazel`**: Defines `//compiler-rt:profile`, the source-based coverage runtime (`clang_rt.profile`) built from `compiler-rt/lib/profile` for Windows only, because the Windows clang prebuilt ships no MSVC compiler-rt.
  - `coverage:windows` in `toplevel.bazelrc` links it into every test through `--@bazel_tools//tools/cpp:link_extra_libs`. It writes raw profile version 10, which the clang prebuilt (`clang-r614150`) emits and its `llvm-profdata` reads; recheck this when updating either this module or the clang prebuilt.
  - Sets `features = ["-coverage"]` so a broad `--instrumentation_filter` never instruments the runtime itself, and is tagged `__DONT_DEPEND_ON_DEF_PARSER__` (like `@bazel_tools//tools/cpp:link_extra_lib`) to avoid a dependency cycle when `def_parser` is built from source.
- **`REPO.bazel`**: Calls `ignore_directories(["utils/bazel"])` so `@@llvm-project+//...` skips the un-mounted `utils/bazel/llvm-project-overlay/` template BUILD files in the upstream archive.

## Patches (`21.1.8.aemu/patches/`)

- **`a558d656043734cc4d02e0a0a12e4c308c28f8c7.patch`**: Upstream LLVM PR `#160804` (`[CodeGen] Get rid of incorrect std template specializations`), replacing stateful `std::less<RegisterRef>` / `std::equal_to<RegisterRef>` specializations with `llvm::rdf::RegisterRefLess` and `llvm::rdf::RegisterRefEqualTo`.
