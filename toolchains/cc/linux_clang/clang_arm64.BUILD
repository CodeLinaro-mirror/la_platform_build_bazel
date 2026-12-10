load("@bazel_skylib//rules:copy_file.bzl", "copy_file")
load("@bazel_tools//tools/build_defs/cc:action_names.bzl", "ACTION_NAMES")
load("@goldfish_build//rules:simple_toolchain.bzl", "simple_toolchain")
load(
    "@goldfish_build//toolchains/cc:actions.bzl",
    "ARCHIVER_ACTIONS",
    "ASSEMBLE_ACTIONS",
    "CPP_COMPILE_ACTIONS",
    "C_COMPILE_ACTIONS",
    "LINK_ACTIONS",
    "LTO_BACKEND_ACTIONS",
    "LTO_INDEX_ACTIONS",
    "OBJC_COMPILE_ACTIONS",
)
load(
    "@goldfish_build//toolchains/cc:rules.bzl",
    "cc_tool",
    "cc_toolchain_import",
)

package(default_visibility = ["@toolchain_hub//:__subpackages__"])

# Android's linux-arm64 Clang prebuilt binaries are linked against musl and
# jemalloc.
_HOST_RUNTIME_LIBS = [
    ":lib/libc_musl.so",
    ":lib/libjemalloc5.so",
]

filegroup(
    name = "llvm_cov",
    srcs = [
        "bin/llvm-cov",
    ] + _HOST_RUNTIME_LIBS,
    visibility = ["//visibility:public"],
)

filegroup(
    name = "llvm_profdata",
    srcs = [
        "bin/llvm-profdata",
    ] + _HOST_RUNTIME_LIBS,
    visibility = ["//visibility:public"],
)

cc_tool(
    name = "llvm-cov",
    applied_actions = [
        "gcov",
        "llvm-cov",
    ],
    runfiles = _HOST_RUNTIME_LIBS,
    tool = ":bin/llvm-cov",
    visibility = ["//visibility:public"],
)

cc_tool(
    name = "llvm-profdata",
    applied_actions = ["llvm-profdata"],
    runfiles = _HOST_RUNTIME_LIBS,
    tool = ":bin/llvm-profdata",
    visibility = ["//visibility:public"],
)

cc_tool(
    name = "clang",
    applied_actions = C_COMPILE_ACTIONS + OBJC_COMPILE_ACTIONS + CPP_COMPILE_ACTIONS + ASSEMBLE_ACTIONS + LINK_ACTIONS + LTO_BACKEND_ACTIONS + LTO_INDEX_ACTIONS,
    runfiles = glob(
        [
            "bin/clang*",
            "bin/*lld",
            "lib/libxml2.so*",
        ],
        exclude = [
            "bin/clang++*",
            "bin/clang-check",
            "bin/clang-scan-deps",
            "bin/clangd",
            "bin/*clang-format",
            "bin/clang-tidy*",
        ],
    ) + _HOST_RUNTIME_LIBS,
    tool = ":bin/clang",
    visibility = ["//visibility:public"],
)

cc_tool(
    name = "archiver",
    applied_actions = ARCHIVER_ACTIONS,
    runfiles = _HOST_RUNTIME_LIBS,
    tool = ":bin/llvm-ar",
)

cc_tool(
    name = "strip",
    applied_actions = [ACTION_NAMES.strip],
    runfiles = [":bin/llvm-objcopy"] + _HOST_RUNTIME_LIBS,
    tool = ":bin/llvm-strip",
)

cc_tool(
    name = "clang-tidy",
    applied_actions = ["clang-tidy"],
    runfiles = glob(["bin/clang-tidy*"]) + _HOST_RUNTIME_LIBS + [
        ":lib/libedit.so.0",
        ":lib/libncurses.so.6",
    ],
    tool = ":bin/clang-tidy",
)

cc_toolchain_import(
    name = "libcxx",
    dynamic_mode_libs = [
        ":lib/aarch64-unknown-linux-gnu/libc++.so",
        ":lib/aarch64-unknown-linux-gnu/libc++abi.so",
    ],
    include_paths = [
        ":include/aarch64-unknown-linux-gnu/c++/v1",
        ":include/c++/v1",
    ],
    static_mode_libs = [
        ":lib/aarch64-unknown-linux-gnu/libc++.a",
        ":lib/aarch64-unknown-linux-gnu/libc++abi.a",
    ],
    support_files = glob(
        [
            "include/aarch64-unknown-linux-gnu/c++/v1/**",
            "include/c++/v1/**",
        ],
        # include/c++/v1/__config_site symlinks to the musl config
        # (_LIBCPP_HAS_MUSL_LIBC 1), which mismatches our glibc sysroot.
        # Exclude it so libc++ picks up the glibc config from
        # include/aarch64-unknown-linux-gnu/c++/v1 instead.
        exclude = ["include/c++/v1/__config_site"],
    ),
    visibility = ["//visibility:public"],
)

cc_toolchain_import(
    name = "compiler_hdrs",
    include_paths = glob(
        ["lib/clang/*/include"],
        exclude_directories = 0,
    ),
    support_files = glob([
        "lib/clang/*/include/**",
        "lib/clang/*/share/**",
    ]),
    visibility = ["//visibility:public"],
)

cc_toolchain_import(
    name = "compiler_rt",
    lib_search_paths = glob(
        ["lib/clang/*/lib/aarch64-unknown-linux-gnu"],
        exclude_directories = 0,
    ),
    support_files = glob(["lib/clang/*/lib/aarch64-unknown-linux-gnu/*"]),
    visibility = ["//visibility:public"],
    deps = [":compiler_hdrs"],
)

copy_file(
    name = "libunwind_as_libgcc",
    src = ":lib/aarch64-unknown-linux-gnu/libunwind.a",
    out = "lib_patch/aarch64-unknown-linux-gnu/libgcc_s.a",
    visibility = ["//visibility:private"],
)

cc_toolchain_import(
    name = "libunwind",
    libs = [
        ":lib/aarch64-unknown-linux-gnu/libunwind.a",
        ":libunwind_as_libgcc",
    ],
    visibility = ["//visibility:public"],
)

simple_toolchain(
    name = "objcopy",
    executable = ":bin/llvm-objcopy",
    runfiles = _HOST_RUNTIME_LIBS,
)

filegroup(
    name = "other_binaries",
    srcs = [
        "bin/llvm-ar",
        "bin/llvm-nm",
        "bin/llvm-objcopy",
        "bin/llvm-objdump",
        "bin/llvm-ranlib",
        "bin/llvm-strings",
        "bin/llvm-strip",
    ] + _HOST_RUNTIME_LIBS,
    visibility = ["//visibility:public"],
)
